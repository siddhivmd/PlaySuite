"""Parents registering themselves on the tablet at the entrance.

The tablet is signed in once as the zone's **kiosk** account and stays signed
in (security.issue_jwt gives it a session that does not lapse; revoking it is
done on the server). A kiosk can do exactly two things: read the zone's
plans and submit a request. Everything else refuses its role.

A request is not a visit. It waits, pending, on reception's screens until
they take the money; approving it is the check-in -- the kids go on the
floor and their play time starts then -- and goes through
services.visits.check_in like any other, priced by the server.
"""
import json
from datetime import datetime, timedelta

from ..extensions import db
from ..models import CheckinRequest, Child, Customer, Firm
from . import visits
from .billing import parse_socks_quantity, parse_socks_sizes
from .validation import (
    alt_phone_error,
    has_markup_chars,
    is_full_name,
    is_valid_phone,
    normalize_name,
    parse_optional_kid_details,
)

MAX_KIDS = 6
# The same parent pressing Submit twice (a slow tablet, an impatient tap) is
# one request, not two.
DUPLICATE_WINDOW = timedelta(minutes=5)


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def parse_submission(data):
    """The tablet's form, checked with the same rules as Register Kid.
    Returns (parent_name, phone, alt_phone, kids)."""
    name = (data.get("parentName") or "").strip() if isinstance(data.get("parentName"), (str, type(None))) else ""
    phone = (data.get("phone") or "").strip() if isinstance(data.get("phone"), (str, type(None))) else ""
    alt_phone = (data.get("altPhone") or "").strip() if isinstance(data.get("altPhone"), (str, type(None))) else ""
    if not name or not is_full_name(name):
        raise RequestError("Please enter your name.")
    if not is_valid_phone(phone):
        raise RequestError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
    error = alt_phone_error(alt_phone, phone)
    if error:
        raise RequestError(error)
    raw_kids = data.get("kids")
    if not isinstance(raw_kids, list) or not raw_kids:
        raise RequestError("Please add at least one child.")
    if len(raw_kids) > MAX_KIDS:
        raise RequestError(f"Please add no more than {MAX_KIDS} children to one request.")
    kids = []
    for raw in raw_kids:
        if not isinstance(raw, dict):
            raise RequestError("The details for each child are not in the right format.")
        kid_name = raw.get("name")
        kid_name = kid_name.strip() if isinstance(kid_name, str) else ""
        if not is_full_name(kid_name) or has_markup_chars(kid_name):
            raise RequestError("Please enter each child's name.")
        gender = raw.get("gender") if isinstance(raw.get("gender"), str) else ""
        dob = raw.get("dob") if isinstance(raw.get("dob"), str) else ""
        gender, dob_date, error = parse_optional_kid_details(gender, dob)
        if error:
            raise RequestError(error)
        plan = raw.get("plannedDuration")
        if isinstance(plan, bool) or plan not in (30, 60):
            raise RequestError("Please choose 30 or 60 minutes for each child.")
        kids.append({
            "name": kid_name,
            "dob": dob_date.isoformat() if dob_date else None,
            "gender": gender,
            "plannedDuration": plan,
        })
    if len({normalize_name(k["name"]) for k in kids}) != len(kids):
        raise RequestError("Two children have the same name. Please check the names and try again.")
    return name, phone, alt_phone or None, kids


def parse_socks(raw_quantity, raw_sizes):
    """Socks reception adds when approving (the parent does not pick them on
    the tablet): pairs and their optional sizes, with the same rules as at
    Register Kid."""
    quantity, error = parse_socks_quantity(raw_quantity)
    if error:
        raise RequestError(error)
    sizes, error = parse_socks_sizes(raw_sizes, quantity)
    if error:
        raise RequestError(error)
    return quantity, sizes


def submit(firm_id, data, now=None):
    """Records a pending request, or returns the one this same submission
    already made. Returns (request, created)."""
    now = now or datetime.utcnow()
    name, phone, alt_phone, kids = parse_submission(data)
    kids_json = json.dumps(kids, sort_keys=True)
    recent = CheckinRequest.query.filter(
        CheckinRequest.firm_id == firm_id,
        CheckinRequest.status == "pending",
        CheckinRequest.phone == phone,
        CheckinRequest.submitted_at >= now - DUPLICATE_WINDOW,
    ).all()
    for existing in recent:
        if existing.kids_json == kids_json:
            return existing, False
    request_row = CheckinRequest(
        firm_id=firm_id, status="pending", parent_name=name, phone=phone, alt_phone=alt_phone,
        kids_json=kids_json, submitted_at=now,
    )
    db.session.add(request_row)
    db.session.commit()
    return request_row, True


def _family(request_row):
    """The family as the request describes it, found by its number or created.
    A kid already on the family's record under the same name is reused (and
    has a DOB / gender filled in if the record had none); a new name is a new
    kid. Runs inside the check-in's transaction."""
    customer = (
        Customer.query.filter_by(phone=request_row.phone).first()
        or Customer.query.filter_by(alt_phone=request_row.phone).order_by(Customer.id).first()
    )
    if customer is None:
        customer = Customer(
            name=request_row.parent_name, phone=request_row.phone, alt_phone=request_row.alt_phone,
            email="", address="",
        )
        db.session.add(customer)
        db.session.flush()
    else:
        if not (customer.name or "").strip():
            customer.name = request_row.parent_name
        if request_row.alt_phone and not customer.alt_phone and request_row.alt_phone != customer.phone:
            customer.alt_phone = request_row.alt_phone
    existing = Child.query.filter_by(parent_id=customer.id).all()
    children = []
    for kid in json.loads(request_row.kids_json):
        dob = datetime.strptime(kid["dob"], "%Y-%m-%d").date() if kid.get("dob") else None
        match = next((c for c in existing if normalize_name(c.name) == normalize_name(kid["name"])), None)
        if match is None:
            match = Child(parent_id=customer.id, name=kid["name"], dob=dob, gender=kid.get("gender") or "")
            db.session.add(match)
            db.session.flush()
            existing.append(match)
        else:
            if match.dob is None and dob is not None:
                match.dob = dob
            if not match.gender and kid.get("gender"):
                match.gender = kid["gender"]
        children.append(match)
    return customer, children


def approve(request_row, admin, *, payment_method, upi_amount, expected_amount=None,
            socks_quantity=0, socks_sizes=None):
    """Reception has the money: the kids are checked in now, with any socks
    reception adds here. Returns the sessions. Two people approving the same
    request at once: exactly one wins; the other is told it was already
    approved."""
    firm = db.session.get(Firm, request_row.firm_id)
    kids = json.loads(request_row.kids_json)
    claimed = CheckinRequest.query.filter_by(id=request_row.id, status="pending").update(
        {"status": "approved", "decided_at": datetime.utcnow(), "decided_by_name": admin.name or admin.email},
        synchronize_session=False,
    )
    db.session.commit()
    if not claimed:
        db.session.refresh(request_row)
        raise RequestError(f"This request has already been {request_row.status}.", status=409)

    participants_state = {}

    def participants():
        customer, children = _family(request_row)
        for child in children:
            conflict = visits.open_session_error(child, firm)
            if conflict:
                raise conflict
            # A gate ticket with time left today: no second visit from the
            # tablet (a manager can still check the kid in at reception).
            from .gate import _left_text, reentry_ticket

            held = reentry_ticket(child.id)
            if held:
                raise visits.VisitError(
                    409, f"{child.name} has a gate ticket ({held[0].ticket_number}) with {_left_text(held[1])} "
                         "left today. Scan it at the gate instead.", code="TICKET_TIME_LEFT")
        participants_state["children"] = children
        return customer, children

    try:
        created = visits.check_in(
            firm, admin,
            participants=participants,
            planned_duration=kids[0]["plannedDuration"],
            planned_durations=[k["plannedDuration"] for k in kids],
            payment_method=payment_method,
            upi_amount=upi_amount,
            notes="Self check-in (tablet)",
            socks_quantity=socks_quantity,
            socks_sizes=socks_sizes,
            use_package=False,
            expected_amount=expected_amount,
        )
    except Exception:
        db.session.rollback()
        CheckinRequest.query.filter_by(id=request_row.id).update(
            {"status": "pending", "decided_at": None, "decided_by_name": None}, synchronize_session=False,
        )
        db.session.commit()
        raise
    CheckinRequest.query.filter_by(id=request_row.id).update(
        {"checkin_ids": ",".join(str(c.id) for c in created)}, synchronize_session=False,
    )
    db.session.commit()
    db.session.refresh(request_row)
    return created


def reject(request_row, admin, reason):
    reason = (reason or "").strip()[:200]
    if has_markup_chars(reason):
        raise RequestError("Reason cannot contain < or >.")
    claimed = CheckinRequest.query.filter_by(id=request_row.id, status="pending").update(
        {
            "status": "rejected", "decided_at": datetime.utcnow(),
            "decided_by_name": admin.name or admin.email, "reject_reason": reason or None,
        },
        synchronize_session=False,
    )
    db.session.commit()
    db.session.refresh(request_row)
    if not claimed:
        raise RequestError(f"This request has already been {request_row.status}.", status=409)
    return request_row


# A request nobody approved within this long is from a family that left (or
# was checked in by hand instead); it drops off the pending list.
STALE_AFTER = timedelta(hours=3)


def expire_stale(now=None):
    now = now or datetime.utcnow()
    count = CheckinRequest.query.filter(
        CheckinRequest.status == "pending", CheckinRequest.submitted_at < now - STALE_AFTER,
    ).update(
        {"status": "rejected", "decided_at": now, "reject_reason": "Not approved within 3 hours"},
        synchronize_session=False,
    )
    db.session.commit()
    return count
