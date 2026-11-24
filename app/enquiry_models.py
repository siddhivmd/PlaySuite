"""Birthday party enquiries: the WhatsApp inbox fed by Periskope.

Customers write to the one central WhatsApp number. Periskope (the WhatsApp
tool that number runs on) posts every message to ``/webhooks/periskope``, and
each customer's open conversation becomes one *enquiry* that the Super Admin
assigns to a branch's manager. The rules live in services.enquiries.

Every table here is new, so ``db.create_all()`` creates it at start-up and no
existing table is altered (see app._ensure_schema). This is the module's final
schema: the later phases (reply tracking, reminders, converting an enquiry to
a booking, replying from the portal) only add code, so the columns they need
are already here, NULL or 0 until then.

MySQL (utf8mb4): every unique or indexed string is at most 191 characters,
the longest an index key can be, and Text columns only have Python-side
defaults.

Lead sources (services.lead_ingest) added columns to these tables later: all
of them nullable, so ``app._ensure_schema`` can add them to a database that
already has the tables, and NULL reads as "WhatsApp, as before".
"""
import json
from datetime import datetime

from .extensions import db
from .models import to_iso_utc

OPEN_STATUSES = ("new", "assigned", "contacted", "quoted")
CLOSED_STATUSES = ("booked", "lost", "closed")
STATUSES = OPEN_STATUSES + CLOSED_STATUSES
REPLY_STATUSES = ("not_sent", "sent")

# Where an enquiry came from: (code, label, short label for a badge).
SOURCES = (
    ("whatsapp", "WhatsApp", "WhatsApp"),
    ("facebook_form", "Facebook lead form", "Facebook form"),
    ("instagram_form", "Instagram lead form", "Instagram form"),
    ("messenger", "Messenger chat", "Messenger"),
    ("instagram_dm", "Instagram DM", "Instagram DM"),
    ("google_form", "Google Ads lead form", "Google form"),
    ("agency", "Agency", "Agency"),
)
SOURCE_CODES = tuple(code for code, _label, _short in SOURCES)
SOURCE_LABELS = {code: label for code, label, _short in SOURCES}
SOURCE_SHORT_LABELS = {code: short for code, _label, short in SOURCES}
DEFAULT_SOURCE = "whatsapp"

# wa_contacts.channel: NULL is a WhatsApp number (every contact made before
# lead sources). The others have no phone number of their own.
CONTACT_CHANNELS = ("messenger", "instagram", "lead")


def source_of(enquiry):
    return enquiry.source or DEFAULT_SOURCE


def _loads(text, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


class WaContact(db.Model):
    """One WhatsApp number that has written to the business number. A
    customer can send many enquiries over the years; the name typed in the
    portal (or the one Periskope knows) is kept here, so it covers all of
    them."""
    __tablename__ = "wa_contacts"
    __table_args__ = (
        db.Index("ux_wa_contacts_external_id", "external_id", unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    # Country code + number, digits only: 919876543210. A contact with no
    # number (``channel`` set: a Messenger or Instagram sender, or a lead that
    # gave none) holds a placeholder here instead -- "m:…", "i:…" or "l:…",
    # never digits only -- which no number ever matches; ``has_phone`` says
    # which it is, and nothing shows, dials or searches a placeholder.
    phone = db.Column(db.String(20), unique=True, nullable=False)
    # What Periskope expects for this chat: 919876543210@c.us ("" when no number).
    chat_id = db.Column(db.String(64), nullable=False)
    # May be empty: Periskope's webhook carries no sender name.
    name = db.Column(db.String(200), nullable=False, default="")
    # The family already on file with this mobile number, if any.
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    # NULL = a WhatsApp number; else one of CONTACT_CHANNELS.
    channel = db.Column(db.String(12), nullable=True)
    # A contact with no number: "messenger:<page-scoped id>", "instagram:<id>"
    # or "lead:<lead id>". NULL for a WhatsApp number.
    external_id = db.Column(db.String(191), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer = db.relationship("Customer", foreign_keys=[customer_id])

    @property
    def has_phone(self):
        return not self.channel


class BirthdayEnquiry(db.Model):
    """One conversation about a party, from the customer's first message
    until it is booked, lost or closed.

    ``open_lock`` is the guard that keeps it to one open enquiry per customer,
    the same way ``party_bookings.slot_lock`` keeps a slot to one booking: it
    holds ``contact_id`` while the enquiry is open and is NULL otherwise, and
    its unique index refuses a second open enquiry however two webhook calls
    interleave, on MySQL and SQLite alike."""
    __tablename__ = "birthday_enquiries"
    __table_args__ = (
        db.Index("ux_birthday_enquiries_external_id", "external_id", unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    contact_id = db.Column(db.Integer, db.ForeignKey("wa_contacts.id"), nullable=False, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    # The branch the party is for (NULL until the Super Admin assigns it).
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True, index=True)
    assigned_to_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True, index=True)
    assigned_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    assigned_at = db.Column(db.DateTime, nullable=True)
    # One of STATUSES.
    status = db.Column(db.String(12), nullable=False, default="new", index=True)
    # Why it was lost or closed: a code from services.enquiries LOST_REASONS
    # or CLOSE_REASONS, with an optional note.
    outcome_reason = db.Column(db.String(40), nullable=True)
    outcome_note = db.Column(db.String(500), nullable=True)
    # NULL until assigned, then "not_sent" until the manager has replied.
    reply_status = db.Column(db.String(10), nullable=True, index=True)
    reply_sent_at = db.Column(db.DateTime, nullable=True)
    reply_sent_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    reply_note = db.Column(db.String(300), nullable=True)
    reminder_count = db.Column(db.Integer, nullable=False, default=0)
    last_reminder_at = db.Column(db.DateTime, nullable=True)
    party_date = db.Column(db.Date, nullable=True)
    kids_count = db.Column(db.Integer, nullable=True)
    # Free-text details of the enquiry, edited in the portal.
    notes = db.Column(db.Text, nullable=False, default="")
    # The booking it turned into (converted, or linked to an existing one).
    booking_id = db.Column(db.Integer, db.ForeignKey("party_bookings.id"), nullable=True, index=True)
    # The customer's first text, or a label such as "[Photo]" until there is one.
    preview = db.Column(db.String(200), nullable=False, default="")
    # WhatsApp times (UTC) of the customer's first message, of the latest
    # message either way, and of the customer's latest message.
    first_message_at = db.Column(db.DateTime, nullable=True)
    last_message_at = db.Column(db.DateTime, nullable=True)
    last_inbound_at = db.Column(db.DateTime, nullable=True)
    # When the current assignee first opened it (NULL = not seen yet).
    assignee_seen_at = db.Column(db.DateTime, nullable=True)
    open_lock = db.Column(db.Integer, nullable=True, unique=True)
    # When it left the open statuses (booked, lost or closed).
    closed_at = db.Column(db.DateTime, nullable=True)
    # When it arrived in the portal.
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)

    # ── Lead sources ──
    # One of SOURCE_CODES; NULL (an enquiry from before) reads as WhatsApp.
    source = db.Column(db.String(20), nullable=True, default=DEFAULT_SOURCE, index=True)
    # The id of what opened it: the WhatsApp / Messenger message id, the
    # Meta or Google lead id, or "<agency message id>#<n>" for the n-th
    # person in an agency's list. Unique: a lead delivered twice is one.
    external_id = db.Column(db.String(191), nullable=True)
    # Lead forms: the form, campaign and ad it came through.
    form_name = db.Column(db.String(200), nullable=True)
    campaign_name = db.Column(db.String(200), nullable=True)
    ad_name = db.Column(db.String(200), nullable=True)
    # Every answer on the form, in order: [{"question": …, "answer": …}].
    form_answers_json = db.Column(db.Text, nullable=True)
    # The agency that passed the lead on.
    agency_name = db.Column(db.String(200), nullable=True)
    # An agency message nobody could be read from: a person has to look.
    needs_review = db.Column(db.Boolean, nullable=True)

    @property
    def form_answers(self):
        answers = _loads(self.form_answers_json, [])
        return answers if isinstance(answers, list) else []

    # Joined: no enquiry is ever shown without its phone number.
    contact = db.relationship("WaContact", lazy="joined")
    customer = db.relationship("Customer", foreign_keys=[customer_id])
    firm = db.relationship("Firm", foreign_keys=[firm_id])
    assigned_to = db.relationship("AdminUser", foreign_keys=[assigned_to_id])
    assigned_by = db.relationship("AdminUser", foreign_keys=[assigned_by_id])
    reply_sent_by = db.relationship("AdminUser", foreign_keys=[reply_sent_by_id])
    booking = db.relationship("PartyBooking", foreign_keys=[booking_id])


class WaMessage(db.Model):
    """One WhatsApp message in a customer's chat with the business number,
    either way. ``periskope_message_id`` is WhatsApp's own id for it, unique,
    which is what makes a repeated webhook delivery harmless."""
    __tablename__ = "wa_messages"

    id = db.Column(db.Integer, primary_key=True)
    contact_id = db.Column(db.Integer, db.ForeignKey("wa_contacts.id"), nullable=False, index=True)
    # NULL for a business message sent while the customer had no open enquiry.
    enquiry_id = db.Column(db.Integer, db.ForeignKey("birthday_enquiries.id"), nullable=True, index=True)
    # "in" = from the customer, "out" = from the business.
    direction = db.Column(db.String(3), nullable=False)
    body = db.Column(db.Text, nullable=False, default="")
    # Periskope's message_type: chat, image, video, document, audio, ptt, ...
    message_type = db.Column(db.String(20), nullable=False, default="chat")
    # Only http(s) links are kept. They may expire (Periskope's media privacy).
    media_url = db.Column(db.String(1000), nullable=True)
    media_mime = db.Column(db.String(100), nullable=True)
    media_name = db.Column(db.String(255), nullable=True)
    # NULL only while a reply sent from the portal is still queued.
    periskope_message_id = db.Column(db.String(191), nullable=True, unique=True)
    # Periskope's id for a message sent through its API, to match the reply.
    periskope_unique_id = db.Column(db.String(100), nullable=True, index=True)
    # Periskope's performed_by: the team member's email, "api", or NULL when
    # it was sent from the phone itself.
    sender_label = db.Column(db.String(255), nullable=True)
    # The portal user who sent it from the portal.
    sent_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    # received | queued | sent | failed
    status = db.Column(db.String(12), nullable=False, default="received")
    # WhatsApp's time for the message (UTC).
    sent_at = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    # NULL = WhatsApp. Else messenger, instagram, lead_form (a form's answers,
    # as the customer submitted them) or agency (a lead an agency passed on).
    channel = db.Column(db.String(12), nullable=True)
    # A file kept on this server, relative to ENQUIRY_MEDIA_DIR (an agency's
    # lead sheet). Served only through the enquiry's own API.
    stored_file = db.Column(db.String(255), nullable=True)

    sent_by = db.relationship("AdminUser", foreign_keys=[sent_by_id])

    def to_dict(self):
        sender = self.sent_by
        return {
            "id": self.id, "direction": self.direction, "body": self.body or "",
            "type": self.message_type, "mediaUrl": self.media_url, "mediaMime": self.media_mime,
            "mediaName": self.media_name, "sentAt": to_iso_utc(self.sent_at),
            "senderLabel": self.sender_label,
            "sentByName": (sender.name or sender.email) if sender else None,
            "status": self.status,
            "channel": self.channel or "whatsapp",
            "hasFile": bool(self.stored_file),
        }


class EnquiryActivity(db.Model):
    """The enquiry's history: who did what, and when. ``user_name`` is a
    snapshot, like audit_log.actor_name, so the line still reads correctly
    after an account is renamed."""
    __tablename__ = "enquiry_activity_log"

    id = db.Column(db.Integer, primary_key=True)
    enquiry_id = db.Column(db.Integer, db.ForeignKey("birthday_enquiries.id"), nullable=False, index=True)
    # NULL = the system (the webhook, an automatic reminder).
    user_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    user_name = db.Column(db.String(120), nullable=False, default="System")
    # created, assigned, reassigned, reply_marked_sent, reminder_sent,
    # status_changed, call_logged, note_added, converted, details_updated,
    # booking_linked, portal_reply_sent, closed, reopened
    action = db.Column(db.String(30), nullable=False)
    details_json = db.Column(db.Text, nullable=False, default="{}")
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    @property
    def details(self):
        return _loads(self.details_json, {})

    def to_dict(self):
        return {
            "id": self.id, "action": self.action, "userName": self.user_name,
            "details": self.details, "createdAt": to_iso_utc(self.created_at),
        }


class EnquiryNotification(db.Model):
    """A notification in the portal for one user (an enquiry assigned to
    them, a reminder, an alert for the Super Admin), and whether the WhatsApp
    copy of it went out."""
    __tablename__ = "enquiry_notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=False, index=True)
    enquiry_id = db.Column(db.Integer, db.ForeignKey("birthday_enquiries.id"), nullable=True, index=True)
    # assigned | reminder | auto_reminder | admin_alert
    kind = db.Column(db.String(20), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    read_at = db.Column(db.DateTime, nullable=True)
    # sent | failed | skipped; NULL when no WhatsApp copy was attempted.
    whatsapp_status = db.Column(db.String(10), nullable=True)

    def to_dict(self):
        return {
            "id": self.id, "enquiryId": self.enquiry_id, "kind": self.kind, "message": self.message,
            "createdAt": to_iso_utc(self.created_at), "readAt": to_iso_utc(self.read_at),
            "whatsappStatus": self.whatsapp_status,
        }


class EnquiryAlertPhone(db.Model):
    """A manager's own WhatsApp number for enquiry alerts. Kept here rather
    than as a column on admin_users so that no existing table changes. A
    message from one of these numbers is staff, not a customer, and never
    becomes an enquiry."""
    __tablename__ = "enquiry_alert_phones"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=False, unique=True)
    # Country code + number, digits only.
    phone = db.Column(db.String(20), nullable=False, index=True)
    active = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {"id": self.id, "userId": self.user_id, "phone": self.phone, "active": self.active,
                "updatedAt": to_iso_utc(self.updated_at)}
