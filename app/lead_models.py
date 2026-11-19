"""Leads from Meta lead-form ads (Facebook and Instagram Instant Forms).

A **Lead** is one form someone filled in on an ad. Meta's own id for it
(``leadgen_id``) is unique, so a lead that arrives twice -- by the webhook and
again by the safety check -- is stored once. Name, phone, email and city are
copied out of the form's answers into their own columns; every answer is kept
in ``answers_json`` as Meta sent it. A lead has no branch until a Super Admin
sends it to one.

The work is done by app/services/leads (an event bus with one handler per
event); routes and the webhook only call it.
"""
import json
from datetime import datetime

from .extensions import db
from .models import to_iso_utc

STATUSES = ("NEW", "CONTACTED", "QUOTED", "BOOKED", "LOST")


class Lead(db.Model):
    __tablename__ = "leads"

    id = db.Column(db.Integer, primary_key=True)
    leadgen_id = db.Column(db.String(64), nullable=False, unique=True)
    platform = db.Column(db.String(12), nullable=False, default="facebook")   # facebook | instagram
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
    status = db.Column(db.String(12), nullable=False, default="NEW", index=True)
    notes = db.Column(db.String(2000), nullable=False, default="")
    seen_at = db.Column(db.DateTime, nullable=True)      # first opened by anyone
    submitted_at = db.Column(db.DateTime, nullable=False, index=True)   # when the form was filled in
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    firm = db.relationship("Firm", lazy="joined")
    manager = db.relationship("AdminUser", lazy="joined", foreign_keys=[assigned_manager_id])

    @property
    def answers(self):
        try:
            value = json.loads(self.answers_json or "[]")
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []

    def to_dict(self):
        return {
            "id": self.id, "leadgenId": self.leadgen_id, "platform": self.platform,
            "formId": self.form_id, "formName": self.form_name or "", "adId": self.ad_id,
            "adName": self.ad_name or "", "adsetName": self.adset_name or "", "campaignName": self.campaign_name or "",
            "isTest": self.is_test,
            "name": self.name, "phone": self.phone, "email": self.email, "city": self.city,
            "answers": self.answers, "customerId": self.customer_id,
            "centreId": self.firm_id, "centreName": self.firm.name if self.firm else None,
            "assignedManagerId": self.assigned_manager_id,
            "assignedManagerName": (self.manager.name or self.manager.email) if self.manager else None,
            "status": self.status, "notes": self.notes, "isNew": self.seen_at is None,
            "submittedAt": to_iso_utc(self.submitted_at), "createdAt": to_iso_utc(self.created_at),
            "updatedAt": to_iso_utc(self.updated_at),
        }


class LeadStatusHistory(db.Model):
    __tablename__ = "lead_status_history"

    id = db.Column(db.Integer, primary_key=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id"), nullable=False, index=True)
    from_status = db.Column(db.String(12), nullable=True)   # None for the first status
    to_status = db.Column(db.String(12), nullable=False)
    changed_by_user_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    changed_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    note = db.Column(db.String(300), nullable=False, default="")

    changed_by = db.relationship("AdminUser", lazy="joined")

    def to_dict(self):
        return {
            "id": self.id, "fromStatus": self.from_status, "toStatus": self.to_status,
            "changedByName": (self.changed_by.name or self.changed_by.email) if self.changed_by else "Meta",
            "changedAt": to_iso_utc(self.changed_at), "note": self.note,
        }
