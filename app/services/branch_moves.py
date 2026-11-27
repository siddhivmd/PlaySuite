"""The Super Admin's home: every branch at a glance, and moving work from one
branch to another.

Only the Super Admin reaches any of this (blueprints/branch_moves.py). Every
other login stays pinned to its own branch by security.resolve_firm_id.

What can move, and what deliberately stays put:

* **Party bookings** (paid: deposit or in full) move to a free room and time
  at the other branch. The family keeps the price they agreed: the amounts on
  the booking are not recalculated. The package, theme and extra services are
  matched by name at the new branch. Money already taken stays in the books of
  the branch that took it -- moving a party does not rewrite a past day's
  takings or cash count.
* **Stock** moves out of one branch's product and into the same product at the
  other branch (matched by SKU, then by name; copied there if it has none).
  Both branches' stock history show the transfer.
* **Staff logins** move on Team & Roles (PATCH /api/auth/users, firmId).
* **Enquiries and leads** are sent to a branch on their own pages, which show
  the Super Admin every branch already.

Families are not moved: a family is one record shared by every branch.
"""
import json

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..fm_models import PartyAddon, PartyBooking, PartyPackage, PartyRoom, PartySlot, Product, ProductCategory
from ..models import AdminUser, Firm
from . import fm_analytics
from . import fm_common as fm
from . import party_booking as pb
from .pos import _move

# Paid bookings only: a "pending" one is a checkout still in progress (or an
# unpaid hold), which is cancelled and booked again rather than moved.
MOVABLE_STATUSES = ("partially_paid", "confirmed")


class MoveError(fm.FmError):
    pass


def _target_firm(raw):
    try:
        firm_id = int(str(raw).strip())
    except (TypeError, ValueError):
        raise MoveError("Please choose the branch to move to.")
    firm = db.session.get(Firm, firm_id)
    if firm is None:
        raise MoveError("This branch could not be found. Please refresh the page and try again.", 404)
    if not firm.active:
        raise MoveError(f"{firm.name} is closed. Please choose an open branch.")
    return firm


def _same_name(model, firm_id, name, **filters):
    return (model.query.filter_by(firm_id=firm_id, **filters)
            .filter(db.func.lower(model.name) == (name or "").strip().lower())
            .order_by(model.active.desc(), model.id).first())


# ── Every branch at a glance ──────────────────────────────────────────────

def summary():
    """One card per branch (open ones first): today's takings, who is inside,
    parties, enquiries and leads waiting, and the team."""
    from ..enquiry_models import OPEN_STATUSES, BirthdayEnquiry
    from ..lead_models import Lead

    day = fm.ist_today()
    out = []
    for firm in Firm.query.order_by(Firm.active.desc(), Firm.id).all():
        card = {"id": firm.id, "name": firm.name, "code": firm.code, "address": firm.address or "",
                "phone": firm.phone or "", "active": bool(firm.active)}
        if firm.active:
            data = fm_analytics.overview(firm.id, day)
            card.update({
                "revenueToday": data["revenue"].get("net", 0), "monthNet": data["monthNet"],
                "inside": data["inside"], "capacity": data["capacity"],
                "partiesToday": data["partyBookingsToday"], "upcomingParties": data["upcomingParties"],
                "alerts": len(data["alerts"]),
            })
        card["openEnquiries"] = BirthdayEnquiry.query.filter(
            BirthdayEnquiry.firm_id == firm.id, BirthdayEnquiry.status.in_(OPEN_STATUSES)).count()
        card["leadsNotReplied"] = Lead.query.filter_by(firm_id=firm.id, status="NOT_REPLIED").count()
        card["team"] = AdminUser.query.filter(AdminUser.firm_id == firm.id, AdminUser.active.is_(True),
                                              AdminUser.role != "kiosk").count()
        out.append(card)
    unassigned = {
        "enquiries": BirthdayEnquiry.query.filter(BirthdayEnquiry.firm_id.is_(None),
                                                  BirthdayEnquiry.status.in_(OPEN_STATUSES)).count(),
        "leads": Lead.query.filter(Lead.firm_id.is_(None)).count(),
    }
    return {"date": day.isoformat(), "branches": out, "unassigned": unassigned}


# ── Party bookings ────────────────────────────────────────────────────────

def _booking_row(b, firms):
    firm = firms.get(b.firm_id)
    return {**b.to_dict(), "category": pb.category_of(b), "firmId": b.firm_id,
            "firmName": firm.name if firm else "", "firmCode": firm.code if firm else ""}


def movable_bookings(q=None, firm_id=None, limit=100):
    """Upcoming paid bookings at every branch (or one), soonest first."""
    query = PartyBooking.query.filter(PartyBooking.status.in_(MOVABLE_STATUSES),
                                      PartyBooking.party_date >= fm.ist_today())
    if firm_id:
        query = query.filter(PartyBooking.firm_id == firm_id)
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        query = query.filter(or_(PartyBooking.booking_number.ilike(like), PartyBooking.parent_name.ilike(like),
                                 PartyBooking.phone.like(like), PartyBooking.birthday_child.ilike(like)))
    rows = query.order_by(PartyBooking.party_date, PartyBooking.start_time, PartyBooking.id).limit(limit).all()
    firms = {f.id: f for f in Firm.query.all()}
    return [_booking_row(b, firms) for b in rows]


def _movable(booking_id):
    booking = db.session.get(PartyBooking, booking_id)
    if booking is None:
        raise MoveError("This booking could not be found. Please refresh the page and try again.", 404)
    if booking.status not in MOVABLE_STATUSES or booking.party_date < fm.ist_today():
        raise MoveError("Only upcoming bookings with a deposit or full payment can be moved to another branch.",
                        409)
    return booking


def _matches(booking, target):
    """The package, theme and extra services of ``booking`` at ``target``,
    matched by name. Raises with everything missing, so it can be added in
    Party Setup at that branch in one go."""
    missing = []
    package = _same_name(PartyPackage, target.id, booking.package_name)
    if package is None or not package.active:
        missing.append(f"the {booking.package_name} package")
    elif pb.category_of(package) != pb.category_of(booking):
        kind = "shared" if pb.is_shared(booking) else "private"
        raise MoveError(f"At {target.name} the {package.name} package is not a {kind} party, so this booking "
                        f"cannot move there as it is.")
    theme = None
    if booking.theme_id or (booking.theme_name or "").strip():
        theme = _same_name(PartyAddon, target.id, booking.theme_name, kind="theme")
        if theme is None or not theme.active:
            missing.append(f"the {booking.theme_name} theme")
    services = {}
    for item in booking.addons:
        svc = _same_name(PartyAddon, target.id, item.get("name"), kind="service")
        if svc is None or not svc.active:
            missing.append(f"the {item.get('name')} extra")
        else:
            services[item.get("id")] = svc
    if missing:
        listed = ", ".join(missing[:-1]) + (" and " if len(missing) > 1 else "") + missing[-1]
        raise MoveError(f"{target.name} does not offer {listed}. Please add "
                        f"{'it' if len(missing) == 1 else 'them'} in Party Setup at {target.name} first.", 409)
    return package, theme, services


def move_options(booking_id, target_raw, day_raw=None):
    """Where ``booking`` can go at the target branch on a day (its own date
    unless another is given): the free rooms and times."""
    booking = _movable(booking_id)
    target = _target_firm(target_raw)
    if target.id == booking.firm_id:
        raise MoveError("This booking is already at this branch. Please choose a different branch.")
    _matches(booking, target)
    day = pb.parse_day(day_raw) if day_raw else booking.party_date
    if pb.is_shared(booking):
        data = pb.shared_availability(target.id, day, override=True)
        slots = [{"slotId": s["id"], "display": s["display"], "roomId": data["roomId"], "roomName": data["roomName"],
                  "free": s["status"] == "available", "status": s["status"], "left": s["left"]}
                 for s in data["slots"]]
    else:
        data = pb.day_availability(target.id, day, override=True)
        slots = []
        for s in data["slots"]:
            for cell in s["rooms"]:
                room = db.session.get(PartyRoom, cell["roomId"])
                fits = room is not None and booking.kids_count <= room.max_kids and \
                    booking.kids_count + booking.adults_count <= room.max_guests
                slots.append({"slotId": s["id"], "display": s["display"], "roomId": cell["roomId"],
                              "roomName": cell["roomName"], "free": cell["status"] == "available" and fits,
                              "status": cell["status"] if fits or cell["status"] != "available" else "too_small"})
    return {"booking": _booking_row(booking, {f.id: f for f in Firm.query.all()}),
            "branch": {"id": target.id, "name": target.name}, "date": day.isoformat(), "options": slots}


def move_booking(booking_id, data):
    """Moves a paid upcoming booking to a free room and time at another
    branch, keeping its agreed price and its payments where they were taken."""
    data = data if isinstance(data, dict) else {}
    booking = _movable(booking_id)
    target = _target_firm(data.get("firmId"))
    if target.id == booking.firm_id:
        raise MoveError("This booking is already at this branch. Please choose a different branch.")
    package, theme, services = _matches(booking, target)
    day = pb.parse_day(data.get("date")) if data.get("date") else booking.party_date
    slot = pb._get(PartySlot, target.id, data.get("slotId"), "time slot")
    source = db.session.get(Firm, booking.firm_id)

    if pb.is_shared(booking):
        room = pb.shared_room(target.id)
        pb.release_lapsed_holds(target.id)
        pb._serialise_shared(target.id)
        problem = pb._shared_problem(target.id, day, slot, fm.get_settings(target.id), True)
        if problem:
            raise MoveError(problem, 409)
        key = None
    else:
        room = pb._get(PartyRoom, target.id, data.get("roomId"), "room")
        if room.shared:
            raise MoveError("This is a private party, so it needs a room of its own. Please choose a party room.")
        if booking.kids_count > room.max_kids or booking.kids_count + booking.adults_count > room.max_guests:
            raise MoveError(f"The {room.name} at {target.name} fits up to {room.max_kids} children and "
                            f"{room.max_guests} guests in total, and this party has {booking.kids_count} children "
                            f"and {booking.adults_count} adults. Please choose a bigger room.")
        cell = None
        for s in pb.day_availability(target.id, day, override=True)["slots"]:
            if s["id"] == slot.id:
                cell = next((c for c in s["rooms"] if c["roomId"] == room.id), None)
        if cell is None or cell["status"] != "available":
            raise MoveError("The selected room and time are not free. Please choose another.", 409)
        key = pb.lock_key(room.id, day, slot.id)

    before = {"branch": source.name if source else None, "date": booking.party_date.isoformat(),
              "room": booking.room_name, "slot": booking.start_time}
    booking.firm_id = target.id
    booking.slot_lock = key
    booking.room_id, booking.room_name = room.id, room.name
    booking.party_date, booking.slot_id = day, slot.id
    booking.start_time, booking.end_time = slot.start_time, slot.end_time
    booking.package_id = package.id
    booking.theme_id = theme.id if theme is not None else None
    addons = booking.addons
    for item in addons:
        item["id"] = services[item.get("id")].id
    booking.addons_json = json.dumps(addons)
    after = {"branch": target.name, "date": day.isoformat(), "room": room.name, "slot": slot.start_time}
    fm.audit("party.move_branch", "party_booking", booking.id, firm_id=source.id if source else None,
             before=before, after=after)
    fm.audit("party.move_branch", "party_booking", booking.id, firm_id=target.id, before=before, after=after)
    if booking.invite_sent_at is not None:
        # A new card: the one already forwarded names the old branch.
        from . import invitations
        invitations.queue_for_party(booking, "moved branch")
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise MoveError("This room and time have just been taken by another booking. Please choose another.", 409)
    return _booking_row(booking, {f.id: f for f in Firm.query.all()})


# ── Stock ─────────────────────────────────────────────────────────────────

def stock_products(firm_id):
    """The branch's stock-tracked products, for choosing what to send."""
    firm = db.session.get(Firm, firm_id)
    if firm is None:
        raise MoveError("This branch could not be found. Please refresh the page and try again.", 404)
    rows = (Product.query.filter_by(firm_id=firm_id, track_stock=True)
            .order_by(Product.active.desc(), Product.name).all())
    return [{"id": p.id, "name": p.name, "sku": p.sku, "stock": p.stock_qty, "active": bool(p.active)} for p in rows]


def _counterpart(product, target):
    """The same product at ``target``: by SKU, then barcode (unique within a
    branch), then name. None if none."""
    if product.sku:
        match = (Product.query.filter_by(firm_id=target.id)
                 .filter(db.func.lower(Product.sku) == product.sku.lower()).order_by(Product.id).first())
        if match is not None:
            return match
    if product.barcode:
        match = Product.query.filter_by(firm_id=target.id, barcode=product.barcode).first()
        if match is not None:
            return match
    return _same_name(Product, target.id, product.name)


def _copy_to(product, target):
    """A copy of ``product`` (and its category, if missing) at ``target``,
    with no stock yet."""
    cat = db.session.get(ProductCategory, product.category_id)
    kind = cat.kind if cat else "cafe"
    dest_cat = _same_name(ProductCategory, target.id, cat.name if cat else "", kind=kind) if cat else None
    if dest_cat is None:
        dest_cat = ProductCategory(firm_id=target.id, name=cat.name if cat else "Other", kind=kind,
                                   emoji=cat.emoji if cat else "🛒", active=True,
                                   sort_order=cat.sort_order if cat else 0)
        db.session.add(dest_cat)
        db.session.flush()
    copy = Product(firm_id=target.id, category_id=dest_cat.id, name=product.name, sku=product.sku,
                   barcode=product.barcode, price=product.price, cost_price=product.cost_price,
                   gst_rate=product.gst_rate, emoji=product.emoji, image_url=product.image_url,
                   track_stock=True, stock_qty=0, low_stock_level=product.low_stock_level, active=True)
    db.session.add(copy)
    db.session.flush()
    fm.audit("product.create", "product", copy.id, firm_id=target.id, name=copy.name, copiedFrom=product.id)
    return copy


def transfer_stock(data):
    """Sends ``quantity`` units of a product from its branch to another."""
    data = data if isinstance(data, dict) else {}
    try:
        product_id = int(data.get("productId"))
    except (TypeError, ValueError):
        raise MoveError("Please choose the product to send.")
    product = Product.query.filter_by(id=product_id).with_for_update().first()
    if product is None:
        raise MoveError("This product could not be found. Please refresh the page and try again.", 404)
    target = _target_firm(data.get("toFirmId"))
    if target.id == product.firm_id:
        raise MoveError("The product is already at this branch. Please choose a different branch.")
    raw = data.get("quantity")
    if isinstance(raw, bool) or not isinstance(raw, (int, str)) or not str(raw).strip().isdigit():
        raise MoveError("Please enter how many units to send, as a whole number.")
    qty = int(str(raw).strip())
    if qty < 1:
        raise MoveError("Please send at least 1 unit.")
    if not product.track_stock:
        raise MoveError("Stock is not tracked for this product, so it cannot be sent to another branch.")
    if qty > (product.stock_qty or 0):
        raise MoveError(f"Only {product.stock_qty} of {product.name} in stock, so {qty} cannot be sent. "
                        f"Please check the quantity.")
    source = db.session.get(Firm, product.firm_id)
    dest = _counterpart(product, target)
    created = dest is None
    if created:
        dest = _copy_to(product, target)
    elif not dest.track_stock:
        raise MoveError(f"{target.name} does not track stock for {dest.name}. Please switch on stock tracking for "
                        f"it there first.")
    note = (data.get("note") or "").strip()[:200] if isinstance(data.get("note"), str) else ""
    _move(product, -qty, "transfer", reference=f"To {target.code}", note=note)
    _move(dest, qty, "transfer", reference=f"From {source.code}", note=note, unit_cost=product.cost_price)
    details = dict(name=product.name, quantity=qty, fromBranch=source.name, toBranch=target.name)
    fm.audit("stock.transfer_out", "product", product.id, firm_id=source.id, **details)
    fm.audit("stock.transfer_in", "product", dest.id, firm_id=target.id, **details)
    db.session.commit()
    return {"quantity": qty, "productName": product.name, "created": created,
            "from": {"firmId": source.id, "firmName": source.name, "productId": product.id,
                     "stock": product.stock_qty},
            "to": {"firmId": target.id, "firmName": target.name, "productId": dest.id, "stock": dest.stock_qty}}
