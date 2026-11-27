"""Birthday party booking — public portal APIs, the bookings desk, and setup.

Public (no login; the branch is fm_common.default_firm()):
    GET  /api/public/party/config
    GET  /api/public/party/calendar?month=YYYY-MM
    GET  /api/public/party/availability?date=YYYY-MM-DD
    POST /api/public/party/quote
    POST /api/public/party/hold                     -> booking + checkout payload
    GET  /api/public/party/bookings/<token>
    POST /api/public/party/bookings/<token>/pay     {option: deposit|full}
    GET  /api/public/party/bookings/<token>/calendar.ics

Staff (/api/party/...): bookings list/detail/board, counter bookings,
payments, reschedule, modify, cancel/refund, complete, resend; and setup
CRUD for packages, add-ons, rooms, slots and blackout dates.
"""
from datetime import datetime, timedelta
from decimal import Decimal

from flask import Blueprint, Response, g, jsonify, render_template, request
from sqlalchemy import and_, or_

from ..extensions import db
from ..fm_models import BlackoutDate, PartyAddon, PartyBooking, PartyPackage, PartyRoom, PartySlot
from ..models import Firm
from ..security import firm_required, role_required
from ..services import fm_common as fm
from ..services import party_booking as pb
from ..services import invitations, pos, ratelimit
from ..services.validation import has_markup_chars

party_bp = Blueprint("party", __name__)

PARTY_DESK = ("super_admin", "manager", "staff", "party_manager")

# Each public hold locks a room/slot until it is paid or lapses, so holds are
# throttled: without this one script could keep the whole calendar unbookable.
HOLDS_PER_IP_PER_HOUR = 10
HOLDS_PER_PHONE_PER_DAY = 5


def _err(exc):
    db.session.rollback()
    return jsonify({"error": exc.message}), exc.status


def _public_firm():
    firm = fm.default_firm()
    if firm is None:
        raise pb.PartyError("Online booking is not available at the moment. Please call us to book.", 503)
    return firm


# ───────────────────────────── admin pages ─────────────────────────────

@party_bp.route("/admin/parties")
def admin_parties_page():
    return render_template("admin/parties.html", active_page="parties")


@party_bp.route("/admin/party-setup")
def admin_party_setup_page():
    return render_template("admin/party-setup.html", active_page="party-setup")


# ───────────────────────────── public API ──────────────────────────────

@party_bp.route("/api/public/party/config", methods=["GET"])
def public_config():
    try:
        firm = _public_firm()
        data = pb.catalog(firm.id)
        db.session.commit()
    except fm.FmError as exc:
        return _err(exc)
    data["branch"] = {"name": firm.name, "address": firm.address, "phone": firm.phone}
    return jsonify(data)


def _month_arg():
    """?month=YYYY-MM, this month when absent. A month that isn't one, or is
    absurdly far off (9999-12 used to crash the calendar), is a 400."""
    raw = (request.args.get("month") or "").strip()
    if not raw:
        when = pb.now_ist()
        return when.year, when.month
    try:
        when = datetime.strptime(raw, "%Y-%m")
    except ValueError:
        raise pb.PartyError("Please choose a valid month, for example 2026-12.")
    if abs(when.year - pb.now_ist().year) > 10:
        raise pb.PartyError("Please choose a month within the next few years.")
    return when.year, when.month


@party_bp.route("/api/public/party/calendar", methods=["GET"])
def public_calendar():
    try:
        firm = _public_firm()
        year, month = _month_arg()
        return jsonify(pb.month_calendar(firm.id, year, month))
    except fm.FmError as exc:
        return _err(exc)


def _public_availability(data):
    for slot in data["slots"]:
        for cell in slot["rooms"]:
            cell.pop("booking", None)
    return data


@party_bp.route("/api/public/party/availability", methods=["GET"])
def public_availability():
    try:
        firm = _public_firm()
        day = pb.parse_day(request.args.get("date"))
        return jsonify(_public_availability(pb.day_availability(firm.id, day)))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/public/party/quote", methods=["POST"])
def public_quote():
    try:
        firm = _public_firm()
        return jsonify(pb.quote(firm.id, request.get_json(silent=True) or {}))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/public/party/hold", methods=["POST"])
def public_hold():
    data = request.get_json(silent=True) or {}
    if not data.get("acceptTerms"):
        return jsonify({"error": "Please accept the booking terms to continue."}), 400
    ip = ratelimit.client_ip()
    phone = str(data.get("phone") or "").strip()[:30]
    if (ratelimit.too_many("party_hold_ip", ip, HOLDS_PER_IP_PER_HOUR, timedelta(hours=1))
            or ratelimit.too_many("party_hold_phone", phone, HOLDS_PER_PHONE_PER_DAY, timedelta(days=1))):
        return jsonify({"error": "There have been too many booking attempts. Please try again later, or call us "
                                 "to book."}), 429
    ratelimit.record("party_hold_ip", ip)
    ratelimit.record("party_hold_phone", phone)
    db.session.commit()
    try:
        firm = _public_firm()
        # remote_addr is the real client: wsgi.py's ProxyFix trusts the one
        # nginx hop, so a client-sent X-Forwarded-For can't dodge the limit.
        booking = pb.create_booking(firm, data, source="online", client_ip=request.remote_addr)
        payload = pb.start_online_payment(booking, data.get("paymentOption") or "deposit")
    except fm.FmError as exc:
        return _err(exc)
    return jsonify({"booking": pb.public_view(booking), "token": booking.public_token, "checkout": payload}), 201


def _by_token(token):
    booking = PartyBooking.query.filter_by(public_token=token).first()
    if booking is None:
        raise pb.PartyError("This booking could not be found. Please check the link, or contact us for help.", 404)
    return booking


@party_bp.route("/api/public/party/bookings/<token>", methods=["GET"])
def public_booking(token):
    try:
        pb.release_lapsed_holds()
        booking = _by_token(token)
        data = pb.public_view(booking)
        db.session.commit()
        return jsonify(data)
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/public/party/bookings/<token>/pay", methods=["POST"])
def public_pay(token):
    data = request.get_json(silent=True) or {}
    try:
        booking = _by_token(token)
        return jsonify({"checkout": pb.start_online_payment(booking, data.get("option") or "deposit")})
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/public/party/bookings/<token>/calendar.ics", methods=["GET"])
def public_ics(token):
    try:
        booking = _by_token(token)
    except fm.FmError as exc:
        return _err(exc)
    body = pb.ics(booking, db.session.get(Firm, booking.firm_id))
    return Response(body, mimetype="text/calendar",
                    headers={"Content-Disposition": f"attachment; filename={booking.booking_number}.ics"})


# ───────────────────────────── staff API ───────────────────────────────

def _booking(booking_id):
    booking = PartyBooking.query.filter_by(id=booking_id, firm_id=g.firm_id).first()
    if booking is None:
        raise pb.PartyError("This booking could not be found. Please refresh the page and try again.", 404)
    return booking


def _detail(booking):
    data = booking.to_dict()
    data["payments"] = [p.to_dict() for p in fm.payments_for(pb.SOURCE, booking.id)]
    data["policy"] = pb.cancel_policy(booking)
    data["netPaid"] = pb.net_paid(booking)
    data["display"] = {"date": pb.fmt_day(booking.party_date),
                       "time": f"{pb.fmt_time(booking.start_time)} – {pb.fmt_time(booking.end_time)}"}
    data["gst"] = pb.booking_gst(booking)
    # Café orders put on the party's bill and not paid yet (collected when
    # the party is marked completed).
    data["cafeTab"] = pos.tab_summary(pos.party_tab(booking))
    data["invitation"] = invitations.summary("party", booking)
    return data


@party_bp.route("/api/party/catalog", methods=["GET"])
@role_required(*pb.fm.PARTY_VIEW)
@firm_required
def staff_catalog():
    include_inactive = request.args.get("all") == "1"
    data = pb.catalog(g.firm_id, include_inactive=include_inactive)
    data["blackouts"] = [b.to_dict() for b in BlackoutDate.query.filter(
        BlackoutDate.firm_id == g.firm_id, BlackoutDate.date >= pb.now_ist().date() - timedelta(days=1)
    ).order_by(BlackoutDate.date).all()]
    db.session.commit()
    return jsonify(data)


@party_bp.route("/api/party/board", methods=["GET"])
@role_required(*fm.PARTY_VIEW)
@firm_required
def staff_board():
    try:
        day = pb.parse_day(request.args.get("date") or pb.now_ist().date().isoformat())
        data = pb.day_availability(g.firm_id, day, override=True, with_bookings=True)
        # The shared play area: its slots with "N of M parties" and the
        # shared parties in each (non-private packages are booked here).
        data["shared"] = pb.shared_availability(g.firm_id, day, override=True, with_bookings=True)
    except fm.FmError as exc:
        return _err(exc)
    rows = PartyBooking.query.filter(PartyBooking.firm_id == g.firm_id, PartyBooking.party_date == day,
                                     PartyBooking.status.in_(pb.BOOKED_STATUSES + ("pending",))).all()
    data["summary"] = {
        "bookings": len([b for b in rows if b.status != "pending"]),
        "pending": len([b for b in rows if b.status == "pending"]),
        "kids": sum(b.kids_count for b in rows if b.status != "pending"),
        "value": fm.money(sum(float(b.total) for b in rows if b.status != "pending")),
        "balanceDue": fm.money(sum(max(b.balance_due, 0) for b in rows if b.status != "pending")),
        "private": len([b for b in rows if b.status != "pending" and not pb.is_shared(b)]),
        "shared": len([b for b in rows if b.status != "pending" and pb.is_shared(b)]),
    }
    return jsonify(data)


@party_bp.route("/api/party/calendar", methods=["GET"])
@role_required(*fm.PARTY_VIEW)
@firm_required
def staff_calendar():
    try:
        year, month = _month_arg()
    except fm.FmError as exc:
        return _err(exc)
    return jsonify(pb.month_calendar(g.firm_id, year, month, override=True))


@party_bp.route("/api/party/bookings", methods=["GET"])
@role_required(*fm.PARTY_VIEW)
@firm_required
def staff_bookings():
    pb.release_lapsed_holds(g.firm_id)
    query = PartyBooking.query.filter(PartyBooking.firm_id == g.firm_id)
    try:
        if request.args.get("from"):
            query = query.filter(PartyBooking.party_date >= pb.parse_day(request.args["from"]))
        if request.args.get("to"):
            query = query.filter(PartyBooking.party_date <= pb.parse_day(request.args["to"]))
    except fm.FmError as exc:
        return _err(exc)
    category = request.args.get("category") or ""
    if category in ("shared", "non_private"):
        query = query.filter(PartyBooking.category == pb.SHARED)
    elif category == "private":
        query = query.filter(PartyBooking.category != pb.SHARED)
    elif category not in ("", "all"):
        return jsonify({"error": "Please choose all, private or shared parties."}), 400
    status = request.args.get("status")
    if status == "upcoming":
        query = query.filter(PartyBooking.status.in_(("pending", "partially_paid", "confirmed")))
    elif status == "attention":
        query = query.filter(PartyBooking.attention.isnot(None))
    elif status:
        query = query.filter(PartyBooking.status == status)
    elif request.args.get("includeExpired") != "1":
        query = query.filter(PartyBooking.status != "expired")
    q = (request.args.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        query = query.filter(or_(PartyBooking.parent_name.ilike(like), PartyBooking.phone.ilike(like),
                                 PartyBooking.booking_number.ilike(like), PartyBooking.birthday_child.ilike(like)))
    rows = query.order_by(PartyBooking.party_date.asc(), PartyBooking.start_time.asc()).limit(500).all()
    return jsonify([b.to_dict() for b in rows])


@party_bp.route("/api/party/bookings/<int:booking_id>", methods=["GET"])
@role_required(*fm.PARTY_VIEW)
@firm_required
def staff_booking(booking_id):
    try:
        return jsonify(_detail(_booking(booking_id)))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/quote", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_quote():
    try:
        return jsonify(pb.quote(g.firm_id, request.get_json(silent=True) or {}))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/bookings", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_create_booking():
    """A booking taken at the desk or over the phone. Optional immediate
    payment; otherwise the slot is held for 24 hours awaiting payment."""
    data = request.get_json(silent=True) or {}
    try:
        firm = fm.current_firm()
        booking = pb.create_booking(firm, data, source="counter", override=True)
        pay = data.get("payment") or {}
        if pay.get("amount"):
            pb.record_counter_payment(booking, pay.get("method"), pay.get("amount"))
        else:
            fm.audit("party.reserved_unpaid", "party_booking", booking.id)
            db.session.commit()
    except fm.FmError as exc:
        return _err(exc)
    return jsonify(_detail(booking)), 201


@party_bp.route("/api/party/bookings/<int:booking_id>/payments", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_payment(booking_id):
    data = request.get_json(silent=True) or {}
    try:
        booking = _booking(booking_id)
        pb.record_counter_payment(booking, (data.get("method") or "").strip().lower(), data.get("amount"),
                                  (data.get("reference") or "")[:120])
        return jsonify(_detail(booking))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/bookings/<int:booking_id>/payment-link", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_payment_link(booking_id):
    """The booking's public page, where the customer can pay online."""
    try:
        booking = _booking(booking_id)
    except fm.FmError as exc:
        return _err(exc)
    return jsonify({"url": f"/party/booking/{booking.public_token}"})


@party_bp.route("/api/party/bookings/<int:booking_id>/send-invitation", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_send_invitation(booking_id):
    """Sends the birthday invitation card to the family's WhatsApp (again)."""
    try:
        booking = _booking(booking_id)
    except fm.FmError as exc:
        return _err(exc)
    if booking.status not in ("pending", "partially_paid", "confirmed"):
        return jsonify({"error": "This booking is no longer upcoming, so there is no invitation to send."}), 409
    if not (booking.birthday_child or "").strip():
        return jsonify({"error": "Please add the birthday child's name to the booking first."}), 400
    if not (booking.phone or "").strip():
        return jsonify({"error": "Please add the family's mobile number to the booking first."}), 400
    try:
        invitations.choose_design(booking, (request.get_json(silent=True) or {}).get("design"))
    except invitations.DesignError as exc:
        return jsonify({"error": str(exc)}), 400
    invitations.queue_for_party(booking, "sent by staff")
    db.session.commit()
    return jsonify(_detail(booking))


@party_bp.route("/api/party/bookings/<int:booking_id>/reschedule", methods=["POST"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def staff_reschedule(booking_id):
    try:
        booking = pb.reschedule(_booking(booking_id), request.get_json(silent=True) or {})
        return jsonify(_detail(booking))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/bookings/<int:booking_id>", methods=["PATCH"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def staff_modify(booking_id):
    try:
        booking = pb.modify(_booking(booking_id), request.get_json(silent=True) or {})
        return jsonify(_detail(booking))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/bookings/<int:booking_id>/cancel", methods=["POST"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def staff_cancel(booking_id):
    data = request.get_json(silent=True) or {}
    method = (data.get("refundMethod") or "").strip().lower() or None
    if method and method not in ("cash", "upi", "card", "online"):
        return jsonify({"error": "Please choose cash, UPI, card or online as the refund method."}), 400
    try:
        # "refunds": [{method, amount}] splits the refund across methods;
        # refundAmount + refundMethod (one method) still works.
        booking = pb.cancel(_booking(booking_id), data.get("reason"), data.get("refundAmount") or 0, method,
                            refunds=data.get("refunds"))
        # Any café orders already on the party's bill stay owed, with a note.
        if pos.note_unpaid_tab(pos.party_tab(booking), "Party cancelled with café orders unpaid"):
            db.session.commit()
        return jsonify(_detail(booking))
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/bookings/<int:booking_id>/complete", methods=["POST"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def staff_complete(booking_id):
    """Marks the party done. Café orders put on the party's bill are settled
    here, like a kid's tab at check-out: ``tab: {orderIds, action: settle |
    leave, paymentMethod, reason}``; without an answer it is refused (409,
    openTab). The tab payment and the completion are one transaction."""
    data = request.get_json(silent=True) or {}
    try:
        booking = _booking(booking_id)
        # Status and date first: don't ask about the café tab for a party
        # that can't be completed yet.
        pb.check_can_complete(booking)
        orders = pos.party_tab(booking, lock=True)
        tab_done = pos.checkout_tab_answer(db.session.get(Firm, g.firm_id), orders, data.get("tab"), required=True)
        if tab_done and tab_done["action"] == "left":
            pos.leave_tab_unpaid(orders, tab_done["reason"], f"{booking.birthday_child}'s party")
        body = _detail(pb.complete(booking))  # commits
        if tab_done:
            body["tabDone"] = tab_done
        return jsonify(body)
    except pos.TabNeedsAnswer as exc:
        db.session.rollback()
        return jsonify({"error": exc.message, "openTab": exc.tab}), 409
    except fm.FmError as exc:
        return _err(exc)


@party_bp.route("/api/party/bookings/<int:booking_id>/resolve", methods=["POST"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def staff_resolve(booking_id):
    """Clears the attention flag once staff have dealt with it."""
    try:
        booking = _booking(booking_id)
    except fm.FmError as exc:
        return _err(exc)
    fm.audit("party.resolve_attention", "party_booking", booking.id, note=booking.attention)
    booking.attention = None
    db.session.commit()
    return jsonify(_detail(booking))


@party_bp.route("/api/party/bookings/<int:booking_id>/resend", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_resend(booking_id):
    try:
        booking = _booking(booking_id)
        pb.resend_confirmation(booking)
        return jsonify({"ok": True})
    except fm.FmError as exc:
        return _err(exc)


# ───────────────────────────── setup CRUD ──────────────────────────────

# How each setup field is named in error messages (a phrase that fits
# "Please enter …" and, capitalised, starts a sentence).
FIELD_LABELS = {
    "name": "the name", "tagline": "the tagline", "price": "the price", "weekendPrice": "the weekend price",
    "includedKids": "the number of children included", "maxKids": "the maximum number of children",
    "extraKidPrice": "the price per extra child", "durationMinutes": "the duration in minutes",
    "inclusions": "the inclusions", "gstRate": "the GST rate", "popular": "the most popular setting",
    "active": "the active setting", "sortOrder": "the display order", "kind": "the type",
    "description": "the description", "unit": "the charging unit", "emoji": "the emoji", "color": "the colour",
    "maxGuests": "the maximum number of guests", "label": "the label", "startTime": "the start time",
    "endTime": "the end time", "weekdays": "the weekdays",
}


def _f_str(limit, required=False):
    def parse(value, label):
        value = str(value or "").strip()
        if required and not value:
            raise pb.PartyError(f"Please enter {label}.")
        if len(value) > limit:
            raise pb.PartyError(f"{pb._cap(label)} must be {limit} characters or fewer. Please shorten it.")
        if has_markup_chars(value):
            raise pb.PartyError(f"{pb._cap(label)} cannot contain < or > characters. Please remove them.")
        return value
    return parse


def _f_money(nullable=False):
    def parse(value, label):
        if value in (None, "") and nullable:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise pb.PartyError(f"Please enter a valid amount for {label}.")
        if number < 0 or number > 10_000_000:
            raise pb.PartyError(f"Please enter an amount between 0 and 1,00,00,000 for {label}.")
        return round(number, 2)
    return parse


def _f_int(lo, hi):
    def parse(value, label):
        return pb._int(value, label, lo, hi)
    return parse


def _f_bool(value, label):
    # A real true/false only: bool("false") is True.
    if not isinstance(value, bool):
        raise pb.PartyError(f"{pb._cap(label)} must be true or false. Please refresh the page and try again.")
    return value


def _f_rate(value, label):
    rate = _f_money()(value, label)
    if rate not in (0, 5, 12, 18, 28):
        raise pb.PartyError("Please choose a GST rate of 0, 5, 12, 18 or 28%.")
    return rate


def _f_time(value, label):
    """Stored as zero-padded HH:MM ("9:00" -> "09:00"), so slots sort and
    compare as times, not as text."""
    value = str(value or "").strip()
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError:
        raise pb.PartyError(f"Please enter {label} as a time, for example 14:00.")
    return parsed.strftime("%H:%M")


def _f_choice(*choices):
    def parse(value, label):
        if value not in choices:
            raise pb.PartyError(f"Please choose a valid option for {label}.")
        return value
    return parse


def _f_lines(value, label):
    if isinstance(value, list):
        value = "\n".join(str(v).strip() for v in value if str(v).strip())
    return _f_str(3000)(value, label)


def _f_weekdays(value, label):
    digits = "".join(sorted(set(ch for ch in str(value or "") if ch in "0123456")))
    if not digits:
        raise pb.PartyError("Please choose at least one weekday.")
    return digits


def _f_color(value, label):
    value = str(value or "").strip()
    if not (len(value) in (4, 7) and value.startswith("#")):
        raise pb.PartyError(f"Please enter {label} as a colour code, for example #0E7C66.")
    return value


SPECS = {
    "packages": (PartyPackage, {
        "name": ("name", _f_str(60, True), True), "tagline": ("tagline", _f_str(160), False),
        "price": ("price", _f_money(), True), "weekendPrice": ("weekend_price", _f_money(True), False),
        "includedKids": ("included_kids", _f_int(1, 300), True), "maxKids": ("max_kids", _f_int(1, 500), True),
        "extraKidPrice": ("extra_kid_price", _f_money(), False),
        "category": ("category", _f_choice("private", "non_private"), False),
        "durationMinutes": ("duration_minutes", _f_int(30, 720), False),
        "inclusions": ("inclusions", _f_lines, False), "gstRate": ("gst_rate", _f_rate, False),
        "popular": ("popular", _f_bool, False), "active": ("active", _f_bool, False),
        "sortOrder": ("sort_order", _f_int(0, 999), False),
    }),
    "addons": (PartyAddon, {
        "kind": ("kind", _f_choice("theme", "service"), True), "name": ("name", _f_str(60, True), True),
        "description": ("description", _f_str(200), False), "price": ("price", _f_money(), True),
        "unit": ("unit", _f_choice("flat", "per_kid"), False), "emoji": ("emoji", _f_str(8), False),
        "gstRate": ("gst_rate", _f_rate, False), "active": ("active", _f_bool, False),
        "sortOrder": ("sort_order", _f_int(0, 999), False),
    }),
    "rooms": (PartyRoom, {
        "name": ("name", _f_str(80, True), True), "description": ("description", _f_str(300), False),
        "maxKids": ("max_kids", _f_int(1, 500), True), "maxGuests": ("max_guests", _f_int(1, 1000), True),
        "color": ("color", _f_color, False), "active": ("active", _f_bool, False),
        "sortOrder": ("sort_order", _f_int(0, 999), False),
    }),
    "slots": (PartySlot, {
        "label": ("label", _f_str(40, True), True), "startTime": ("start_time", _f_time, True),
        "endTime": ("end_time", _f_time, True), "weekdays": ("weekdays", _f_weekdays, False),
        "active": ("active", _f_bool, False),
    }),
}
PRICE_FIELDS = {"price", "weekend_price", "extra_kid_price", "gst_rate"}


def _apply(model, fields, row, data, creating):
    changes = {}
    for key, (attr, parse, required) in fields.items():
        label = FIELD_LABELS.get(key, key)
        if key not in data:
            if creating and required:
                raise pb.PartyError(f"Please enter {label}.")
            continue
        value = parse(data.get(key), label)
        old = getattr(row, attr)
        old = float(old) if isinstance(old, Decimal) else old
        if creating or old != value:
            changes[attr] = {"from": None if creating else old, "to": value}
            setattr(row, attr, value)
    if model is PartyPackage and row.max_kids is not None and row.included_kids is not None \
            and row.max_kids < row.included_kids:
        raise pb.PartyError("The maximum number of children cannot be less than the number of children included. "
                            "Please increase the maximum or reduce the number included.")
    if model is PartyRoom and row.max_guests is not None and row.max_kids is not None and row.max_guests < row.max_kids:
        raise pb.PartyError("The maximum number of guests cannot be less than the maximum number of children. "
                            "Please increase the maximum number of guests.")
    if model is PartySlot and row.start_time and row.end_time:
        if pb._hm(row.end_time) <= pb._hm(row.start_time):
            raise pb.PartyError("The end time must be after the start time. Please check the slot times.")
        if row.active is not False:
            _refuse_overlap(row)
    return changes


def _refuse_overlap(slot):
    """A slot runs in every room, so two active slots overlapping on a shared
    weekday would let one room host two parties at once."""
    days = set(slot.weekdays or "0123456")
    start, end = pb._hm(slot.start_time), pb._hm(slot.end_time)
    query = PartySlot.query.filter(PartySlot.firm_id == slot.firm_id, PartySlot.active.is_(True))
    if slot.id is not None:
        query = query.filter(PartySlot.id != slot.id)
    for other in query.all():
        shared = days & set(other.weekdays or "")
        if shared and start < pb._hm(other.end_time) and pb._hm(other.start_time) < end:
            names = ", ".join(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[int(d)] for d in sorted(shared))
            raise pb.PartyError(f"This slot overlaps “{other.label}” ({other.start_time}–{other.end_time}) on "
                                f"{names}. Please change the times or the days so that a room never has two parties "
                                f"at once.")


@party_bp.route("/api/party/setup/<kind>", methods=["POST"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def setup_create(kind):
    if kind not in SPECS:
        return jsonify({"error": "This item could not be found. Please refresh the page and try again."}), 404
    model, fields = SPECS[kind]
    row = model(firm_id=g.firm_id)
    if model is PartySlot:
        row.weekdays = "0123456"
    try:
        changes = _apply(model, fields, row, request.get_json(silent=True) or {}, True)
    except fm.FmError as exc:
        return _err(exc)
    db.session.add(row)
    db.session.flush()
    fm.audit(f"party_setup.{kind}.create", model.__tablename__, row.id, values=changes)
    db.session.commit()
    return jsonify(row.to_dict()), 201


@party_bp.route("/api/party/setup/<kind>/<int:row_id>", methods=["PATCH"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def setup_update(kind, row_id):
    if kind not in SPECS:
        return jsonify({"error": "This item could not be found. Please refresh the page and try again."}), 404
    model, fields = SPECS[kind]
    row = model.query.filter_by(id=row_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This item could not be found. Please refresh the page and try again."}), 404
    try:
        changes = _apply(model, fields, row, request.get_json(silent=True) or {}, False)
    except fm.FmError as exc:
        return _err(exc)
    if changes:
        action = "price_change" if PRICE_FIELDS & set(changes) else "update"
        fm.audit(f"party_setup.{kind}.{action}", model.__tablename__, row.id, changes=changes)
    db.session.commit()
    return jsonify(row.to_dict())


@party_bp.route("/api/party/setup/blackouts", methods=["POST"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def blackout_create():
    data = request.get_json(silent=True) or {}
    try:
        day = pb.parse_day(data.get("date"))
        if day < pb.now_ist().date():
            raise pb.PartyError("This date has already passed. Please choose a future date.")
        room_id = data.get("roomId") or None
        if room_id is not None:
            room = pb._get(PartyRoom, g.firm_id, room_id, "room", active_only=False)
            room_id = room.id
        reason = _f_str(120)(data.get("reason"), "the reason")
        # Already closed: for every room, or for this room.
        closed = BlackoutDate.query.filter(BlackoutDate.firm_id == g.firm_id, BlackoutDate.date == day)
        closed = closed.filter(BlackoutDate.room_id.is_(None)) if room_id is None else \
            closed.filter(or_(BlackoutDate.room_id.is_(None), BlackoutDate.room_id == room_id))
        if closed.first() is not None:
            raise pb.PartyError("This date is already closed" + ("" if room_id is None else " for this room") + ".", 409)
    except fm.FmError as exc:
        return _err(exc)
    # Live parties that day: private ones hold a slot lock, shared ones none.
    clash = PartyBooking.query.filter(PartyBooking.firm_id == g.firm_id, PartyBooking.party_date == day,
                                      or_(PartyBooking.slot_lock.isnot(None),
                                          and_(PartyBooking.category == pb.SHARED,
                                               PartyBooking.status.in_(pb.LIVE_STATUSES))))
    if room_id:
        clash = clash.filter(PartyBooking.room_id == room_id)
    row = BlackoutDate(firm_id=g.firm_id, date=day, room_id=room_id, reason=reason)
    db.session.add(row)
    db.session.flush()
    fm.audit("party_setup.blackout.create", "blackout_dates", row.id, date=day.isoformat(), room_id=room_id,
             reason=reason)
    db.session.commit()
    result = row.to_dict()
    result["existingBookings"] = clash.count()
    return jsonify(result), 201


@party_bp.route("/api/party/setup/blackouts/<int:row_id>", methods=["DELETE"])
@role_required(*fm.PARTY_ADMIN)
@firm_required
def blackout_delete(row_id):
    row = BlackoutDate.query.filter_by(id=row_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This item could not be found. Please refresh the page and try again."}), 404
    fm.audit("party_setup.blackout.delete", "blackout_dates", row.id, date=row.date.isoformat())
    db.session.delete(row)
    db.session.commit()
    return jsonify({"ok": True})


# ── Party requests (the website asks; the party team confirms) ───────────

@party_bp.route("/api/public/party/requests", methods=["POST"])
def public_request():
    """A customer's party request: {category, packageId, date, slotId? |
    preferredTime?, kids, adults, themeId?, serviceIds[], parentName, phone,
    email?, childName, childAge?, notes?, acceptTerms}. No availability is
    shown or checked here: the party team does that before confirming."""
    from ..services import party_requests

    data = request.get_json(silent=True) or {}
    if not data.get("acceptTerms"):
        return jsonify({"error": "Please accept the booking terms to continue."}), 400
    ip = ratelimit.client_ip()
    phone = str(data.get("phone") or "").strip()[:30]
    if (ratelimit.too_many("party_request_ip", ip, HOLDS_PER_IP_PER_HOUR, timedelta(hours=1))
            or ratelimit.too_many("party_request_phone", phone, HOLDS_PER_PHONE_PER_DAY, timedelta(days=1))):
        return jsonify({"error": "Too many requests have been sent. Please try again later, or call us."}), 429
    ratelimit.record("party_request_ip", ip)
    ratelimit.record("party_request_phone", phone)
    db.session.commit()
    try:
        row = party_requests.create(_public_firm(), data, client_ip=request.remote_addr)
    except fm.FmError as exc:
        return _err(exc)
    return jsonify({**row.to_dict(staff=False), "token": row.token}), 201


@party_bp.route("/api/public/party/requests/<token>", methods=["GET"])
def public_request_status(token):
    from ..fm_models import PartyRequest

    row = PartyRequest.query.filter_by(token=str(token)[:64]).first()
    if row is None:
        return jsonify({"error": "This request could not be found."}), 404
    out = row.to_dict(staff=False)
    if row.status == "confirmed" and row.booking_id:
        booking = db.session.get(PartyBooking, row.booking_id)
        out["bookingUrl"] = f"/party/booking/{booking.public_token}" if booking else None
    return jsonify(out)


@party_bp.route("/api/party/requests", methods=["GET"])
@role_required(*fm.PARTY_VIEW)
@firm_required
def staff_requests():
    from ..fm_models import PartyRequest

    status = request.args.get("status") or "new"
    q = PartyRequest.query.filter_by(firm_id=g.firm_id)
    if status != "all":
        q = q.filter_by(status=status)
    rows = q.order_by(PartyRequest.preferred_date, PartyRequest.id).limit(300).all()
    return jsonify([r.to_dict() for r in rows])


def _request_or_404(request_id):
    from ..fm_models import PartyRequest
    return PartyRequest.query.filter_by(id=request_id, firm_id=g.firm_id).first()


@party_bp.route("/api/party/requests/<int:request_id>/confirm", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_confirm_request(request_id):
    """Books it in the room and slot chosen here (plus any changes to the
    package, guests, theme or extras), and sends the customer the deposit link."""
    from ..services import party_requests

    row = _request_or_404(request_id)
    if row is None:
        return jsonify({"error": "This request could not be found."}), 404
    data = request.get_json(silent=True) or {}
    allowed = {k: data[k] for k in ("date", "roomId", "slotId", "packageId", "kids", "adults", "themeId",
                                    "serviceIds", "notes") if k in data}
    try:
        booking = party_requests.confirm(db.session.get(Firm, g.firm_id), row, allowed, fm.actor_name())
    except fm.FmError as exc:
        return _err(exc)
    return jsonify(_detail(booking))


@party_bp.route("/api/party/requests/<int:request_id>/decline", methods=["POST"])
@role_required(*PARTY_DESK)
@firm_required
def staff_decline_request(request_id):
    from ..services import party_requests

    row = _request_or_404(request_id)
    if row is None:
        return jsonify({"error": "This request could not be found."}), 404
    try:
        party_requests.decline(row, (request.get_json(silent=True) or {}).get("reason"), fm.actor_name())
    except fm.FmError as exc:
        return _err(exc)
    return jsonify(row.to_dict())
