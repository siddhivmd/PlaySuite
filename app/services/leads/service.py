"""Leads: what the routes, the webhook and the timed safety check call.

Nothing here pushes to the page or writes the status history itself: each
action changes the lead, commits, and emits its event; the handlers in
handlers/ do the rest.
"""
import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from flask import current_app
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from ...extensions import db
from ...lead_models import STATUSES, Lead, LeadStatusHistory
from ...models import AdminUser, Customer, Firm
from . import meta
from .bus import bus
from .events import LeadAssigned, LeadCreated, LeadReceived, LeadStatusChanged, LeadUpdated

logger = logging.getLogger("leads")

MANAGER_ROLES = ("manager", "party_manager")
PAGE_ROLES = ("super_admin",) + MANAGER_ROLES
PLATFORMS = {"fb": "facebook", "facebook": "facebook", "ig": "instagram", "instagram": "instagram"}


class LeadError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def digits(value):
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def local_phone(value):
    """10 digits for an Indian mobile (+91 dropped), as everywhere else in the app."""
    d = digits(value)
    if len(d) == 12 and d.startswith("91"):
        return d[2:]
    if len(d) == 11 and d.startswith("0"):
        return d[1:]
    return d[:20]


# ── Meta's webhook ──────────────────────────────────────────────────────

def parse_webhook(payload):
    """The lead-form submissions in a Page webhook body, as LeadReceived
    events. Anything it can't read is skipped, never raised."""
    def items(container, key):
        found = container.get(key) if isinstance(container, dict) else None
        return found if isinstance(found, list) else []

    events = []
    for entry in items(payload, "entry"):
        for change in items(entry, "changes"):
            if not isinstance(change, dict) or change.get("field") != "leadgen":
                continue
            value = change.get("value") if isinstance(change.get("value"), dict) else {}
            leadgen_id = str(value.get("leadgen_id") or "").strip()
            if leadgen_id:
                events.append(LeadReceived(leadgen_id=leadgen_id[:64], page_id=str(value.get("page_id") or "")[:64],
                                           form_id=str(value.get("form_id") or "")[:64],
                                           ad_id=str(value.get("ad_id") or "")[:64]))
    return events


def ingest_webhook(payload):
    """Runs after the webhook has answered Meta: one event per new lead."""
    events = parse_webhook(payload)
    for event in events:
        if Lead.query.filter_by(leadgen_id=event.leadgen_id).first() is None:
            bus.emit(event)
    return len(events)


# ── A lead from Meta's answers ──────────────────────────────────────────

def _question_label(key):
    text = str(key or "").replace("_", " ").strip().rstrip("?").strip()
    return (text[:1].upper() + text[1:]) if text else "Answer"


def answers_from(field_data):
    """Meta's field_data as [{key, question, answer}]."""
    out = []
    for field in field_data if isinstance(field_data, list) else []:
        if not isinstance(field, dict):
            continue
        key = str(field.get("name") or "")
        values = field.get("values") if isinstance(field.get("values"), list) else [field.get("values")]
        answer = ", ".join(str(v) for v in values if v not in (None, ""))
        out.append({"key": key[:100], "question": _question_label(key)[:200], "answer": answer[:1000]})
    return out


def details_from(answers):
    """Name, phone, email and city out of the form's standard questions."""
    by_key = {a["key"].lower(): a["answer"] for a in answers}

    def first(*keys):
        return next((by_key[k] for k in keys if by_key.get(k)), "")

    name = first("full_name", "name") or " ".join(x for x in (first("first_name"), first("last_name")) if x)
    return {
        "name": " ".join(name.split())[:200],
        "phone": local_phone(first("phone_number", "phone", "mobile_number", "mobile")),
        "email": first("email", "work_email").strip().lower()[:255],
        "city": " ".join(first("city", "city_name", "locality", "state", "street_address").split())[:120],
    }


def _meta_time(value):
    """Meta's "2026-11-18T10:15:30+0000" as naive UTC (now if unreadable)."""
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError):
        return datetime.utcnow()


def save_lead(raw, *, is_test=False, form_name=None):
    """Stores one lead from Meta's shape ({id, created_time, field_data, ad_name,
    campaign_name, form_id, platform, ...}). Returns ``(lead, created)``; a lead
    already stored (by its Meta id) is returned untouched."""
    leadgen_id = str(raw.get("id") or "").strip()[:64]
    if not leadgen_id:
        raise LeadError("The lead has no id.")
    existing = Lead.query.filter_by(leadgen_id=leadgen_id).first()
    if existing is not None:
        return existing, False
    answers = answers_from(raw.get("field_data"))
    details = details_from(answers)
    customer = Customer.query.filter_by(phone=details["phone"]).first() if len(details["phone"]) == 10 else None
    lead = Lead(
        leadgen_id=leadgen_id, platform=PLATFORMS.get(str(raw.get("platform") or "").lower(), "facebook"),
        page_id=str(raw.get("page_id") or "")[:64] or None, form_id=str(raw.get("form_id") or "")[:64] or None,
        form_name=(form_name or raw.get("form_name") or "")[:200] or None,
        ad_id=str(raw.get("ad_id") or "")[:64] or None, ad_name=str(raw.get("ad_name") or "")[:200] or None,
        adset_name=str(raw.get("adset_name") or "")[:200] or None,
        campaign_name=str(raw.get("campaign_name") or "")[:200] or None,
        is_test=bool(is_test), answers_json=json.dumps(answers), customer_id=customer.id if customer else None,
        status="NEW", submitted_at=_meta_time(raw.get("created_time")), **details)
    db.session.add(lead)
    try:
        db.session.flush()
        db.session.add(LeadStatusHistory(lead_id=lead.id, from_status=None, to_status="NEW",
                                         note="Lead form submitted" + (" (test)" if is_test else "")))
        db.session.commit()
    except IntegrityError:  # the same lead arrived twice at once
        db.session.rollback()
        return Lead.query.filter_by(leadgen_id=leadgen_id).first(), False
    return lead, True


def fetch_and_save(leadgen_id, form_id=""):
    """The webhook's path: ask Meta for the lead, then store it."""
    raw = meta.fetch_lead(leadgen_id)
    lead, created = save_lead(raw, form_name=meta.form_name(raw.get("form_id") or form_id))
    if created:
        bus.emit(LeadCreated(lead_id=lead.id))
    return lead, created


def add_test_lead(*, name, phone, email="", city="", answers=None, campaign="", ad="", form="", platform="facebook"):
    """A lead made here instead of by Meta ("Add test lead", MOCK_META_LEADS)."""
    field_data = [{"name": "full_name", "values": [name]}, {"name": "phone_number", "values": [phone]}]
    if email:
        field_data.append({"name": "email", "values": [email]})
    if city:
        field_data.append({"name": "city", "values": [city]})
    for question, answer in (answers or {}).items():
        field_data.append({"name": question, "values": [answer]})
    raw = {"id": f"TEST-{uuid.uuid4().hex[:16]}", "created_time": time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime()),
           "field_data": field_data, "campaign_name": campaign, "ad_name": ad, "platform": platform,
           "form_id": "TEST-FORM", "form_name": form or "Test lead form"}
    lead, created = save_lead(raw, is_test=True)
    if created:
        bus.emit(LeadCreated(lead_id=lead.id))
    return lead


# ── Safety check and import ─────────────────────────────────────────────

_last_sync = {"at": None}


def sync(since):
    """Every lead on every form of the Page since ``since`` that isn't stored
    yet. Returns how many were new."""
    new = 0
    for form in meta.page_forms():
        for raw in meta.form_leads(form["id"], since):
            raw.setdefault("form_id", form["id"])
            lead, created = save_lead(raw, form_name=form.get("name"))
            if created:
                new += 1
                bus.emit(LeadCreated(lead_id=lead.id))
    return new


def run_scheduled(now=None):
    """The timed safety check (services.scheduler, every minute): every
    META_LEADS_SYNC_MINUTES, asks Meta for leads the webhook may have missed."""
    if not meta.configured():
        return "off"
    now = now or datetime.utcnow()
    every = timedelta(minutes=max(1, int(current_app.config.get("META_LEADS_SYNC_MINUTES") or 10)))
    if _last_sync["at"] is not None and now - _last_sync["at"] < every:
        return "waiting"
    _last_sync["at"] = now
    latest = db.session.query(db.func.max(Lead.submitted_at)).filter(Lead.is_test.is_(False)).scalar()
    since = (latest - timedelta(hours=1)) if latest else now - timedelta(days=1)
    try:
        return sync(since)
    except meta.MetaError as exc:
        logger.warning("Lead safety check failed: %s", exc)
        return "failed"


def import_recent(days=90):
    days = max(1, min(int(days), 90))   # Meta keeps leads for 90 days
    return sync(datetime.utcnow() - timedelta(days=days))


# ── Who may see and do what ─────────────────────────────────────────────

def visible(query, admin):
    """Super Admins see every lead; a manager only their branch's."""
    if admin.role == "super_admin":
        return query
    if admin.role in MANAGER_ROLES and admin.firm_id:
        return query.filter(Lead.firm_id == admin.firm_id)
    return query.filter(db.false())


def get_visible(admin, lead_id):
    lead = visible(Lead.query.filter(Lead.id == lead_id), admin).first()
    if lead is None:
        raise LeadError("This lead could not be found.", 404)
    return lead


def list_leads(admin, *, status=None, centre_id=None, campaign=None, form=None, platform=None,
               date_from=None, date_to=None, q=None, page=1, per_page=50):
    query = visible(Lead.query, admin)
    if status:
        query = query.filter(Lead.status == status)
    if centre_id == "none":
        query = query.filter(Lead.firm_id.is_(None))
    elif centre_id:
        query = query.filter(Lead.firm_id == centre_id)
    if campaign:
        query = query.filter(Lead.campaign_name == campaign)
    if form:
        query = query.filter(Lead.form_name == form)
    if platform:
        query = query.filter(Lead.platform == platform)
    if date_from:
        query = query.filter(Lead.submitted_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        query = query.filter(Lead.submitted_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if q:
        like = f"%{q.strip()}%"
        conditions = [Lead.name.ilike(like), Lead.email.ilike(like), Lead.city.ilike(like)]
        if digits(q):
            conditions.append(Lead.phone.like(f"%{digits(q)}%"))
        query = query.filter(or_(*conditions))
    total = query.count()
    rows = query.order_by(Lead.submitted_at.desc(), Lead.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
    return {"items": [r.to_dict() for r in rows], "total": total, "page": page, "perPage": per_page}


def filter_options(admin):
    """Campaigns and forms leads have come from, for the filters."""
    def distinct(column):
        rows = visible(db.session.query(column).filter(column.isnot(None), column != ""), admin).distinct().all()
        return sorted(r[0] for r in rows)
    return {"campaigns": distinct(Lead.campaign_name), "forms": distinct(Lead.form_name)}


def detail(lead):
    history = (LeadStatusHistory.query.filter_by(lead_id=lead.id)
               .order_by(LeadStatusHistory.changed_at, LeadStatusHistory.id).all())
    return {**lead.to_dict(), "history": [h.to_dict() for h in history]}


def managers_by_branch():
    rows = (AdminUser.query.filter(AdminUser.active.is_(True), AdminUser.role.in_(MANAGER_ROLES))
            .order_by(AdminUser.name).all())
    firms = Firm.query.filter_by(active=True).order_by(Firm.id).all()
    return [{"id": f.id, "name": f.name,
             "managers": [{"id": m.id, "name": m.name or m.email, "role": m.role} for m in rows if m.firm_id == f.id]}
            for f in firms]


# ── Actions ─────────────────────────────────────────────────────────────

def change_status(lead, admin, to_status, note=""):
    if to_status not in STATUSES:
        raise LeadError("Please choose a valid status.")
    if to_status == lead.status:
        return lead
    from_status = lead.status
    lead.status = to_status
    db.session.commit()
    bus.emit(LeadStatusChanged(lead_id=lead.id, from_status=from_status, to_status=to_status,
                               by_user_id=admin.id if admin else None, note=(note or "")[:300]))
    return lead


def assign(lead, admin, firm_id, manager_id=None):
    if admin.role != "super_admin":
        raise LeadError("Only an Admin can send a lead to a branch.", 403)
    firm = db.session.get(Firm, firm_id) if firm_id else None
    if firm is None or not firm.active:
        raise LeadError("Please choose an active branch.")
    manager = None
    if manager_id:
        manager = db.session.get(AdminUser, manager_id)
        if (manager is None or not manager.active or manager.role not in MANAGER_ROLES
                or manager.firm_id != firm.id):
            raise LeadError("Please choose a manager of that branch.")
    lead.firm_id = firm.id
    lead.assigned_manager_id = manager.id if manager else None
    db.session.commit()
    bus.emit(LeadAssigned(lead_id=lead.id, firm_id=firm.id, manager_id=lead.assigned_manager_id, by_user_id=admin.id))
    return lead


def update_details(lead, fields):
    for key, value in fields.items():
        setattr(lead, key, value)
    if "phone" in fields:
        customer = Customer.query.filter_by(phone=lead.phone).first() if len(lead.phone) == 10 else None
        lead.customer_id = customer.id if customer else None
    db.session.commit()
    bus.emit(LeadUpdated(lead_id=lead.id))
    return lead


def mark_seen(lead):
    if lead.seen_at is None:
        lead.seen_at = datetime.utcnow()
        db.session.commit()
        bus.emit(LeadUpdated(lead_id=lead.id))
    return lead


def parse_date(value):
    if value in (None, ""):
        return None
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise LeadError("Please enter dates as YYYY-MM-DD.")
    if not date(2000, 1, 1) <= day <= date(2099, 12, 31):
        raise LeadError("Please choose a date between 2000 and 2099.")
    return day
