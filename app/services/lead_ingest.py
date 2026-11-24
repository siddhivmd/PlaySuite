"""Birthday enquiries from every lead source except a customer's own
WhatsApp chat (which services.enquiries.ingest files, as before).

Two entry points, used by every platform's processor:

* ``ingest_lead`` -- a lead with a person's details: a Facebook, Instagram
  or Google Ads lead form, or one person from an agency's list.
* ``ingest_chat`` -- a message in a Messenger or Instagram DM conversation,
  whose sender has no phone number.

The rules are WhatsApp's (services.enquiries): one open enquiry per contact
(``open_lock``), a family on file matched by mobile number, and the same lead
or message delivered twice stored once (``wa_messages.periskope_message_id``
is unique for every channel). A lead whose phone number already has an open
enquiry is added to that enquiry as a message ("Submitted Facebook lead form
…") instead of opening a second one.

Nothing here knows whether a lead is real or simulated: the simulator
(services.lead_simulator) hands the same payloads to the same processors.
Nothing here logs a name, a phone number or a form answer.
"""
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload

from ..enquiry_models import SOURCE_LABELS, BirthdayEnquiry, WaContact, WaMessage
from ..extensions import db
from . import enquiries as enq
from . import fm_common as fm
from . import periskope

logger = logging.getLogger(__name__)

# Column widths (enquiry_models).
ID_MAX = 191
NAME_MAX = 200
LABEL_MAX = 200
MEDIA_NAME_MAX = 255
BODY_MAX = periskope.BODY_MAX
ANSWER_MAX = 500
ANSWERS_MAX = 40

# The prefix of a contact's placeholder "phone" (see WaContact.phone).
_PLACEHOLDER_PREFIX = {"messenger": "m:", "instagram": "i:", "lead": "l:"}


@dataclass
class LeadResult:
    """What became of one lead or message: created | attached | duplicate |
    ignored, and the enquiry it is on."""
    result: str
    enquiry_id: int | None = None
    reason: str | None = None


@dataclass
class Lead:
    """One person's lead, from whichever platform. ``answers`` is every
    question and answer as the customer saw them, in order."""
    source: str
    # The id that makes a redelivery harmless, already namespaced
    # ("leadgen:<id>", "google:<id>", "<message id>#2"). Also the message id.
    lead_id: str
    name: str | None = None
    phone: str | None = None
    answers: list = field(default_factory=list)
    form_name: str | None = None
    campaign_name: str | None = None
    ad_name: str | None = None
    agency_name: str | None = None
    # The conversation line the lead adds: the form's answers, or the
    # agency's message (or sheet row).
    body: str = ""
    channel: str = "lead_form"
    sent_at: datetime | None = None
    message_type: str = "chat"
    media_name: str | None = None
    media_mime: str | None = None
    stored_file: str | None = None
    needs_review: bool = False
    # Read from the answers when the lead has them.
    party_date: object = None
    kids_count: int | None = None


# ── Small helpers ─────────────────────────────────────────────────────────

def fit_id(value):
    """An id that fits the 191-character columns: a longer one keeps its
    start and a hash of the whole, so it still matches its own redelivery."""
    value = str(value or "").strip()
    if len(value) <= ID_MAX:
        return value
    return value[:ID_MAX - 41] + "#" + hashlib.sha1(value.encode("utf-8")).hexdigest()


def clip(value, limit):
    """A one-line optional string: None when absent or blank."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    value = " ".join(str(value).split())
    return value[:limit] or None


def normalize_phone(value):
    """A phone number as the contacts store it -- country code + number,
    digits only -- or None when it is not one. Indian mobiles may come
    without the 91, with a leading 0 or 0091, spaced or dashed; any other
    number needs its country code (written with + or 00)."""
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    text = str(value).strip()
    plus = text.startswith("+") or text.startswith("00")
    digits = re.sub(r"\D", "", text)
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0") and enq._INDIAN_MOBILE.match(digits[1:]):
        digits = digits[1:]
    if enq._INDIAN_MOBILE.match(digits):
        return "91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return digits if enq._INDIAN_MOBILE.match(digits[2:]) else None
    if plus and 11 <= len(digits) <= 15:
        return digits
    return None


def placeholder_phone(channel, external_id):
    """The unique stand-in a contact with no number keeps in ``phone``: a
    channel letter, a colon and a hash -- never all digits, so no number,
    search or family match can ever reach it."""
    digest = hashlib.sha1(external_id.encode("utf-8")).hexdigest()
    return (_PLACEHOLDER_PREFIX[channel] + digest)[:20]


def lead_time(value):
    """A platform's time as naive UTC; anything unreadable, before 2000 or
    more than a day ahead is taken as now."""
    moment = periskope.parse_timestamp(value) if value not in (None, "") else datetime.utcnow()
    now = datetime.utcnow()
    if moment.year < 2000 or moment > now + timedelta(days=1):
        return now
    return moment


def question_label(key):
    """"which_branch_would_you_like?" -> "Which branch would you like?"."""
    text = " ".join(str(key or "").replace("_", " ").split())
    return text[:1].upper() + text[1:] if text else "Answer"


def answer_rows(pairs):
    """[(question, answer), …] -> [{"question", "answer"}, …], blank answers
    and anything beyond ANSWERS_MAX left out."""
    rows = []
    for question, answer in pairs:
        answer = clip(answer, ANSWER_MAX)
        question = clip(question, LABEL_MAX)
        if answer and question:
            rows.append({"question": question, "answer": answer})
        if len(rows) >= ANSWERS_MAX:
            break
    return rows


def summary_text(source, form_name, answers, extra_lines=()):
    """The message a lead form adds to the conversation:
    'Submitted Facebook lead form “Birthday Party Enquiry”:' and one line
    per answer."""
    head = f"Submitted {SOURCE_LABELS.get(source, 'lead form')}"
    if form_name:
        head += f" “{form_name}”"
    lines = [head + ":"] + [f"{row['question']}: {row['answer']}" for row in answers] + list(extra_lines)
    return "\n".join(lines)[:BODY_MAX]


# ── Party details from answers ────────────────────────────────────────────

_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%d %b %Y", "%d %B %Y",
                 "%b %d %Y", "%B %d %Y", "%d %b, %Y", "%d %B, %Y", "%b %d, %Y", "%B %d, %Y")


def _key(text):
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


def parse_party_date(value):
    """A party date from a form or sheet ("2026-12-12", "12/12/2026",
    "12 Dec 2026"), or None. Like a date typed in the portal, it must fall
    between a year back and two years ahead."""
    if value is None:
        return None
    if isinstance(value, datetime):
        day = value.date()
    elif hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"):
        day = value
    else:
        text = " ".join(str(value).replace(",", ", ").split()).strip()
        text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", text):
            text = text[:10]
        day = None
        for fmt in _DATE_FORMATS:
            try:
                day = datetime.strptime(text.replace(" ,", ","), fmt).date()
                break
            except ValueError:
                continue
        if day is None:
            return None
    today = fm.ist_today()
    if not today - timedelta(days=365) <= day <= today + timedelta(days=730):
        return None
    return day


def parse_kids_count(value):
    """The number of children from an answer like "20", "15-20 kids" or
    "around 25" (the first number), or None."""
    if value is None or isinstance(value, bool):
        return None
    match = re.search(r"\d+", str(value))
    if not match:
        return None
    number = int(match.group(0))
    return number if 1 <= number <= enq.KIDS_MAX else None


def is_date_question(question):
    key = _key(question)
    return "date" in key and "birth" not in key and "dob" not in key


def is_kids_question(question):
    key = _key(question)
    if "age" in key.split("_") or "name" in key:
        return False
    return any(word in key for word in ("kid", "child", "guest", "pax")) and any(
        word in key for word in ("number", "how_many", "no_of", "count", "total", "kids", "children", "guests"))


def party_details(answers):
    """(party date, number of children) from a lead's answers."""
    party_date = kids = None
    for row in answers:
        question, answer = row["question"], row["answer"]
        if party_date is None and is_date_question(question):
            party_date = parse_party_date(answer)
        if kids is None and is_kids_question(question):
            kids = parse_kids_count(answer)
    return party_date, kids


# ── Idempotency ───────────────────────────────────────────────────────────

def message_on_file(message_id):
    """(enquiry id,) of a message already stored under this id, or None."""
    return db.session.query(WaMessage.enquiry_id).filter(WaMessage.periskope_message_id == message_id).first()


def enquiry_on_file(external_id):
    return db.session.query(BirthdayEnquiry.id).filter(BirthdayEnquiry.external_id == external_id).first()


# ── Filing ────────────────────────────────────────────────────────────────

def _retrying(work):
    """``work()`` once more after a unique index refused it: a concurrent
    request saved the same lead, contact or open enquiry first, and the
    retry sees its row (the same pattern as services.enquiries.ingest)."""
    for attempt in (1, 2):
        try:
            return work()
        except IntegrityError:
            db.session.rollback()
            if attempt == 2:
                raise
            logger.info("Lead saved by a concurrent request first; filing it again")


def _phone_contact(phone, name):
    """The WhatsApp-number contact for ``phone``, created if new (with the
    family on file matched), its blank name filled in."""
    contact = WaContact.query.filter(WaContact.phone == phone).first()
    if contact is None:
        family = enq.match_family(phone)
        contact = WaContact(phone=phone, chat_id=f"{phone}@c.us", name="",
                            customer_id=family.id if family is not None else None)
        db.session.add(contact)
        db.session.flush()
    elif contact.customer_id is None:
        family = enq.match_family(phone)
        if family is not None:
            contact.customer_id = family.id
    if name and not (contact.name or "").strip():
        contact.name = name
    return contact


def _channel_contact(channel, external_id, name=None, resolve_name=None):
    """The contact with no number for ``channel:external_id``, created if
    new. ``resolve_name`` (a profile lookup) runs only for a new contact."""
    key = fit_id(f"{channel}:{external_id}")
    contact = WaContact.query.filter(WaContact.external_id == key).first()
    if contact is None:
        if not name and resolve_name is not None:
            name = enq.clean_contact_name(resolve_name())
        contact = WaContact(phone=placeholder_phone(channel, key), chat_id="", name=name or "",
                            channel=channel, external_id=key)
        db.session.add(contact)
        db.session.flush()
    elif name and not (contact.name or "").strip():
        contact.name = name
    return contact


def _open_enquiry(contact):
    return (BirthdayEnquiry.query.options(lazyload(BirthdayEnquiry.contact))
            .filter(BirthdayEnquiry.open_lock == contact.id).first())


def _file(contact, *, source, external_id, message, enquiry_fields, activity):
    """Adds ``message`` to the contact's open enquiry, or opens one with
    ``enquiry_fields``. Commits. Returns a LeadResult."""
    enquiry = _open_enquiry(contact)
    sent_at = message.sent_at
    if enquiry is None:
        enquiry = BirthdayEnquiry(
            contact_id=contact.id, customer_id=contact.customer_id, status="new", open_lock=contact.id,
            preview=enq.preview_for(message.body, message.message_type, message.media_name)[:200],
            first_message_at=sent_at, notes="", source=source, external_id=external_id, **enquiry_fields)
        db.session.add(enquiry)
        db.session.flush()
        enq._log_activity(enquiry, "created", source=source)
        outcome = "created"
    else:
        outcome = "attached"
        if enquiry.customer_id is None and contact.customer_id is not None:
            enquiry.customer_id = contact.customer_id
        # Only blanks are filled: never a date or a number someone has typed.
        if enquiry.party_date is None and enquiry_fields.get("party_date") is not None:
            enquiry.party_date = enquiry_fields["party_date"]
        if enquiry.kids_count is None and enquiry_fields.get("kids_count") is not None:
            enquiry.kids_count = enquiry_fields["kids_count"]
        text_preview = enq.preview_text(message.body)
        if text_preview and (not enquiry.preview or enq.is_media_label(enquiry.preview)):
            enquiry.preview = text_preview
        enquiry.first_message_at = enq._earlier(enquiry.first_message_at, sent_at)
        if activity:
            enq._log_activity(enquiry, "lead_added", source=source)
    enquiry.last_message_at = enq._later(enquiry.last_message_at, sent_at)
    enquiry.last_inbound_at = enq._later(enquiry.last_inbound_at, sent_at)
    enquiry.updated_at = datetime.utcnow()
    message.contact_id = contact.id
    message.enquiry_id = enquiry_id = enquiry.id
    message.direction = "in"
    message.status = "received"
    db.session.add(message)
    db.session.commit()
    if outcome == "created":
        logger.info("Birthday enquiry #%s created from a %s lead", enquiry_id, source)
    return LeadResult(outcome, enquiry_id)


def ingest_lead(lead):
    """Files one person's lead (see Lead). Idempotent on ``lead.lead_id``."""
    lead_id = fit_id(lead.lead_id)
    if not lead_id:
        return LeadResult("ignored", reason="no_lead_id")

    def work():
        on_file = message_on_file(lead_id)
        if on_file is not None:
            return LeadResult("duplicate", on_file.enquiry_id)
        on_file = enquiry_on_file(lead_id)
        if on_file is not None:
            return LeadResult("duplicate", on_file.id)
        name = enq.clean_contact_name(lead.name) if lead.name else None
        phone = normalize_phone(lead.phone)
        if phone:
            contact = _phone_contact(phone, name)
        else:
            contact = _channel_contact("lead", lead_id, name=name)
        answers = lead.answers or []
        party_date, kids = lead.party_date, lead.kids_count
        if party_date is None or kids is None:
            from_answers = party_details(answers)
            party_date = party_date if party_date is not None else from_answers[0]
            kids = kids if kids is not None else from_answers[1]
        message = WaMessage(
            body=(lead.body or "")[:BODY_MAX], message_type=lead.message_type or "chat",
            media_name=clip(lead.media_name, MEDIA_NAME_MAX), media_mime=clip(lead.media_mime, 100),
            periskope_message_id=lead_id, sent_at=lead.sent_at or datetime.utcnow(), channel=lead.channel,
            stored_file=lead.stored_file,
        )
        fields = {
            "form_name": clip(lead.form_name, LABEL_MAX), "campaign_name": clip(lead.campaign_name, LABEL_MAX),
            "ad_name": clip(lead.ad_name, LABEL_MAX), "agency_name": clip(lead.agency_name, LABEL_MAX),
            "form_answers_json": json.dumps(answers, ensure_ascii=False) if answers else None,
            "needs_review": True if (lead.needs_review or not phone) else None,
            "party_date": party_date, "kids_count": kids,
        }
        return _file(contact, source=lead.source, external_id=lead_id, message=message,
                     enquiry_fields=fields, activity=True)

    return _retrying(work)


def ingest_chat(source, channel, sender_id, message_id, body="", message_type="chat", media_url=None,
                media_mime=None, sent_at=None, resolve_name=None):
    """Files one inbound Messenger / Instagram DM message from ``sender_id``
    (the page-scoped id; such a sender has no phone number). The sender's
    name is looked up (``resolve_name``) only when the contact is new."""
    message_id = fit_id(message_id)
    sender_id = str(sender_id or "").strip()
    if not message_id or not sender_id:
        return LeadResult("ignored", reason="no_message_id")

    def work():
        on_file = message_on_file(message_id)
        if on_file is not None:
            return LeadResult("duplicate", on_file.enquiry_id)
        contact = _channel_contact(channel, sender_id, resolve_name=resolve_name)
        message = WaMessage(
            body=(body or "")[:BODY_MAX], message_type=message_type or "chat",
            media_url=periskope._http_url(media_url), media_mime=clip(media_mime, 100),
            periskope_message_id=message_id, sent_at=sent_at or datetime.utcnow(), channel=channel,
        )
        return _file(contact, source=source, external_id=message_id, message=message,
                     enquiry_fields={}, activity=False)

    return _retrying(work)
