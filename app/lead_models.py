"""Leads from Meta ads (the "Meta AI Ads" page): lead forms on Facebook and
Instagram, and people who message the business WhatsApp number.

A **Lead** is one form someone filled in on an ad, or one WhatsApp chat
(``source``). Meta's own id for a form lead (``leadgen_id``) is unique, so a
lead that arrives twice -- by the webhook and again by the safety check -- is
stored once; a WhatsApp lead uses ``wa:<first message id>``. Name, phone,
email and city are copied out of the answers into their own columns; every
answer (or WhatsApp message) is kept in ``answers_json``. A lead has no centre
until the Admin sends it to one.

Each lead has a reply status (``NOT_REPLIED`` until someone replies, then
``REPLIED``, with who and when) and an optional outcome (``BOOKED`` /
``NOT_INTERESTED``). Every change is kept in LeadStatusHistory.

The work is done by app/services/leads (an event bus with one handler per
event); routes and the webhooks only call it.
"""
import json
from datetime import datetime

from .extensions import db
from .models import to_iso_utc

# Whether someone has replied to the lead yet, and (optionally) how it ended.
STATUSES = ("NOT_REPLIED", "REPLIED")
OUTCOMES = ("BOOKED", "NOT_INTERESTED")
SOURCES = ("meta_form", "whatsapp")
# The old five-step statuses, as they map onto status + outcome (app._ensure_schema
# converts rows stored before the change, once, when the outcome column is added).
OLD_STATUSES = {"NEW": ("NOT_REPLIED", None), "CONTACTED": ("REPLIED", None), "QUOTED": ("REPLIED", None),
                "BOOKED": ("REPLIED", "BOOKED"), "LOST": ("REPLIED", "NOT_INTERESTED")}


class Lead(db.Model):
    __tablename__ = "leads"

    id = db.Column(db.Integer, primary_key=True)
    leadgen_id = db.Column(db.String(64), nullable=False, unique=True)
    source = db.Column(db.String(12), nullable=False, default="meta_form", index=True)   # meta_form | whatsapp
    platform = db.Column(db.String(12), nullable=False, default="facebook")   # facebook | instagram | whatsapp
    page_id = db.Column(db.String(64), nullable=True)
    form_id = db.Column(db.String(64), nullable=True, index=True)
    form_name = db.Column(db.String(200), nullable=True)
    ad_id = db.Column(db.String(64), nullable=True)
    ad_name = db.Column(db.String(200), nullable=True)
    adset_name = db.Column(db.String(200), nullable=True)
    campaign_name = db.Column(db.String(200), nullable=True, index=True)
    is_test = db.Column(db.Boolean, nullable=False, default=False)   # Meta's testing tool or "Add test lead"
    # From the form's answers (and editable by staff).
    name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(20), nullable=False, default="", index=True)
    email = db.Column(db.String(255), nullable=False, default="")
    city = db.Column(db.String(120), nullable=False, default="")
    answers_json = db.Column(db.Text, nullable=False, default="[]")   # [{"question", "answer"}]
    # The family it belongs to, matched by mobile (none for a number never seen).
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True, index=True)
    assigned_manager_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True, index=True)
    status = db.Column(db.String(12), nullable=False, default="NOT_REPLIED", index=True)
    outcome = db.Column(db.String(16), nullable=True)            # BOOKED | NOT_INTERESTED | None
    replied_by_user_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    replied_at = db.Column(db.DateTime, nullable=True)
    last_message_at = db.Column(db.DateTime, nullable=True)      # WhatsApp: their latest message
    notes = db.Column(db.String(2000), nullable=False, default="")
    seen_at = db.Column(db.DateTime, nullable=True)      # first opened by anyone
    submitted_at = db.Column(db.DateTime, nullable=False, index=True)   # when the form was filled in / first message
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    firm = db.relationship("Firm", lazy="joined")
    manager = db.relationship("AdminUser", lazy="joined", foreign_keys=[assigned_manager_id])
    replied_by = db.relationship("AdminUser", lazy="joined", foreign_keys=[replied_by_user_id])

    @property
    def answers(self):
        try:
            value = json.loads(self.answers_json or "[]")
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []

    def to_dict(self):
        return {
            "id": self.id, "leadgenId": self.leadgen_id, "source": self.source or "meta_form",
            "platform": self.platform,
            "formId": self.form_id, "formName": self.form_name or "", "adId": self.ad_id,
            "adName": self.ad_name or "", "adsetName": self.adset_name or "", "campaignName": self.campaign_name or "",
            "isTest": self.is_test,
            "name": self.name, "phone": self.phone, "email": self.email, "city": self.city,
            "answers": self.answers, "customerId": self.customer_id,
            "centreId": self.firm_id, "centreName": self.firm.name if self.firm else None,
            "assignedManagerId": self.assigned_manager_id,
            "assignedManagerName": (self.manager.name or self.manager.email) if self.manager else None,
            "status": self.status, "outcome": self.outcome, "notes": self.notes, "isNew": self.seen_at is None,
            "repliedById": self.replied_by_user_id,
            "repliedByName": (self.replied_by.name or self.replied_by.email) if self.replied_by else None,
            "repliedAt": to_iso_utc(self.replied_at) if self.replied_at else None,
            "lastMessageAt": to_iso_utc(self.last_message_at) if self.last_message_at else None,
            "submittedAt": to_iso_utc(self.submitted_at), "createdAt": to_iso_utc(self.created_at),
            "updatedAt": to_iso_utc(self.updated_at),
        }


class LeadStatusHistory(db.Model):
    __tablename__ = "lead_status_history"

    id = db.Column(db.Integer, primary_key=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id"), nullable=False, index=True)
    from_status = db.Column(db.String(12), nullable=True)   # None for the first status
    to_status = db.Column(db.String(12), nullable=False)
    from_outcome = db.Column(db.String(16), nullable=True)
    to_outcome = db.Column(db.String(16), nullable=True)
    changed_by_user_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    changed_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    note = db.Column(db.String(300), nullable=False, default="")

    changed_by = db.relationship("AdminUser", lazy="joined")

    def to_dict(self):
        return {
            "id": self.id, "fromStatus": self.from_status, "toStatus": self.to_status,
            "fromOutcome": self.from_outcome, "toOutcome": self.to_outcome,
            "changedByName": (self.changed_by.name or self.changed_by.email) if self.changed_by else "Automatic",
            "changedAt": to_iso_utc(self.changed_at), "note": self.note,
        }
