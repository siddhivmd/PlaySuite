"""WhatsApp leads: people who message the business WhatsApp number (usually
from a click-to-WhatsApp ad on Facebook or Instagram).

Called by the WhatsApp Cloud API webhook (app/blueprints/webhooks.py) after
its signature check. An incoming message from a number with no WhatsApp lead
in the last 30 days becomes a new lead (``leadgen_id = "wa:<message id>"``);
a later message from the same number is added to that lead instead. Nothing
is ever sent back from here.

Never raises on a payload it can't read: Meta only needs a 200.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...lead_models import Lead, LeadStatusHistory
from ...models import Customer
from .bus import bus
from .events import LeadCreated, LeadUpdated
from .service import local_phone

logger = logging.getLogger("leads.whatsapp")

SAME_LEAD_DAYS = 30
MAX_MESSAGES = 100          # messages kept on one lead
MAX_TEXT = 1000

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}\b")
# "City: Pune", "Location - Thane", "Area : Andheri West" on a line of its own.
CITY_RE = re.compile(r"^\s*(?:city|location|area|locality)\s*[:\-–]\s*([A-Za-z][A-Za-z .'-]{1,58})\s*$",
                     re.IGNORECASE | re.MULTILINE)


def _list(container, key):
    value = container.get(key) if isinstance(container, dict) else None
    return value if isinstance(value, list) else []


def _dict(container, key):
    value = container.get(key) if isinstance(container, dict) else None
    return value if isinstance(value, dict) else {}


def _str(value, limit):
    return str(value).strip()[:limit] if isinstance(value, (str, int, float)) else ""


def message_text(message):
    """What the person sent, as text (a placeholder for a photo, voice note...)."""
    kind = _str(message.get("type"), 20) or "text"
    if kind == "text":
        return _str(_dict(message, "text").get("body"), MAX_TEXT)
    if kind == "button":
        return _str(_dict(message, "button").get("text"), MAX_TEXT)
    if kind == "interactive":
        inter = _dict(message, "interactive")
        reply = _dict(inter, "button_reply") or _dict(inter, "list_reply")
        return _str(reply.get("title"), MAX_TEXT)
    caption = _str(_dict(message, kind).get("caption"), MAX_TEXT)
    label = {"image": "a photo", "video": "a video", "audio": "a voice note", "document": "a document",
             "sticker": "a sticker", "location": "a location", "contacts": "a contact"}.get(kind, "a message")
    return f"(Sent {label})" + (f" {caption}" if caption else "")


def extract_details(text):
    """An email address and a city, only when written plainly."""
    email = EMAIL_RE.search(text or "")
    city = CITY_RE.search(text or "")
    return {"email": email.group(0).lower()[:255] if email else "",
            "city": " ".join(city.group(1).split())[:120] if city else ""}


def incoming_messages(payload):
    """[(message, profile name)] for every message *from a customer* in a
    WhatsApp webhook body. Statuses and anything unreadable are skipped."""
    found = []
    for entry in _list(payload, "entry"):
        for change in _list(entry, "changes"):
            if not isinstance(change, dict):
                continue
            if change.get("field") not in (None, "messages"):
                continue
            value = _dict(change, "value")
            names = {}
            for contact in _list(value, "contacts"):
                if isinstance(contact, dict):
                    names[_str(contact.get("wa_id"), 32)] = _str(_dict(contact, "profile").get("name"), 200)
            for message in _list(value, "messages"):
                if not isinstance(message, dict):
                    continue
                sender = _str(message.get("from"), 32)
                if not sender or not _str(message.get("id"), 200):
                    continue
                name = names.get(sender) or next((n for n in names.values() if n), "")
                found.append((message, name))
    return found


def _when(message):
    try:
        stamp = int(str(message.get("timestamp")))
        return datetime.fromtimestamp(stamp, tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.utcnow()


def _entry(message_id, text, when):
    return {"key": "whatsapp_message", "messageId": message_id,
            "question": "WhatsApp message", "answer": text, "at": when.strftime("%Y-%m-%dT%H:%M:%SZ")}


def save_message(message, profile_name=""):
    """Stores one incoming message. Returns ``(lead, created)``, or
    ``(None, False)`` when it can't be used or was already stored."""
    message_id = _str(message.get("id"), 200)
    phone = local_phone(_str(message.get("from"), 32))
    if not message_id or not phone:
        return None, False
    leadgen_id = f"wa:{message_id}"[:64]
    text = message_text(message)
    when = _when(message)
    # Meta retries a webhook it thinks failed: the same message twice is one.
    if Lead.query.filter_by(leadgen_id=leadgen_id).first() is not None:
        return None, False
    since = datetime.utcnow() - timedelta(days=SAME_LEAD_DAYS)
    lead = (Lead.query.filter(Lead.source == "whatsapp", Lead.phone == phone,
                              db.or_(Lead.last_message_at >= since, Lead.submitted_at >= since))
            .order_by(Lead.submitted_at.desc(), Lead.id.desc()).first())
    details = extract_details(text)

    if lead is not None:
        answers = lead.answers
        if any(isinstance(a, dict) and a.get("messageId") == message_id for a in answers):
            return None, False
        answers.append(_entry(message_id, text, when))
        lead.answers_json = json.dumps(answers[-MAX_MESSAGES:])
        lead.last_message_at = max(when, lead.last_message_at or when)
        lead.seen_at = None   # shows as new again on the page
        if not lead.name and profile_name:
            lead.name = profile_name
        if not lead.email and details["email"]:
            lead.email = details["email"]
        if not lead.city and details["city"]:
            lead.city = details["city"]
        db.session.commit()
        bus.emit(LeadUpdated(lead_id=lead.id))
        return lead, False

    referral = _dict(message, "referral")
    source_url = _str(referral.get("source_url"), 500)
    platform = "instagram" if "instagram" in source_url.lower() else ("facebook" if referral else "whatsapp")
    answers = [_entry(message_id, text, when)]
    if referral:
        for label, key in (("Ad headline", "headline"), ("Ad text", "body"), ("Ad link", "source_url")):
            value = _str(referral.get(key), 500)
            if value:
                answers.append({"key": f"ad_{key}", "question": label, "answer": value})
    customer = Customer.query.filter_by(phone=phone).first() if len(phone) == 10 else None
    is_ad = _str(referral.get("source_type"), 20).lower() == "ad"
    lead = Lead(
        leadgen_id=leadgen_id, source="whatsapp", platform=platform,
        ad_id=(_str(referral.get("source_id"), 64) or None) if is_ad else None,
        ad_name=_str(referral.get("headline"), 200) or None, form_name="WhatsApp message",
        name=" ".join(profile_name.split())[:200], phone=phone, email=details["email"], city=details["city"],
        answers_json=json.dumps(answers), customer_id=customer.id if customer else None,
        status="NOT_REPLIED", submitted_at=when, last_message_at=when)
    db.session.add(lead)
    try:
        db.session.flush()
        db.session.add(LeadStatusHistory(lead_id=lead.id, from_status=None, to_status="NOT_REPLIED",
                                         note="WhatsApp message received" + (" from an ad" if referral else "")))
        db.session.commit()
    except IntegrityError:   # the same message arrived twice at once
        db.session.rollback()
        return None, False
    bus.emit(LeadCreated(lead_id=lead.id))
    return lead, True


def ingest(payload):
    """Every incoming message in the webhook body; returns how many were stored.
    One bad message never stops the rest, and nothing is raised."""
    stored = 0
    for message, name in incoming_messages(payload):
        try:
            lead, _ = save_message(message, name)
            stored += 1 if lead is not None else 0
        except Exception:  # noqa: BLE001 -- Meta only needs a 200
            db.session.rollback()
            logger.exception("WhatsApp message %s not stored as a lead", _str(message.get("id"), 80))
    return stored
