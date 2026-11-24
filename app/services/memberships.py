"""Memberships: free entry while valid, linked to the family's mobile.

* Plans (``MembershipPlan``) are set by the Admin and sold at every centre:
  a period plan (monthly, quarterly) gives one free session a day while
  valid; a visit pack gives N free sessions within its validity.
* A membership belongs to one child. At the Ticket Counter a member child's
  pass costs nothing (``member_kids``) and the visit is recorded (``use``).
* ``run_reminders`` (daily, services.scheduler) reminds the family a few days
  before a membership ends.
"""
import json
from datetime import date, datetime, timedelta

from ..extensions import db
from ..fm_models import Membership, MembershipPlan, MembershipVisit
from ..models import Child, Customer
from . import fm_common as fm
from .notify import notify

REMIND_DAYS = 3


# ── Plans ───────────────────────────────────────────────────────────────

def plans(include_inactive=False):
    q = MembershipPlan.query
    if not include_inactive:
        q = q.filter_by(active=True)
    return q.order_by(MembershipPlan.price, MembershipPlan.name).all()


def apply_plan(row, data, creating):
    def need(key):
        return creating or key in data

    if need("name"):
        name = str(data.get("name") or "").strip()
        if not name or len(name) > 60:
            raise fm.FmError("Please enter a plan name of up to 60 characters.")
        clash = MembershipPlan.query.filter(db.func.lower(MembershipPlan.name) == name.lower(),
                                            MembershipPlan.id != (row.id or 0)).first()
        if clash:
            raise fm.FmError("A plan with this name already exists. Please choose another name.", 409)
        row.name = name
    if need("kind"):
        kind = data.get("kind")
        if kind not in ("period", "visits"):
            raise fm.FmError("Please choose whether the plan is for a period or a number of visits.")
        row.kind = kind
    if need("days"):
        days = data.get("days")
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 730:
            raise fm.FmError("Please enter how many days the plan is valid for, from 1 to 730.")
        row.days = days
    if row.kind == "visits" and (need("visits") or creating):
        visits = data.get("visits")
        if isinstance(visits, bool) or not isinstance(visits, int) or not 1 <= visits <= 500:
            raise fm.FmError("Please enter the number of free visits, from 1 to 500.")
        row.visits = visits
    elif row.kind == "period":
        row.visits = None
    if need("price"):
        price = data.get("price")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not 0 <= price <= 500000:
            raise fm.FmError("Please enter a price from 0 to 5,00,000.")
        row.price = round(float(price), 2)
    if need("gstRate"):
        rate = data.get("gstRate", 18)
        if isinstance(rate, bool) or rate not in (0, 5, 12, 18, 28):
            raise fm.FmError("Please choose a GST rate of 0, 5, 12, 18 or 28%.")
        row.gst_rate = rate
    if "ticketTypeNames" in data:
        names = data.get("ticketTypeNames") or []
        if not isinstance(names, list) or any(not isinstance(n, str) or len(n) > 60 for n in names):
            raise fm.FmError("Please choose the passes the plan covers from the list.")
        row.ticket_type_names_json = json.dumps(sorted({n.strip() for n in names if n.strip()}))
    if "active" in data:
        row.active = bool(data["active"])
    return row


# ── A child's membership ────────────────────────────────────────────────

def covers(membership, plan, ticket_type):
    names = plan.ticket_type_names if plan else []
    if names:
        return ticket_type.name in names
    return not ticket_type.unlimited


def usable(membership, day):
    """Active and in date, with a visit left, and not already used today."""
    if membership.status != "active" or not membership.starts_on <= day <= membership.ends_on:
        return False
    if membership.visits_total is not None and membership.visits_used >= membership.visits_total:
        return False
    return MembershipVisit.query.filter_by(membership_id=membership.id, day=day).first() is None


def active_for_child(child_id, day):
    rows = (Membership.query.filter(Membership.child_id == child_id, Membership.status == "active",
                                    Membership.starts_on <= day, Membership.ends_on >= day)
            .order_by(Membership.ends_on).all())
    return next((m for m in rows if usable(m, day)), None)


def family(customer_id, day=None):
    """A family's memberships still running (for the counter), newest first."""
    day = day or fm.ist_today()
    rows = (Membership.query.filter(Membership.customer_id == customer_id, Membership.status == "active",
                                    Membership.ends_on >= day)
            .order_by(Membership.ends_on.desc()).all())
    return [{**m.to_dict(), "usableToday": usable(m, day)} for m in rows]


def member_kids(child_ids, ticket_type, day):
    """{child_id: membership} for the children whose membership pays for this pass today."""
    out = {}
    for child_id in child_ids:
        if not child_id:
            continue
        m = active_for_child(child_id, day)
        if m is not None and covers(m, db.session.get(MembershipPlan, m.plan_id), ticket_type):
            out[child_id] = m
    return out


def use(membership, firm_id, day, ticket_order_id=None):
    """Records the free session (inside the caller's transaction)."""
    db.session.add(MembershipVisit(membership_id=membership.id, day=day, firm_id=firm_id,
                                   ticket_order_id=ticket_order_id))
    membership.visits_used = (membership.visits_used or 0) + 1


# ── Selling ─────────────────────────────────────────────────────────────

def sell(firm, data):
    """A membership for one child: {phone, parentName?, childId | childName,
    planId, paymentMethod | payments}. Commits. Returns the membership."""
    from . import pos as _pos

    try:
        plan = db.session.get(MembershipPlan, int(data.get("planId")))
    except (TypeError, ValueError):
        plan = None
    if plan is None or not plan.active:
        raise fm.FmError("Please choose a membership plan that is on sale.")
    phone = str(data.get("phone") or "").strip()
    customer = fm.find_or_create_customer(phone, str(data.get("parentName") or "").strip(),
                                          str(data.get("email") or "").strip())
    if data.get("childId"):
        child = Child.query.filter_by(id=int(data["childId"]), parent_id=customer.id).first()
        if child is None:
            raise fm.FmError("This child is not on the family's record. Please refresh the page.")
    else:
        child = fm.find_or_create_child(customer, data.get("childName"), None)
    price = fm.money(plan.price)
    split = data.get("payments")
    if split:
        parts = _pos._read_payments(split, price)
        method = parts[0][0] if len(parts) == 1 else "split"
    else:
        method = str(data.get("paymentMethod") or "").strip().lower()
        if price > 0 and method not in ("cash", "upi", "card"):
            raise fm.FmError("Please choose a payment method: cash, UPI or card.")
        parts = [(method, price)] if price > 0 else []
    refs = _pos._payment_references(split) if split else (
        [str(data.get("cardReference") or "").strip()[:40]] if method == "card" else [])
    today = fm.ist_today()
    # A second plan for the same child starts when the current one ends.
    current = (Membership.query.filter(Membership.child_id == child.id, Membership.status == "active",
                                       Membership.ends_on >= today)
               .order_by(Membership.ends_on.desc()).first())
    starts = current.ends_on + timedelta(days=1) if current else today
    row = Membership(
        membership_number=fm.next_number(Membership, Membership.membership_number, "MEM", firm),
        firm_id=firm.id, plan_id=plan.id, plan_name=plan.name, kind=plan.kind, customer_id=customer.id,
        child_id=child.id, child_name=child.name, starts_on=starts, ends_on=starts + timedelta(days=plan.days - 1),
        visits_total=plan.visits if plan.kind == "visits" else None, price_paid=price,
        payment_method=method or "cash", created_by_name=fm.actor_name())
    db.session.add(row)
    db.session.flush()
    for (part_method, amount), ref in zip(parts, refs + [""] * len(parts)):
        fm.record_payment(firm, source_type="membership", source_id=row.id, customer_id=customer.id,
                          method=part_method, amount=amount, reference=row.membership_number,
                          note=f"Card slip {ref}" if part_method == "card" and ref else "")
    fm.audit("membership.sell", "membership", row.id, firm_id=firm.id, plan=plan.name, child=child.name,
             price=price)
    db.session.commit()
    notify("membership_confirmation", firm_id=firm.id, phone=customer.phone, email=customer.email or None,
           related_type="membership", related_id=row.id, commit=True, name=customer.name or "there",
           child=child.name, plan=plan.name, until=row.ends_on.strftime("%d %b %Y"))
    return row


def cancel(row, reason):
    if row.status != "active":
        raise fm.FmError("This membership is already cancelled.", 409)
    reason = str(reason or "").strip()[:200]
    if not reason:
        raise fm.FmError("Please enter a reason for cancelling the membership.")
    row.status = "cancelled"
    fm.audit("membership.cancel", "membership", row.id, firm_id=row.firm_id, reason=reason)
    db.session.commit()
    return row


# ── Reminders ───────────────────────────────────────────────────────────

def run_reminders(today=None):
    """Families whose membership ends in REMIND_DAYS days get one reminder."""
    today = today or fm.ist_today()
    due = today + timedelta(days=REMIND_DAYS)
    rows = Membership.query.filter(Membership.status == "active", Membership.ends_on <= due,
                                   Membership.ends_on >= today, Membership.reminded_at.is_(None)).all()
    sent = []
    for row in rows:
        # A plan already bought to follow this one needs no reminder.
        if Membership.query.filter(Membership.child_id == row.child_id, Membership.status == "active",
                                   Membership.starts_on > row.ends_on).first() is not None:
            continue
        customer = db.session.get(Customer, row.customer_id)
        row.reminded_at = datetime.utcnow()
        notify("membership_expiring", firm_id=row.firm_id, phone=customer.phone if customer else None,
               email=(customer.email or None) if customer else None, related_type="membership", related_id=row.id,
               commit=False, name=(customer.name if customer else "") or "there", child=row.child_name,
               plan=row.plan_name, until=row.ends_on.strftime("%d %b %Y"))
        sent.append(row.id)
    db.session.commit()
    return sent


def ist_day(value):
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise fm.FmError("Please enter the date as YYYY-MM-DD.")
