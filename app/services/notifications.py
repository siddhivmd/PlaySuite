"""Parent notifications over WhatsApp, via Meta's Cloud API.

Sending is always best-effort: by the time this is called, the triggering
action (e.g. a cancellation) is already committed to the database, so a
delivery failure here must never surface as an error to the caller — it's
logged, and the caller records ``notified=False`` for manual follow-up.

Requires WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID to be configured (see
app/config.py); until a real WhatsApp Business phone number and template are
approved in Meta's dashboard, calls are logged and skipped.
"""
import logging

import requests
from flask import current_app

from . import whatsapp_budget

logger = logging.getLogger(__name__)


def _to_whatsapp_number(phone):
    phone = (phone or "").strip()
    return phone if phone.startswith("91") else f"91{phone}"


def send_whatsapp_template(to_phone, template_name, params=None, lang="en", header=None):
    """Returns the WhatsApp message id on success (used to correlate the
    delivery-status webhook back to this send), or None if skipped/failed.

    ``header`` is one already-built header parameter, for a template whose
    header is a document or image rather than text — see
    [send_receipt_document]. Omitted for the plain text templates, whose
    approved form has no header at all.
    """
    token = current_app.config.get("WHATSAPP_TOKEN")
    phone_number_id = current_app.config.get("WHATSAPP_PHONE_NUMBER_ID")
    if not token or not phone_number_id:
        logger.warning("WhatsApp not configured; skipping %s to %s", template_name, to_phone)
        return None

    # The monthly spending cap (services.whatsapp_budget): past it, nothing is
    # sent at all, by hand or automatically.
    if not whatsapp_budget.can_send():
        logger.warning("WhatsApp monthly limit reached; not sending %s", template_name)
        return None

    api_version = current_app.config.get("WHATSAPP_API_VERSION", "v20.0")
    body_params = [{"type": "text", "text": str(p)} for p in (params or [])]
    components = []
    # Header first: Meta rejects the message if the components are out of order
    # relative to the approved template.
    if header:
        components.append({"type": "header", "parameters": [header]})
    if body_params:
        components.append({"type": "body", "parameters": body_params})
    payload = {
        "messaging_product": "whatsapp",
        "to": _to_whatsapp_number(to_phone),
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": lang},
            "components": components,
        },
    }

    try:
        response = requests.post(
            f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and status >= 400:
            # Meta's own reason (template not approved, wrong language, ...) is
            # in the body; without it the log says only "400".
            logger.error("WhatsApp refused template %s to %s: %s",
                         template_name, to_phone, str(getattr(response, "text", ""))[:500])
        response.raise_for_status()
        messages = response.json().get("messages") or []
        message_id = messages[0]["id"] if messages else None
        if message_id:
            whatsapp_budget.record(template_name, message_id)
        return message_id
    except Exception:
        logger.exception("Failed to send WhatsApp template %s to %s", template_name, to_phone)
        return None


def send_cancellation_notice(phone, child_name, reason, refund_amount):
    """Uses a pre-approved "session_cancelled" utility template with three
    body variables: {{1}} child name, {{2}} reason, {{3}} refund amount.
    Returns the WhatsApp message id, or None if the send failed/was skipped."""
    return send_whatsapp_template(
        phone,
        current_app.config.get("WHATSAPP_CANCELLED_TEMPLATE") or "session_cancelled",
        params=[child_name, reason, f"{refund_amount:.2f}"],
    )


# ---------------------------------------------------------------------------
# Receipts
#
# A receipt is a PDF, which the text-template path above cannot carry. Meta
# sends a document one of two ways: it fetches a public URL, or it serves a
# media id that was uploaded to it first.
#
# Uploading is the only acceptable option here. A receipt URL that Meta could
# fetch is a URL anyone could fetch — every customer's name, phone number, kid
# and billing total on the open internet, guessable by bill number. The
# receipt endpoints are behind a bearer token precisely so that cannot happen,
# and this must not quietly undo that.
#
# So: POST the bytes to /media, get an id back, send the id. Nothing is ever
# published, and the id is useless to anyone without the account's token.
# ---------------------------------------------------------------------------

# Defaults; the live names come from config (WHATSAPP_*_TEMPLATE), since Meta
# never lets an approved template be renamed.
RECEIPT_TEMPLATE_NAME = "visit_receipt"
PACKAGE_RECEIPT_TEMPLATE_NAME = "package_receipt"


def upload_whatsapp_document(pdf_bytes, filename):
    """Uploads a PDF to the WhatsApp account's media store.

    Returns the media id, or None if the upload was skipped or failed. Meta
    keeps an uploaded file for 30 days, which is far longer than the seconds
    between this and the send that follows it.
    """
    return upload_whatsapp_media(pdf_bytes, filename, "application/pdf")


def upload_whatsapp_media(data, filename, mime_type):
    """Uploads a file (a PDF receipt, a PNG invitation card) to the WhatsApp
    account's media store. Returns the media id, or None."""
    token = current_app.config.get("WHATSAPP_TOKEN")
    phone_number_id = current_app.config.get("WHATSAPP_PHONE_NUMBER_ID")
    if not token or not phone_number_id:
        logger.warning("WhatsApp not configured; skipping media upload of %s", filename)
        return None
    if not whatsapp_budget.can_send():
        logger.warning("WhatsApp monthly limit reached; not uploading %s", filename)
        return None

    api_version = current_app.config.get("WHATSAPP_API_VERSION", "v20.0")
    try:
        response = requests.post(
            f"https://graph.facebook.com/{api_version}/{phone_number_id}/media",
            headers={"Authorization": f"Bearer {token}"},
            data={"messaging_product": "whatsapp", "type": mime_type},
            files={"file": (filename, data, mime_type)},
            timeout=30,  # a file upload, not a JSON post — 10s is not enough
        )
        response.raise_for_status()
        return response.json().get("id")
    except Exception:
        logger.exception("Failed to upload WhatsApp document %s", filename)
        return None


def send_receipt_document(phone, pdf_bytes, filename, child_name, bill_number, amount):
    """Sends a receipt PDF on WhatsApp.

    Uses a pre-approved "visit_receipt" utility template with a DOCUMENT header
    and three body variables: {{1}} child name, {{2}} bill number, {{3}} amount.

    Returns the WhatsApp message id, or None if it was skipped or failed. Like
    every send here it is best-effort: the visit is already checked out, billed
    and receipted by the time this runs, so a delivery failure is logged and
    reported, never raised at the till.
    """
    media_id = upload_whatsapp_document(pdf_bytes, filename)
    if not media_id:
        return None

    return send_whatsapp_template(
        phone,
        current_app.config.get("WHATSAPP_RECEIPT_TEMPLATE") or RECEIPT_TEMPLATE_NAME,
        params=[child_name, bill_number, f"{amount:.2f}"],
        header=_document_header(media_id, filename),
    )


def _document_header(media_id, filename):
    # filename is what the parent sees in their chat, so it carries the
    # receipt number rather than arriving as "document.pdf".
    return {"type": "document", "document": {"id": media_id, "filename": filename}}


def send_package_receipt_document(phone, pdf_bytes, filename, *, package_name, child_name,
                                  hours, valid_until, purchase_number, amount):
    """Sends a package-purchase receipt PDF on WhatsApp.

    Uses a pre-approved "package_receipt" utility template with a DOCUMENT
    header and six body variables: {{1}} package name, {{2}} child name,
    {{3}} hours, {{4}} valid until, {{5}} receipt number, {{6}} amount.

    Returns the WhatsApp message id, or None if it was skipped or failed --
    best-effort like every send here: the sale is already recorded.
    """
    media_id = upload_whatsapp_document(pdf_bytes, filename)
    if not media_id:
        return None

    return send_whatsapp_template(
        phone,
        current_app.config.get("WHATSAPP_PACKAGE_RECEIPT_TEMPLATE") or PACKAGE_RECEIPT_TEMPLATE_NAME,
        params=[package_name, child_name, hours, valid_until, purchase_number, f"{amount:.2f}"],
        header=_document_header(media_id, filename),
    )


EVENT_RECEIPT_TEMPLATE_NAME = "event_receipt"


def send_event_receipt_document(phone, pdf_bytes, filename, *, booking, receipt_number, amount):
    """Sends a booking's receipt (a birthday party, a school picnic, ...) on
    WhatsApp.

    Uses a pre-approved "event_receipt" utility template with a DOCUMENT
    header and three body variables: {{1}} what was booked, {{2}} receipt
    number, {{3}} amount. Returns the message id, or None -- best-effort like
    every send here: the booking is already recorded."""
    media_id = upload_whatsapp_document(pdf_bytes, filename)
    if not media_id:
        return None
    return send_whatsapp_template(
        phone,
        current_app.config.get("WHATSAPP_EVENT_RECEIPT_TEMPLATE") or EVENT_RECEIPT_TEMPLATE_NAME,
        params=[booking, receipt_number, f"{amount:.2f}"],
        header=_document_header(media_id, filename),
    )
