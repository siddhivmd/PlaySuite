"""Birthday party booking engine: availability, pricing, holds, payments,
reschedule / modify / cancel.

Times are the branch's local (IST) wall-clock: ``party_date`` plus the slot's
"HH:MM". A booking occupies its room-slot through ``slot_lock`` (unique), set
for pending holds and live bookings and cleared on expiry / cancellation — so
no two bookings can ever hold the same room, date and slot.

Two kinds of party, from the package (``PartyPackage.category``, kept on the
booking as ``PartyBooking.category``): a **private** party has a room to
itself, exactly as above; a **shared** ("non_private") party is held in the
branch's shared play area (the one ``PartyRoom.shared`` room) alongside other
visitors. A shared booking takes no slot lock: instead at most
``FmSettings.party_shared_per_slot`` live shared parties share one date and
slot. A private party never uses the shared area, and a shared one never a
private room.

Prices are GST-inclusive and always computed here, never taken from a client.
"""
import json
import math
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..fm_models import (
    PARTY_ACTIVE_STATUSES, BlackoutDate, PartyAddon, PartyBooking, PartyPackage, PartyRoom, PartySlot,
)
from ..fm_models import FmSettings
from ..models import Firm
from . import fm_common as fm
from . import payment_gateway
from .notify import notify

SOURCE = "party_booking"
BOOKED_STATUSES = ("partially_paid", "confirmed", "completed")
LIVE_STATUSES = PARTY_ACTIVE_STATUSES  # pending, partially_paid, confirmed, completed
COUNTER_HOLD_HOURS = 24
PRIVATE, SHARED = "private", "non_private"
CATEGORY_LABELS = {PRIVATE: "Private", SHARED: "Shared"}
# Staff may book further ahead than the online window, but not without limit
# (a typo'd 2099 used to be accepted). The online window wins if it is longer.
STAFF_MAX_DAYS_AHEAD = 365
# An online hold takes a slot off the portal for party_hold_minutes before any
# money moves, so one number / one connection may only take a few (QA-28).
HOLDS_PER_MOBILE = 2          # unpaid holds open at once for one mobile number
HOLDS_PER_IP_PER_HOUR = 6     # unpaid holds started from one address in an hour
# Refunds go back the way the money came: the gateway first (it can only
# refund to the card/UPI it was paid from), then the desk methods.
REFUND_ORDER = ("online", "upi", "card", "cash")
REFUND_DUE = "Refund due:"
# Shown on a checkout page left open for a booking that was then cancelled.
CANCELLED_UNPAYABLE = "This booking has been cancelled, so it cannot be paid. No money was taken."


class PartyError(fm.FmError):
    pass


# ── Time helpers ───────────────────────────────────────────────────────────

def now_ist():
    return datetime.utcnow() + fm.IST_OFFSET


def parse_day(value):
    try:
        return datetime.strptime(str(value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise PartyError("Please choose a valid date.")


def _hm(value):
    h, m = str(value).split(":")
    return int(h) * 60 + int(m)


def slot_start(day, slot):
    return datetime(day.year, day.month, day.day) + timedelta(minutes=_hm(slot.start_time))


def lock_key(room_id, day, slot_id):
    return f"{room_id}:{day.isoformat()}:{slot_id}"


def fmt_day(day):
    return day.strftime("%a, %d %b %Y")


def inr(amount):
    """₹ amount for labels shown in the portal and admin (no "Rs.")."""
    amount = fm.money(amount)
    return f"₹{amount:,.0f}" if amount == int(amount) else f"₹{amount:,.2f}"


def fmt_time(hhmm):
    t = datetime.strptime(hhmm, "%H:%M")
    return t.strftime("%I:%M %p").lstrip("0")


# ── Private and shared parties ─────────────────────────────────────────────

def category_of(row):
    """"private" or "non_private" for a package or a booking."""
    return SHARED if (getattr(row, "category", None) or PRIVATE) == SHARED else PRIVATE


def is_shared(row):
    return category_of(row) == SHARED


def holds_place(booking):
    """Whether ``booking`` still has its place: a private party through its
    slot lock, a shared one by being live (shared parties take no lock)."""
    if is_shared(booking):
        return booking.status in LIVE_STATUSES
    return booking.slot_lock is not None


def kind_note(booking):
    """What the customer is told about where the party is held."""
    if is_shared(booking):
        return "Your party is in our shared play area, alongside other visitors."
    return f"The {booking.room_name or 'party room'} is yours alone for the party."


def shared_room(firm_id):
    """The branch's shared play area (made at start-up; made here too if a
    branch somehow has none)."""
    room = PartyRoom.query.filter_by(firm_id=firm_id, shared=True, active=True).order_by(PartyRoom.id).first()
    if room is None:
        from .fm_seed import ensure_shared_area
        room = ensure_shared_area(firm_id)
    return room


def private_rooms(firm_id, include_inactive=False):
    return [r for r in _active(PartyRoom, firm_id, include_inactive) if not r.shared]


def shared_limit(settings):
    return max(1, int(settings.party_shared_per_slot or 4))


def _shared_live(firm_id, day, slot_id=None, exclude_id=None):
    query = PartyBooking.query.filter(PartyBooking.firm_id == firm_id, PartyBooking.party_date == day,
                                      PartyBooking.category == SHARED,
                                      PartyBooking.status.in_(LIVE_STATUSES))
    if slot_id is not None:
        query = query.filter(PartyBooking.slot_id == slot_id)
    if exclude_id is not None:
        query = query.filter(PartyBooking.id != exclude_id)
    return query.order_by(PartyBooking.id).all()


# ── Holds ──────────────────────────────────────────────────────────────────

def release_lapsed_holds(firm_id=None, now=None):
    """Pending holds past their expiry give their slot back. Holds that
    already took money are never expired — staff resolve those. Commits.
    Returns how many were released."""
    now = now or datetime.utcnow()
    query = PartyBooking.query.filter(
        PartyBooking.status == "pending",
        PartyBooking.hold_expires_at.isnot(None),
        PartyBooking.hold_expires_at < now,
        PartyBooking.amount_paid <= 0,
    )
    if firm_id is not None:
        query = query.filter(PartyBooking.firm_id == firm_id)
    rows = query.all()
    for row in rows:
        row.status = "expired"
        row.slot_lock = None
    if rows:
        db.session.commit()
    return len(rows)


def run_scheduled():
    """Scheduler job (services.scheduler)."""
    return release_lapsed_holds()


# ── Catalogue ──────────────────────────────────────────────────────────────

def _active(model, firm_id, include_inactive=False):
    query = model.query.filter_by(firm_id=firm_id)
    if not include_inactive:
        query = query.filter_by(active=True)
    order = [model.sort_order] if hasattr(model, "sort_order") else []
    return query.order_by(*order, model.id).all()


def slots_for(firm_id, include_inactive=False):
    query = PartySlot.query.filter_by(firm_id=firm_id)
    if not include_inactive:
        query = query.filter_by(active=True)
    # By clock time, not text: "9:00" (saved before times were normalised)
    # sorts before "14:00".
    return sorted(query.all(), key=lambda s: (_hm(s.start_time), s.id))


def catalog(firm_id, include_inactive=False):
    settings = fm.get_settings(firm_id)
    addons = _active(PartyAddon, firm_id, include_inactive)
    return {
        "packages": [p.to_dict() for p in _active(PartyPackage, firm_id, include_inactive)],
        "themes": [a.to_dict() for a in addons if a.kind == "theme"],
        "services": [a.to_dict() for a in addons if a.kind == "service"],
        "rooms": [r.to_dict() for r in private_rooms(firm_id, include_inactive)],
        "slots": [s.to_dict() for s in slots_for(firm_id, include_inactive)],
        "rules": rules(settings),
    }


def rules(settings):
    return {
        "depositPercent": settings.party_deposit_percent,
        "depositMode": settings.party_deposit_mode or "percent",
        "depositAmount": settings.party_deposit_amount or 0,
        "holdMinutes": settings.party_hold_minutes,
        "minDaysAhead": settings.party_min_days_ahead,
        "maxDaysAhead": settings.party_max_days_ahead,
        "freeCancelDays": settings.party_free_cancel_days,
        "openTime": settings.party_open_time,
        "closeTime": settings.party_close_time,
        "sharedPerSlot": shared_limit(settings),
        "cancellationPolicy": cancellation_text(settings),
    }


def cancellation_text(settings):
    days = settings.party_free_cancel_days
    return (f"Cancellation is free up to {days} day{'s' if days != 1 else ''} before the party, with a full "
            f"refund of everything paid. After that, the deposit is retained and any amount paid above it "
            f"is refunded. Date changes are free, subject to availability.")


# ── Availability ───────────────────────────────────────────────────────────

def _blackouts(firm_id, start, end):
    rows = BlackoutDate.query.filter(BlackoutDate.firm_id == firm_id, BlackoutDate.date >= start,
                                     BlackoutDate.date <= end).all()
    by_day = {}
    for row in rows:
        by_day.setdefault(row.date, []).append(row)
    return by_day


def _live_bookings(firm_id, start, end):
    rows = PartyBooking.query.filter(
        PartyBooking.firm_id == firm_id, PartyBooking.party_date >= start, PartyBooking.party_date <= end,
        PartyBooking.slot_lock.isnot(None),
    ).all()
    return {(b.room_id, b.party_date, b.slot_id): b for b in rows}


def window_problem(day, settings, now=None, override=False):
    """Why ``day`` can't be booked online, or None."""
    today = (now or now_ist()).date()
    if day < today:
        return "past"
    ahead = (day - today).days
    if override:
        return "too_far" if ahead > staff_max_days_ahead(settings) else None
    if ahead < settings.party_min_days_ahead:
        return "too_soon"
    if ahead > settings.party_max_days_ahead:
        return "too_far"
    return None


def staff_max_days_ahead(settings):
    return max(settings.party_max_days_ahead, STAFF_MAX_DAYS_AHEAD)


def _cell_status(day, slot, room, settings, blackouts, bookings, now, override):
    if str(day.weekday()) not in (slot.weekdays or ""):
        return "closed", None
    if _hm(slot.start_time) < _hm(settings.party_open_time) or _hm(slot.end_time) > _hm(settings.party_close_time):
        return "closed", None
    for b in blackouts.get(day, []):
        if b.room_id is None or b.room_id == room.id:
            return "blackout", None
    booking = bookings.get((room.id, day, slot.id))
    if booking is not None:
        return ("held" if booking.status == "pending" else "booked"), booking
    if slot_start(day, slot) <= now:
        return "past", None
    problem = window_problem(day, settings, now, override)
    if problem:
        return problem, None
    return "available", None


def day_availability(firm_id, day, *, override=False, with_bookings=False):
    """Every room × slot for ``day``. Releases lapsed holds first."""
    release_lapsed_holds(firm_id)
    settings = fm.get_settings(firm_id)
    now = now_ist()
    rooms = private_rooms(firm_id)
    slots = slots_for(firm_id)
    blackouts = _blackouts(firm_id, day, day)
    bookings = _live_bookings(firm_id, day, day)
    out_slots = []
    for slot in slots:
        cells = []
        for room in rooms:
            status, booking = _cell_status(day, slot, room, settings, blackouts, bookings, now, override)
            cell = {"roomId": room.id, "roomName": room.name, "status": status}
            if with_bookings and booking is not None:
                cell["booking"] = _board_chip(booking)
            cells.append(cell)
        if str(day.weekday()) not in (slot.weekdays or ""):
            continue  # not offered that weekday at all: don't list it
        out_slots.append({**slot.to_dict(), "label": slot.label,
                          "display": f"{fmt_time(slot.start_time)} – {fmt_time(slot.end_time)}",
                          "rooms": cells,
                          "available": sum(1 for c in cells if c["status"] == "available")})
    blackout_reason = next((b.reason for b in blackouts.get(day, []) if b.room_id is None), None)
    return {
        "date": day.isoformat(), "weekend": day.weekday() >= 5,
        "blackout": blackout_reason is not None, "blackoutReason": blackout_reason,
        "window": window_problem(day, settings, now, override),
        "rooms": [r.to_dict() for r in rooms],
        "slots": out_slots,
        "available": sum(s["available"] for s in out_slots),
    }


def _board_chip(b):
    return {"id": b.id, "bookingNumber": b.booking_number, "status": b.status, "category": category_of(b),
            "birthdayChild": b.birthday_child, "parentName": b.parent_name, "kidsCount": b.kids_count,
            "packageName": b.package_name, "themeName": b.theme_name, "balanceDue": b.balance_due,
            "attention": b.attention}


def shared_availability(firm_id, day, *, override=False, with_bookings=False, exclude_id=None, release=True):
    """The shared play area's slots for ``day``: each with its status (as a
    room cell's, plus "full"), how many shared parties it holds and how many
    more it takes ("N of M parties"). ``exclude_id`` leaves one booking out
    of the count (the one being moved). Releases lapsed holds first, unless
    the caller already did (and holds the shared lock: that would commit)."""
    if release:
        release_lapsed_holds(firm_id)
    settings = fm.get_settings(firm_id)
    now = now_ist()
    room = shared_room(firm_id)
    limit = shared_limit(settings)
    blackouts = _blackouts(firm_id, day, day)
    by_slot = {}
    for b in _shared_live(firm_id, day, exclude_id=exclude_id):
        by_slot.setdefault(b.slot_id, []).append(b)
    out = []
    for slot in slots_for(firm_id):
        if str(day.weekday()) not in (slot.weekdays or ""):
            continue
        status, _ = _cell_status(day, slot, room, settings, blackouts, {}, now, override)
        booked = by_slot.get(slot.id, [])
        if status in ("available", "too_soon") and len(booked) >= limit:
            status = "full"
        entry = {**slot.to_dict(), "display": f"{fmt_time(slot.start_time)} – {fmt_time(slot.end_time)}",
                 "status": status, "booked": len(booked), "limit": limit, "left": max(0, limit - len(booked))}
        if with_bookings:
            entry["bookings"] = [_board_chip(b) for b in booked]
        out.append(entry)
    return {"roomId": room.id, "roomName": room.name, "limit": limit, "slots": out,
            "available": sum(1 for s in out if s["status"] == "available")}


def month_calendar(firm_id, year, month, override=False):
    release_lapsed_holds(firm_id)
    settings = fm.get_settings(firm_id)
    now = now_ist()
    first = date(year, month, 1)
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1))
    rooms = private_rooms(firm_id)
    slots = slots_for(firm_id)
    blackouts = _blackouts(firm_id, first, last)
    bookings = _live_bookings(firm_id, first, last)
    days = []
    day = first
    while day <= last:
        counts = {}
        total = 0
        for slot in slots:
            if str(day.weekday()) not in (slot.weekdays or ""):
                continue
            for room in rooms:
                status, _ = _cell_status(day, slot, room, settings, blackouts, bookings, now, override)
                counts[status] = counts.get(status, 0) + 1
                total += 1
        free = counts.get("available", 0)
        if day < now.date():
            state = "past"
        elif any(b.room_id is None for b in blackouts.get(day, [])):
            state = "blackout"
        elif free:
            state = "available" if free > 2 else "few"
        elif counts.get("too_soon") or counts.get("too_far"):
            state = "out_of_window"
        elif counts.get("booked") or counts.get("held"):
            state = "sold_out"
        else:
            state = "closed"
        days.append({"date": day.isoformat(), "state": state, "free": free, "total": total})
        day += timedelta(days=1)
    return {"month": f"{year:04d}-{month:02d}", "days": days, "rules": rules(settings),
            "today": now.date().isoformat()}


# ── Pricing ────────────────────────────────────────────────────────────────

def _whole(value):
    """``value`` as an int when it is a whole number (5, 5.0 or "5"), else
    None — so 5.7 kids is refused instead of quietly becoming 5."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d{1,9}\s*", value):
        return int(value)
    return None


def _cap(text):
    return text[:1].upper() + text[1:]


def _int(value, label, lo=None, hi=None):
    """``label`` is a phrase such as "the number of children"."""
    number = _whole(value)
    if number is None:
        raise PartyError(f"Please enter a whole number for {label}.")
    if lo is not None and number < lo:
        raise PartyError(f"{_cap(label)} must be at least {lo}. Please enter a larger number.")
    if hi is not None and number > hi:
        raise PartyError(f"{_cap(label)} can be at most {hi}. Please enter a smaller number.")
    return number


def _get(model, firm_id, row_id, label, active_only=True):
    if row_id in (None, ""):
        raise PartyError(f"Please choose {'an' if label[:1] in 'aeiou' else 'a'} {label}.")
    number = _whole(row_id)
    row = db.session.get(model, number) if number and number > 0 else None
    if row is None or row.firm_id != firm_id or (active_only and not row.active):
        raise PartyError(f"This {label} is not available. Please choose another {label}.")
    return row


def price(firm_id, *, day, package, kids, adults, theme=None, services=(), room=None):
    """Priced lines and totals for a selection. Validates guest numbers."""
    settings = fm.get_settings(firm_id)
    kids = _int(kids, "the number of children", 1, package.max_kids)
    adults = _int(adults or 0, "the number of adults", 0, 500)
    if room is not None and not room.shared:
        if kids > room.max_kids:
            raise PartyError(f"The {room.name} fits up to {room.max_kids} children. Please reduce the number of "
                             f"children or choose another room.")
        if kids + adults > room.max_guests:
            raise PartyError(f"The {room.name} fits up to {room.max_guests} guests in total. Please reduce the "
                             f"number of guests or choose another room.")
    weekend = day.weekday() >= 5
    base = package.weekend_price if weekend and package.weekend_price is not None else package.price
    pkg_rate = float(package.gst_rate)
    lines = [{"kind": "package", "label": f"{package.name} package · {'weekend' if weekend else 'weekday'}",
              "amount": fm.money(base), "gstRate": pkg_rate}]
    extra = max(0, kids - package.included_kids)
    if extra:
        lines.append({"kind": "extra_kids",
                      "label": f"Extra {'child' if extra == 1 else 'children'} · {extra} × "
                               f"{inr(package.extra_kid_price)}",
                      "amount": fm.money(extra * fm.money(package.extra_kid_price)), "gstRate": pkg_rate})
    snapshot = []
    if theme is not None:
        lines.append({"kind": "theme", "label": f"{theme.emoji} {theme.name} theme",
                      "amount": fm.money(theme.price), "gstRate": float(theme.gst_rate)})
    for svc in services:
        qty = kids if svc.unit == "per_kid" else 1
        amount = fm.money(qty * fm.money(svc.price))
        label = f"{svc.emoji} {svc.name}" + (f" · {qty} × {inr(svc.price)}" if svc.unit == "per_kid" else "")
        lines.append({"kind": "service", "label": label, "amount": amount, "gstRate": float(svc.gst_rate)})
        snapshot.append({"id": svc.id, "name": svc.name, "emoji": svc.emoji, "unit": svc.unit, "quantity": qty,
                         "unitPrice": fm.money(svc.price), "amount": amount, "gstRate": float(svc.gst_rate)})
    total = fm.money(sum(line["amount"] for line in lines))
    gst = fm.gst_breakdown([(line["amount"], line["gstRate"]) for line in lines])
    package_amount = fm.money(sum(l["amount"] for l in lines if l["kind"] in ("package", "extra_kids")))
    if (settings.party_deposit_mode or "percent") == "fixed":
        # A fixed deposit (the proposal's Rs 5,000), never more than the party.
        deposit = float(settings.party_deposit_amount or 0) if total else 0.0
    else:
        deposit = float(math.ceil(total * settings.party_deposit_percent / 100)) if total else 0.0
    return {
        "weekend": weekend, "kids": kids, "adults": adults, "lines": lines, "gst": gst,
        "packageAmount": package_amount, "addonsAmount": fm.money(total - package_amount),
        "taxAmount": gst["tax"], "total": total, "depositDue": min(deposit, total),
        "depositPercent": settings.party_deposit_percent, "servicesSnapshot": snapshot,
    }


def resolve_selection(firm_id, data, *, need_slot=True):
    """Looks up and validates everything a quote/hold names."""
    day = parse_day(data.get("date"))
    package = _get(PartyPackage, firm_id, data.get("packageId"), "package")
    room = _room_for(firm_id, package, data.get("roomId"), need_slot)
    slot = _get(PartySlot, firm_id, data.get("slotId"), "time slot") if (need_slot or data.get("slotId")) else None
    theme = None
    if data.get("themeId") not in (None, ""):
        theme = _get(PartyAddon, firm_id, data.get("themeId"), "theme")
        if theme.kind != "theme":
            raise PartyError("This theme is not available. Please choose another theme.")
    services = []
    seen = set()
    for raw in _id_list(data.get("serviceIds")):
        svc = _get(PartyAddon, firm_id, raw, "extra service")
        if svc.kind != "service":
            raise PartyError("This extra service is not available. Please choose another extra service.")
        if svc.id not in seen:
            seen.add(svc.id)
            services.append(svc)
    return day, package, room, slot, theme, services


def _room_for(firm_id, package, room_id, need_slot):
    """The room a package is booked in: a shared package always goes in the
    shared play area (the client need not name it), a private one in the
    private room named. Mixing them up is refused."""
    if is_shared(package):
        room = _get(PartyRoom, firm_id, room_id, "room") if room_id not in (None, "") else None
        if room is not None and not room.shared:
            raise PartyError(f"The {package.name} package is a shared party, held in the shared play area rather "
                             f"than a room of its own. Please choose a time in the shared play area.")
        return room if room is not None else (shared_room(firm_id) if need_slot else None)
    if not need_slot and room_id in (None, ""):
        return None
    room = _get(PartyRoom, firm_id, room_id, "room")
    if room.shared:
        raise PartyError(f"The {package.name} package is a private party, so it needs a room of its own. Please "
                         f"choose one of the party rooms, or a shared package for the shared play area.")
    return room


def _slot_messages(settings, override):
    min_days = settings.party_min_days_ahead
    return {
        "held": "Someone else is completing a booking for this slot right now. Please choose another slot.",
        "booked": "This slot has just been booked by someone else. Please choose another slot.",
        "blackout": "The venue is closed for parties on this date. Please choose another date.",
        "past": "This slot has already started. Please choose a later slot.",
        "too_soon": (f"Online bookings must be made at least {min_days} day{'s' if min_days != 1 else ''} "
                     f"in advance. Please choose a later date, or call us to book sooner."),
        "too_far": (f"Bookings can be taken up to {staff_max_days_ahead(settings)} days in advance. "
                    f"Please choose an earlier date." if override else
                    f"Online bookings open {settings.party_max_days_ahead} days in advance. "
                    f"Please choose an earlier date."),
        "closed": "This slot is not offered on this day. Please choose another slot.",
    }


def _shared_problem(firm_id, day, slot, settings, override, exclude_id=None):
    """Why a shared party can't go in ``slot`` on ``day``, or None."""
    data = shared_availability(firm_id, day, override=override, exclude_id=exclude_id, release=False)
    entry = next((s for s in data["slots"] if s["id"] == slot.id), None)
    if entry is None:
        return "This time slot is not offered on this day. Please choose another slot."
    if entry["status"] == "available":
        return None
    if entry["status"] == "full":
        booked = entry["booked"]
        return (f"We are sorry, but the shared play area already has {booked} "
                f"part{'y' if booked == 1 else 'ies'} at this time, which is as many as we can take. "
                f"Please choose another time or date.")
    return _slot_messages(settings, override).get(entry["status"],
                                                  "This slot is not available. Please choose another slot.")


def _serialise_shared(firm_id):
    """Shared parties have no unique slot lock, so two bookings made at once
    are taken one after the other: both lock the branch's settings row
    (MySQL; SQLite runs one writer at a time anyway)."""
    db.session.query(FmSettings).filter_by(firm_id=firm_id).with_for_update().first()


def _id_list(value):
    """The extra-service ids sent by a client: a list, never a string (whose
    characters "78" used to be read as services 7 and 8)."""
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise PartyError("The extra services must be sent as a list. Please refresh the page and try again.")
    return value


def quote(firm_id, data):
    day, package, room, slot, theme, services = resolve_selection(firm_id, data, need_slot=False)
    result = price(firm_id, day=day, package=package, kids=data.get("kids") or package.included_kids,
                   adults=data.get("adults") or 0, theme=theme, services=services, room=room)
    result.pop("servicesSnapshot", None)
    return result


# ── Creating a booking ─────────────────────────────────────────────────────

def _apply_pricing(booking, priced, package, theme):
    booking.package_id = package.id
    booking.package_name = package.name
    booking.theme_id = theme.id if theme else None
    booking.theme_name = theme.name if theme else ""
    booking.addons_json = json.dumps(priced["servicesSnapshot"])
    booking.price_lines_json = json.dumps(priced["lines"])
    booking.kids_count = priced["kids"]
    booking.adults_count = priced["adults"]
    booking.package_amount = priced["packageAmount"]
    booking.addons_amount = priced["addonsAmount"]
    booking.tax_amount = priced["taxAmount"]
    booking.total = priced["total"]
    booking.deposit_due = priced["depositDue"]


def _clean(data, key, label, limit, required=False):
    value = str(data.get(key) or "").strip()
    if required and not value:
        raise PartyError(f"Please enter {label}.")
    if len(value) > limit:
        raise PartyError(f"{_cap(label)} must be {limit} characters or fewer. Please shorten it.")
    from .validation import has_markup_chars
    if has_markup_chars(value):
        raise PartyError(f"{_cap(label)} cannot contain < or > characters. Please remove them.")
    return value


def hold_limit_problem(firm_id, phone, client_ip, settings, now=None):
    """Why another online hold must not be taken, or None (QA-28). Only unpaid
    holds count: a parent who paid is a real booking, not a squatter."""
    now = now or datetime.utcnow()
    unpaid = PartyBooking.query.filter(PartyBooking.firm_id == firm_id, PartyBooking.source == "online",
                                       PartyBooking.amount_paid <= 0)
    if phone:
        open_holds = unpaid.filter(PartyBooking.status == "pending", PartyBooking.phone == phone,
                                   PartyBooking.hold_expires_at > now).count()
        if open_holds >= HOLDS_PER_MOBILE:
            return (f"This mobile number already has {open_holds} party slots on hold. Please complete the payment "
                    f"for one of them, or wait for a hold to expire (holds last {settings.party_hold_minutes} "
                    f"minutes), before holding another slot.")
    if client_ip:
        recent = unpaid.filter(PartyBooking.client_ip == client_ip,
                               PartyBooking.created_at >= now - timedelta(hours=1)).count()
        if recent >= HOLDS_PER_IP_PER_HOUR:
            return ("Too many unpaid slot holds have been started from this connection in the last hour. "
                    "Please complete a payment, try again later, or call us to book.")
    return None


def create_booking(firm, data, *, source="online", override=False, client_ip=None):
    """Validates everything again and takes the slot. Online bookings are a
    pending hold until paid; counter bookings may be paid on the spot.
    Commits. Raises PartyError(409) if the slot was taken meanwhile, and
    PartyError(429) if this number or connection already holds too many."""
    release_lapsed_holds(firm.id)
    settings = fm.get_settings(firm.id)
    day, package, room, slot, theme, services = resolve_selection(firm.id, data)
    shared = is_shared(package)
    if shared:
        # Lapsed holds were released above; lock, then count.
        _serialise_shared(firm.id)
        problem = _shared_problem(firm.id, day, slot, settings, override)
        if problem:
            raise PartyError(problem, 409)
        cell = {"status": "available"}
    else:
        availability = day_availability(firm.id, day, override=override)
        cell = None
        for s in availability["slots"]:
            if s["id"] == slot.id:
                cell = next((c for c in s["rooms"] if c["roomId"] == room.id), None)
        if cell is None:
            raise PartyError("This time slot is not offered on this day. Please choose another slot.", 409)
    if cell["status"] != "available":
        # The same parent retrying their own unpaid hold gets it back.
        mine = PartyBooking.query.filter_by(slot_lock=lock_key(room.id, day, slot.id), status="pending").first()
        phone = str(data.get("phone") or "").strip()
        if mine is not None and fm.money(mine.amount_paid) <= 0 and phone and mine.phone == phone:
            mine.status, mine.slot_lock = "expired", None
            db.session.commit()
        else:
            messages = _slot_messages(settings, override)
            raise PartyError(messages.get(cell["status"], "This slot is not available. Please choose another slot."),
                             409)

    if source == "online":
        problem = hold_limit_problem(firm.id, str(data.get("phone") or "").strip(), client_ip, settings)
        if problem:
            raise PartyError(problem, 429)

    priced = price(firm.id, day=day, package=package, kids=data.get("kids"), adults=data.get("adults"),
                   theme=theme, services=services, room=room)
    parent_name = _clean(data, "parentName", "the parent's name", 200, required=True)
    child = _clean(data, "childName", "the birthday child's name", 120, required=True)
    notes = _clean(data, "notes", "the notes", 1000)
    age = data.get("childAge")
    age = _int(age, "the child's age", 1, 17) if age not in (None, "") else None
    customer = fm.find_or_create_customer(data.get("phone"), parent_name, data.get("email"))

    booking = PartyBooking(
        firm_id=firm.id,
        booking_number=fm.next_number(PartyBooking, PartyBooking.booking_number, "PTY", firm),
        public_token=fm.new_token(), status="pending", source=source, category=category_of(package),
        slot_lock=None if shared else lock_key(room.id, day, slot.id),
        room_id=room.id, room_name=room.name, party_date=day, slot_id=slot.id,
        start_time=slot.start_time, end_time=slot.end_time,
        birthday_child=child, child_age=age, customer_id=customer.id,
        parent_name=parent_name, phone=customer.phone, email=(data.get("email") or "").strip(),
        notes=notes, created_by_name=fm.actor_name(),
        client_ip=(client_ip or None) and str(client_ip)[:45],
        hold_expires_at=datetime.utcnow() + (timedelta(hours=COUNTER_HOLD_HOURS) if source == "counter"
                                             else timedelta(minutes=settings.party_hold_minutes)),
    )
    _apply_pricing(booking, priced, package, theme)
    db.session.add(booking)
    try:
        db.session.flush()
    except IntegrityError:
        db.session.rollback()
        raise PartyError("This slot has just been booked by someone else. Please choose another slot.", 409)
    fm.audit("party.create", "party_booking", booking.id, firm_id=firm.id, number=booking.booking_number,
             source=source, total=fm.money(booking.total))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise PartyError("This slot has just been booked by someone else. Please choose another slot.", 409)
    return booking


# ── Payments ───────────────────────────────────────────────────────────────

def net_paid(booking):
    return fm.money(fm.money(booking.amount_paid) - fm.money(booking.amount_refunded))


def _lock(booking):
    """Re-reads the booking under a row lock before money changes, so two
    requests at once (a double-click, two counters, callback + webhook) are
    applied one after the other and the second sees the first's result."""
    db.session.refresh(booking, with_for_update=True)


def _retake_lock(booking):
    """A pending booking whose hold lapsed: take the slot back if still free
    (a shared party: if the shared play area still has room at that time)."""
    if is_shared(booking):
        _serialise_shared(booking.firm_id)
        settings = fm.get_settings(booking.firm_id)
        taken = len(_shared_live(booking.firm_id, booking.party_date, booking.slot_id, exclude_id=booking.id))
        if taken >= shared_limit(settings):
            return False
        if booking.status == "expired":
            booking.status = "pending"
        return True
    key = lock_key(booking.room_id, booking.party_date, booking.slot_id)
    holder = PartyBooking.query.filter(PartyBooking.slot_lock == key, PartyBooking.id != booking.id).first()
    if holder is not None:
        return False
    booking.slot_lock = key
    if booking.status == "expired":
        booking.status = "pending"
    return True


def _add_attention(booking, note):
    """Adds ``note`` to whatever staff already have to act on."""
    if not booking.attention or booking.attention.startswith(REFUND_DUE):
        booking.attention = note[:300]
    elif note not in booking.attention:
        booking.attention = f"{booking.attention} {note}"[:300]


def _flag_overpaid(booking):
    """A live booking holding more money than its total owes the family the
    difference (two payments landing, or the party made smaller after it was
    paid). The balance alone would just go quietly negative, so staff get a
    "refund due" flag with the amount (QA-03, QA-27). Cleared again if the
    booking grows back."""
    over = fm.money(net_paid(booking) - fm.money(booking.total))
    if over > 0:
        _add_attention(booking, f"{REFUND_DUE} {fm.rupees(over)} has been paid above the booking total of "
                                f"{fm.rupees(booking.total)}. Please refund the difference to the customer.")
    elif booking.attention and booking.attention.startswith(REFUND_DUE):
        booking.attention = None


def _after_payment(booking, amount, first_payment):
    booking.amount_paid = fm.money(fm.money(booking.amount_paid) + amount)
    if booking.status in ("pending", "expired", "partially_paid", "confirmed"):
        if not holds_place(booking) and not _retake_lock(booking):
            # Money that landed anyway (a webhook racing the hold expiring):
            # never lost, never pretending the slot is held — the parent's page
            # says so (public_view "slotLost") and staff are flagged.
            booking.status = "pending"
            _add_attention(booking, f"A payment of {fm.rupees(amount)} was received after the slot was taken by "
                                    f"another booking. Please reschedule the party or refund the customer.")
            return
        booking.status = "confirmed" if net_paid(booking) >= fm.money(booking.total) else "partially_paid"
        booking.hold_expires_at = None
        if booking.confirmed_at is None:
            booking.confirmed_at = datetime.utcnow()
    elif booking.status in ("cancelled", "refunded"):
        _add_attention(booking, f"A payment of {fm.rupees(amount)} was received for a cancelled booking. "
                                f"Please refund it to the customer.")
    if booking.status not in ("cancelled", "refunded"):
        _flag_overpaid(booking)
    _notify_paid(booking, amount, first_payment)


def _notify_paid(booking, amount, first_payment):
    balance = max(booking.balance_due, 0)
    paid = fm.rupees(net_paid(booking))
    if balance > 0:
        balance_line = (f"Amount paid: {paid}. The balance of {fm.rupees(balance)} is payable at the venue."
                        if first_payment else f"Balance due: {fm.rupees(balance)}.")
    else:
        balance_line = (f"Amount paid: {paid}. Your booking is paid in full, so there is nothing more to pay."
                        if first_payment else "Your booking is now paid in full.")
    params = dict(name=booking.parent_name, child=booking.birthday_child, date=fmt_day(booking.party_date),
                  time=fmt_time(booking.start_time), room=booking.room_name, number=booking.booking_number,
                  paid=paid, balance=fm.rupees(balance), balance_line=balance_line,
                  amount=fm.rupees(amount))
    event = "party_confirmed" if first_payment else "party_payment_receipt"
    notify(event, firm_id=booking.firm_id, phone=booking.phone, email=booking.email or None,
           related_type=SOURCE, related_id=booking.id, **params)
    if first_payment and booking.status in ("partially_paid", "confirmed"):
        # The party is real now: the family's invitation card to forward.
        from . import invitations
        invitations.queue_for_party(booking, "confirmed")


def capture_online(order, payment_id):
    """payment_gateway capture handler. Must not commit."""
    booking = db.session.get(PartyBooking, order.source_id)
    if booking is None:
        raise PartyError("The booking for this payment could not be found. Please contact us for help.", 404)
    _lock(booking)
    firm = db.session.get(Firm, booking.firm_id)
    first = fm.money(booking.amount_paid) <= 0
    amount = fm.money(order.amount)
    # The customer's money has already moved, so it is always recorded. More
    # than is owed (e.g. paid at the counter while a checkout was open) is
    # flagged "Refund due" by _after_payment -> _flag_overpaid.
    fm.record_payment(firm, source_type=SOURCE, source_id=booking.id, customer_id=booking.customer_id,
                      method="online", amount=amount, gateway="simulated", gateway_order_id=order.order_ref,
                      gateway_payment_id=payment_id, reference=booking.booking_number,
                      note=f"Online {order.purpose} payment")
    _after_payment(booking, amount, first)


def payable_problem(order):
    """Why the gateway must not take ``order``'s money now, or None. Asked at
    the "bank" step, before any money moves (payment_gateway.simulate_checkout),
    so a stale checkout page can't pay for a slot that is no longer the
    parent's (QA-02), a booking already paid by another order (QA-03) or a
    cancelled one (QA-27). Each answer says plainly that nothing was taken."""
    booking = db.session.get(PartyBooking, order.source_id)
    if booking is None:
        return "This booking no longer exists, so the payment has been stopped. No money was taken."
    if booking.status in ("cancelled", "refunded"):
        return CANCELLED_UNPAYABLE
    lapsed = booking.status == "pending" and booking.hold_expires_at is not None \
        and booking.hold_expires_at < datetime.utcnow()
    if booking.status == "expired" or not holds_place(booking) or lapsed:
        return ("Your slot hold expired before the payment was made, so the payment has been stopped and no money "
                "was taken. Please open your booking to check whether the slot is still free.")
    balance = booking.balance_due
    if balance <= 0:
        return "This booking is already paid in full, so no further payment is needed. No money was taken."
    if fm.money(order.amount) > balance + 0.001:
        return (f"Only {inr(balance)} is left to pay on this booking, so this older payment request has been "
                f"stopped. No money was taken. Please open your booking to pay the balance.")
    return None


payment_gateway.register_capture_handler(SOURCE, capture_online, check=payable_problem)


def start_online_payment(booking, option):
    """Creates a gateway order for the deposit, the full amount or the
    remaining balance. Commits. Returns the checkout payload. Any older
    payment request still open for the booking is withdrawn first: one open
    order at a time, so two can never both be paid (QA-03)."""
    _lock(booking)
    if booking.status in ("cancelled", "refunded", "completed"):
        raise PartyError("This booking can no longer be paid online. Please contact us if you need help.", 409)
    if booking.status in ("pending", "expired"):
        if booking.hold_expires_at and booking.hold_expires_at < datetime.utcnow() and booking.status == "pending" \
                and fm.money(booking.amount_paid) <= 0:
            booking.status, booking.slot_lock = "expired", None
        if not holds_place(booking):
            if not _retake_lock(booking):
                db.session.commit()
                raise PartyError("We are sorry, but your hold expired and the slot has since been booked by someone "
                                 "else. Please start a new booking.", 409)
            settings = fm.get_settings(booking.firm_id)
            booking.hold_expires_at = datetime.utcnow() + timedelta(minutes=settings.party_hold_minutes)
    balance = booking.balance_due
    if balance <= 0:
        raise PartyError("There is nothing left to pay on this booking.", 409)
    if fm.money(booking.amount_paid) <= 0:
        if option == "deposit" and fm.money(booking.deposit_due) > 0:
            amount, purpose = fm.money(booking.deposit_due), "deposit"
        else:
            amount, purpose = balance, "full"
    else:
        amount, purpose = balance, "balance"
    firm = db.session.get(Firm, booking.firm_id)
    payment_gateway.withdraw_open_orders(
        SOURCE, booking.id, "A newer payment request has replaced this one, so this link can no longer be used. "
                            "No money was taken. Please use the latest payment link.")
    purpose_label = {"deposit": "deposit", "full": "full payment", "balance": "balance payment"}.get(purpose, purpose)
    order = payment_gateway.create_order(
        firm, source_type=SOURCE, source_id=booking.id, amount=amount, purpose=purpose,
        return_url=f"/party/booking/{booking.public_token}",
        description=f"Birthday party {booking.booking_number} · {purpose_label}",
        customer_name=booking.parent_name, customer_phone=booking.phone,
    )
    db.session.commit()
    return payment_gateway.checkout_payload(order)


def record_counter_payment(booking, method, amount, reference=""):
    if method not in ("cash", "upi", "card"):
        raise PartyError("Please choose cash, UPI or card as the payment method.")
    try:
        amount = fm.money(amount)
    except (TypeError, ValueError):
        raise PartyError("Please enter the amount received.")
    if amount <= 0:
        raise PartyError("Please enter the amount received.")
    _lock(booking)
    if booking.status in ("cancelled", "refunded"):
        raise PartyError("This booking has been cancelled, so a payment cannot be recorded.", 409)
    if amount > booking.balance_due + 0.001:
        raise PartyError(f"The balance due is only {fm.rupees(booking.balance_due)}. Please enter an amount no "
                         f"higher than the balance due.")
    firm = db.session.get(Firm, booking.firm_id)
    first = fm.money(booking.amount_paid) <= 0
    # Paid at the venue: retire any checkout the parent left open, so it can't
    # be completed for an amount that is no longer owed (the bank step answers 410).
    payment_gateway.withdraw_open_orders(
        SOURCE, booking.id, "A payment for this booking was made at the venue, so this payment link has been "
                            "closed and no money was taken. Please open your booking to see if anything is left to pay.")
    fm.record_payment(firm, source_type=SOURCE, source_id=booking.id, customer_id=booking.customer_id,
                      method=method, amount=amount, reference=reference or booking.booking_number,
                      note="Paid at counter")
    if booking.status == "completed":
        booking.amount_paid = fm.money(fm.money(booking.amount_paid) + amount)
        _notify_paid(booking, amount, False)
    else:
        _after_payment(booking, amount, first)
    fm.audit("party.payment", "party_booking", booking.id, firm_id=booking.firm_id, method=method, amount=amount)
    db.session.commit()


# ── Changes ────────────────────────────────────────────────────────────────

def _editable(booking):
    if booking.status not in ("pending", "partially_paid", "confirmed"):
        raise PartyError("This booking can no longer be changed. Only upcoming bookings can be rescheduled or "
                         "modified.", 409)


def reschedule(booking, data, override=True):
    _editable(booking)
    firm_id = booking.firm_id
    day = parse_day(data.get("date"))
    slot = _get(PartySlot, firm_id, data.get("slotId"), "time slot")
    package = db.session.get(PartyPackage, booking.package_id) if booking.package_id else None
    if is_shared(booking):
        # A shared party moves within the shared play area only.
        room = shared_room(firm_id)
        if data.get("roomId") not in (None, ""):
            chosen = _get(PartyRoom, firm_id, data.get("roomId"), "room")
            if not chosen.shared:
                raise PartyError("This is a shared party, held in the shared play area. Please choose a time in "
                                 "the shared play area, not a room.")
        if day == booking.party_date and slot.id == booking.slot_id and room.id == booking.room_id:
            raise PartyError("This is already the booking's current slot. Please choose a different date or time.")
        release_lapsed_holds(firm_id)
        _serialise_shared(firm_id)
        problem = _shared_problem(firm_id, day, slot, fm.get_settings(firm_id), override, exclude_id=booking.id)
        if problem:
            raise PartyError(problem, 409)
        key = None
    else:
        room = _get(PartyRoom, firm_id, data.get("roomId"), "room")
        if room.shared:
            raise PartyError("This is a private party, so it needs a room of its own. Please choose one of the "
                             "party rooms.")
        key = lock_key(room.id, day, slot.id)
        if key == booking.slot_lock:
            raise PartyError("This is already the booking's current slot. Please choose a different date, room or "
                             "time.")
        availability = day_availability(firm_id, day, override=override)
        cell = None
        for s in availability["slots"]:
            if s["id"] == slot.id:
                cell = next((c for c in s["rooms"] if c["roomId"] == room.id), None)
        if cell is None or cell["status"] != "available":
            raise PartyError("The selected slot is not free. Please choose another slot.", 409)
    if package is None:
        raise PartyError("This booking's package no longer exists. Please modify the booking to choose a current "
                         "package first.")
    theme = db.session.get(PartyAddon, booking.theme_id) if booking.theme_id else None
    services = [s for s in (db.session.get(PartyAddon, a["id"]) for a in booking.addons) if s is not None]
    priced = price(firm_id, day=day, package=package, kids=booking.kids_count, adults=booking.adults_count,
                   theme=theme, services=services, room=room)
    before = {"date": booking.party_date.isoformat(), "room": booking.room_name, "slot": booking.start_time,
              "total": fm.money(booking.total)}
    booking.slot_lock = key
    booking.room_id, booking.room_name = room.id, room.name
    booking.party_date, booking.slot_id = day, slot.id
    booking.start_time, booking.end_time = slot.start_time, slot.end_time
    _apply_pricing(booking, priced, package, theme)
    _restatus(booking)
    _flag_overpaid(booking)
    fm.audit("party.reschedule", "party_booking", booking.id, firm_id=firm_id, before=before,
             after={"date": day.isoformat(), "room": room.name, "slot": slot.start_time,
                    "total": fm.money(booking.total)})
    if booking.invite_sent_at is not None:
        # The card the family already forwarded shows the old date: a new one.
        from . import invitations
        invitations.queue_for_party(booking, "rescheduled")
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise PartyError("This slot has just been taken by another booking. Please choose another slot.", 409)
    return booking


def modify(booking, data):
    _editable(booking)
    firm_id = booking.firm_id
    package = _get(PartyPackage, firm_id, data.get("packageId", booking.package_id), "package", active_only=False)
    theme = None
    theme_id = data.get("themeId", booking.theme_id)
    if theme_id not in (None, ""):
        theme = _get(PartyAddon, firm_id, theme_id, "theme", active_only=False)
        if theme.kind != "theme":  # same rule as a new booking (resolve_selection)
            raise PartyError("This theme is not available. Please choose another theme.")
    raw_services = data.get("serviceIds")
    raw_services = [a["id"] for a in booking.addons] if raw_services is None else _id_list(raw_services)
    services = []
    for raw in raw_services:
        svc = _get(PartyAddon, firm_id, raw, "extra service", active_only=False)
        if svc.kind != "service":
            raise PartyError("This extra service is not available. Please choose another extra service.")
        if svc not in services:
            services.append(svc)
    if "email" in data:
        from .validation import is_valid_email
        email = str(data.get("email") or "").strip()
        if email and not is_valid_email(email):
            raise PartyError("Please enter a valid email address.")
    room = db.session.get(PartyRoom, booking.room_id)
    move = None
    if category_of(package) != category_of(booking):
        move = _kind_change(booking, package, data)
        room = move["room"]
    priced = price(firm_id, day=booking.party_date, package=package, kids=data.get("kids", booking.kids_count),
                   adults=data.get("adults", booking.adults_count), theme=theme, services=services, room=room)
    before = {"kids": booking.kids_count, "adults": booking.adults_count, "package": booking.package_name,
              "theme": booking.theme_name, "addons": [a["name"] for a in booking.addons],
              "total": fm.money(booking.total)}
    _apply_pricing(booking, priced, package, theme)
    if move is not None:
        before["kind"] = category_of(booking)
        before["room"] = booking.room_name
        booking.category = category_of(package)
        booking.room_id, booking.room_name = move["room"].id, move["room"].name
        booking.slot_lock = move["lock"]
    card_before = (booking.birthday_child, booking.parent_name, booking.room_name)
    for key, attr, label, limit in (("parentName", "parent_name", "the parent's name", 200),
                                    ("childName", "birthday_child", "the child's name", 120),
                                    ("notes", "notes", "the notes", 1000),
                                    ("email", "email", "the email address", 255)):
        if key in data:
            setattr(booking, attr, _clean(data, key, label, limit, required=key in ("parentName", "childName")))
    if booking.invite_sent_at is not None and (booking.birthday_child, booking.parent_name,
                                               booking.room_name) != card_before:
        # What the invitation card shows has changed: send the new one.
        from . import invitations
        invitations.queue_for_party(booking, "details changed")
    _restatus(booking)
    _flag_overpaid(booking)
    fm.audit("party.modify", "party_booking", booking.id, firm_id=firm_id, before=before,
             after={"kids": booking.kids_count, "adults": booking.adults_count, "package": booking.package_name,
                    "theme": booking.theme_name, "addons": [a["name"] for a in booking.addons],
                    "total": fm.money(booking.total), "kind": category_of(booking), "room": booking.room_name})
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise PartyError("This room has just been taken by another booking. Please choose another room.", 409)
    return booking


def _kind_change(booking, package, data):
    """A modify that switches the package between private and shared moves
    the party: into the shared play area (if it still has room at that time),
    or into the private room named by ``roomId`` (if free). Returns the new
    room and slot lock; changes nothing itself."""
    firm_id = booking.firm_id
    if not holds_place(booking):
        raise PartyError("This booking no longer holds its time slot. Please reschedule it first.", 409)
    slot = db.session.get(PartySlot, booking.slot_id)
    if slot is None:
        raise PartyError("This booking's time slot no longer exists. Please reschedule it first.", 409)
    if is_shared(package):
        release_lapsed_holds(firm_id)
        _serialise_shared(firm_id)
        problem = _shared_problem(firm_id, booking.party_date, slot, fm.get_settings(firm_id), True,
                                  exclude_id=booking.id)
        if problem:
            raise PartyError(problem, 409)
        return {"room": shared_room(firm_id), "lock": None}
    if data.get("roomId") in (None, ""):
        raise PartyError(f"The {package.name} package is a private party, so it needs a room of its own. Please "
                         f"choose a free room for it.")
    room = _room_for(firm_id, package, data.get("roomId"), True)
    availability = day_availability(firm_id, booking.party_date, override=True)
    cell = None
    for s in availability["slots"]:
        if s["id"] == slot.id:
            cell = next((c for c in s["rooms"] if c["roomId"] == room.id), None)
    if cell is None or cell["status"] != "available":
        raise PartyError(f"The {room.name} is not free at this time. Please choose another room, or reschedule "
                         f"the party.", 409)
    return {"room": room, "lock": lock_key(room.id, booking.party_date, slot.id)}


def _restatus(booking):
    # A pending booking that already holds money and has a slot again — staff
    # moved a late payer (whose slot was taken) to a free one — is booked now.
    paid_hold = booking.status == "pending" and holds_place(booking) and net_paid(booking) > 0
    if booking.status in ("partially_paid", "confirmed") or paid_hold:
        booking.status = "confirmed" if net_paid(booking) >= fm.money(booking.total) else "partially_paid"
        if paid_hold:
            booking.hold_expires_at = None
            booking.confirmed_at = booking.confirmed_at or datetime.utcnow()


def cancel_policy(booking):
    settings = fm.get_settings(booking.firm_id)
    days_until = (booking.party_date - now_ist().date()).days
    paid = net_paid(booking)
    free = days_until >= settings.party_free_cancel_days
    suggested = paid if free else max(0.0, fm.money(paid - fm.money(booking.deposit_due)))
    return {"daysUntil": days_until, "freeCancelDays": settings.party_free_cancel_days, "freeCancel": free,
            "netPaid": paid, "suggestedRefund": fm.money(suggested),
            "paidByMethod": paid_by_method(booking),
            "suggestedSplit": refund_split(booking, suggested),
            "text": cancellation_text(settings)}


def paid_by_method(booking):
    """What the family has paid each way, less what went back that way."""
    by = {}
    for p in fm.payments_for(SOURCE, booking.id):
        if p.status != "success":
            continue
        sign = 1 if p.kind == "payment" else -1
        by[p.method] = fm.money(by.get(p.method, 0) + sign * fm.money(p.amount))
    return {m: v for m, v in by.items() if v > 0}


def refund_split(booking, amount):
    """``amount`` sent back the way it was paid (REFUND_ORDER), each method
    up to what was paid that way — so a party paid partly online and partly
    in cash isn't refunded all by one method, leaving one drawer up and the
    other down for the day (QA-39)."""
    left = fm.money(amount)
    split = []
    paid = paid_by_method(booking)
    for method in REFUND_ORDER:
        part = fm.money(min(left, paid.get(method, 0)))
        if part > 0:
            split.append({"method": method, "amount": part})
            left = fm.money(left - part)
    if left > 0:  # only if refunds went out some other way earlier
        split.append({"method": "cash", "amount": left})
    return split


def _refund_amount(value):
    if value in (None, ""):
        return 0.0
    number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if number is None and isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            number = None
    if number is None or not math.isfinite(number):
        raise PartyError("Please enter the refund amount as a number.")
    if number < 0:
        raise PartyError("The refund amount cannot be negative. Please enter 0 or more.")
    return fm.money(number)


def _parse_refunds(booking, refund_amount, refund_method, refunds):
    """[{method, amount}] to refund. ``refunds`` (a list) splits it across
    methods; the older single ``refund_amount`` + ``refund_method`` still
    works, and with no method it goes back the way it was paid."""
    if refunds is not None:
        if not isinstance(refunds, list):
            raise PartyError("The refunds must be sent as a list of amounts by method. Please refresh the page "
                             "and try again.")
        merged = {}
        for item in refunds:
            if not isinstance(item, dict):
                raise PartyError("The refunds must be sent as a list of amounts by method. Please refresh the page "
                                 "and try again.")
            method = str(item.get("method") or "").strip().lower()
            if method not in REFUND_ORDER:
                raise PartyError("Please choose cash, UPI, card or online as the refund method.")
            merged[method] = fm.money(merged.get(method, 0) + _refund_amount(item.get("amount")))
        return [{"method": m, "amount": a} for m, a in merged.items() if a > 0]
    refund = _refund_amount(refund_amount)
    if refund <= 0:
        return []
    if refund_method:
        return [{"method": refund_method, "amount": refund}]
    return refund_split(booking, refund)


def cancel(booking, reason, refund_amount=0, refund_method=None, refunds=None):
    _lock(booking)
    if booking.status in ("cancelled", "refunded", "expired"):
        raise PartyError("This booking has already been cancelled.", 409)
    reason = str(reason or "").strip()
    if not reason:
        raise PartyError("Please give a reason for the cancellation.")
    split = _parse_refunds(booking, refund_amount, refund_method, refunds)
    refund = fm.money(sum(r["amount"] for r in split))
    paid = net_paid(booking)
    if refund > paid + 0.001:
        raise PartyError(f"The refund cannot be more than {fm.rupees(paid)}, the amount paid. Please enter a "
                         f"smaller refund.")
    # The gateway can only send back what came through it.
    online_paid = paid_by_method(booking).get("online", 0.0)
    online_refund = fm.money(sum(r["amount"] for r in split if r["method"] == "online"))
    if online_refund > online_paid + 0.001:
        raise PartyError(f"Only {fm.rupees(online_paid)} was paid online, so no more than that can be refunded "
                         f"online. Please refund the rest by cash, UPI or card.")
    firm = db.session.get(Firm, booking.firm_id)
    for part in split:
        fm.record_payment(firm, source_type=SOURCE, source_id=booking.id, customer_id=booking.customer_id,
                          method=part["method"], amount=part["amount"], kind="refund",
                          reference=booking.booking_number, note=f"Cancellation refund: {reason[:120]}")
    if refund > 0:
        booking.amount_refunded = fm.money(fm.money(booking.amount_refunded) + refund)
    booking.status = "refunded" if refund > 0 and abs(refund - paid) < 0.01 else "cancelled"
    booking.slot_lock = None
    booking.hold_expires_at = None
    booking.cancelled_at = datetime.utcnow()
    booking.cancel_reason = reason[:200]
    booking.attention = None
    # A payment link left open must not take money for a cancelled party (QA-27).
    payment_gateway.withdraw_open_orders(SOURCE, booking.id, CANCELLED_UNPAYABLE)
    fm.audit("party.cancel", "party_booking", booking.id, firm_id=booking.firm_id, reason=reason,
             refund=refund, method=refund_method, refunds=split)
    refund_line = (f"A refund of {fm.rupees(refund)} has been processed." if refund > 0
                   else "No refund is due under the cancellation policy." if paid > 0 else "")
    notify("party_cancelled", firm_id=booking.firm_id, phone=booking.phone, email=booking.email or None,
           related_type=SOURCE, related_id=booking.id, name=booking.parent_name, number=booking.booking_number,
           date=fmt_day(booking.party_date), refund_line=refund_line)
    if refund > 0:
        methods = (fm_method_label(split[0]["method"]) if len(split) == 1 else
                   " and ".join(f"{fm_method_label(r['method'])} ({fm.rupees(r['amount'])})" for r in split))
        notify("refund_processed", firm_id=booking.firm_id, phone=booking.phone, email=booking.email or None,
               related_type=SOURCE, related_id=booking.id, name=booking.parent_name,
               number=booking.booking_number, amount=fm.rupees(refund), method=methods)
    db.session.commit()
    return booking


def fm_method_label(method):
    return {"cash": "cash", "upi": "UPI", "card": "card", "online": "original payment method"}.get(method or "online",
                                                                                                 "account")


def check_can_complete(booking):
    """Raises if the booking cannot be marked completed yet (QA-39). Callers
    check this before asking staff anything else, e.g. about a café tab."""
    if booking.status not in ("partially_paid", "confirmed"):
        raise PartyError("This booking cannot be marked as completed because it is not confirmed.", 409)
    if booking.party_date > now_ist().date():
        raise PartyError(f"This party is on {fmt_day(booking.party_date)}. It can be marked as completed on or "
                         f"after that day.", 409)


def complete(booking):
    check_can_complete(booking)
    booking.status = "completed"
    fm.audit("party.complete", "party_booking", booking.id, firm_id=booking.firm_id)
    db.session.commit()
    return booking


def resend_confirmation(booking):
    if booking.status not in ("partially_paid", "confirmed", "completed"):
        raise PartyError("A confirmation can only be sent once the booking has been paid.", 409)
    _notify_paid(booking, 0, True)
    db.session.commit()


def send_reminders(days_ahead=2):
    """Reminder messages for parties ``days_ahead`` days away (scheduler-safe)."""
    target = now_ist().date() + timedelta(days=days_ahead)
    rows = PartyBooking.query.filter(PartyBooking.party_date == target,
                                     PartyBooking.status.in_(("partially_paid", "confirmed"))).all()
    for b in rows:
        notify("party_reminder", firm_id=b.firm_id, phone=b.phone, email=b.email or None, related_type=SOURCE,
               related_id=b.id, name=b.parent_name, child=b.birthday_child, date=fmt_day(b.party_date),
               time=fmt_time(b.start_time))
    db.session.commit()
    return len(rows)


# ── Calendar file ──────────────────────────────────────────────────────────

def ics(booking, firm):
    def stamp(day, hhmm):
        local = datetime(day.year, day.month, day.day) + timedelta(minutes=_hm(hhmm))
        return (local - fm.IST_OFFSET).strftime("%Y%m%dT%H%M%SZ")

    def esc(text):
        return str(text or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")

    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Funkey Monkey//Party Booking//EN", "BEGIN:VEVENT",
        f"UID:{booking.public_token}@funkeymonkey",
        f"DTSTAMP:{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}",
        f"DTSTART:{stamp(booking.party_date, booking.start_time)}",
        f"DTEND:{stamp(booking.party_date, booking.end_time)}",
        f"SUMMARY:{esc(booking.birthday_child)}'s birthday party at Funkey Monkey",
        f"LOCATION:{esc((firm.name if firm else 'Funkey Monkey') + ' — ' + booking.room_name)}",
        f"DESCRIPTION:{esc('Booking ' + booking.booking_number + ' · ' + booking.package_name + ' package')}",
        "END:VEVENT", "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def public_view(booking):
    data = booking.to_dict()
    for key in ("customerId", "createdByName", "attention", "publicToken"):
        data.pop(key, None)
    # Money taken for a hold whose slot went to someone else (a payment that
    # raced the hold expiring): the page must say exactly that, never "your
    # slot is held" (QA-02).
    slot_lost = booking.status in ("pending", "expired") and not holds_place(booking) and net_paid(booking) > 0
    data["slotLost"] = slot_lost
    data["holdSecondsLeft"] = (max(0, int((booking.hold_expires_at - datetime.utcnow()).total_seconds()))
                               if booking.status == "pending" and booking.hold_expires_at and not slot_lost
                               else None)
    data["slotHeld"] = holds_place(booking)
    data["kindLabel"] = CATEGORY_LABELS[category_of(booking)]
    data["kindNote"] = kind_note(booking)
    data["display"] = {"date": fmt_day(booking.party_date),
                       "time": f"{fmt_time(booking.start_time)} – {fmt_time(booking.end_time)}"}
    data["policy"] = cancellation_text(fm.get_settings(booking.firm_id))
    data["gst"] = booking_gst(booking)
    return data


def booking_gst(booking):
    """GST by rate for a booking, from what was booked — never from today's
    catalogue — so the rows add up to the booking's total and stored tax
    (QA-31)."""
    lines = booking.price_lines
    if lines:
        return fm.gst_breakdown([(line.get("amount", 0), line.get("gstRate", 18)) for line in lines])
    return _match_stored_tax(fm.gst_breakdown(_legacy_gst_lines(booking)), booking)


def _legacy_gst_lines(booking):
    """A booking made before its priced lines were kept: the package (with
    any extra kids) and the extras as stored, and the theme as whatever of
    the total is left. Only the GST rates come from the catalogue."""
    package = db.session.get(PartyPackage, booking.package_id) if booking.package_id else None
    theme = db.session.get(PartyAddon, booking.theme_id) if booking.theme_id else None
    addons = booking.addons
    lines = [(fm.money(booking.package_amount), float(package.gst_rate) if package else 18.0)]
    theme_amount = fm.money(fm.money(booking.total) - fm.money(booking.package_amount)
                            - sum(fm.money(a.get("amount", 0)) for a in addons))
    if theme_amount > 0:
        lines.append((theme_amount, float(theme.gst_rate) if theme else 18.0))
    for a in addons:
        lines.append((a.get("amount", 0), a.get("gstRate", 18)))
    return lines


def _match_stored_tax(gst, booking):
    """The quote worked out the package and the extra kids separately, which
    an old booking can no longer do, so its rows can be a paisa or two off
    the tax it was charged. The stored tax is what was charged: the rounding
    difference goes on the largest row."""
    diff = round(fm.money(booking.tax_amount) - gst["tax"], 2)
    if not gst["rows"] or diff == 0 or abs(diff) > 0.05:
        return gst
    row = max(gst["rows"], key=lambda r: r["tax"])
    gross = round(row["taxable"] + row["tax"], 2)
    # CGST = SGST = half, rounded half-up (as fm.gst_breakdown does), and the
    # row still adds up: taxable + CGST + SGST = the amount.
    half = float((Decimal(str(round(row["tax"] + diff, 2))) / 2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    row["cgst"] = row["sgst"] = half
    row["tax"] = round(half * 2, 2)
    row["taxable"] = round(gross - row["tax"], 2)
    gst["tax"] = round(sum(r["tax"] for r in gst["rows"]), 2)
    gst["taxable"] = round(sum(r["taxable"] for r in gst["rows"]), 2)
    return gst
