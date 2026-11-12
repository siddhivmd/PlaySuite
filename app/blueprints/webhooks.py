"""Meta WhatsApp Cloud API webhook — delivery/read status callbacks.

Two responsibilities:
1. GET: the one-time verification handshake Meta performs when the webhook
   URL is registered in the app dashboard.
2. POST: ongoing delivery-status events. Used to upgrade a Cancellation's
   `notified` flag from "the send call succeeded" to "WhatsApp actually
   delivered it", and to flip it back to False on an explicit failure.

Unauthenticated by design (Meta calls this, not a logged-in admin) — trust
is established via the shared verify token (GET) and, implicitly, by only
ever downgrading/upgrading a boolean flag on a matching message id (POST).
"""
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
    return jsonify({"error": "Verification failed"}), 403


@webhooks_bp.route("/whatsapp", methods=["POST"])
def whatsapp_status_callback():
    payload = request.get_json(silent=True) or {}
    try:
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                for status in change.get("value", {}).get("statuses", []):
                    _apply_status(status)
    except Exception:
        logger.exception("Failed to process WhatsApp webhook payload")

    # Meta only cares that this returns 200 promptly; retries otherwise.
    return jsonify({"ok": True})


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
