"""Funkey Monkey — Fast Gate Ticketing: passes, counter sales, the gate
(the parent's mobile number or the ticket number is typed in; no wristbands
or ticket QR codes), play sessions and digital waivers.

Pages
    GET  /admin/ticket-counter · /admin/entries · /admin/ticketing-setup
    (/admin/gate is gone: play starts at the sale; it opens the Live Floor)
    GET  /admin/print/tickets?ids=…        printable tickets (A6-ish cards)
Public (no sign-in)
    GET  /api/public/waiver                 active waiver text
    POST /api/public/waivers                sign the waiver
Staff API — see the route docstrings below.
"""
from datetime import timedelta

from flask import Blueprint, Response, g, jsonify, render_template, request

from ..extensions import db
from ..fm_models import GateScan, GateTicket, TicketOrder, TicketType, WaiverSignature
from ..models import CheckinSession, Child, Customer, Firm
from ..security import firm_required, role_required
from ..services import fm_common as fm
from ..services import gate, pos, ratelimit, ticketing, waivers
from ..services.fm_common import FmError
from ..services.notify import notify

gate_bp = Blueprint("gate", __name__)

# Public waiver signing (no sign-in): see public_sign_waiver.
WAIVERS_PER_PHONE_PER_DAY = 5
WAIVERS_PER_IP_PER_HOUR = 60


def _fail(exc):
    db.session.rollback()
    body = {"error": exc.message}
    if getattr(exc, "field", None):
        body["field"] = exc.field  # lets a long form (the waiver) show it beside the field
    return jsonify(body), exc.status


def _ticket_or_404(ticket_id):
    return GateTicket.query.filter_by(id=ticket_id, firm_id=g.firm_id).first()


# ── Pages ────────────────────────────────────────────────────────────────

@gate_bp.route("/admin/ticket-counter")
def page_ticket_counter():
    return render_template("admin/ticket-counter.html", active_page="ticket-counter")


@gate_bp.route("/admin/gate")
def page_gate():
    """No gate any more: play time starts when the ticket is sold, and the
    Live Floor checks children out."""
    from flask import redirect

    return redirect("/admin/playing")


@gate_bp.route("/admin/entries")
def page_entries():
    return render_template("admin/entries.html", active_page="entries")


@gate_bp.route("/admin/ticketing-setup")
def page_setup():
    return render_template("admin/ticketing-setup.html", active_page="ticketing-setup")


@gate_bp.route("/admin/print/tickets")
def page_print_tickets():
    return render_template("admin/print-tickets.html", active_page="ticket-counter")


# ── Public: QR images (waiver links), waiver ──────────────────────────────────

def _svg(body):
    return Response(body, mimetype="image/svg+xml", headers={"Cache-Control": "private, max-age=86400"})


QR_MIN_SIZE, QR_MAX_SIZE = 60, 1000


def _qr_size(default):
    """The ?s= size of a QR image in pixels. A typed "abc" or 0 used to crash
    (500), and any size at all was drawn."""
    raw = request.args.get("s")
    if raw in (None, ""):
        return default
    if not raw.isdigit() or not QR_MIN_SIZE <= int(raw) <= QR_MAX_SIZE:
        raise fm.FmError(f"The QR size (s) must be a whole number from {QR_MIN_SIZE} to {QR_MAX_SIZE}.")
    return int(raw)


@gate_bp.route("/api/payments/upi-qr", methods=["GET"])
@role_required(*fm.GATE, "cafe_staff", "retail_staff")
@firm_required
def upi_qr():
    """A UPI QR for the exact bill amount (the branch's HDFC merchant UPI ID):
    ``?amount=&note=`` -> {configured, svg, payload}. The customer scans it
    with any UPI app; the counter confirms the payment."""
    from urllib.parse import quote as q

    settings = fm.get_settings(g.firm_id)
    if not settings.upi_vpa:
        return jsonify({"configured": False,
                        "message": "No UPI ID is set for this branch. A manager can add it in Waivers & Rules › Counter rules."})
    try:
        amount = round(float(request.args.get("amount")), 2)
    except (TypeError, ValueError):
        return jsonify({"error": "Please give the amount."}), 400
    if not 0 < amount <= 10_000_000:
        return jsonify({"error": "The amount must be more than zero."}), 400
    note = "".join(ch for ch in (request.args.get("note") or "") if ch.isalnum() or ch in " -/")[:40]
    name = settings.upi_payee_name or (db.session.get(Firm, g.firm_id).name if g.firm_id else "")
    payload = (f"upi://pay?pa={q(settings.upi_vpa, safe='@.')}&pn={q(name)}&am={amount:.2f}&cu=INR"
               + (f"&tn={q(note)}" if note else ""))
    return jsonify({"configured": True, "payload": payload, "vpa": settings.upi_vpa, "amount": amount,
                    "svg": ticketing.qr_svg(payload, size=220)})


@gate_bp.route("/qr.svg")
def any_qr():
    """QR for a short public URL on this site (the waiver link shown at the
    counter). Only same-site paths are encoded, so this can't be used to
    mint QR codes pointing anywhere else."""
    path = request.args.get("path") or "/"
    if not path.startswith("/") or path.startswith("//") or len(path) > 200:
        return jsonify({"error": "This QR code link is not valid."}), 400
    try:
        size = _qr_size(200)
    except fm.FmError as exc:
        return _fail(exc)
    return _svg(ticketing.qr_svg(request.host_url.rstrip("/") + path, size=size))


def _public_firm(token):
    """The branch a public waiver page works for, and the request behind its
    link: the request's branch when the link has one (a counter / gate link),
    else the main branch (someone opening /waiver themselves). An expired or
    unknown link is an error, never silently the main branch."""
    if token:
        req = waivers.request_by_token(token)
        if req is None:
            raise fm.FmError("This waiver link has expired. Please ask at reception for a new one.", 410)
        return db.session.get(Firm, req.firm_id), req
    return fm.default_firm(), None


@gate_bp.route("/api/public/waiver", methods=["GET"])
def public_waiver():
    """The active waiver text; with ?r=<token>, that branch's text and the
    family's details to fill in."""
    try:
        firm, req = _public_firm(request.args.get("r"))
    except fm.FmError as exc:
        return _fail(exc)
    version = waivers.active_version(firm.id) if firm else None
    if version is None:
        return jsonify({"error": "No waiver has been published yet. Please ask at reception."}), 404
    settings = fm.get_settings(firm.id)
    body = {**version.to_dict(), "validityDays": settings.waiver_validity_days, "branch": firm.name}
    if req is not None:
        body["prefill"] = waivers.request_prefill(req)
    db.session.commit()
    return jsonify(body)


@gate_bp.route("/api/public/waivers", methods=["POST"])
def public_sign_waiver():
    data = request.get_json(silent=True) or {}
    # Anyone can call this, so it is throttled: a few signings per mobile
    # number a day (each one messages that number), and a cap per device/IP
    # that a busy counter tablet stays well under.
    ip = ratelimit.client_ip()
    phone = str(data.get("phone") or "").strip()[:30]
    if (ratelimit.too_many("waiver_phone", phone, WAIVERS_PER_PHONE_PER_DAY, timedelta(days=1))
            or ratelimit.too_many("waiver_ip", ip, WAIVERS_PER_IP_PER_HOUR, timedelta(hours=1))):
        return jsonify({"error": "Too many waivers have been signed from here. Please ask at the counter."}), 429
    try:
        firm, req = _public_firm(data.get("requestToken"))
        if firm is None:
            return jsonify({"error": "Waiver signing is not available at the moment. Please ask at reception."}), 404
        row = waivers.sign(firm, data, ip_address=ip, user_agent=request.headers.get("User-Agent"), request=req)
        ratelimit.record("waiver_phone", phone)
        ratelimit.record("waiver_ip", ip)
        db.session.commit()
    except waivers.NameCheck as exc:
        db.session.rollback()
        return jsonify({"error": exc.message, "suggestions": exc.suggestions}), 409
    except fm.FmError as exc:
        return _fail(exc)
    notify("waiver_signed", firm_id=firm.id, phone=row.phone, email=row.email or None,
           related_type="waiver", related_id=row.id, commit=True, name=row.parent_name,
           version=row.version_number, children=", ".join(row.children),
           expires=(row.expires_at + fm.IST_OFFSET).strftime("%d %b %Y"))
    return jsonify({"id": row.id, "parentName": row.parent_name, "children": row.children,
                    "versionNumber": row.version_number, "signedAt": row.to_dict()["signedAt"],
                    "expiresAt": row.to_dict()["expiresAt"]}), 201


# ── Ticket types ─────────────────────────────────────────────────────────

@gate_bp.route("/api/ticket-types", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def list_ticket_types():
    """The passes. On the counter (no ``?all=1``) each carries ``today``: whether
    it is on sale today and the price the system will charge right now."""
    include_all = request.args.get("all") == "1"
    from ..services import pricing

    now = pricing.now_ist()
    rows = []
    for t in ticketing.ticket_types(g.firm_id, include_inactive=include_all):
        row = t.to_dict()
        row["saleDaysText"] = pricing.sale_days_text(t)
        row["today"] = {"onSale": pricing.on_sale(t, now.date()), **pricing.price_for(t, g.firm_id, now)}
        rows.append(row)
    return jsonify(rows)


# ── Holiday calendar (every centre) and happy hours (per centre) ─────────

@gate_bp.route("/api/holidays", methods=["GET"])
@role_required(*fm.GATE, firm_optional=True)
def list_holidays():
    from ..fm_models import Holiday
    return jsonify([h.to_dict() for h in Holiday.query.order_by(Holiday.day).all()])


@gate_bp.route("/api/holidays", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def add_holiday():
    from ..services import pricing

    data = request.get_json(silent=True) or {}
    try:
        row = pricing.add_holiday(data.get("date"), data.get("name"), fm.actor_name())
        db.session.flush()
        fm.audit("holiday.add", "holiday", row.id, date=row.day.isoformat(), name=row.name)
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict()), 201


@gate_bp.route("/api/holidays/<int:holiday_id>", methods=["DELETE"])
@role_required("super_admin", firm_optional=True)
def delete_holiday(holiday_id):
    from ..fm_models import Holiday

    row = db.session.get(Holiday, holiday_id)
    if row is None:
        return jsonify({"error": "This holiday could not be found. Please refresh the page."}), 404
    fm.audit("holiday.delete", "holiday", row.id, date=row.day.isoformat(), name=row.name)
    db.session.delete(row)
    db.session.commit()
    return jsonify({"ok": True})


@gate_bp.route("/api/happy-hours", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def list_happy_hours():
    from ..fm_models import HappyHour
    rows = HappyHour.query.filter_by(firm_id=g.firm_id).order_by(HappyHour.start_time, HappyHour.id).all()
    return jsonify([r.to_dict() for r in rows])


@gate_bp.route("/api/happy-hours", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def create_happy_hour():
    from ..fm_models import HappyHour
    from ..services import pricing

    try:
        row = pricing.apply_happy_hour(HappyHour(firm_id=g.firm_id), request.get_json(silent=True) or {}, g.firm_id)
        db.session.add(row)
        db.session.flush()
        fm.audit("happy_hour.create", "happy_hour", row.id, **row.to_dict())
        db.session.commit()
    except fm.FmError as exc:
        db.session.rollback()
        return _fail(exc)
    return jsonify(row.to_dict()), 201


@gate_bp.route("/api/happy-hours/<int:row_id>", methods=["PATCH", "DELETE"])
@role_required(*fm.MANAGERS)
@firm_required
def change_happy_hour(row_id):
    from ..fm_models import HappyHour
    from ..services import pricing

    row = HappyHour.query.filter_by(id=row_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This happy hour could not be found. Please refresh the page."}), 404
    if request.method == "DELETE":
        fm.audit("happy_hour.delete", "happy_hour", row.id, name=row.name)
        db.session.delete(row)
        db.session.commit()
        return jsonify({"ok": True})
    try:
        pricing.apply_happy_hour(row, {**row.to_dict(), **(request.get_json(silent=True) or {})}, g.firm_id)
        fm.audit("happy_hour.update", "happy_hour", row.id, **row.to_dict())
        db.session.commit()
    except fm.FmError as exc:
        db.session.rollback()
        return _fail(exc)
    return jsonify(row.to_dict())


@gate_bp.route("/api/ticket-types", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def create_ticket_type():
    data = request.get_json(silent=True) or {}
    try:
        row = ticketing.apply_ticket_type(TicketType(firm_id=g.firm_id), data, creating=True)
        db.session.add(row)
        db.session.flush()
        fm.audit("ticket_type.create", "ticket_type", row.id, name=row.name, price=float(row.price))
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict()), 201


@gate_bp.route("/api/ticket-types/custom", methods=["POST"])
@role_required(*fm.RECEPTION)
@firm_required
def create_custom_pass():
    """Anyone at the Ticket Counter can make a custom pass (play time and
    price, with a reason); it is saved to the pass list and audited."""
    try:
        row, created = ticketing.custom_pass(g.firm_id, request.get_json(silent=True) or {},
                                             g.current_admin.name or g.current_admin.email)
    except fm.FmError as exc:
        db.session.rollback()
        return _fail(exc)
    return jsonify(row.to_dict()), 201 if created else 200


@gate_bp.route("/api/ticket-types/<int:type_id>", methods=["PATCH"])
@role_required(*fm.RECEPTION)
@firm_required
def update_ticket_type(type_id):
    """Edit a pass (name, play time, weekday/weekend/bank-holiday prices...).
    Anyone at the Ticket Counter may; every change is audited."""
    row = TicketType.query.filter_by(id=type_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This pass could not be found. Please refresh the page and try again."}), 404
    data = request.get_json(silent=True) or {}
    before = row.to_dict()
    try:
        ticketing.apply_ticket_type(row, data, creating=False)
        after = row.to_dict()
        changes = {k: {"from": before[k], "to": after[k]} for k in after if before.get(k) != after[k]}
        if changes:
            fm.audit("ticket_type.update", "ticket_type", row.id, changes=changes)
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict())


@gate_bp.route("/api/ticket-types/<int:type_id>", methods=["DELETE"])
@role_required(*fm.RECEPTION)
@firm_required
def remove_ticket_type(type_id):
    """The cross on a pass at the counter: takes it off sale. It is hidden,
    not erased, so past sales and reports keep its name (a manager can switch
    it back by making a custom pass with the same name, time and price)."""
    row = TicketType.query.filter_by(id=type_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This pass could not be found. Please refresh the page and try again."}), 404
    row.active = False
    fm.audit("ticket_type.remove", "ticket_type", row.id, name=row.name)
    db.session.commit()
    return jsonify({"ok": True, "id": row.id})


# ── Counter: family lookup, quote, sale ──────────────────────────────────

@gate_bp.route("/api/tickets/family", methods=["GET"])
@role_required(*fm.RECEPTION)
@firm_required
def family_lookup():
    """The family for a mobile number: kids, waiver status, and today's tickets."""
    phone = (request.args.get("phone") or "").strip()
    if len(phone) != 10 or not phone.isdigit():
        return jsonify({"error": "Please enter a 10-digit mobile number."}), 400
    customer = Customer.query.filter_by(phone=phone).first()
    status = waivers.status(g.firm_id, phone=phone, customer_id=customer.id if customer else None)
    db.session.commit()
    # Signed links for this family's waiver: the QR for the parent's phone,
    # and signing on this screen. Only reception can make them (see
    # services.waivers.signing_link), and a family already on file can only
    # be signed for through one.
    links = {"qr": waivers.signing_link(phone), "counter": waivers.signing_link(phone, "counter")}
    if customer is None:
        return jsonify({"found": False, "phone": phone, "waiver": status, "waiverLinks": links,
                        "kids": [], "activeTickets": []})
    kids = Child.query.filter_by(parent_id=customer.id).order_by(Child.id).all()
    active = GateTicket.query.filter(GateTicket.firm_id == g.firm_id, GateTicket.customer_id == customer.id,
                                     GateTicket.status.in_(("not_entered", "active"))).all()
    return jsonify({
        "found": True, "phone": phone, "customer": customer.to_dict(), "waiver": status, "waiverLinks": links,
        "kids": [k.to_dict() for k in kids],
        "activeTickets": [{"childId": t.child_id, "childName": t.child_name, "status": t.status,
                           "ticketNumber": t.ticket_number} for t in active],
        # Memberships running for this family's kids (free entry at the counter).
        "memberships": _family_memberships(customer.id),
    })


def _family_memberships(customer_id):
    from ..fm_models import MembershipPlan
    from ..services import memberships

    rows = memberships.family(customer_id)
    plans = {p.id: p for p in MembershipPlan.query.filter(MembershipPlan.id.in_({r["planId"] for r in rows} or {0}))}
    for r in rows:
        plan = plans.get(r["planId"])
        r["coversPasses"] = plan.ticket_type_names if plan else []
    return rows


@gate_bp.route("/api/tickets/quote", methods=["POST"])
@role_required(*fm.RECEPTION)
@firm_required
def quote():
    data = request.get_json(silent=True) or {}
    ticket_type = TicketType.query.filter_by(firm_id=g.firm_id, id=data.get("ticketTypeId"), active=True).first()
    if ticket_type is None:
        return jsonify({"error": "Please choose a pass."}), 400
    kids = data.get("kidsCount") or 1
    if isinstance(kids, str) and kids.strip().isdigit():
        kids = int(kids)
    if isinstance(kids, bool) or not isinstance(kids, int) or not 1 <= kids <= ticketing.MAX_KIDS_PER_ORDER:
        return jsonify({"error": "The number of children must be a whole number from 1 to "
                                 f"{ticketing.MAX_KIDS_PER_ORDER}."}), 400
    try:
        return jsonify(ticketing.quote(g.firm_id, ticket_type, kids, data, g.current_admin))
    except fm.FmError as exc:
        return _fail(exc)


@gate_bp.route("/api/tickets/orders", methods=["POST"])
@role_required(*fm.RECEPTION)
@firm_required
def create_order():
    """Sells passes. Body: phone, parentName, email?, ticketTypeId,
    kids: [{childId} | {name, age?}], discount?: {type, value, reason},
    paymentMethod: cash|upi|card."""
    try:
        order, _tickets = ticketing.sell(fm.current_firm(), g.current_admin, request.get_json(silent=True) or {})
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(ticketing.order_payload(order)), 201


@gate_bp.route("/api/tickets/orders/<int:order_id>", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def get_order(order_id):
    order = TicketOrder.query.filter_by(id=order_id, firm_id=g.firm_id).first()
    if order is None:
        return jsonify({"error": "This order could not be found. Please refresh the page and try again."}), 404
    return jsonify(ticketing.order_payload(order))


@gate_bp.route("/api/tickets/orders", methods=["GET"])
@role_required(*fm.RECEPTION)
@firm_required
def recent_orders():
    start, end = fm.ist_day_bounds()
    rows = (TicketOrder.query.filter(TicketOrder.firm_id == g.firm_id, TicketOrder.created_at >= start,
                                     TicketOrder.created_at < end)
            .order_by(TicketOrder.created_at.desc()).limit(50).all())
    names = {c.id: c for c in Customer.query.filter(Customer.id.in_([r.customer_id for r in rows] or [0]))}
    out = []
    for r in rows:
        d = r.to_dict()
        cust = names.get(r.customer_id)
        d["customerName"] = (cust.name if cust else "") or ""
        d["phone"] = cust.phone if cust else ""
        out.append(d)
    return jsonify(out)


@gate_bp.route("/api/tickets/print-data", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def print_data():
    ids = [int(x) for x in (request.args.get("ids") or "").split(",") if x.strip().isdigit()][:60]
    if request.args.get("order"):
        order = request.args["order"].strip()
        if not order.isdigit():
            return jsonify({"error": "The order reference is not valid. Please reopen this page from the "
                                     "Ticket Counter."}), 400
        ids = [t.id for t in GateTicket.query.filter_by(firm_id=g.firm_id, order_id=int(order))]
    rows = GateTicket.query.filter(GateTicket.firm_id == g.firm_id, GateTicket.id.in_(ids or [0])) \
        .order_by(GateTicket.id).all()
    firm = fm.current_firm()
    out = []
    for t in rows:
        p = ticketing.ticket_payload(t)
        p["maskedPhone"] = ticketing.masked_phone(t.phone)
        out.append(p)
    return jsonify({"branch": firm.name, "branchPhone": firm.phone, "tickets": out})


@gate_bp.route("/api/tickets/<int:ticket_id>", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def get_ticket(ticket_id):
    ticket = _ticket_or_404(ticket_id)
    if ticket is None:
        return jsonify({"error": "This ticket could not be found. Please refresh the page and try again."}), 404
    if gate.refresh(ticket):
        db.session.commit()
    data = ticketing.ticket_payload(ticket)
    data["secondsLeft"] = gate.seconds_left(ticket) if ticket.entered_at else None
    data["scans"] = [s.to_dict() for s in GateScan.query.filter_by(ticket_id=ticket.id)
                     .order_by(GateScan.scanned_at.desc()).limit(30)]
    return jsonify(data)


# ── Gate ─────────────────────────────────────────────────────────────────

@gate_bp.route("/api/network-passes", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def network_passes():
    """A family's network passes not used yet, bought at any centre, by the
    parent's mobile or a ticket number (``?q=``): what the counter's Network
    Pass Check-in shows, each with "Check in here" (POST /api/gate/scan)."""
    from datetime import datetime

    q = (request.args.get("q") or "").strip()
    if len(q) < 4 or len(q) > 40:
        return jsonify({"error": "Please enter the parent's mobile number or the ticket number."}), 400
    digits = "".join(ch for ch in q if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    query = GateTicket.query.filter(GateTicket.network.is_(True))
    if q.upper().startswith("TKT"):
        query = query.filter(GateTicket.ticket_number == q.upper())
    elif len(digits) == 10:
        query = query.filter(GateTicket.phone == digits)
    else:
        return jsonify({"error": "Please enter a 10-digit mobile number or a ticket number such as TKT-…"}), 400
    now = datetime.utcnow()
    rows = query.order_by(GateTicket.valid_until.desc()).limit(30).all()
    firms = {f.id: f.name for f in Firm.query.all()}
    out = []
    for t in rows:
        gate.refresh(t, now)
        if t.redeemed_at is not None:
            where, usable = firms.get(t.firm_id, ""), False
            state = "used_here" if t.firm_id == g.firm_id else "used_elsewhere"
        elif t.status == "not_entered":
            where, usable, state = None, True, "unused"
        else:
            where, usable, state = None, False, t.status
        out.append({"ticketNumber": t.ticket_number, "childName": t.child_name, "parentName": t.parent_name,
                    "phone": t.phone, "passName": t.ticket_type_name, "minutes": t.minutes,
                    "soldAt": firms.get(t.sold_firm_id or t.firm_id, ""), "validUntil": t.valid_until.isoformat() + "Z",
                    "state": state, "usedAt": where, "usable": usable, "inside": bool(t.inside)})
    db.session.commit()
    out.sort(key=lambda r: (not r["usable"], r["childName"]))
    return jsonify({"passes": out, "message": _no_network_message(q, digits, firms) if not out else None})


def _no_network_message(q, digits, firms):
    """Why nothing was found: an ordinary ticket, a family with no network
    pass, or nothing at all -- so the counter can say which."""
    if q.upper().startswith("TKT"):
        ticket = GateTicket.query.filter_by(ticket_number=q.upper()).first()
        if ticket is None:
            return "No ticket was found with this number. Please check the ticket number."
        where = firms.get(ticket.firm_id, "the centre that sold it")
        return (f"{ticket.ticket_number} is a normal {ticket.ticket_type_name} ticket for {ticket.child_name}, "
                f"bought at {where}. This customer did not buy a network pass, so it can only be used at {where}.")
    customer = Customer.query.filter_by(phone=digits).first()
    if customer is None and not GateTicket.query.filter_by(phone=digits).first():
        return "No customer was found with this mobile number. Please check the number."
    name = (customer.name if customer and customer.name else "This customer")
    return (f"{name} ({digits}) did not buy a network pass. A network pass can be sold at the counter: choose a "
            "pass and tick \"Sell as a network pass\".")


@gate_bp.route("/api/gate/scan", methods=["POST"])
@role_required(*fm.GATE)
@firm_required
def scan():
    data = request.get_json(silent=True) or {}
    return jsonify(gate.scan(g.firm_id, data.get("code"), data.get("direction") or "auto"))


@gate_bp.route("/api/gate/visits/<int:checkin_id>/return-gift", methods=["POST"])
@role_required(*fm.GATE)
@firm_required
def gate_return_gift(checkin_id):
    """The gate's "Give a return gift?" answer after a ticket kid's exit:
    {"returnGift": true, "returnGiftName": "Ball"} or {"returnGift": false}."""
    from ..services import visits
    from ..services.validation import has_markup_chars

    data = request.get_json(silent=True) or {}
    given = data.get("returnGift")
    if not isinstance(given, bool):
        return jsonify({"error": "returnGift must be true or false"}), 400
    raw = data.get("returnGiftName")
    name = raw.strip() if isinstance(raw, str) else ""
    if given and not name:
        return jsonify({"error": "Choose which gift was given"}), 400
    if len(name) > 120 or has_markup_chars(name):
        return jsonify({"error": "That gift name isn't allowed"}), 400
    try:
        checkin = gate.answer_gift(g.firm_id, checkin_id, given, name or None)
    except visits.VisitError as exc:
        return jsonify(exc.body()), exc.status
    return jsonify({"returnGift": checkin.return_gift, "returnGiftName": checkin.return_gift_name})


@gate_bp.route("/api/gate/stats", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def gate_stats():
    start, end = fm.ist_day_bounds()
    settings = fm.get_settings(g.firm_id)
    scans = (GateScan.query.filter(GateScan.firm_id == g.firm_id, GateScan.scanned_at >= start)
             .order_by(GateScan.scanned_at.desc()).limit(15).all())
    names = {t.id: t for t in GateTicket.query.filter(GateTicket.id.in_([s.ticket_id for s in scans if s.ticket_id] or [0]))}
    recent = []
    for s in scans:
        d = s.to_dict()
        t = names.get(s.ticket_id)
        d["childName"] = t.child_name if t else ""
        d["ticketNumber"] = t.ticket_number if t else ""
        recent.append(d)
    entries_today = GateScan.query.filter(GateScan.firm_id == g.firm_id, GateScan.scanned_at >= start,
                                          GateScan.scanned_at < end, GateScan.result.in_(("valid", "reentry"))).count()
    refused = GateScan.query.filter(GateScan.firm_id == g.firm_id, GateScan.scanned_at >= start,
                                    GateScan.scanned_at < end,
                                    GateScan.result.notin_(gate.NOT_REFUSALS)).count()
    db.session.commit()
    return jsonify({"insideNow": gate.inside_count(g.firm_id), "capacity": settings.play_capacity,
                    "entriesToday": entries_today, "refusedToday": refused, "recent": recent})


@gate_bp.route("/api/gate/entries", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def list_entries():
    try:
        day = fm.parse_ist_day(request.args.get("date"))
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(gate.entries(g.firm_id, day=day, status=request.args.get("status"), q=request.args.get("q")))


@gate_bp.route("/api/tickets/<int:ticket_id>/override", methods=["POST"])
@role_required(*fm.GATE)
@firm_required
def override(ticket_id):
    """Manual entry or exit, with a reason (audited, marked "manual"): the
    Gate's "Manual entry" button and Play Sessions. A manager does it alone;
    anyone else at the gate needs a manager's email and password
    (``approval``), as for a price change at the counter."""
    ticket = _ticket_or_404(ticket_id)
    if ticket is None:
        return jsonify({"error": "This ticket could not be found. Please refresh the page and try again."}), 404
    data = request.get_json(silent=True) or {}
    action = data.get("action")
    reason = (data.get("reason") or "").strip()[:200]
    if action not in ("in", "out"):
        return jsonify({"error": "Please choose a manual check-in or a manual check-out."}), 400
    if not reason:
        return jsonify({"error": "Please enter a reason for the manual override."}), 400
    approved_by = None
    if g.current_admin.role not in fm.MANAGERS:
        try:
            approver = ticketing.manager_approval(data, g.firm_id, g.current_admin)
        except FmError as exc:
            return _fail(exc)
        if approver is None:
            return jsonify({"error": "A manual entry needs a manager's approval. Please ask a manager to enter "
                                     "their email and password.", "needsApproval": True}), 403
        approved_by = approver.name or approver.email
        reason = f"{reason} (approved by {approved_by})"[:200]
    # A manual check-out closes the play session like any other, so it has to
    # say what happens to the café tab: paid now, or left unpaid with a reason
    # (pos.checkout_tab_answer). Without an answer it is refused with the tab.
    tab_orders, tab_done = [], None
    if action == "out" and ticket.inside:
        tab_orders = gate.exit_tab_orders(ticket)
        try:
            tab_done = pos.checkout_tab_answer(db.session.get(Firm, g.firm_id), tab_orders, data.get("tab"),
                                               required=True)
            db.session.commit()
        except pos.TabNeedsAnswer as exc:
            db.session.rollback()
            return jsonify({"error": exc.message, "openTab": exc.tab}), 409
        except FmError as exc:
            db.session.rollback()
            return jsonify({"error": exc.message}), exc.status
    fm.audit("gate.override", "gate_ticket", ticket.id, direction=action, reason=reason,
             approvedBy=approved_by)
    result = gate.scan(g.firm_id, ticket.token, action, manual=True, reason=reason)
    if tab_done and tab_done["action"] == "left":
        pos.leave_tab_unpaid(tab_orders, tab_done["reason"], ticket.child_name)
        db.session.commit()
    if tab_done:
        result["tabDone"] = tab_done
        if tab_done["action"] == "settled" and result.get("result") != "exit":
            # Paid first, then the exit was refused: say the money was taken.
            result["message"] = (f"The café tab ({fm.rupees(tab_done['total'])}) was paid, but the check-out "
                                 f"did not go through: {result.get('message', '')}")
    return jsonify(result)


@gate_bp.route("/api/tickets/<int:ticket_id>/void", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def void(ticket_id):
    ticket = _ticket_or_404(ticket_id)
    if ticket is None:
        return jsonify({"error": "This ticket could not be found. Please refresh the page and try again."}), 404
    data = request.get_json(silent=True) or {}
    method = data.get("refundMethod") or "cash"
    if method not in ("cash", "upi", "card"):
        return jsonify({"error": "Please choose a refund method: cash, UPI or card."}), 400
    # Voiding closes the ticket's play session, so the café tab on it is asked
    # about like at a check-out: paid now or left unpaid with a reason. The
    # void, the tab payment and the note are one transaction.
    checkin = db.session.get(CheckinSession, ticket.checkin_id) if ticket.checkin_id else None
    tab_orders = pos.checkout_tab(checkin) if checkin is not None and checkin.status == "checked_in" else []
    try:
        refund = data.get("refundAmount") or 0
        if isinstance(refund, bool) or not isinstance(refund, (int, float)):
            raise fm.FmError("Please enter the refund amount as a number.")
        gate.void_ticket(ticket, data.get("reason"), refund, method)
        tab_done = pos.checkout_tab_answer(db.session.get(Firm, g.firm_id), tab_orders, data.get("tab"),
                                           required=True)
        if tab_done and tab_done["action"] == "left":
            pos.leave_tab_unpaid(tab_orders, tab_done["reason"], ticket.child_name)
        db.session.commit()
    except pos.TabNeedsAnswer as exc:
        db.session.rollback()
        return jsonify({"error": exc.message, "openTab": exc.tab}), 409
    except fm.FmError as exc:
        return _fail(exc)
    body = ticket.to_dict()
    if tab_done:
        body["tabDone"] = tab_done
    return jsonify(body)


# ── Waivers (staff) ──────────────────────────────────────────────────────

@gate_bp.route("/api/waivers/status", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def waiver_status():
    phone = (request.args.get("phone") or "").strip()
    customer = Customer.query.filter_by(phone=phone).first() if phone else None
    result = waivers.status(g.firm_id, phone=phone, customer_id=customer.id if customer else None)
    db.session.commit()
    return jsonify(result)


@gate_bp.route("/api/waivers/requests", methods=["POST"])
@role_required(*fm.GATE)
@firm_required
def create_waiver_request():
    """A waiver link for the parent (QR / Sign at counter): ``{phone,
    parentName?, email?, kids: [{childId?, name}]}`` → ``{token, url}``."""
    try:
        row = waivers.create_request(db.session.get(Firm, g.firm_id), request.get_json(silent=True) or {},
                                     by_name=fm.actor_name())
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify({"token": row.token, "url": f"/waiver?r={row.token}",
                    "expiresAt": row.expires_at.isoformat() + "Z", "kids": row.kids}), 201


@gate_bp.route("/api/waivers/versions", methods=["GET"])
@role_required(*fm.MANAGERS)
@firm_required
def waiver_versions():
    rows = waivers.versions(g.firm_id)
    counts = dict(db.session.query(WaiverSignature.version_id, db.func.count(WaiverSignature.id))
                  .filter(WaiverSignature.firm_id == g.firm_id).group_by(WaiverSignature.version_id).all())
    return jsonify([{**r.to_dict(), "signatures": counts.get(r.id, 0)} for r in rows])


@gate_bp.route("/api/waivers/versions", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def create_waiver_version():
    data = request.get_json(silent=True) or {}
    try:
        row = waivers.create_version(g.firm_id, data.get("title"), data.get("body"), fm.actor_name())
        fm.audit("waiver.publish", "waiver_version", row.id, version=row.version)
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict()), 201


@gate_bp.route("/api/waivers/versions/<int:version_id>/activate", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def activate_waiver_version(version_id):
    try:
        row = waivers.activate_version(g.firm_id, version_id)
        fm.audit("waiver.activate", "waiver_version", row.id, version=row.version)
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict())


@gate_bp.route("/api/waivers/signatures", methods=["GET"])
@role_required(*fm.GATE)
@firm_required
def waiver_signatures():
    """Signed waivers without the sensitive fields."""
    rows = waivers.search(g.firm_id, request.args.get("q"))
    return jsonify([r.to_dict() for r in rows])


@gate_bp.route("/api/waivers/signatures/<int:sig_id>", methods=["GET"])
@role_required(*fm.MANAGERS)
@firm_required
def waiver_signature(sig_id):
    """Full record incl. signature, emergency and medical notes — managers
    only, and every view is audited."""
    row = WaiverSignature.query.filter_by(id=sig_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This waiver record could not be found. Please refresh the page and try again."}), 404
    fm.audit("waiver.view", "waiver_signature", row.id, phone=row.phone)
    db.session.commit()
    return jsonify(row.to_dict(include_sensitive=True))
