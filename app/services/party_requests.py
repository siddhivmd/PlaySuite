"""Party requests: customers ask, the party team confirms.

The website no longer shows the availability calendar. A customer picks the
category (private / non-private), a package, a preferred date and time, the
guests, theme and add-ons, and sends a **request** (``create``). The party team
checks the day on its own board and either **confirms** it -- choosing the
room and slot, which makes a PartyBooking held for the customer and sends
them the link to pay the deposit online -- or **declines** it with a reason.
"""
import json
from datetime import datetime

from ..extensions import db
from ..fm_models import PartyRequest
from . import fm_common as fm
from . import party_booking as pb
from .notify import notify

CATEGORIES = ("private", "non_private")
CATEGORY_LABELS = {"private": "Private party", "non_private": "Non-private party"}


def create(firm, data, client_ip=None):
    """A customer's request. Validates it like a booking (date window, guests,
    contact) and keeps the estimate shown to them. Commits."""
    settings = fm.get_settings(firm.id)
    category = data.get("category") or "private"
    if category not in CATEGORIES:
        raise pb.PartyError("Please choose a private or a non-private party.")
    clean = {k: v for k, v in data.items() if k not in ("roomId",)}
    day, package, _room, slot, theme, services = pb.resolve_selection(firm.id, clean, need_slot=False)
    if (package.category or "private") != category:
        raise pb.PartyError("This package is not offered for the chosen kind of party. Please choose another package.")
    problem = pb.window_problem(day, settings)
    if problem:
        raise pb.PartyError(problem)
    priced = pb.price(firm.id, day=day, package=package, kids=data.get("kids"), adults=data.get("adults"),
                      theme=theme, services=services)
    parent = pb._clean(data, "parentName", "the parent's name", 200, required=True)
    child = pb._clean(data, "childName", "the birthday child's name", 120, required=True)
    notes = pb._clean(data, "notes", "the notes", 1000)
    phone = str(data.get("phone") or "").strip()
    from .validation import is_valid_email, is_valid_phone
    if not is_valid_phone(phone):
        raise pb.PartyError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
    email = str(data.get("email") or "").strip()
    if email and not is_valid_email(email):
        raise pb.PartyError("Please enter a valid email address, such as name@example.com.")
    age = data.get("childAge")
    age = pb._int(age, "the child's age", 1, 17) if age not in (None, "") else None
    row = PartyRequest(
        firm_id=firm.id, request_number=fm.next_number(PartyRequest, PartyRequest.request_number, "PRQ", firm),
        token=fm.new_token(), status="new", category=category, package_id=package.id, package_name=package.name,
        preferred_date=day, preferred_slot_id=slot.id if slot else None,
        preferred_time=(f"{slot.label} ({slot.start_time}–{slot.end_time})" if slot
                        else pb._clean(data, "preferredTime", "the preferred time", 60)),
        kids=pb._int(data.get("kids"), "the number of children", 1, 500),
        adults=pb._int(data.get("adults") or 0, "the number of adults", 0, 1000), theme_id=theme.id if theme else None,
        service_ids_json=json.dumps([s.id for s in services]), estimate=priced["total"],
        parent_name=parent, phone=phone, email=email, birthday_child=child, child_age=age, notes=notes,
        client_ip=(str(client_ip)[:45] if client_ip else None))
    db.session.add(row)
    fm.audit("party.request", "party_request", None, firm_id=firm.id, phone=phone, date=day.isoformat())
    db.session.commit()
    notify("party_request_received", firm_id=firm.id, phone=phone, email=email or None,
           related_type="party_request", related_id=row.id, commit=True, name=parent,
           child=child, date=pb.fmt_day(day), number=row.request_number)
    return row


def confirm(firm, request_row, data, by_name):
    """Books the requested party in the room and slot staff chose (any
    package/guest changes in ``data``), held for the customer, and sends them
    the link to pay the deposit. Returns the booking."""
    if request_row.status != "new":
        raise pb.PartyError("This request has already been handled.", 409)
    merged = {
        "date": request_row.preferred_date.isoformat(), "packageId": request_row.package_id,
        "kids": request_row.kids, "adults": request_row.adults, "themeId": request_row.theme_id,
        "serviceIds": request_row.service_ids, "parentName": request_row.parent_name, "phone": request_row.phone,
        "email": request_row.email, "childName": request_row.birthday_child, "childAge": request_row.child_age,
        "notes": request_row.notes,
    }
    merged.update({k: v for k, v in (data or {}).items() if v is not None})
    booking = pb.create_booking(firm, merged, source="counter", override=True)
    request_row.status = "confirmed"
    request_row.booking_id = booking.id
    request_row.handled_by_name = by_name
    request_row.handled_at = datetime.utcnow()
    fm.audit("party.request_confirm", "party_request", request_row.id, firm_id=firm.id,
             booking=booking.booking_number)
    db.session.commit()
    deposit = fm.money(booking.deposit_due)
    notify("party_request_confirmed", firm_id=firm.id, phone=booking.phone, email=booking.email or None,
           related_type="party_booking", related_id=booking.id, commit=True, name=booking.parent_name,
           child=booking.birthday_child, date=pb.fmt_day(booking.party_date),
           time=f"{pb.fmt_time(booking.start_time)}–{pb.fmt_time(booking.end_time)}",
           deposit=pb.inr(deposit), link=f"/party/booking/{booking.public_token}")
    return booking


def decline(request_row, reason, by_name):
    if request_row.status != "new":
        raise pb.PartyError("This request has already been handled.", 409)
    reason = str(reason or "").strip()[:300]
    if not reason:
        raise pb.PartyError("Please tell the customer why: for example, the date is fully booked.")
    request_row.status = "declined"
    request_row.decline_reason = reason
    request_row.handled_by_name = by_name
    request_row.handled_at = datetime.utcnow()
    fm.audit("party.request_decline", "party_request", request_row.id, firm_id=request_row.firm_id, reason=reason)
    db.session.commit()
    notify("party_request_declined", firm_id=request_row.firm_id, phone=request_row.phone,
           email=request_row.email or None, related_type="party_request", related_id=request_row.id, commit=True,
           name=request_row.parent_name, date=pb.fmt_day(request_row.preferred_date), reason=reason)
    return request_row
