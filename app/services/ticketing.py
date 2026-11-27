"""Walk-in ticket sales.

A sale at the counter writes, in one transaction:

* a ``TicketOrder`` (the family, the pass, discount, GST, total, method);
* one ``GateTicket`` per kid with a ticket number (TKT-…) and an unguessable
  ``token``. There are no wristbands and no QR codes on tickets (no scanner
  hardware): at the gate staff type the parent's mobile number or the ticket
  number. ``qrPayload`` (``FMK1:<token>``) stays as an internal code the
  gate also accepts;
* one ``CheckinSession`` per kid, so the ticket shows on the existing Live
  Floor / Currently Playing screens and in the original play reports. Its
  ``paid_amount`` is the kid's share of the order total;
* one ``Payment`` row (``source_type="ticket_order"``) for the order total.

Revenue note for reports: the same money therefore appears on the
CheckinSessions (``paid_amount``) *and* as the ticket_order Payment. A
consolidated ledger must count ticket revenue once — from ``payments`` —
and skip CheckinSessions that have a GateTicket (``gate_tickets.checkin_id``).
"""
import re
from datetime import datetime, timedelta

from flask import g

from ..extensions import db
from ..fm_models import GateTicket, TicketOrder, TicketType
from ..models import CheckinSession, Child, Firm
from . import fm_common as fm
from . import pricing
from .notify import notify
from .visits import commit_with_number_retry, next_bill_number

QR_PREFIX = "FMK1:"
SELL_METHODS = ("cash", "upi", "card")
MAX_KIDS_PER_ORDER = 40
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


# ── Ticket types ─────────────────────────────────────────────────────────

# A network pass (any pass sold with the network fee) is bought to be used
# later, at any centre: valid for 30 days.
NETWORK_DAYS = 30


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
        from ..services.validation import has_markup_chars

        if not name or len(name) > 60 or has_markup_chars(name):
            raise fm.FmError("Please enter a pass name of up to 60 characters, using letters, numbers "
                             "and simple punctuation.")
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
    for key, attr, label in (("weekendPrice", "weekend_price", "weekend price"),
                             ("holidayPrice", "holiday_price", "bank holiday price")):
        if key in data:
            value = data.get(key)
            if value in (None, ""):
                setattr(row, attr, None)  # same as the weekday price
            elif isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100000:
                raise fm.FmError(f"Please enter the {label} from 0 to 1,00,000, or leave it blank.")
            else:
                setattr(row, attr, round(float(value), 2))
    if "unlimited" in data:
        row.unlimited = bool(data["unlimited"])
    if "saleDays" in data:
        row.sale_days = pricing.parse_days(data.get("saleDays"), "days it is on sale")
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


def custom_pass(firm_id, data, by_name):
    """A pass made at the counter by anyone selling tickets: play time and
    price per child, with a reason. It is saved with the other passes (so it
    can be picked again) and named "Custom 90 min ₹500" unless given a name.
    The same name with the same time and price is reused, not duplicated.
    Returns (pass, created)."""
    from ..services.validation import has_markup_chars

    reason = data.get("reason")
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > 100 or has_markup_chars(reason):
        raise fm.FmError("Please give a short reason for the custom pass (up to 100 characters).")
    minutes, price = data.get("minutes"), data.get("price")
    probe = TicketType(firm_id=firm_id)
    apply_ticket_type(probe, {"minutes": minutes, "price": price}, creating=False)  # validates both
    name = data.get("name")
    name = name.strip() if isinstance(name, str) else ""
    if has_markup_chars(name):
        raise fm.FmError("Please use only letters, numbers and simple punctuation in the pass name.")
    if not name:
        name = f"Custom {probe.minutes} min ₹{float(probe.price):g}"
    same = TicketType.query.filter(TicketType.firm_id == firm_id,
                                   db.func.lower(TicketType.name) == name.lower()).first()
    if same and same.minutes == probe.minutes and float(same.price) == float(probe.price):
        same.active = True
        fm.audit("ticket_type.custom", "ticket_type", same.id, name=same.name, reused=True, reason=reason)
        db.session.commit()
        return same, False
    row = apply_ticket_type(TicketType(firm_id=firm_id), {
        "name": name, "minutes": probe.minutes, "price": float(probe.price), "gstRate": 18,
        "sortOrder": 900, "description": f"Custom pass made at the counter by {by_name}: {reason}",
        "color": "#64748B"}, creating=True)
    db.session.add(row)
    db.session.flush()
    fm.audit("ticket_type.custom", "ticket_type", row.id, name=row.name, minutes=row.minutes,
             price=float(row.price), reason=reason)
    db.session.commit()
    return row, True


# ── Sale ─────────────────────────────────────────────────────────────────

def manager_approval(data, firm_id, admin):
    """A manager standing at the counter approves something reception can't
    do alone (a bigger discount, a price override): ``approval`` = their
    {"email", "password"}. Returns the approving manager, or None when none was
    given. Wrong passwords are limited (5 in 15 minutes per counter login)."""
    from datetime import timedelta as _td

    from werkzeug.security import check_password_hash

    from ..models import AdminUser
    from . import ratelimit

    raw = data.get("approval")
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise fm.FmError("Please ask a manager to enter their email and password to approve.")
    key = f"{admin.id}"
    if ratelimit.too_many("manager_approval", key, 5, _td(minutes=15)):
        raise fm.FmError("Too many wrong manager passwords. Please wait 15 minutes and try again.", 429)
    email = str(raw.get("email") or "").strip().lower()
    password = str(raw.get("password") or "")
    manager = AdminUser.query.filter_by(email=email).first() if email else None
    ok = (manager is not None and manager.active and manager.role in fm.MANAGERS
          and (manager.role == "super_admin" or manager.firm_id == firm_id)
          and check_password_hash(manager.password_hash, password))
    if not ok:
        ratelimit.record("manager_approval", key)
        db.session.commit()
        raise fm.FmError("The manager's email or password is not correct, or they cannot approve for this branch.",
                         403)
    return manager


def _discount(subtotal, data, admin, firm_id=None):
    """Discount in rupees from {"type": "percent"|"amount", "value", "reason"}.
    Staff are capped at the branch's limit; above it a manager approves at the
    counter (``approval``). Managers and admins are not capped."""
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
        branch = firm_id or admin.firm_id or g.firm_id
        limit = fm.get_settings(branch).staff_discount_limit_percent
        if subtotal and amount / subtotal * 100 > limit + 1e-9:
            approver = manager_approval(data, branch, admin)
            if approver is None:
                raise fm.FmError(f"Reception can give a discount of up to {limit}%. "
                                 "Please ask a manager to approve a larger discount.", 403)
            reason = f"{reason} (approved by {approver.name or approver.email})"[:120]
    return amount, reason


def _override(data, firm_id, admin, price):
    """A manager's price for one child instead of the system's, with a reason:
    ``priceOverride`` = {"unitPrice", "reason"}. Reception needs a manager's
    approval at the counter. Returns (unit price, note) or None."""
    raw = data.get("priceOverride")
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise fm.FmError("Please enter the new price and a reason.")
    unit = raw.get("unitPrice")
    if isinstance(unit, bool) or not isinstance(unit, (int, float)) or not 0 <= unit <= 100000:
        raise fm.FmError("Please enter the new price per child from 0 to 1,00,000.")
    reason = str(raw.get("reason") or "").strip()[:100]
    if not reason:
        raise fm.FmError("Please enter a reason for changing the price.")
    who = admin
    if admin.role not in fm.MANAGERS:
        who = manager_approval(data, firm_id, admin)
        if who is None:
            raise fm.FmError("Only a manager can change the price. Please ask a manager to approve.", 403)
    note = f"Price changed from {fm.rupees(price['unitPrice'])} by {who.name or who.email}: {reason}"
    return round(float(unit), 2), note


def quote(firm_id, ticket_type, kids_count, data, admin, moment=None):
    price = pricing.price_for(ticket_type, firm_id, moment)
    unit, note = price["unitPrice"], price["label"]
    override = _override(data, firm_id, admin, price)
    if override:
        unit, note = override[0], f"{price['label']} · {override[1]}"
    subtotal = round(unit * kids_count, 2)
    discount, reason = _discount(subtotal, data, admin, firm_id)
    network = data.get("network") is True
    network_fee = float(fm.get_settings(firm_id).network_pass_fee or 0) if network else 0.0
    network_amount = round(network_fee * kids_count, 2)
    total = round(subtotal - discount + network_amount, 2)
    gst = fm.gst_breakdown([(total, ticket_type.gst_rate)])
    return {"subtotal": subtotal, "discount": discount, "discountReason": reason, "total": total,
            "network": network, "networkFee": network_fee, "networkAmount": network_amount,
            "tax": gst["tax"], "gst": gst, "unitPrice": unit, "systemUnitPrice": price["unitPrice"],
            "basePrice": price["basePrice"], "dayType": price["dayType"], "happyHour": price["happyHour"],
            "priceLabel": price["label"], "priceNote": note[:200], "overridden": bool(override)}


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
    today = pricing.now_ist().date()
    if not pricing.on_sale(ticket_type, today):
        raise fm.FmError(f"{ticket_type.name} is only sold on {pricing.sale_days_text(ticket_type)}. "
                         "Please choose another pass.", 409)
    # One method ("paymentMethod"), or a split across several ("payments":
    # [{method, amount, reference?}] adding up to the bill).
    split = data.get("payments")
    method = "split" if split else (data.get("paymentMethod") or "").strip().lower()
    if not split and method not in SELL_METHODS:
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
    # Sold as a network pass (the network fee is on the bill): used later, at
    # any centre, so nothing starts at the sale.
    network = data.get("network") is True
    phone = (data.get("phone") or "").strip()
    parent_name = (data.get("parentName") or "").strip()
    email = (data.get("email") or "").strip()
    settings = fm.get_settings(firm.id)
    # Members play free: their children are left out of the bill and their
    # visit is recorded with the sale (services.memberships).
    from . import memberships as _members
    today = pricing.now_ist().date()
    known_ids = [int(k["childId"]) for k in kids if isinstance(k, dict) and str(k.get("childId") or "").isdigit()]
    members = _members.member_kids(known_ids, ticket_type, today)
    paying = len(kids) - len(members)
    if network and members:
        raise fm.FmError("Members play free at this centre, so their children cannot be sold a network pass. "
                         "Please sell the network pass without them.", 409)
    priced = quote(firm.id, ticket_type, max(paying, 0), data, admin)
    if network:
        fee_note = f"Network pass +{fm.rupees(priced['networkFee'])} × {paying}"
        priced["priceNote"] = (f"{priced['priceNote']} · {fee_note}" if priced.get("priceNote") else fee_note)[:200]
    if members:
        names = ", ".join(f"{m.child_name} ({m.plan_name})" for m in members.values())
        priced["priceNote"] = (f"Members free: {names}" + (f" · {priced['priceNote']}" if paying else ""))[:200]
    from . import pos as _pos
    if split:
        parts = _pos._read_payments(split, priced["total"])
        refs = _pos._payment_references(split)
        if len(parts) == 1:
            method = parts[0][0]
    else:
        parts = [(method, priced["total"])] if priced["total"] > 0 else []
        refs = [str(data.get("cardReference") or "").strip()[:40]] if method == "card" else []
    # A play session keeps one method (extras on it are paid that way).
    session_method = parts[0][0] if parts else (method if method in SELL_METHODS else "cash")
    # Unlimited passes play until the ticket expires.
    play_minutes = (min(1440, (settings.ticket_validity_hours or 12) * 60) if ticket_type.unlimited
                    else ticket_type.minutes)
    # Branch setting (Waivers & Rules > Counter rules): no sale until the family has a
    # valid waiver. Off by default -- many counters sell first and let the
    # parent sign on their phone while the bands are printed.
    if settings.waiver_before_sale and settings.waiver_required and not network:
        from . import waivers
        if waivers.active_version(firm.id) is not None and \
                waivers.valid_signature(firm.id, phone=phone) is None:
            raise fm.FmError("This branch needs the waiver signed before the ticket is sold. "
                             "Please let the parent sign the waiver at the counter, then complete the sale.",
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
                        f"{child.name} already has an unused ticket ({unused.ticket_number}). Please use it at "
                        f"the gate, or void it before selling a new one.", 409)
            children.append(child)

        # No gate: play starts now, so every child must already be on a
        # signed waiver (the gate used to check this at entry).
        if settings.play_starts_at_sale and settings.waiver_required and not network:
            from . import waivers
            if waivers.active_version(firm.id) is not None:
                missing = [c.name for c in children
                           if waivers.valid_signature(firm.id, phone=phone, customer_id=customer.id, now=now,
                                                      child_id=c.id, child_name=c.name) is None]
                if missing:
                    raise fm.FmError(
                        f"Please have the parent sign the waiver for {', '.join(missing)} before selling the "
                        "ticket (Sign at counter, or send the link).", 409)

        order = TicketOrder(
            firm_id=firm.id, order_number=fm.next_number(TicketOrder, TicketOrder.order_number, "TKO", firm),
            customer_id=customer.id, ticket_type_id=ticket_type.id, ticket_type_name=ticket_type.name,
            kids_count=len(children), subtotal=priced["subtotal"], discount_amount=priced["discount"],
            discount_reason=priced["discountReason"], price_note=priced["priceNote"],
            tax_amount=priced["tax"], total=priced["total"],
            payment_method=method, status="paid", created_by_name=fm.actor_name(), created_at=now,
        )
        db.session.add(order)
        db.session.flush()
        tickets = []
        valid_until = (now + timedelta(days=NETWORK_DAYS) if network
                       else now + timedelta(hours=settings.ticket_validity_hours or 12))
        payers = [c for c in children if c.id not in members]
        payer_shares = dict(zip([c.id for c in payers], _shares(priced["total"], len(payers)) if payers else []))
        for child in children:
            share = payer_shares.get(child.id, 0.0)
            membership = members.get(child.id)
            if membership is not None:
                _members.use(membership, firm.id, today, order.id)
            if network:
                # No play session yet: it opens at the centre where the pass
                # is first used (gate.redeem_network).
                ticket = GateTicket(
                    firm_id=firm.id, sold_firm_id=firm.id, network=True,
                    ticket_number=fm.next_number(GateTicket, GateTicket.ticket_number, "TKT", firm),
                    token=fm.new_token(), order_id=order.id, checkin_id=None,
                    ticket_type_id=ticket_type.id, ticket_type_name=ticket_type.name, customer_id=customer.id,
                    child_id=child.id, child_name=child.name, parent_name=customer.name or "",
                    phone=customer.phone, minutes=play_minutes, price=share, status="not_entered",
                    valid_until=valid_until, created_by_name=fm.actor_name(), created_at=now,
                )
                db.session.add(ticket)
                db.session.flush()
                tickets.append(ticket)
                continue
            checkin = CheckinSession(
                firm_id=firm.id, customer_id=customer.id, child_id=child.id, child_name=child.name,
                parent_name=customer.name or "", phone=customer.phone,
                bill_number=next_bill_number(now, firm), created_by_id=admin.id,
                created_by_name=fm.actor_name(), check_in_time=now, planned_duration=play_minutes,
                base_amount=share, paid_amount=share, payment_method=session_method, status="checked_in",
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
                phone=customer.phone, minutes=play_minutes, price=share, status="not_entered",
                valid_until=valid_until, created_by_name=fm.actor_name(), created_at=now,
            )
            db.session.add(ticket)
            db.session.flush()
            tickets.append(ticket)
        for (part_method, amount), ref in zip(parts, refs + [""] * len(parts)):
            fm.record_payment(firm, source_type="ticket_order", source_id=order.id, customer_id=customer.id,
                              method=part_method, amount=amount, reference=order.order_number,
                              note=f"Card slip {ref}" if part_method == "card" and ref else "")
        if priced["discount"]:
            fm.audit("ticket.discount", "ticket_order", order.id, firm_id=firm.id,
                     amount=priced["discount"], reason=priced["discountReason"], subtotal=priced["subtotal"])
        created["order"], created["tickets"], created["customer"] = order, tickets, customer

    try:
        commit_with_number_retry(assign)
    except fm.FmError:
        db.session.rollback()
        raise
    order, tickets, customer = created["order"], created["tickets"], created["customer"]
    if network:
        until = (tickets[0].valid_until + fm.IST_OFFSET).strftime("%d %b %Y")
        notify("network_pass_confirmation", firm_id=firm.id, phone=customer.phone, email=customer.email or None,
               related_type="ticket_order", related_id=order.id, commit=True,
               name=customer.name or "there", tickets=", ".join(t.ticket_number for t in tickets),
               amount=fm.rupees(order.total), until=until, pass_name=f"{ticket_type.name} network pass")
        return order, tickets
    if settings.play_starts_at_sale:
        # Play time starts at the sale: each child is entered straight away
        # (the gate's own entry, so the Live Floor and reports work as before).
        from . import gate
        for ticket in tickets:
            gate.scan(firm.id, ticket.token, "in", operator=fm.actor_name())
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
    ticket_type = db.session.get(TicketType, ticket.ticket_type_id) if ticket.ticket_type_id else None
    data = ticket.to_dict()
    if ticket.network:
        sold = db.session.get(Firm, ticket.sold_firm_id) if ticket.sold_firm_id else None
        used = db.session.get(Firm, ticket.firm_id) if ticket.redeemed_at else None
        data.update({"soldAt": sold.name if sold else None, "usedAt": used.name if used else None})
    data.update({
        "qrPayload": QR_PREFIX + ticket.token,   # internal code the gate accepts; not shown
        "color": ticket_type.color if ticket_type else "#0E7C66",
    })
    return data


def masked_phone(phone):
    phone = (phone or "").strip()
    return phone[:2] + "••••" + phone[-4:] if len(phone) >= 8 else phone


# ── QR images (UPI payment and waiver links, scanned by phones) ──────────────────────────────────────────────────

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


def _svg(render_svg, drawing):
    return render_svg.drawToString(drawing)
