"""Meta WhatsApp Cloud API webhook — delivery/read status callbacks, and
incoming messages that become leads on the Meta AI Ads page.

Responsibilities:
1. GET: the one-time verification handshake Meta performs when the webhook
   URL is registered in the app dashboard.
2. POST: ongoing delivery-status events. Used to upgrade a Cancellation's
   `notified` flag from "the send call succeeded" to "WhatsApp actually
   delivered it", and to flip it back to False on an explicit failure.

No staff login is involved (Meta calls this, not a logged-in admin). Trust
comes from the shared verify token (GET) and, once ``WHATSAPP_APP_SECRET`` is
configured, from Meta's ``X-Hub-Signature-256`` header on every POST -- an
HMAC-SHA256 of the raw body keyed with the app secret. Without that secret
anyone could post fake "failed"/"delivered" statuses, so set it on any server
connected to Meta; left blank (development, the simulated demo) POSTs are
accepted unsigned as before, and the damage is still limited to a boolean
flag on a matching message id.

3. POST: messages people send to the business number (often from a
   click-to-WhatsApp ad) are stored as leads (services.leads.whatsapp) --
   only from a signed POST, or in MOCK_META_LEADS mode, never unsigned on a
   live server.
"""
import hashlib
import hmac
import logging

from flask import Blueprint, current_app, jsonify, request

from ..extensions import db
from ..models import Cancellation, CheckinSession, Event, PackagePurchase

webhooks_bp = Blueprint("webhooks", __name__, url_prefix="/webhooks")

logger = logging.getLogger(__name__)


@webhooks_bp.route("/whatsapp", methods=["GET"])
def verify_whatsapp_webhook():
    verify_token = current_app.config.get("WHATSAPP_VERIFY_TOKEN")
    mode = request.args.get("hub.mode")
    token = request.args.get("hub.verify_token")
    challenge = request.args.get("hub.challenge", "")

    if mode == "subscribe" and verify_token and token == verify_token:
        return challenge, 200
    return jsonify({"error": "Webhook verification failed. The mode or verify token does not match."}), 403


def _signature_ok(secret):
    """Whether X-Hub-Signature-256 is Meta's signature of this exact body."""
    sent = request.headers.get("X-Hub-Signature-256", "")
    if not sent.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), request.get_data(cache=True), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sent[len("sha256="):].strip().lower(), expected)


@webhooks_bp.route("/whatsapp", methods=["POST"])
def whatsapp_status_callback():
    secret = current_app.config.get("WHATSAPP_APP_SECRET")
    if secret and not _signature_ok(secret):
        logger.warning("WhatsApp webhook refused: missing or wrong X-Hub-Signature-256")
        return jsonify({"error": "The X-Hub-Signature-256 header is missing or does not match the request body."}), 401
    process_payload(request.get_json(silent=True) or {}, signed=bool(secret))

    # Meta only cares that this returns 200 promptly; retries otherwise.
    return jsonify({"ok": True})


def process_payload(payload, signed):
    """Everything a WhatsApp webhook body carries, once its signature has been
    checked (``signed``: it was checked against WHATSAPP_APP_SECRET). Also
    called by the Meta AI Ads page's "Simulate WhatsApp message" in mock mode,
    so a pretend message takes exactly the path a real one does."""
    try:
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                for status in change.get("value", {}).get("statuses", []):
                    _apply_status(status)
    except Exception:
        logger.exception("Failed to process WhatsApp webhook payload")
    _incoming_leads(payload, signed=signed)


def _incoming_leads(payload, signed):
    """Messages *from* customers become leads on the Meta AI Ads page
    (services.leads.whatsapp). Only from a signed webhook -- or in mock mode
    (development, tests) -- since a lead is something staff act on: unsigned,
    anyone could post fake ones. Statuses above are unaffected by this."""
    try:
        from ..services.leads import whatsapp

        if not whatsapp.incoming_messages(payload):
            return
        if not signed and not current_app.config.get("MOCK_META_LEADS", True):
            logger.error("WhatsApp messages not stored as leads: WHATSAPP_APP_SECRET is not set")
            return
        whatsapp.ingest(payload)
    except Exception:  # noqa: BLE001 -- Meta only needs a 200
        db.session.rollback()
        logger.exception("Failed to store WhatsApp messages as leads")


def _apply_status(status):
    """Upgrades "we sent it" to "WhatsApp delivered it", for every kind of
    message this app sends — a cancellation notice, a visit receipt or a
    package receipt.

    A message id belongs to exactly one of them, so whichever matches is the
    one to update; an id matching none is some other message on the same
    WhatsApp number and is ignored rather than treated as an error.
    """
    message_id = status.get("id")
    state = status.get("status")
    if not message_id or not state:
        return
    if state not in ("delivered", "read", "failed"):
        return  # "sent" adds nothing over what the send call already told us
    delivered = state != "failed"
    if not delivered:
        # Meta's reason is the only way to tell "not on WhatsApp" from a
        # template or media problem. Codes and titles only, no phone number.
        reasons = "; ".join(
            f"{e.get('code')} {e.get('title') or e.get('message') or ''} "
            f"{(e.get('error_data') or {}).get('details') or ''}".strip()
            for e in (status.get("errors") or [])
        )
        logger.warning("WhatsApp message %s failed: %s", message_id, reasons or "no reason given")

    cancellation = Cancellation.query.filter_by(whatsapp_message_id=message_id).first()
    if cancellation:
        cancellation.notified = delivered
        db.session.commit()
        return

    receipt = CheckinSession.query.filter_by(
        receipt_whatsapp_message_id=message_id
    ).first()
    if receipt:
        receipt.receipt_sent = delivered
        db.session.commit()
        return

    package_receipt = PackagePurchase.query.filter_by(
        receipt_whatsapp_message_id=message_id
    ).first()
    if package_receipt:
        package_receipt.receipt_sent = delivered
        db.session.commit()
        return

    event_receipt = Event.query.filter_by(receipt_whatsapp_message_id=message_id).first()
    if event_receipt:
        event_receipt.receipt_sent = delivered
        db.session.commit()
