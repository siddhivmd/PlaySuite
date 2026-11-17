"""Walk-in ticket sales, QR/barcode images and wristbands.

A sale at the counter writes, in one transaction:

* a ``TicketOrder`` (the family, the pass, discount, GST, total, method);
* one ``GateTicket`` per kid, carrying an unguessable ``token`` — the QR
  code's payload is ``FMK1:<token>`` and only this server can resolve it;
* one ``CheckinSession`` per kid, so the ticket shows on the existing Live
  Floor / Currently Playing screens and in the original play reports. Its
  ``paid_amount`` is the kid's share of the order total;
* one ``Wristband`` per ticket (assigned at sale, printed on demand);
* one ``Payment`` row (``source_type="ticket_order"``) for the order total.

Revenue note for reports: the same money therefore appears on the
CheckinSessions (``paid_amount``) *and* as the ticket_order Payment. A
consolidated ledger must count ticket revenue once — from ``payments`` —
and skip CheckinSessions that have a GateTicket (``gate_tickets.checkin_id``).

Wristband hardware
------------------
Bands are laid out for direct-thermal wristband printers such as the Zebra
ZD510-HC (also Zebra HC100, TSC/Honeywell PC42 with wristband cartridges):
25 mm wide, 254 mm long media, 203/300 dpi. The print page is an HTML page
sized with ``@page { size: 25mm 254mm }`` and printed through the browser's
print dialog with the wristband printer as the target (driver installed,
"actual size"). Silent one-click printing needs Zebra Browser Print or a ZPL
print service on the counter PC — a post-demo integration; the console's
"Send to wristband printer" button records the print and is labelled as a
simulation until that service exists.
"""
import re
from datetime import datetime, timedelta

from flask import g

from ..extensions import db
from ..fm_models import GateTicket, TicketOrder, TicketType, Wristband
from ..models import CheckinSession, Child
from . import fm_common as fm
from .notify import notify
from .visits import commit_with_number_retry, next_bill_number

QR_PREFIX = "FMK1:"
SELL_METHODS = ("cash", "upi", "card")
MAX_KIDS_PER_ORDER = 40
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


# ── Ticket types ─────────────────────────────────────────────────────────

def ticket_types(firm_id, include_inactive=False):
    query = TicketType.query.filter_by(firm_id=firm_id)
    if not include_inactive:
        query = query.filter_by(active=True)
    return query.order_by(TicketType.sort_order, TicketType.price).all()


def apply_ticket_type(row, data, creating):
    def need(key):
        return creating or key in data

    if need("name"):
        name = (data.get("name") or "").strip()
        if not name or len(name) > 60:
            raise fm.FmError("Please enter a pass name of up to 60 characters.")
        clash = TicketType.query.filter(TicketType.firm_id == row.firm_id,
                                        db.func.lower(TicketType.name) == name.lower(),
                                        TicketType.id != (row.id or 0)).first()
        if clash:
            raise fm.FmError("A pass with this name already exists. Please choose a different name.", 409)
        row.name = name
    if "description" in data:
        row.description = (data.get("description") or "").strip()[:200]
    for key, attr, lo, hi, label in (("minutes", "minutes", 15, 1440, "the play time in minutes"),
                                     ("minKids", "min_kids", 1, 100, "the minimum number of children"),
                                     ("sortOrder", "sort_order", 0, 999, "the order on the counter")):
        if need(key) and (key in data or attr != "sort_order"):
            value = data.get(key, 1 if key == "minKids" else None)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value \
                    or not lo <= int(value) <= hi:
                raise fm.FmError(f"Please enter a whole number from {lo} to {hi} for {label}.")
            setattr(row, attr, int(value))
    if need("price"):
        price = data.get("price")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not 0 <= price <= 100000:
            raise fm.FmError("Please enter a price from 0 to 1,00,000.")
        row.price = round(float(price), 2)
    if need("gstRate"):
        rate = data.get("gstRate", 18)
        if isinstance(rate, bool) or rate not in (0, 5, 12, 18, 28):
            raise fm.FmError("Please choose a GST rate of 0, 5, 12, 18 or 28%.")
        row.gst_rate = rate
    if "color" in data:
        color = (data.get("color") or "").strip()
        if not HEX_COLOR.match(color):
            raise fm.FmError("Please enter the colour in the format #0E7C66.")
        row.color = color
    if "active" in data:
        row.active = bool(data["active"])
    return row


# ── Sale ─────────────────────────────────────────────────────────────────

def _discount(subtotal, data, admin):
    """Discount in rupees from {"type": "percent"|"amount", "value", "reason"}.
    Staff are capped at the branch's limit; managers and admins are not."""
    raw = data.get("discount") or {}
    value = raw.get("value") or 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise fm.FmError("Please enter the discount as a positive number.")
    if not value:
        return 0.0, None
    kind = raw.get("type") or "percent"
    if kind == "percent":
        if value > 100:
            raise fm.FmError("A percentage discount cannot be more than 100%. Please enter a lower percentage.")
        amount = round(subtotal * float(value) / 100, 2)
    elif kind == "amount":
        amount = round(float(value), 2)
    else:
        raise fm.FmError("Please choose whether the discount is a percentage or an amount.")
    if amount > subtotal:
        raise fm.FmError("The discount cannot be more than the bill. Please enter a smaller discount.")
    reason = (raw.get("reason") or "").strip()[:120]
    if not reason:
        raise fm.FmError("Please enter a reason for the discount.")
    if admin.role not in fm.MANAGERS:
        limit = fm.get_settings(admin.firm_id or g.firm_id).staff_discount_limit_percent
        if subtotal and amount / subtotal * 100 > limit + 1e-9:
            raise fm.FmError(f"Reception can give a discount of up to {limit}%. "
                             "Please ask a manager for a larger discount.", 403)
    return amount, reason


def quote(firm_id, ticket_type, kids_count, data, admin):
    subtotal = round(fm.money(ticket_type.price) * kids_count, 2)
    discount, reason = _discount(subtotal, data, admin)
    total = round(subtotal - discount, 2)
    gst = fm.gst_breakdown([(total, ticket_type.gst_rate)])
    return {"subtotal": subtotal, "discount": discount, "discountReason": reason, "total": total,
            "tax": gst["tax"], "gst": gst}


def _shares(total, n):
    each = round(total / n, 2)
    shares = [each] * n
    shares[-1] = round(total - each * (n - 1), 2)
    return shares


def sell(firm, admin, data):
    """Sells passes to a family. Returns (order, tickets). Commits."""
    try:
        type_id = int(data.get("ticketTypeId"))
    except (TypeError, ValueError):
        raise fm.FmError("Please choose a pass.")
    ticket_type = TicketType.query.filter_by(firm_id=firm.id, id=type_id, active=True).first()
    if ticket_type is None:
        raise fm.FmError("This pass is not on sale. Please refresh the page and choose another pass.", 404)
    method = (data.get("paymentMethod") or "").strip().lower()
    if method not in SELL_METHODS:
        raise fm.FmError("Please choose a payment method: cash, UPI or card.")
    kids = data.get("kids") or []
    if not isinstance(kids, list) or not kids:
        raise fm.FmError("Please add at least one child.")
    if len(kids) > MAX_KIDS_PER_ORDER:
        raise fm.FmError(f"A single sale can include up to {MAX_KIDS_PER_ORDER} children. "
                         "Please sell the remaining tickets in a second sale.")
    if len(kids) < ticket_type.min_kids:
        raise fm.FmError(f"{ticket_type.name} needs at least {ticket_type.min_kids} children. "
                         "Please add more children or choose another pass.")
    phone = (data.get("phone") or "").strip()
    parent_name = (data.get("parentName") or "").strip()
    email = (data.get("email") or "").strip()
    pricing = quote(firm.id, ticket_type, len(kids), data, admin)
    settings = fm.get_settings(firm.id)
    # Branch setting (Passes & Waivers > Rules): no sale until the family has a
    # valid waiver. Off by default -- many counters sell first and let the
    # parent sign on their phone while the bands are printed.
    if settings.waiver_before_sale and settings.waiver_required:
        from . import waivers
        if waivers.active_version(firm.id) is not None and \
                waivers.valid_signature(firm.id, phone=phone) is None:
            raise fm.FmError("This branch needs the waiver signed before the ticket is sold. "
                             "Please ask the parent to scan the waiver QR code and sign, then complete the sale.",
                             409)
    created = {}

    def assign():
        now = datetime.utcnow()
        customer = fm.find_or_create_customer(phone, parent_name, email)
        children, seen = [], set()
        for kid in kids:
            if isinstance(kid, dict) and kid.get("childId"):
                child = Child.query.filter_by(id=int(kid["childId"]), parent_id=customer.id).first()
                if child is None:
                    raise fm.FmError("One of the selected children is not on this family's record. "
                                     "Please refresh the page and try again.")
            else:
                name = kid.get("name") if isinstance(kid, dict) else kid
                child = fm.find_or_create_child(customer, name, kid.get("age") if isinstance(kid, dict) else None)
            if child.id in seen:
                raise fm.FmError(f"{child.name} has been added to the bill twice. Please remove the duplicate.")
            seen.add(child.id)
            open_session = CheckinSession.query.filter_by(child_id=child.id, status="checked_in").first()
            if open_session:
                unused = GateTicket.query.filter(GateTicket.checkin_id == open_session.id,
                                                 GateTicket.entered_at.is_(None)).first()
                if unused is None:
                    raise fm.FmError(f"{child.name} is already inside on another bill. "
                                     "Please check them out before selling a new ticket.", 409)
                # Sold earlier but never scanned in. Expired: its session is
                # closed now and a new ticket can be sold. Still valid: a
                # second sale would charge the family twice, so say which
                # ticket to use (or void).
                from .gate import refresh
                if not refresh(unused, now):
                    raise fm.FmError(
                        f"{child.name} already has an unused ticket ({unused.ticket_number}). Please scan it at "
                        f"the gate, or void it before selling a new one.", 409)
            children.append(child)

        order = TicketOrder(
            firm_id=firm.id, order_number=fm.next_number(TicketOrder, TicketOrder.order_number, "TKO", firm),
            customer_id=customer.id, ticket_type_id=ticket_type.id, ticket_type_name=ticket_type.name,
            kids_count=len(children), subtotal=pricing["subtotal"], discount_amount=pricing["discount"],
            discount_reason=pricing["discountReason"], tax_amount=pricing["tax"], total=pricing["total"],
            payment_method=method, status="paid", created_by_name=fm.actor_name(), created_at=now,
        )
        db.session.add(order)
        db.session.flush()
        tickets = []
        valid_until = now + timedelta(hours=settings.ticket_validity_hours or 12)
        for child, share in zip(children, _shares(pricing["total"], len(children))):
            checkin = CheckinSession(
                firm_id=firm.id, customer_id=customer.id, child_id=child.id, child_name=child.name,
                parent_name=customer.name or "", phone=customer.phone,
                bill_number=next_bill_number(now, firm), created_by_id=admin.id,
                created_by_name=fm.actor_name(), check_in_time=now, planned_duration=ticket_type.minutes,
                base_amount=share, paid_amount=share, payment_method=method, status="checked_in",
                notes=f"{ticket_type.name} · {order.order_number}",
            )
            db.session.add(checkin)
            db.session.flush()
            ticket = GateTicket(
                firm_id=firm.id,
                ticket_number=fm.next_number(GateTicket, GateTicket.ticket_number, "TKT", firm),
                token=fm.new_token(), order_id=order.id, checkin_id=checkin.id,
                ticket_type_id=ticket_type.id, ticket_type_name=ticket_type.name, customer_id=customer.id,
                child_id=child.id, child_name=child.name, parent_name=customer.name or "",
                phone=customer.phone, minutes=ticket_type.minutes, price=share, status="not_entered",
                valid_until=valid_until, created_by_name=fm.actor_name(), created_at=now,
            )
            db.session.add(ticket)
            db.session.flush()
            db.session.add(Wristband(firm_id=firm.id, ticket_id=ticket.id, band_code=new_band_code()))
            tickets.append(ticket)
        if pricing["total"] > 0:
            fm.record_payment(firm, source_type="ticket_order", source_id=order.id, customer_id=customer.id,
                              method=method, amount=pricing["total"], reference=order.order_number)
        if pricing["discount"]:
            fm.audit("ticket.discount", "ticket_order", order.id, firm_id=firm.id,
                     amount=pricing["discount"], reason=pricing["discountReason"], subtotal=pricing["subtotal"])
        created["order"], created["tickets"], created["customer"] = order, tickets, customer

    try:
        commit_with_number_retry(assign)
    except fm.FmError:
        db.session.rollback()
        raise
    order, tickets, customer = created["order"], created["tickets"], created["customer"]
    notify("ticket_confirmation", firm_id=firm.id, phone=customer.phone, email=customer.email or None,
           related_type="ticket_order", related_id=order.id, commit=True,
           name=customer.name or "there", tickets=", ".join(t.ticket_number for t in tickets),
           amount=fm.rupees(order.total))
    return order, tickets


def order_payload(order):
    tickets = GateTicket.query.filter_by(order_id=order.id).order_by(GateTicket.id).all()
    ticket_type = db.session.get(TicketType, order.ticket_type_id) if order.ticket_type_id else None
    rate = fm.money(ticket_type.gst_rate) if ticket_type else 18
    return {
        **order.to_dict(),
        "gst": fm.gst_breakdown([(order.total, rate)]),
        "tickets": [ticket_payload(t) for t in tickets],
    }


def ticket_payload(ticket):
    band = wristband_for(ticket.id)
    ticket_type = db.session.get(TicketType, ticket.ticket_type_id) if ticket.ticket_type_id else None
    data = ticket.to_dict()
    data.update({
        "qrPayload": QR_PREFIX + ticket.token,
        "qrUrl": f"/t/{ticket.token}/qr.svg",
        "barcodeUrl": f"/t/{ticket.token}/barcode.svg",
        "color": ticket_type.color if ticket_type else "#0E7C66",
        "wristband": band.to_dict() if band else None,
    })
    return data


# ── Wristbands ───────────────────────────────────────────────────────────

def new_band_code():
    for _ in range(20):
        code = "FM-" + fm.short_code(5)
        if not Wristband.query.filter_by(band_code=code).first():
            return code
    raise fm.FmError("A wristband code could not be created. Please try again.", 503)


def wristband_for(ticket_id):
    return (Wristband.query.filter_by(ticket_id=ticket_id, status="active")
            .order_by(Wristband.id.desc()).first())


def record_print(ticket, admin, template, reason=None, replace=False):
    """Records a (simulated) wristband print. The first print is free; a
    reprint needs a manager or a reason, and is audited either way.
    ``replace`` voids the old band and issues a new code (lost/damaged band)."""
    band = wristband_for(ticket.id)
    if band is None:
        band = Wristband(firm_id=ticket.firm_id, ticket_id=ticket.id, band_code=new_band_code())
        db.session.add(band)
        db.session.flush()
    reason = (reason or "").strip()[:200]
    if band.print_count > 0:
        if admin.role not in fm.MANAGERS and not reason:
            raise fm.FmError("This wristband has already been printed. Please enter a reason for the reprint, "
                             "or ask a manager to reprint it.", 403)
        if replace:
            band.status = "void"
            band = Wristband(firm_id=ticket.firm_id, ticket_id=ticket.id, band_code=new_band_code())
            db.session.add(band)
            db.session.flush()
        fm.audit("wristband.reprint", "gate_ticket", ticket.id, firm_id=ticket.firm_id,
                 band=band.band_code, reason=reason or "(manager)", replaced=replace)
    band.template = template if template in ("standard", "compact") else "standard"
    band.print_count += 1
    band.last_printed_at = datetime.utcnow()
    band.last_printed_by = fm.actor_name()
    return band


def masked_phone(phone):
    phone = (phone or "").strip()
    return phone[:2] + "••••" + phone[-4:] if len(phone) >= 8 else phone


# ── QR / barcode images ──────────────────────────────────────────────────

def qr_svg(payload, size=220):
    from reportlab.graphics import renderSVG
    from reportlab.graphics.barcode.qr import QrCodeWidget
    from reportlab.graphics.shapes import Drawing

    widget = QrCodeWidget(payload, barLevel="M")
    x0, y0, x1, y1 = widget.getBounds()
    w, h = x1 - x0, y1 - y0
    drawing = Drawing(size, size, transform=[size / w, 0, 0, size / h, 0, 0])
    drawing.add(widget)
    return _svg(renderSVG, drawing)


def barcode_svg(value):
    from reportlab.graphics import renderSVG
    from reportlab.graphics.barcode import createBarcodeDrawing

    drawing = createBarcodeDrawing("Code128", value=value, barHeight=40, barWidth=1.1,
                                   humanReadable=True, fontSize=9, quiet=True)
    return _svg(renderSVG, drawing)


def _svg(render_svg, drawing):
    return render_svg.drawToString(drawing)
