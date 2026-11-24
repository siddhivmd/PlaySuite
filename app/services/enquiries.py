"""Birthday party enquiries: the rules of the WhatsApp inbox.

A customer's message on the central WhatsApp number (services.periskope)
becomes an *enquiry* -- one per customer while it is open -- that the Super
Admin assigns to a branch's manager, who replies to the customer and follows
it up until it is booked, lost or closed.

Who sees what is decided here, for every read and write (``visible_query``):
the Super Admin sees every enquiry whatever branch is selected; a Branch
Manager sees their own branch's and any assigned to them; nobody else sees
any. An enquiry someone may not see answers exactly like one that does not
exist (404), so an id never confirms that it is real.

Settings are installation-wide rows in ``app_settings`` (keys ``enq.*``).
Nothing here logs a message body or a full phone number.
"""
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import and_, case, false, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import contains_eager, joinedload, lazyload

from ..enquiry_models import (
    DEFAULT_SOURCE, OPEN_STATUSES, SOURCE_CODES, SOURCE_LABELS, SOURCE_SHORT_LABELS, SOURCES, BirthdayEnquiry,
    EnquiryActivity, EnquiryAlertPhone, EnquiryNotification, WaContact, WaMessage, source_of,
)
from ..extensions import db
from ..models import AdminUser, AppSetting, Child, Customer, Firm, to_iso_utc
from . import fm_common as fm
from . import periskope
from .background import run_soon
from .fm_common import FmError
from .validation import NAME_MAX_LENGTH, has_markup_chars, markup_chars_error, tidy_name

logger = logging.getLogger(__name__)

NOT_FOUND = "This enquiry could not be found. Please refresh the page and try again."

TABS = ("new", "reply_not_sent", "assigned", "in_progress", "open", "booked", "lost", "closed", "all")
IN_PROGRESS_STATUSES = ("contacted", "quoted")

CLOSE_REASONS = (
    ("not_party", "Not a party enquiry"),
    ("spam", "Spam"),
    ("duplicate", "Duplicate"),
    ("other", "Other"),
)
LOST_REASONS = (
    ("price", "Price too high"),
    ("date_unavailable", "Date or slot not available"),
    ("booked_elsewhere", "Booked elsewhere"),
    ("no_response", "No response from the customer"),
    ("plans_changed", "Plans changed"),
    ("other", "Other"),
)
CLOSE_REASON_LABELS = dict(CLOSE_REASONS)
LOST_REASON_LABELS = dict(LOST_REASONS)
# How a closed enquiry is described in "This enquiry is already …".
_CLOSED_WORDS = {"booked": "booked", "lost": "marked as lost", "closed": "closed"}

LIST_LIMIT_DEFAULT = 50
LIST_LIMIT_MAX = 100
DETAIL_MESSAGES = 200
DETAIL_ACTIVITY = 100
NOTE_MAX = 1000
NOTES_MAX = 2000
OUTCOME_NOTE_MAX = 500
SIMULATED_TEXT_MAX = 1000
KIDS_MAX = 500

# ── Preview ───────────────────────────────────────────────────────────────

PREVIEW_MAX = 140
MEDIA_LABELS = {
    "image": "[Photo]", "video": "[Video]", "document": "[Document]", "audio": "[Audio]",
    "ptt": "[Voice note]", "location": "[Location]", "vcard": "[Contact card]",
    "poll_creation": "[Poll]", "sticker": "[Sticker]",
}
OTHER_LABEL = "[Message]"
_LABEL_RE = re.compile(r"^\[(Photo|Video|Document(: .*)?|Audio|Voice note|Location|Contact card|Poll|Sticker|"
                       r"Message)\]$", re.DOTALL)


def _cut(text, limit):
    """``text`` in at most ``limit`` characters, cut on a word boundary."""
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:  # a long unbroken word (a link) is cut where it is
        cut = cut[:space]
    return cut.rstrip(" ,.;:-") + "…"


def preview_text(body):
    """The message's text on one line, or "" when it has none."""
    return _cut(" ".join((body or "").split()), PREVIEW_MAX)


def media_label(message_type, media_name=None):
    if message_type == "document" and media_name:
        return f"[Document: {_cut(' '.join(media_name.split()), 150)}]"
    return MEDIA_LABELS.get(message_type, OTHER_LABEL)


def preview_for(body, message_type, media_name=None):
    """What the list shows for a message: its text, else a label by type."""
    return preview_text(body) or media_label(message_type, media_name)


def is_media_label(preview):
    return bool(_LABEL_RE.match(preview or ""))


# ── Phones, names and families ────────────────────────────────────────────

_INDIAN_MOBILE = re.compile(r"^[6-9]\d{9}$")


def phone_from_chat_id(chat_id):
    """"919876543210@c.us" -> "919876543210" ("" when it is not a number)."""
    head = str(chat_id or "").strip().split("@", 1)[0]
    return head if head.isdigit() and head.isascii() else ""


def local_mobile(phone):
    """The 10-digit mobile number of an Indian WhatsApp number (91 + a mobile),
    which is how families are stored; None for any other number."""
    phone = str(phone or "")
    if len(phone) == 12 and phone.startswith("91") and _INDIAN_MOBILE.match(phone[2:]):
        return phone[2:]
    return None


def display_phone(phone):
    """"+91 98765 43210" for an Indian mobile, "+<digits>" otherwise."""
    phone = str(phone or "")
    if not phone:
        return ""
    local = local_mobile(phone)
    if local:
        return f"+91 {local[:5]} {local[5:]}"
    return f"+{phone}"


def family_name(customer):
    """The family's name when it is a real one -- the same rule as
    Customer.to_dict(), which shows "—" for a blank name or a phone number
    typed in as one."""
    if customer is None:
        return None
    name = (customer.name or "").strip()
    bare = name.replace("+", "").replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if not name or name == "—" or name == (customer.phone or "").strip() or (bare.isdigit() and len(bare) >= 7):
        return None
    return name


def match_family(phone):
    """The family on file whose mobile or alternate number is this WhatsApp
    number (the oldest when several share it), or None."""
    local = local_mobile(phone)
    if not local:
        return None
    return (Customer.query.filter(or_(Customer.phone == local, Customer.alt_phone == local))
            .order_by(Customer.id).first())


def display_name(enquiry):
    """The name typed in the portal (or Periskope's), else the family's;
    None when there is neither, and the screens show the number."""
    contact = enquiry.contact
    name = (contact.name or "").strip() if contact else ""
    return name or family_name(enquiry.customer)


def contact_phone(contact):
    """The contact's phone number, or "" for one that has none (a Messenger
    or Instagram sender, or a lead that gave none: see WaContact.phone)."""
    return contact.phone if contact is not None and contact.has_phone else ""


def who_label(enquiry):
    """How a message or notification names the customer: their name, else
    their number, else where the lead came from."""
    name = display_name(enquiry)
    if name:
        return name
    phone = contact_phone(enquiry.contact)
    if phone:
        return display_phone(phone)
    return enquiry.agency_name or SOURCE_LABELS.get(source_of(enquiry), "Unknown")


def clean_contact_name(name):
    """A name from Periskope fit to show: one line, no < or >, not just the
    phone number again, and no longer than a typed name may be."""
    if not isinstance(name, str):
        return None
    name = tidy_name(name.replace("<", "").replace(">", ""))[:NAME_MAX_LENGTH].strip()
    bare = name.replace("+", "").replace(" ", "").replace("-", "")
    if not name or (bare.isdigit() and len(bare) >= 7):
        return None
    return name


def user_name(user):
    return (user.name or user.email) if user is not None else None


# ── Settings ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Setting:
    api_key: str
    db_key: str
    default: object
    kind: str  # int | bool | time
    low: int = 0
    high: int = 0
    # Fits "Please enter …" (int, time) or "Please choose on or off for …" (bool).
    label: str = ""


SETTINGS = (
    _Setting("unassignedOverdueMinutes", "enq.unassigned_overdue_minutes", 15, "int", 5, 1440,
             "the minutes before a new enquiry counts as overdue"),
    _Setting("replyOverdueMinutes", "enq.reply_overdue_minutes", 60, "int", 10, 2880,
             "the minutes before a reply that has not been sent counts as overdue"),
    _Setting("autoReminderEnabled", "enq.auto_reminder_enabled", False, "bool", label="automatic reminders"),
    _Setting("autoReminderAfterMinutes", "enq.auto_reminder_after_minutes", 120, "int", 30, 2880,
             "the minutes before the first automatic reminder"),
    _Setting("autoReminderRepeatMinutes", "enq.auto_reminder_repeat_minutes", 120, "int", 30, 2880,
             "the minutes between automatic reminders"),
    _Setting("autoReminderMax", "enq.auto_reminder_max", 3, "int", 1, 10,
             "the number of automatic reminders"),
    _Setting("quietHoursStart", "enq.quiet_hours_start", "21:00", "time", label="the start of the quiet hours"),
    _Setting("quietHoursEnd", "enq.quiet_hours_end", "10:00", "time", label="the end of the quiet hours"),
    _Setting("whatsappAlerts", "enq.whatsapp_alerts", False, "bool", label="WhatsApp alerts"),
)


_INT_MAX = 2**31 - 1  # an INT column; a larger id is no row, not a database error


def _int_value(value):
    """A whole number from JSON or a query string, else None. True/False,
    fractions and numbers no INT column can hold are not numbers here."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        value = int(value) if value.is_integer() else None
    elif isinstance(value, str):
        value = int(value) if re.fullmatch(r"\s*-?[0-9]{1,9}\s*", value) else None
    if not isinstance(value, int) or abs(value) > _INT_MAX:
        return None
    return value


def _hhmm(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,2}:\d{2}", value.strip()):
        return None
    try:
        return datetime.strptime(value.strip(), "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


def _read_setting(setting, stored):
    """A stored value, or the default when it is missing or unreadable."""
    if stored is None:
        return setting.default
    if setting.kind == "int":
        number = _int_value(stored)
        return number if number is not None and setting.low <= number <= setting.high else setting.default
    if setting.kind == "bool":
        return {"true": True, "1": True, "false": False, "0": False}.get(str(stored).strip().lower(),
                                                                         setting.default)
    return _hhmm(stored) or setting.default


def load_settings():
    """Every setting by its API key, defaults filled in. One query."""
    stored = {row.key: row.value for row in AppSetting.query.filter(
        AppSetting.key.in_([s.db_key for s in SETTINGS])).all()}
    return {s.api_key: _read_setting(s, stored.get(s.db_key)) for s in SETTINGS}


def _parse_setting(setting, value):
    """The value to store, or FmError naming the field and its range."""
    if setting.kind == "int":
        number = _int_value(value)
        if number is None or not setting.low <= number <= setting.high:
            raise FmError(f"Please enter {setting.label} as a whole number from {setting.low:,} to "
                          f"{setting.high:,}.", 400, setting.api_key)
        return str(number)
    if setting.kind == "bool":
        if not isinstance(value, bool):
            raise FmError(f"Please choose on or off for {setting.label}.", 400, setting.api_key)
        return "true" if value else "false"
    parsed = _hhmm(value)
    if parsed is None:
        raise FmError(f"Please enter {setting.label} as a time, for example 21:00.", 400, setting.api_key)
    return parsed


def reason_list(reasons):
    return [{"code": code, "label": label} for code, label in reasons]


def simulator_allowed():
    """The test-message tool files fake customer messages, so it runs only
    where that is intended: development, tests, the DEMO=1 demo, or a server
    that set ENQUIRY_SIMULATOR_ALLOWED=true on purpose."""
    cfg = current_app.config
    return bool(cfg.get("DEBUG") or cfg.get("TESTING") or cfg.get("DEMO_MODE")
                or cfg.get("ENQUIRY_SIMULATOR_ALLOWED"))


def settings_view(webhook_url, lead_urls=None):
    """The settings response: every setting, plus how Periskope and the
    other lead sources are set up on this server (never a key itself) and
    the reason lists."""
    cfg = current_app.config
    data = load_settings()
    data["simulatorAvailable"] = simulator_allowed()
    data["periskope"] = {
        "webhookConfigured": bool(str(cfg.get("PERISKOPE_SIGNING_KEY") or "").strip()),
        "apiConfigured": periskope.api_configured(),
        "phone": periskope.digits(cfg.get("PERISKOPE_PHONE")) or None,
        "webhookUrl": webhook_url,
    }
    lead_urls = lead_urls or {}

    def is_set(name):
        return bool(str(cfg.get(name) or "").strip())

    agency_count = len([e for e in str(cfg.get("AGENCY_NUMBERS") or "").split(",") if re.sub(r"\D", "", e)])
    data["leadSources"] = {
        "meta": {"webhookUrl": lead_urls.get("meta"), "appSecretSet": is_set("META_APP_SECRET"),
                 "verifyTokenSet": is_set("META_VERIFY_TOKEN"), "pageTokenSet": is_set("META_PAGE_ACCESS_TOKEN")},
        "google": {"webhookUrl": lead_urls.get("google"), "keySet": is_set("GOOGLE_LEAD_KEY")},
        "agencyNumbers": agency_count,
    }
    data["closeReasons"] = reason_list(CLOSE_REASONS)
    data["lostReasons"] = reason_list(LOST_REASONS)
    return data


def update_settings(admin, data):
    """Saves any subset of the settings; unknown keys are ignored. Every
    value is checked before anything is saved."""
    _require_admin(admin, "change the enquiry settings")
    data = data if isinstance(data, dict) else {}
    values = {s.db_key: _parse_setting(s, data[s.api_key]) for s in SETTINGS if s.api_key in data}
    if not values:
        return
    for attempt in (1, 2):
        try:
            for db_key, value in values.items():
                row = db.session.get(AppSetting, db_key)
                if row is None:
                    db.session.add(AppSetting(key=db_key, value=value))
                else:
                    row.value = value
            db.session.commit()
            return
        except IntegrityError:
            # Another save created the row first; the second pass updates it.
            db.session.rollback()
            if attempt == 2:
                raise


# ── Who sees what ─────────────────────────────────────────────────────────

def is_admin(admin):
    return admin is not None and admin.role == "super_admin"


def _visible_condition(admin):
    """None = everything (the Super Admin)."""
    if is_admin(admin):
        return None
    if admin is not None and admin.role == "manager":
        mine = BirthdayEnquiry.assigned_to_id == admin.id
        if admin.firm_id is not None:
            return or_(BirthdayEnquiry.firm_id == admin.firm_id, mine)
        return mine
    return false()


def _can_see(admin, enquiry):
    """The same rule as _visible_condition, for a row already loaded."""
    if is_admin(admin):
        return True
    if admin is None or admin.role != "manager":
        return False
    return enquiry.assigned_to_id == admin.id or (
        admin.firm_id is not None and enquiry.firm_id == admin.firm_id)


def visible_query(admin):
    condition = _visible_condition(admin)
    query = BirthdayEnquiry.query
    return query if condition is None else query.filter(condition)


def get_visible(admin, enquiry_id, lock=False, options=()):
    """The enquiry if this person may see it; else the same 404 as for one
    that does not exist. ``lock`` re-reads it under a row lock for a change,
    so two people acting at once are applied one after the other."""
    enquiry_id = _int_value(enquiry_id)
    enquiry = None
    if enquiry_id is not None:
        enquiry = visible_query(admin).options(*options).filter(BirthdayEnquiry.id == enquiry_id).first()
    if enquiry is not None and lock:
        _lock(enquiry)
        if not _can_see(admin, enquiry):
            enquiry = None
    if enquiry is None:
        raise FmError(NOT_FOUND, 404)
    return enquiry


def _lock(enquiry):
    """Re-reads the enquiry ``FOR UPDATE`` -- its own row only (the contact is
    not joined into the lock) and its latest committed values."""
    (BirthdayEnquiry.query.options(lazyload(BirthdayEnquiry.contact))
     .filter(BirthdayEnquiry.id == enquiry.id).with_for_update().populate_existing().first())


def _require_admin(admin, action):
    if not is_admin(admin):
        raise FmError(f"Only the Super Admin can {action}.", 403)


def _log_activity(enquiry, action, admin=None, **details):
    db.session.add(EnquiryActivity(
        enquiry_id=enquiry.id,
        user_id=admin.id if admin is not None else None,
        user_name=(user_name(admin) or "System")[:120] if admin is not None else "System",
        action=action,
        details_json=json.dumps(details, default=str),
    ))


# ── Overdue ───────────────────────────────────────────────────────────────

def overdue_state(enquiry, settings, now):
    """("unassigned" | "reply" | None, since when)."""
    if enquiry.status == "new" and enquiry.created_at is not None:
        since = enquiry.created_at + timedelta(minutes=settings["unassignedOverdueMinutes"])
        if since <= now:
            return "unassigned", since
    if (enquiry.status in OPEN_STATUSES and enquiry.reply_status == "not_sent"
            and enquiry.assigned_at is not None):
        since = enquiry.assigned_at + timedelta(minutes=settings["replyOverdueMinutes"])
        if since <= now:
            return "reply", since
    return None, None


# ── Serializers ───────────────────────────────────────────────────────────

def _iso(value):
    return to_iso_utc(value)


def serialize_row(enquiry, viewer, settings, now):
    """One enquiry as the list shows it (and the base of the detail). Reads
    only the contact, family, branch and assignee -- eager-loaded by the
    list, so a page of rows costs no extra queries."""
    contact = enquiry.contact
    overdue, since = overdue_state(enquiry, settings, now)
    phone = contact_phone(contact)
    source = source_of(enquiry)
    return {
        "id": enquiry.id,
        "name": display_name(enquiry) or (None if phone else who_label(enquiry)),
        "phone": phone,
        "phoneDisplay": display_phone(phone),
        "source": source,
        "sourceLabel": SOURCE_LABELS.get(source, source),
        "sourceShort": SOURCE_SHORT_LABELS.get(source, source),
        "needsReview": bool(enquiry.needs_review),
        "agencyName": enquiry.agency_name,
        "formName": enquiry.form_name,
        "campaignName": enquiry.campaign_name,
        "preview": enquiry.preview or "",
        "status": enquiry.status,
        "replyStatus": enquiry.reply_status,
        "firmId": enquiry.firm_id,
        "firmName": enquiry.firm.name if enquiry.firm is not None else None,
        "assignedToId": enquiry.assigned_to_id,
        "assignedToName": user_name(enquiry.assigned_to),
        "reminderCount": enquiry.reminder_count or 0,
        "lastReminderAt": _iso(enquiry.last_reminder_at),
        "partyDate": enquiry.party_date.isoformat() if enquiry.party_date else None,
        "kidsCount": enquiry.kids_count,
        "bookingId": enquiry.booking_id,
        "createdAt": _iso(enquiry.created_at),
        "assignedAt": _iso(enquiry.assigned_at),
        "replySentAt": _iso(enquiry.reply_sent_at),
        "firstMessageAt": _iso(enquiry.first_message_at),
        "lastMessageAt": _iso(enquiry.last_message_at),
        "lastInboundAt": _iso(enquiry.last_inbound_at),
        "unseen": bool(viewer is not None and enquiry.assigned_to_id == viewer.id
                       and enquiry.assignee_seen_at is None),
        "overdue": overdue,
        "overdueSince": _iso(since),
    }


def outcome_label(enquiry):
    code = enquiry.outcome_reason
    if not code:
        return None
    if enquiry.status == "lost":
        return LOST_REASON_LABELS.get(code, code)
    return CLOSE_REASON_LABELS.get(code) or LOST_REASON_LABELS.get(code) or code


def _contact_view(contact):
    phone = contact_phone(contact)
    return {
        "id": contact.id, "name": (contact.name or "").strip() or None, "phone": phone,
        "phoneDisplay": display_phone(phone), "telLink": f"tel:+{phone}" if phone else None,
        "whatsappLink": f"https://wa.me/{phone}" if phone else None,
        # whatsapp, or messenger / instagram / lead for a contact with no number.
        "channel": contact.channel or "whatsapp",
    }


def _lead_view(enquiry):
    """Where a lead came from, for the detail's "Lead details"."""
    return {
        "formName": enquiry.form_name, "campaignName": enquiry.campaign_name, "adName": enquiry.ad_name,
        "agencyName": enquiry.agency_name, "answers": enquiry.form_answers,
    }


def _family_view(customer):
    if customer is None:
        return None
    kids = [name for (name,) in db.session.query(Child.name).filter(Child.parent_id == customer.id)
            .order_by(Child.id).all() if (name or "").strip()]
    return {"customerId": customer.id, "name": family_name(customer), "kids": kids,
            "url": f"/admin/families/{customer.id}"}


def _booking_view(enquiry):
    booking = enquiry.booking if enquiry.booking_id else None
    if booking is None:
        return None
    return {"id": booking.id, "bookingNumber": booking.booking_number, "status": booking.status,
            "partyDate": booking.party_date.isoformat() if booking.party_date else None,
            "firmId": booking.firm_id}


def permissions(enquiry, viewer):
    admin = is_admin(viewer)
    is_open = enquiry.status in OPEN_STATUSES
    return {
        "assign": admin and is_open, "close": admin and is_open,
        "reopen": admin and enquiry.status in ("lost", "closed"),
        "edit": True, "addNote": True,
        # Later phases.
        "remind": False, "markReplySent": False, "changeStatus": False, "convert": False, "reply": False,
    }


# Words that say nothing about which branch a customer means.
GENERIC_BRANCH_WORDS = frozenset({
    "funkey", "funky", "monkey", "play", "arena", "zone", "branch", "kids", "centre", "center", "road",
    "mall", "city", "area", "park",
})


def branch_words(name):
    return {word for word in re.findall(r"\w+", (name or "").lower())
            if len(word) >= 4 and word not in GENERIC_BRANCH_WORDS}


def branch_suggestions(enquiry):
    """Branches whose distinctive name words ("Nashik" in "Funkey Monkey
    Nashik Road") the customer wrote as a whole word. A hint for the Assign
    dialog only; assigning stays a person's decision."""
    bodies = [body for (body,) in db.session.query(WaMessage.body).filter(
        WaMessage.enquiry_id == enquiry.id, WaMessage.direction == "in").all() if body]
    if not bodies:
        return []
    text = "\n".join(bodies)
    found = []
    for firm in Firm.query.filter(Firm.active.is_(True)).order_by(Firm.id).all():
        if any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.IGNORECASE)
               for word in branch_words(firm.name)):
            found.append({"firmId": firm.id, "firmName": firm.name})
    return found


def _detail_options():
    return (joinedload(BirthdayEnquiry.firm), joinedload(BirthdayEnquiry.assigned_to),
            joinedload(BirthdayEnquiry.assigned_by), joinedload(BirthdayEnquiry.reply_sent_by),
            joinedload(BirthdayEnquiry.customer))


def detail_view(viewer, enquiry):
    """The detail response. When the viewer is the assignee opening it for
    the first time, it is marked seen -- without moving it in the lists,
    which are ordered by real activity."""
    settings = load_settings()
    now = datetime.utcnow()
    data = serialize_row(enquiry, viewer, settings, now)
    messages = (WaMessage.query.options(joinedload(WaMessage.sent_by))
                .filter(WaMessage.enquiry_id == enquiry.id)
                .order_by(WaMessage.sent_at.desc(), WaMessage.id.desc()).limit(DETAIL_MESSAGES).all())
    messages.reverse()
    activity = (EnquiryActivity.query.filter(EnquiryActivity.enquiry_id == enquiry.id)
                .order_by(EnquiryActivity.created_at.desc(), EnquiryActivity.id.desc())
                .limit(DETAIL_ACTIVITY).all())
    data.update({
        "notes": enquiry.notes or "",
        "outcomeReason": enquiry.outcome_reason,
        "outcomeReasonLabel": outcome_label(enquiry),
        "outcomeNote": enquiry.outcome_note,
        "closedAt": _iso(enquiry.closed_at),
        "replyNote": enquiry.reply_note,
        "replySentByName": user_name(enquiry.reply_sent_by),
        "assignedByName": user_name(enquiry.assigned_by),
        "contact": _contact_view(enquiry.contact),
        "lead": _lead_view(enquiry),
        "family": _family_view(enquiry.customer),
        "messages": [m.to_dict() for m in messages],
        "activity": [a.to_dict() for a in activity],
        "branchSuggestions": branch_suggestions(enquiry),
        "closeReasons": reason_list(CLOSE_REASONS),
        "lostReasons": reason_list(LOST_REASONS),
        "booking": _booking_view(enquiry),
        "permissions": permissions(enquiry, viewer),
        "now": to_iso_utc(now),
    })
    if data["unseen"]:
        # updated_at is set to itself so its onupdate does not fire.
        db.session.execute(
            update(BirthdayEnquiry)
            .where(BirthdayEnquiry.id == enquiry.id, BirthdayEnquiry.assignee_seen_at.is_(None))
            .values(assignee_seen_at=now, updated_at=BirthdayEnquiry.updated_at)
            .execution_options(synchronize_session=False))
        db.session.commit()
        data["unseen"] = False
    return data


def detail(viewer, enquiry_id):
    return detail_view(viewer, get_visible(viewer, enquiry_id, options=_detail_options()))


# ── List ──────────────────────────────────────────────────────────────────

def _tab_condition(tab):
    E = BirthdayEnquiry
    return {
        "new": E.status == "new",
        "reply_not_sent": and_(E.status.in_(OPEN_STATUSES), E.reply_status == "not_sent"),
        "assigned": E.status == "assigned",
        "in_progress": E.status.in_(IN_PROGRESS_STATUSES),
        "open": E.status.in_(OPEN_STATUSES),
        "booked": E.status == "booked",
        "lost": E.status == "lost",
        "closed": E.status == "closed",
        "all": None,
    }[tab]


def _tab_order(tab):
    E = BirthdayEnquiry
    if tab == "new":
        return E.created_at.asc(), E.id.asc()
    if tab == "reply_not_sent":
        return E.assigned_at.asc(), E.id.asc()
    if tab == "open":
        waiting = E.reply_status == "not_sent"
        return (case((waiting, 0), else_=1).asc(), case((waiting, E.assigned_at), else_=None).asc(),
                E.updated_at.desc(), E.id.desc())
    return E.updated_at.desc(), E.id.desc()


def _like(text):
    """``text`` for a LIKE ... ESCAPE '!' pattern, its wildcards literal."""
    return text.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _search_condition(q):
    """Contact name, family name, or the phone number containing the digits
    typed (so "98765 43210" and "+91 98765…" both find 919876543210)."""
    pattern = f"%{_like(q)}%"
    parts = [WaContact.name.ilike(pattern, escape="!"), Customer.name.ilike(pattern, escape="!")]
    typed_digits = re.sub(r"\D", "", q)
    if typed_digits:
        # Only real numbers: a contact with none holds a placeholder there.
        parts.append(and_(WaContact.channel.is_(None), WaContact.phone.like(f"%{typed_digits}%")))
    return or_(*parts)


def source_condition(source):
    """Enquiries from ``source``; NULL (from before lead sources) is WhatsApp."""
    if source == DEFAULT_SOURCE:
        return or_(BirthdayEnquiry.source == DEFAULT_SOURCE, BirthdayEnquiry.source.is_(None))
    return BirthdayEnquiry.source == source


def source_list():
    return [{"code": code, "label": label, "short": short} for code, label, short in SOURCES]


def _arg(args, name):
    value = args.get(name)
    return value.strip() if isinstance(value, str) else ""


def _paging(args):
    offset, limit = 0, LIST_LIMIT_DEFAULT
    if _arg(args, "offset"):
        offset = _int_value(_arg(args, "offset"))
        if offset is None or offset < 0:
            raise FmError("Please choose a valid page of the list.", 400, "offset")
    if _arg(args, "limit"):
        limit = _int_value(_arg(args, "limit"))
        if limit is None or not 1 <= limit <= LIST_LIMIT_MAX:
            raise FmError(f"Please choose a page size from 1 to {LIST_LIMIT_MAX}.", 400, "limit")
    return offset, limit


def _day(args, name):
    raw = _arg(args, name)
    if not raw:
        return None
    try:
        return fm.parse_ist_day(raw)
    except FmError as exc:
        raise FmError(exc.message, 400, name)


def list_enquiries(viewer, args):
    """One page of a tab. A constant number of queries whatever the page
    size: the settings, the count, and the rows with their contact, family,
    branch and assignee joined in."""
    admin = is_admin(viewer)
    tab = _arg(args, "tab") or ("new" if admin else "open")
    if tab not in TABS:
        raise FmError("Please choose a valid tab.", 400, "tab")
    conditions = []
    tab_condition = _tab_condition(tab)
    if tab_condition is not None:
        conditions.append(tab_condition)
    visible = _visible_condition(viewer)
    if visible is not None:
        conditions.append(visible)
    if admin:
        firm_arg = _arg(args, "firmId")
        if firm_arg.lower() == "none":
            conditions.append(BirthdayEnquiry.firm_id.is_(None))
        elif firm_arg:
            firm_id = _int_value(firm_arg)
            if firm_id is None:
                raise FmError("Please choose a valid branch.", 400, "firmId")
            conditions.append(BirthdayEnquiry.firm_id == firm_id)
        manager_arg = _arg(args, "managerId")
        if manager_arg:
            manager_id = _int_value(manager_arg)
            if manager_id is None:
                raise FmError("Please choose a valid manager.", 400, "managerId")
            conditions.append(BirthdayEnquiry.assigned_to_id == manager_id)
    source_arg = _arg(args, "source")
    if source_arg:
        if source_arg not in SOURCE_CODES:
            raise FmError("Please choose a valid source.", 400, "source")
        conditions.append(source_condition(source_arg))
    day_from, day_to = _day(args, "from"), _day(args, "to")
    if day_from and day_to and day_from > day_to:
        raise FmError("Please choose a From date on or before the To date.", 400, "from")
    if day_from:
        conditions.append(BirthdayEnquiry.created_at >= fm.ist_day_bounds(day_from)[0])
    if day_to:
        conditions.append(BirthdayEnquiry.created_at < fm.ist_day_bounds(day_to)[1])
    q = _arg(args, "q")[:100]
    if q:
        conditions.append(_search_condition(q))
    offset, limit = _paging(args)

    counter = db.session.query(func.count(BirthdayEnquiry.id)).select_from(BirthdayEnquiry)
    if q:
        counter = counter.join(BirthdayEnquiry.contact).outerjoin(BirthdayEnquiry.customer)
    total = counter.filter(*conditions).scalar() or 0

    rows = (BirthdayEnquiry.query
            .join(BirthdayEnquiry.contact).outerjoin(BirthdayEnquiry.customer)
            .options(contains_eager(BirthdayEnquiry.contact), contains_eager(BirthdayEnquiry.customer),
                     joinedload(BirthdayEnquiry.firm), joinedload(BirthdayEnquiry.assigned_to))
            .filter(*conditions).order_by(*_tab_order(tab)).offset(offset).limit(limit).all())
    settings = load_settings()
    now = datetime.utcnow()
    items = [serialize_row(enquiry, viewer, settings, now) for enquiry in rows]
    return {"items": items, "total": total, "offset": offset, "limit": limit,
            "hasMore": offset + len(items) < total, "tab": tab, "now": to_iso_utc(now)}


# ── Summary ───────────────────────────────────────────────────────────────

def _reply_overdue_condition(cutoff):
    E = BirthdayEnquiry
    return and_(E.status.in_(OPEN_STATUSES), E.reply_status == "not_sent", E.assigned_at.isnot(None),
                E.assigned_at <= cutoff)


def summary(viewer):
    """The counts for the tabs, the cards and the sidebar badge. Polled by
    every Super Admin and Manager page, so it is two grouped queries (plus
    the settings), whatever the size of the table."""
    E = BirthdayEnquiry
    now = datetime.utcnow()
    settings = load_settings()
    visible = _visible_condition(viewer)

    def scoped(query):
        return query if visible is None else query.filter(visible)

    tabs = dict.fromkeys(TABS, 0)
    for status, reply_status, count in scoped(
            db.session.query(E.status, E.reply_status, func.count(E.id))).group_by(E.status, E.reply_status).all():
        count = int(count or 0)
        tabs["all"] += count
        if status in ("new", "assigned", "booked", "lost", "closed"):
            tabs[status] += count
        if status in IN_PROGRESS_STATUSES:
            tabs["in_progress"] += count
        if status in OPEN_STATUSES:
            tabs["open"] += count
            if reply_status == "not_sent":
                tabs["reply_not_sent"] += count

    today = fm.ist_today()
    today_start, today_end = fm.ist_day_bounds(today)
    week_start = fm.ist_day_bounds(today - timedelta(days=today.weekday()))[0]
    unassigned_cutoff = now - timedelta(minutes=settings["unassignedOverdueMinutes"])
    reply_cutoff = now - timedelta(minutes=settings["replyOverdueMinutes"])

    def counted(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

    row = scoped(db.session.query(
        counted(and_(E.created_at >= today_start, E.created_at < today_end)),
        counted(and_(E.status == "new", E.created_at <= unassigned_cutoff)),
        counted(_reply_overdue_condition(reply_cutoff)),
        counted(and_(E.status == "booked", E.closed_at >= week_start)),
        counted(and_(E.assigned_to_id == viewer.id, E.assignee_seen_at.is_(None), E.status.in_(OPEN_STATUSES))),
    ).select_from(E)).one()
    new_today, unassigned_overdue, reply_overdue, booked_this_week, unseen = (int(v or 0) for v in row)

    if is_admin(viewer):
        badge = {"new": tabs["new"], "replyNotSent": tabs["reply_not_sent"],
                 "overdue": unassigned_overdue + reply_overdue, "unseen": unseen}
    else:
        badge = {"new": 0, "replyNotSent": tabs["reply_not_sent"], "overdue": reply_overdue, "unseen": unseen}
    # Where the enquiries this person can see came from (NULL is WhatsApp).
    sources = dict.fromkeys(SOURCE_CODES, 0)
    for source, count in scoped(db.session.query(E.source, func.count(E.id))).group_by(E.source).all():
        sources[source if source in sources else DEFAULT_SOURCE] += int(count or 0)
    return {
        "role": viewer.role,
        "now": to_iso_utc(now),
        "tabs": tabs,
        "sources": sources,
        "cards": {"newToday": new_today, "unassigned": tabs["new"], "unassignedOverdue": unassigned_overdue,
                  "replyNotSent": tabs["reply_not_sent"], "replyOverdue": reply_overdue,
                  "bookedThisWeek": booked_this_week},
        "badge": badge,
    }


# ── Assigning ─────────────────────────────────────────────────────────────

def assignees(admin):
    """Active branches (by id), each with its active Branch Managers (by
    name): who an enquiry can be assigned to."""
    _require_admin(admin, "assign enquiries")
    firms = Firm.query.filter(Firm.active.is_(True)).order_by(Firm.id).all()
    managers = (AdminUser.query.filter(AdminUser.role == "manager", AdminUser.active.is_(True),
                                       AdminUser.firm_id.in_([f.id for f in firms]))
                .order_by(AdminUser.name, AdminUser.id).all())
    by_firm = {}
    for manager in managers:
        by_firm.setdefault(manager.firm_id, []).append(
            {"id": manager.id, "name": user_name(manager), "email": manager.email})
    return {
        "branches": [{"id": f.id, "name": f.name, "managers": by_firm.get(f.id, [])} for f in firms],
        "me": {"id": admin.id, "name": user_name(admin)},
    }


def _active_firm(raw):
    firm_id = _int_value(raw)
    firm = db.session.get(Firm, firm_id) if firm_id is not None else None
    if firm is None or not firm.active:
        raise FmError("Please choose a branch.", 400, "firmId")
    return firm


def _branch_manager(raw, firm):
    user_id = _int_value(raw)
    user = db.session.get(AdminUser, user_id) if user_id is not None else None
    if user is None or not user.active or user.role != "manager" or user.firm_id != firm.id:
        raise FmError("Please choose a Branch Manager of this branch.", 400, "userId")
    return user


def assign(admin, enquiry_id, data):
    """Assigns (or reassigns) an open enquiry to a branch and its manager, or
    to the Super Admin themselves. Starts the reply clock again: "Reply not
    sent" from now, reminders back to none."""
    _require_admin(admin, "assign enquiries")
    enquiry = get_visible(admin, enquiry_id, lock=True)
    if enquiry.status not in OPEN_STATUSES:
        raise FmError("This enquiry is closed. Please reopen it before assigning it.", 409)
    data = data if isinstance(data, dict) else {}
    handle_myself = data.get("handleMyself") is True
    if handle_myself:
        assignee = admin
        firm = enquiry.firm if data.get("firmId") in (None, "") else _active_firm(data.get("firmId"))
    else:
        firm = _active_firm(data.get("firmId"))
        assignee = _branch_manager(data.get("userId"), firm)
    firm_id = firm.id if firm is not None else None
    if enquiry.assigned_to_id == assignee.id and enquiry.firm_id == firm_id:
        raise FmError(f"This enquiry is already assigned to {user_name(assignee)}.", 409)

    previous = enquiry.assigned_to
    now = datetime.utcnow()
    enquiry.firm = firm
    enquiry.assigned_to = assignee
    enquiry.assigned_by = admin
    enquiry.assigned_at = now
    enquiry.status = "assigned"
    enquiry.reply_status = "not_sent"
    enquiry.reply_sent_at = None
    enquiry.reply_sent_by = None
    enquiry.reply_note = None
    enquiry.reminder_count = 0
    enquiry.last_reminder_at = None
    enquiry.assignee_seen_at = None
    enquiry.updated_at = now
    _log_activity(enquiry, "assigned" if previous is None else "reassigned", admin,
                  firmId=firm_id, firmName=firm.name if firm is not None else None,
                  userId=assignee.id, userName=user_name(assignee),
                  previousUserId=previous.id if previous is not None else None,
                  previousUserName=user_name(previous), handledByAdmin=handle_myself)
    if assignee.id != admin.id:
        who = who_label(enquiry)
        db.session.add(EnquiryNotification(
            user_id=assignee.id, enquiry_id=enquiry.id, kind="assigned",
            message=f"A new birthday enquiry from {who} has been assigned to you."[:500]))
    db.session.commit()
    return enquiry


# ── Details and notes ─────────────────────────────────────────────────────

def _name_input(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise FmError("Please enter a valid name.", 400, "name")
    # Stored the way typed names are everywhere (spaces collapsed, NFC);
    # validation.normalize_name is for comparing and would lower-case it.
    name = tidy_name(value)
    if has_markup_chars(name):
        raise FmError(markup_chars_error("Name"), 400, "name")
    if len(name) > NAME_MAX_LENGTH:
        raise FmError(f"The name is too long. Please use up to {NAME_MAX_LENGTH} characters.", 400, "name")
    return name


def _party_date(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    error = FmError("Please choose a valid party date.", 400, "partyDate")
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise error
    try:
        day = datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise error
    today = fm.ist_today()
    if not today - timedelta(days=365) <= day <= today + timedelta(days=730):
        raise error
    return day


def _kids_count(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    number = _int_value(value) if not isinstance(value, str) or re.fullmatch(r"\s*[0-9]+\s*", value) else None
    if number is None or not 1 <= number <= KIDS_MAX:
        raise FmError(f"Please enter the number of children as a whole number from 1 to {KIDS_MAX}.", 400,
                      "kidsCount")
    return number


def _notes_input(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise FmError("Please type the notes as text.", 400, "notes")
    text = value.strip()
    if len(text) > NOTES_MAX:
        raise FmError(f"Please keep the notes to {NOTES_MAX:,} characters or fewer.", 400, "notes")
    return text


def update_details(viewer, enquiry_id, data):
    """Name, party date, number of children and notes. The name belongs to
    the customer (the contact), so it shows on all their enquiries."""
    enquiry = get_visible(viewer, enquiry_id, lock=True)
    data = data if isinstance(data, dict) else {}
    if not any(key in data for key in ("name", "partyDate", "kidsCount", "notes")):
        raise FmError("Please change at least one detail.", 400)
    # Everything is checked before anything changes.
    values = {}
    if "name" in data:
        values["name"] = _name_input(data["name"])
    if "partyDate" in data:
        values["partyDate"] = _party_date(data["partyDate"])
    if "kidsCount" in data:
        values["kidsCount"] = _kids_count(data["kidsCount"])
    if "notes" in data:
        values["notes"] = _notes_input(data["notes"])

    changes = {}
    contact = enquiry.contact
    if "name" in values and (contact.name or "") != values["name"]:
        changes["name"] = [contact.name or None, values["name"] or None]
        contact.name = values["name"]
    if "partyDate" in values and enquiry.party_date != values["partyDate"]:
        changes["partyDate"] = [enquiry.party_date.isoformat() if enquiry.party_date else None,
                                values["partyDate"].isoformat() if values["partyDate"] else None]
        enquiry.party_date = values["partyDate"]
    if "kidsCount" in values and enquiry.kids_count != values["kidsCount"]:
        changes["kidsCount"] = [enquiry.kids_count, values["kidsCount"]]
        enquiry.kids_count = values["kidsCount"]
    if "notes" in values and (enquiry.notes or "") != values["notes"]:
        changes["notes"] = "updated"
        enquiry.notes = values["notes"]
    if changes:
        enquiry.updated_at = datetime.utcnow()
        _log_activity(enquiry, "details_updated", viewer, changes=changes)
    db.session.commit()
    return enquiry


def add_note(viewer, enquiry_id, data):
    enquiry = get_visible(viewer, enquiry_id)
    text = data.get("text") if isinstance(data, dict) else None
    text = text.strip() if isinstance(text, str) else ""
    if not 1 <= len(text) <= NOTE_MAX:
        raise FmError(f"Please type a note of up to {NOTE_MAX:,} characters.", 400, "text")
    enquiry.updated_at = datetime.utcnow()
    _log_activity(enquiry, "note_added", viewer, text=text)
    db.session.commit()
    return enquiry


# ── Status (phase 1: the Super Admin closes and reopens) ──────────────────

def change_status(admin, enquiry_id, data):
    data = data if isinstance(data, dict) else {}
    target = data.get("status")
    if target == "closed":
        _require_admin(admin, "close enquiries")
        return _close(admin, get_visible(admin, enquiry_id, lock=True), data)
    if target == "reopen":
        _require_admin(admin, "reopen enquiries")
        return _reopen(admin, get_visible(admin, enquiry_id, lock=True))
    raise FmError("This status change is not available yet.", 400, "status")


def _close(admin, enquiry, data):
    if enquiry.status not in OPEN_STATUSES:
        raise FmError(f"This enquiry is already {_CLOSED_WORDS.get(enquiry.status, 'closed')}. "
                      "Please refresh the page to see its current status.", 409)
    reason = data.get("reason")
    if not isinstance(reason, str) or reason not in CLOSE_REASON_LABELS:
        raise FmError("Please choose a reason for closing the enquiry.", 400, "reason")
    note = data.get("note")
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise FmError("Please type the note as text.", 400, "note")
    note = note.strip()
    if len(note) > OUTCOME_NOTE_MAX:
        raise FmError(f"Please keep the note to {OUTCOME_NOTE_MAX} characters or fewer.", 400, "note")
    if reason == "other" and not note:
        raise FmError("Please add a short note to say why the enquiry is being closed.", 400, "note")
    previous = enquiry.status
    now = datetime.utcnow()
    enquiry.status = "closed"
    enquiry.outcome_reason = reason
    enquiry.outcome_note = note or None
    enquiry.closed_at = now
    enquiry.open_lock = None
    enquiry.updated_at = now
    _log_activity(enquiry, "closed", admin, **{"from": previous, "reason": reason,
                                               "reasonLabel": CLOSE_REASON_LABELS[reason], "note": note or None})
    db.session.commit()
    return enquiry


def _open_enquiry_of(contact_id, other_than=None):
    query = BirthdayEnquiry.query.options(lazyload(BirthdayEnquiry.contact)).filter(
        BirthdayEnquiry.open_lock == contact_id)
    if other_than is not None:
        query = query.filter(BirthdayEnquiry.id != other_than)
    return query.first()


def _already_open(other):
    return FmError(f"This customer already has an open enquiry (#{other.id}). Please use that one.", 409)


def _reopen(admin, enquiry):
    if enquiry.status == "booked":
        raise FmError("A booked enquiry cannot be reopened.", 409)
    if enquiry.status in OPEN_STATUSES:
        raise FmError("This enquiry is already open.", 409)
    enquiry_id, contact_id = enquiry.id, enquiry.contact_id
    other = _open_enquiry_of(contact_id, enquiry_id)
    if other is not None:
        raise _already_open(other)
    previous = enquiry.status
    enquiry.status = "assigned" if enquiry.assigned_to_id else "new"
    enquiry.open_lock = contact_id
    enquiry.closed_at = None
    enquiry.outcome_reason = None
    enquiry.outcome_note = None
    enquiry.updated_at = datetime.utcnow()
    _log_activity(enquiry, "reopened", admin, **{"from": previous})
    try:
        db.session.commit()
    except IntegrityError:
        # A new message opened another enquiry for this customer meanwhile.
        db.session.rollback()
        other = _open_enquiry_of(contact_id, enquiry_id)
        if other is None:
            raise
        raise _already_open(other)
    return enquiry


# ── Incoming messages ─────────────────────────────────────────────────────

@dataclass
class IngestResult:
    """created | attached | duplicate | matched_reply | stored | ignored."""
    result: str
    enquiry_id: int | None = None
    reason: str | None = None


def _later(current, moment):
    return moment if current is None or moment > current else current


def _earlier(current, moment):
    return moment if current is None or moment < current else current


def _is_staff_phone(phone):
    numbers = {phone}
    local = local_mobile(phone)
    if local:
        numbers.add(local)
    return db.session.query(EnquiryAlertPhone.id).filter(
        EnquiryAlertPhone.phone.in_(numbers), EnquiryAlertPhone.active.is_(True)).first() is not None


def ingest(msg, contact_name=None, source="whatsapp"):
    """Files one message (a periskope.ParsedMessage) and says what became of
    it. Idempotent: a message already on file is a ``duplicate``.

    Two attempts: when a concurrent request saves the same message, the same
    new contact or the customer's open enquiry first, the unique index
    refuses ours, and the retry -- which sees the other request's committed
    row -- files it alongside instead. ``contact_name`` (the simulator)
    names a contact that has no name yet."""
    for attempt in (1, 2):
        try:
            result, lookup_id = _ingest_once(msg, contact_name, source)
            break
        except IntegrityError:
            db.session.rollback()
            if attempt == 2:
                raise
            logger.info("Enquiry message saved by a concurrent request first; filing it again")
    if lookup_id is not None:
        # After the commit, and never able to fail the webhook.
        run_soon(lookup_contact_name, lookup_id)
    return result


def _ingest_once(msg, contact_name, source):
    # 1. Already on file (a repeated delivery).
    existing = db.session.query(WaMessage.id, WaMessage.enquiry_id).filter(
        WaMessage.periskope_message_id == msg.message_id).first()
    if existing is not None:
        return IngestResult("duplicate", existing.enquiry_id), None

    # 2. The business's own copy of a reply queued from the portal.
    if msg.from_me and msg.unique_id:
        queued = WaMessage.query.filter(WaMessage.periskope_unique_id == msg.unique_id,
                                        WaMessage.periskope_message_id.is_(None)).first()
        if queued is not None:
            enquiry_id = queued.enquiry_id
            queued.periskope_message_id = msg.message_id
            queued.status = "sent"
            queued.sent_at = msg.sent_at
            if enquiry_id is not None:
                enquiry = db.session.get(BirthdayEnquiry, enquiry_id)
                if enquiry is not None:
                    enquiry.last_message_at = _later(enquiry.last_message_at, msg.sent_at)
            db.session.commit()
            return IngestResult("matched_reply", enquiry_id), None

    # 3. A manager writing from their own alert number is not a customer.
    if not msg.from_me and _is_staff_phone(msg.phone):
        return IngestResult("ignored", reason="staff_number"), None

    # 4. The contact: created by the customer's first message, never by ours.
    contact = WaContact.query.filter(WaContact.phone == msg.phone).first()
    created_contact = False
    if contact is None:
        if msg.from_me:
            return IngestResult("ignored", reason="unknown_contact"), None
        family = match_family(msg.phone)
        contact = WaContact(phone=msg.phone, chat_id=msg.chat_id, name="",
                            customer_id=family.id if family is not None else None)
        db.session.add(contact)
        db.session.flush()
        created_contact = True
    elif not msg.from_me and contact.customer_id is None:
        # The family may have been registered at the counter since.
        family = match_family(msg.phone)
        if family is not None:
            contact.customer_id = family.id
    if contact_name and not (contact.name or "").strip():
        contact.name = contact_name

    # 5. The customer's open enquiry, if there is one.
    enquiry = (BirthdayEnquiry.query.options(lazyload(BirthdayEnquiry.contact))
               .filter(BirthdayEnquiry.open_lock == contact.id).first())
    text_preview = preview_text(msg.body)
    message = WaMessage(
        contact_id=contact.id, body=msg.body, message_type=msg.message_type, media_url=msg.media_url,
        media_mime=msg.media_mime, media_name=msg.media_name, periskope_message_id=msg.message_id,
        periskope_unique_id=msg.unique_id, sent_at=msg.sent_at,
    )

    if msg.from_me:
        # Kept with the customer's enquiry; our own message never opens one.
        message.direction = "out"
        message.status = "sent"
        message.sender_label = msg.performed_by
        enquiry_id = enquiry.id if enquiry is not None else None
        if enquiry is not None:
            message.enquiry_id = enquiry_id
            enquiry.last_message_at = _later(enquiry.last_message_at, msg.sent_at)
        db.session.add(message)
        db.session.commit()
        if enquiry_id is None:
            return IngestResult("stored"), None
        return IngestResult("attached", enquiry_id), None

    if enquiry is None:
        enquiry = BirthdayEnquiry(
            contact_id=contact.id, customer_id=contact.customer_id, status="new", open_lock=contact.id,
            preview=preview_for(msg.body, msg.message_type, msg.media_name)[:200],
            first_message_at=msg.sent_at, notes="", source=DEFAULT_SOURCE, external_id=msg.message_id,
        )
        db.session.add(enquiry)
        db.session.flush()
        _log_activity(enquiry, "created", source=source)
        outcome = "created"
    else:
        outcome = "attached"
        if enquiry.customer_id is None and contact.customer_id is not None:
            enquiry.customer_id = contact.customer_id
        if text_preview and (not enquiry.preview or is_media_label(enquiry.preview)):
            # The first text replaces a "[Photo]" the enquiry started with.
            enquiry.preview = text_preview
        enquiry.first_message_at = _earlier(enquiry.first_message_at, msg.sent_at)
    enquiry.last_message_at = _later(enquiry.last_message_at, msg.sent_at)
    enquiry.last_inbound_at = _later(enquiry.last_inbound_at, msg.sent_at)
    message.direction = "in"
    message.status = "received"
    message.enquiry_id = enquiry_id = enquiry.id
    db.session.add(message)
    # Read before the commit expires them (each read after would be a query).
    lookup_id = None
    if created_contact and not (contact.name or "").strip() and periskope.api_configured():
        lookup_id = contact.id
    db.session.commit()
    if outcome == "created":
        logger.info("Birthday enquiry #%s created from a WhatsApp message", enquiry_id)
    return IngestResult(outcome, enquiry_id), lookup_id


def lookup_contact_name(contact_id):
    """Background job: the name Periskope has for a new contact, if the
    contact still has none by then (a name typed in the portal wins)."""
    contact = db.session.get(WaContact, contact_id)
    if contact is None or (contact.name or "").strip():
        return
    name = clean_contact_name(periskope.get_contact_name(contact.chat_id))
    if not name:
        return
    WaContact.query.filter(WaContact.id == contact_id, WaContact.name == "").update(
        {WaContact.name: name}, synchronize_session=False)
    db.session.commit()


# ── Test messages ─────────────────────────────────────────────────────────

def _simulated_phone(value):
    error = FmError("Please enter a mobile number with its country code, for example 919876543210 "
                    "(a 10-digit Indian mobile number is fine too).", 400, "phone")
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        raise error
    number = re.sub(r"\D", "", value)
    if _INDIAN_MOBILE.match(number):
        number = "91" + number
    if not 11 <= len(number) <= 15:
        raise error
    return number


def simulate(admin, data):
    """Files a made-up customer (or business) message through exactly the
    path a real one takes, so the inbox can be tried without a phone."""
    _require_admin(admin, "send test messages")
    data = data if isinstance(data, dict) else {}
    phone = _simulated_phone(data.get("phone"))
    text = data.get("text")
    text = text.strip() if isinstance(text, str) else ""
    if not 1 <= len(text) <= SIMULATED_TEXT_MAX:
        raise FmError(f"Please type a message of up to {SIMULATED_TEXT_MAX:,} characters.", 400, "text")
    name = data.get("name")
    name = _name_input(name) if name not in (None, "") else ""
    from_me = data.get("fromMe")
    if from_me is None:
        from_me = False
    if not isinstance(from_me, bool):
        raise FmError("Please choose whether the message is from the customer or from the business.", 400,
                      "fromMe")
    msg = periskope.ParsedMessage(
        message_id="sim-" + uuid.uuid4().hex, chat_id=f"{phone}@c.us", phone=phone, from_me=from_me,
        body=text, message_type="chat", sent_at=datetime.utcnow(),
    )
    result = ingest(msg, contact_name=name or None, source="simulator")
    return {"result": result.result, "enquiryId": result.enquiry_id}
