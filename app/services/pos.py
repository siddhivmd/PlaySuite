"""Café & retail point of sale: catalogue, stock, orders, tabs, refunds.

Money rule (shared with services.fm_common): an order records what is
*owed*; only ``payments`` rows (source_type="pos_order") are revenue.
* Pay now   → order status "paid" + one Payment row per method used.
* Add to tab → order status "tab", no Payment row. The money is owed by the
  family / play session until the tab is settled, which writes the Payment
  rows then. A tab can therefore never be counted twice.
* Refund    → Payment row with kind="refund"; revenue nets it out.
* Write off → a tab the family never paid: status "written_off", no Payment
  row and nothing restocked (the food was eaten). Void is only for an order
  rung up by mistake, and puts the items back.

A kid's check-out collects their tab (``checkout_tab``) or records why it was
let go unpaid; ``unpaid_report`` lists what is still owed, by age.

All prices are GST-inclusive. Discounts are spread over the lines they apply
to so each line's GST is computed on what was actually charged.
"""
from datetime import datetime, timedelta

from flask import g

from ..extensions import db
from ..fm_models import (
    GateTicket, NotificationLog, Payment, PartyBooking, PosOrder, PosOrderLine, PosRefundLine, Product, ProductCategory,
    StockMovement, Wristband,
)
from ..models import CheckinSession, Child, Customer
from . import fm_common as fm
from . import ledger
from .fm_common import FmError, money

QR_PREFIX = "FMK1:"
POS_METHODS = ("cash", "upi", "card")
MANAGER_ROLES = ("super_admin", "manager")
STOCK_REASONS = ("purchase", "adjustment")


# ─────────────────────────────── catalogue ───────────────────────────────

def categories(firm_id, include_inactive=True):
    q = ProductCategory.query.filter_by(firm_id=firm_id)
    if not include_inactive:
        q = q.filter_by(active=True)
    return q.order_by(ProductCategory.sort_order, ProductCategory.name).all()


def products(firm_id, include_inactive=True):
    q = Product.query.filter_by(firm_id=firm_id)
    if not include_inactive:
        q = q.filter_by(active=True)
    return q.order_by(Product.name).all()


def get_product(firm_id, product_id, lock=False):
    q = Product.query.filter_by(firm_id=firm_id, id=product_id)
    if lock:
        q = q.with_for_update()
    product = q.first()
    if product is None:
        raise FmError("This product could not be found. Please refresh the page and try again.", 404)
    return product


def _clean_text(value, label, limit, required=False):
    value = (value or "").strip() if isinstance(value, str) or value is None else str(value).strip()
    if required and not value:
        raise FmError(f"Please enter the {label}.")
    if len(value) > limit:
        raise FmError(f"The {label} must be {limit} characters or fewer.")
    if any(ch in value for ch in "<>"):
        raise FmError(f"The {label} cannot contain < or >. Please remove these characters.")
    return value


def _num_text(number):
    """A limit as staff read it in a message: 1000000, not 1e+06."""
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _number(value, label, minimum=0.0, maximum=10_000_000, integer=False):
    if isinstance(value, bool) or value is None or value == "":
        raise FmError(f"Please enter the {label}.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise FmError(f"Please enter a valid number for the {label}.")
    if number != number or not minimum <= number <= maximum:
        raise FmError(f"The {label} must be between {_num_text(minimum)} and {_num_text(maximum)}.")
    if integer:
        if int(number) != number:
            raise FmError(f"The {label} must be a whole number.")
        return int(number)
    return round(number, 2)


def save_category(firm_id, data, category=None):
    category = category or ProductCategory(firm_id=firm_id)
    if category.id is None or "name" in data:
        name = _clean_text(data.get("name"), "category name", 60, required=True)
        clash = ProductCategory.query.filter(
            ProductCategory.firm_id == firm_id, db.func.lower(ProductCategory.name) == name.lower(),
            ProductCategory.id != (category.id or 0)).first()
        if clash:
            raise FmError("A category with this name already exists. Please choose a different name.", 409)
        category.name = name
    if category.id is None or "kind" in data:
        kind = (data.get("kind") or "cafe").strip().lower()
        if kind not in ("cafe", "retail"):
            raise FmError("Please choose whether this category is for the café or retail.")
        category.kind = kind
    if "emoji" in data:
        category.emoji = _clean_text(data.get("emoji"), "icon", 8) or "🛒"
    if "active" in data:
        category.active = bool(data.get("active"))
    if "sortOrder" in data:
        category.sort_order = _number(data.get("sortOrder"), "sort order", 0, 9999, integer=True)
    if category.id is None:
        db.session.add(category)
    db.session.flush()
    return category


def save_product(firm_id, data, product=None):
    """Creates or edits a product from API data. Audits price changes."""
    new = product is None
    product = product or Product(firm_id=firm_id)
    before = {"price": money(product.price), "gstRate": money(product.gst_rate)} if not new else None

    if new or "name" in data:
        product.name = _clean_text(data.get("name"), "product name", 80, required=True)
    if new or "categoryId" in data:
        cat = ProductCategory.query.filter_by(firm_id=firm_id, id=data.get("categoryId")).first()
        if cat is None:
            raise FmError("Please choose a category.")
        product.category_id = cat.id
    # A scanned code is looked up as a barcode first, then as a SKU (see
    # lookup_product), so one product's barcode must never be another
    # product's SKU -- the scan would ring up the wrong item. Checked both
    # ways, case-insensitively, the same way the lookup compares them.
    others = Product.query.filter(Product.firm_id == firm_id, Product.id != (product.id or 0))
    if new or "sku" in data:
        sku = _clean_text(data.get("sku"), "SKU", 40, required=True).upper()
        if others.filter(Product.sku == sku).first():
            raise FmError("Another product already uses this SKU. Please enter a different SKU.", 409)
        clash = others.filter(db.func.upper(Product.barcode) == sku).first()
        if clash:
            raise FmError(f"This SKU is already the barcode of {clash.name}, so typing it would ring up "
                          "the wrong product. Please choose a different SKU.", 409)
        product.sku = sku
    if new or "barcode" in data:
        barcode = _clean_text(data.get("barcode"), "barcode", 40) or None
        if barcode and others.filter(Product.barcode == barcode).first():
            raise FmError("Another product already uses this barcode. Please check the barcode.", 409)
        clash = others.filter(Product.sku == barcode.upper()).first() if barcode else None
        if clash:
            raise FmError(f"This barcode is already the SKU of {clash.name}, so typing it would ring up "
                          "the wrong product. Please check the barcode.", 409)
        product.barcode = barcode
    if new or "price" in data:
        product.price = _number(data.get("price"), "price", 0, 1_000_000)
    if "costPrice" in data:
        cost = data.get("costPrice")
        product.cost_price = None if cost in (None, "") else _number(cost, "cost price", 0, 1_000_000)
    if new or "gstRate" in data:
        rate = _number(data.get("gstRate", 5), "GST rate", 0, 28)
        if rate not in (0, 5, 12, 18, 28):
            raise FmError("Please choose a GST rate of 0, 5, 12, 18 or 28%.")
        product.gst_rate = rate
    if "emoji" in data:
        product.emoji = _clean_text(data.get("emoji"), "icon", 8) or "🛒"
    if "imageUrl" in data:
        url = _clean_text(data.get("imageUrl"), "image URL", 255)
        if url and not (url.startswith("/static/") or url.startswith("https://")):
            raise FmError("The image URL must start with https:// or /static/.")
        product.image_url = url or None
    if "trackStock" in data:
        product.track_stock = bool(data.get("trackStock"))
    if "lowStockLevel" in data:
        product.low_stock_level = _number(data.get("lowStockLevel"), "low-stock level", 0, 100000, integer=True)
    if "active" in data:
        product.active = bool(data.get("active"))

    if new:
        opening = _number(data.get("stockQty", 0) or 0, "opening stock", 0, 1_000_000, integer=True)
        product.stock_qty = 0
        db.session.add(product)
        db.session.flush()
        if opening:
            _move(product, opening, "purchase", note="Opening stock")
        fm.audit("product.create", "product", product.id, name=product.name, price=money(product.price))
    else:
        db.session.flush()
        after = {"price": money(product.price), "gstRate": money(product.gst_rate)}
        if after != before:
            fm.audit("product.price_change", "product", product.id, name=product.name, before=before, after=after)
        else:
            fm.audit("product.update", "product", product.id, name=product.name)
    return product


def _move(product, delta, reason, reference="", note="", unit_cost=None):
    product.stock_qty = (product.stock_qty or 0) + delta
    row = StockMovement(
        firm_id=product.firm_id, product_id=product.id, delta=delta, reason=reason,
        reference=reference[:60], note=(note or "")[:200], stock_after=product.stock_qty,
        unit_cost=unit_cost, by_name=fm.actor_name(),
    )
    db.session.add(row)
    return row


# Which products each counter role keeps stock for. Managers (and anyone
# not listed) are not limited.
STOCK_KIND_BY_ROLE = {"cafe_staff": "cafe", "retail_staff": "retail"}


def stock_entry(firm_id, data):
    """A purchase entry (stock in) or an adjustment (+/-, with a reason).

    Café staff keep café stock and retail staff retail stock; only a manager
    may touch another department's stock. A unit cost entered by staff is
    kept with the entry (it is what the supplier bill says) but only a
    manager's entry changes the product's cost price, which is catalogue
    data like the selling price."""
    product = get_product(firm_id, data.get("productId"), lock=True)
    if not product.track_stock:
        raise FmError("Stock is not tracked for this product, so a stock entry cannot be saved for it.")
    admin = getattr(g, "current_admin", None)
    own_kind = STOCK_KIND_BY_ROLE.get(admin.role) if admin else None
    if own_kind:
        cat = db.session.get(ProductCategory, product.category_id)
        if (cat.kind if cat else "cafe") != own_kind:
            label = "café" if own_kind == "cafe" else "retail"
            raise FmError(f"{label.capitalize()} staff can only enter stock for {label} products. "
                          "Please ask a manager to enter stock for this product.", 403)
    kind = (data.get("type") or "purchase").strip().lower()
    if kind not in STOCK_REASONS:
        raise FmError("Please choose whether this entry is a purchase or an adjustment.")
    note = _clean_text(data.get("note"), "note", 200)
    if kind == "purchase":
        qty = _number(data.get("quantity"), "quantity", 1, 1_000_000, integer=True)
        cost = data.get("unitCost")
        unit_cost = None if cost in (None, "") else _number(cost, "unit cost", 0, 1_000_000)
        if unit_cost is not None and _is_manager():
            product.cost_price = unit_cost
        reference = _clean_text(data.get("reference"), "supplier bill number", 60)
        row = _move(product, qty, "purchase", reference=reference, note=note, unit_cost=unit_cost)
    else:
        qty = _number(data.get("quantity"), "quantity", -1_000_000, 1_000_000, integer=True)
        if qty == 0:
            raise FmError("An adjustment cannot be zero. Please enter how many units to add or remove.")
        if not note:
            raise FmError("Please enter a reason for the adjustment, for example damaged or count correction.")
        if product.stock_qty + qty < 0:
            raise FmError(f"Only {product.stock_qty} in stock, so {-qty} cannot be removed. Please check the quantity.")
        row = _move(product, qty, "adjustment", note=note)
    fm.audit(f"stock.{kind}", "product", product.id, name=product.name, quantity=qty,
             stockAfter=product.stock_qty, note=note)
    return row


def lookup_product(firm_id, code):
    """The product a scanned/typed code names: barcode first, then SKU. A
    product on sale wins over one taken off sale, so an old clash can never
    hide the right item. May return an inactive product -- callers decide
    what to say about it (see refuse_if_off_sale)."""
    code = (code or "").strip()
    if not code:
        return None
    matches = [Product.query.filter_by(firm_id=firm_id, barcode=code).first(),
               Product.query.filter(Product.firm_id == firm_id, Product.sku == code.upper()).first()]
    matches = [p for p in matches if p is not None]
    return next((p for p in matches if p.active), matches[0] if matches else None)


def refuse_if_off_sale(product):
    """Scanning a product that was taken off sale must say so -- the till
    cannot sell it, and it is not in the till's catalogue."""
    if product is not None and not product.active:
        raise FmError(f"{product.name} is not on sale. It was taken off sale in Products & Stock.", 409)
    return product


def inventory_report(firm_id):
    """Stock on hand and its value. Every tracked product counts in the
    units and value totals -- one taken off sale is still stock on the shelf,
    and its row is in the report (marked inactive), so the totals are always
    the sum of the rows. Low / out-of-stock counts are alerts, so they only
    count products on sale."""
    rows, totals = [], {"units": 0, "costValue": 0.0, "sellValue": 0.0, "lowStock": 0, "outOfStock": 0}
    cats = {c.id: c for c in categories(firm_id)}
    for p in products(firm_id):
        cat = cats.get(p.category_id)
        cost_value = round((p.stock_qty or 0) * money(p.cost_price), 2) if p.track_stock else 0.0
        sell_value = round((p.stock_qty or 0) * money(p.price), 2) if p.track_stock else 0.0
        rows.append({
            **p.to_dict(), "categoryName": cat.name if cat else "", "kind": cat.kind if cat else "",
            "costValue": cost_value, "sellValue": sell_value,
        })
        if p.track_stock:
            totals["units"] += p.stock_qty or 0
            totals["costValue"] += cost_value
            totals["sellValue"] += sell_value
            if not p.active:
                continue
            if p.stock_qty <= 0:
                totals["outOfStock"] += 1
            elif p.stock_qty <= p.low_stock_level:
                totals["lowStock"] += 1
    totals["costValue"] = round(totals["costValue"], 2)
    totals["sellValue"] = round(totals["sellValue"], 2)
    return {"rows": rows, "totals": totals}


# ─────────────────────────────── linking ─────────────────────────────────

def _ticket_by_code(firm_id, code):
    raw = code.strip()
    token = raw[len(QR_PREFIX):] if raw.upper().startswith(QR_PREFIX) else raw
    ticket = GateTicket.query.filter_by(firm_id=firm_id, token=token).first()
    if ticket:
        return ticket
    ticket = GateTicket.query.filter(GateTicket.firm_id == firm_id,
                                     db.func.upper(GateTicket.ticket_number) == raw.upper()).first()
    if ticket:
        return ticket
    band = Wristband.query.filter(Wristband.firm_id == firm_id,
                                  db.func.upper(Wristband.band_code) == raw.upper()).first()
    if band:
        if band.status != "active":  # replaced (lost/torn), or its ticket cancelled -- as at the gate
            raise FmError("This old code no longer works. It was replaced, or its ticket was cancelled. "
                          "Please use the parent's mobile number or the ticket number.", 409)
        return GateTicket.query.filter_by(firm_id=firm_id, id=band.ticket_id).first()
    return None


def resolve_code(firm_id, code):
    """What a scanned/typed code at the POS is: a product, a kid's ticket or
    wristband, a party booking, or a family's mobile number."""
    code = (code or "").strip()
    if not code:
        raise FmError("Please type a mobile number, ticket number or product code.")
    product = refuse_if_off_sale(lookup_product(firm_id, code))
    if product:
        return {"type": "product", "product": product.to_dict()}
    ticket = _ticket_by_code(firm_id, code)
    if ticket:
        return {"type": "ticket", "ticketId": ticket.id, "customerId": ticket.customer_id,
                "checkinId": ticket.checkin_id, "context": link_context(firm_id, ticket.customer_id)}
    booking = PartyBooking.query.filter(PartyBooking.firm_id == firm_id,
                                        db.func.upper(PartyBooking.booking_number) == code.upper()).first()
    if booking:
        return {"type": "party", "partyBookingId": booking.id, "customerId": booking.customer_id,
                "context": link_context(firm_id, booking.customer_id) if booking.customer_id else None,
                "booking": booking.to_dict()}
    digits = "".join(ch for ch in code if ch.isdigit())
    if len(digits) == 10:
        customer = Customer.query.filter((Customer.phone == digits) | (Customer.alt_phone == digits)).first()
        if customer:
            return {"type": "customer", "customerId": customer.id, "context": link_context(firm_id, customer.id)}
    raise FmError("No product, ticket, booking or family matches this code. Please check the code and try again.", 404)


def search_customers(query, limit=8):
    query = (query or "").strip()
    if len(query) < 3:
        return []
    digits = "".join(ch for ch in query if ch.isdigit())
    q = Customer.query
    if digits and len(digits) >= 3 and len(digits) == len(query.replace(" ", "")):
        q = q.filter((Customer.phone.like(f"%{digits}%")) | (Customer.alt_phone.like(f"%{digits}%")))
    else:
        q = q.filter(Customer.name.ilike(f"%{query}%"))
    return [c.to_dict() for c in q.order_by(Customer.id.desc()).limit(limit).all()]


def link_context(firm_id, customer_id):
    """The family, the kids playing right now, today's/upcoming parties and
    the open tab — everything the POS shows when a family is linked."""
    customer = db.session.get(Customer, customer_id) if customer_id else None
    if customer is None:
        raise FmError("This family could not be found. Please refresh the page and try again.", 404)
    sessions = (CheckinSession.query
                .filter_by(firm_id=firm_id, customer_id=customer.id, status="checked_in")
                .order_by(CheckinSession.check_in_time.desc()).all())
    tickets = {t.checkin_id: t for t in GateTicket.query.filter(
        GateTicket.firm_id == firm_id,
        GateTicket.checkin_id.in_([s.id for s in sessions] or [0])).all()}
    active = []
    for s in sessions:
        t = tickets.get(s.id)
        active.append({
            "checkinId": s.id, "childName": s.child_name, "billNumber": s.bill_number,
            "checkInTime": s.check_in_time.isoformat() + "Z" if s.check_in_time else None,
            "plannedDuration": s.planned_duration,
            "ticketId": t.id if t else None, "ticketNumber": t.ticket_number if t else None,
            "ticketStatus": t.status if t else None,
        })
    today = fm.ist_today()
    parties = (PartyBooking.query
               .filter(PartyBooking.firm_id == firm_id, PartyBooking.customer_id == customer.id,
                       PartyBooking.party_date >= today,
                       PartyBooking.status.in_(("partially_paid", "confirmed", "completed", "pending")))
               .order_by(PartyBooking.party_date).limit(5).all())
    kids = Child.query.filter_by(parent_id=customer.id).order_by(Child.name).all()
    return {
        "customer": customer.to_dict(),
        "kids": [k.name for k in kids],
        "activeSessions": active,
        "parties": [{"id": p.id, "bookingNumber": p.booking_number, "partyDate": p.party_date.isoformat(),
                     "startTime": p.start_time, "birthdayChild": p.birthday_child, "status": p.status,
                     "roomName": p.room_name, "isToday": p.party_date == today} for p in parties],
        "tab": open_tab_summary(customer_id=customer.id, firm_id=firm_id),
    }


def open_tab_summary(customer_id=None, checkin_id=None, gate_ticket_id=None, firm_id=None):
    """Unpaid ("tab") POS orders for a family, a play session or a ticket.
    Returns ``{"count", "total", "orders"}``. Any one key is enough; with
    several, an order matching any of them counts once."""
    conds = []
    if customer_id:
        conds.append(PosOrder.customer_id == customer_id)
    if checkin_id:
        conds.append(PosOrder.checkin_id == checkin_id)
    if gate_ticket_id:
        conds.append(PosOrder.gate_ticket_id == gate_ticket_id)
    if not conds:
        return {"count": 0, "total": 0.0, "orders": []}
    q = PosOrder.query.filter(PosOrder.status == "tab", db.or_(*conds))
    if firm_id is not None:
        q = q.filter(PosOrder.firm_id == firm_id)
    return tab_summary(q.order_by(PosOrder.created_at).all())


def tab_summary(orders):
    """``{"count", "total", "orders"}`` for a list of tab orders."""
    return {
        "count": len(orders),
        "total": round(sum(money(o.total) for o in orders), 2),
        "orders": [{"id": o.id, "orderNumber": o.order_number, "total": money(o.total),
                    "createdAt": o.created_at.isoformat() + "Z", "channel": o.channel,
                    "unpaidNote": o.unpaid_note or "",
                    "items": ", ".join(f"{l.quantity}× {l.name}" for l in o.lines)} for o in orders],
    }


# ─────────────────────────── tabs at check-out ───────────────────────────

def _waiting_at_gate():
    """Play sessions opened by a ticket sale whose kid has not walked in yet:
    not "playing", so they don't hold the family's tab open."""
    return db.session.query(GateTicket.checkin_id).filter(
        GateTicket.checkin_id.isnot(None), GateTicket.entered_at.is_(None))


def playing_query(firm_id):
    """Sessions with a kid actually on the floor."""
    return CheckinSession.query.filter(
        CheckinSession.firm_id == firm_id, CheckinSession.status == "checked_in",
        ~CheckinSession.id.in_(_waiting_at_gate()))


def checkout_tab(checkin, lock=False):
    """The unpaid tab orders a kid's check-out should collect: those on this
    play session or its gate ticket and, when this is the family's last kid
    still playing, every other unpaid tab of the family too (older visits
    included). A sibling still playing keeps the family's own tab open; one
    with a ticket who hasn't walked in yet doesn't. A party's café orders
    belong to the party (``party_tab``), not to a kid's check-out."""
    conds = [PosOrder.checkin_id == checkin.id]
    ticket_ids = [t.id for t in GateTicket.query.filter_by(checkin_id=checkin.id).all()]
    if ticket_ids:
        conds.append(PosOrder.gate_ticket_id.in_(ticket_ids))
    if checkin.customer_id:
        others = playing_query(checkin.firm_id).filter(
            CheckinSession.customer_id == checkin.customer_id, CheckinSession.id != checkin.id).count()
        if not others:
            conds.append(db.and_(PosOrder.customer_id == checkin.customer_id,
                                 PosOrder.party_booking_id.is_(None)))
    q = PosOrder.query.filter(PosOrder.firm_id == checkin.firm_id, PosOrder.status == "tab", db.or_(*conds))
    if lock:
        q = q.with_for_update()
    return q.order_by(PosOrder.created_at).all()


def payments_from_picker(raw, total):
    """The check-out screen's payment picker (``paymentMethod`` cash / upi /
    card / split, plus ``upiAmount`` for split) as validated POS payments."""
    method = str((raw or {}).get("paymentMethod") or "").strip().lower()
    if method == "split":
        upi = _number(raw.get("upiAmount"), "UPI amount", 0.01, total)
        cash = round(total - upi, 2)
        if cash <= 0:
            raise FmError("For Cash + UPI, both the cash and UPI parts must be more than Rs. 0. "
                          "Please check the UPI amount.")
        parts = [{"method": "cash", "amount": cash}, {"method": "upi", "amount": upi}]
    else:
        parts = [{"method": method, "amount": total}]
    return _read_payments(parts, total)


class TabNeedsAnswer(FmError):
    """A check-out that has to say what happens to the café tab (or whose
    tab changed while the screen was open). Carries the tab to show."""

    def __init__(self, message, orders):
        super().__init__(message, 409)
        self.tab = tab_summary(orders)


def checkout_tab_answer(firm, orders, tab_request, required=False):
    """Applies the ``tab`` part of a check-out request to ``orders`` (the
    tab this check-out collects): ``{orderIds, action: settle|leave,
    paymentMethod, upiAmount?, reason?}``.

    * settle: paid now (Payment rows added; the caller commits).
    * leave: validated here; the caller records it with leave_tab_unpaid
      once the kid is actually out.
    * absent: allowed only when not ``required`` (an older client that
      doesn't know about tabs) -- the tab simply stays owed.

    Returns what was done (``{"action", "count", "total", ...}``) or None."""
    if tab_request is None:
        if required and orders:
            raise TabNeedsAnswer(
                f"There is an unpaid café tab of {fm.rupees(sum(money(o.total) for o in orders))}. "
                "Please collect it now, or leave it unpaid with a reason.", orders)
        return None
    if not isinstance(tab_request, dict):
        raise FmError("The café tab details could not be read. Please refresh the page and try again.")
    sent = tab_request.get("orderIds") or []
    if not isinstance(sent, list) or not all(type(i) is int for i in sent):
        raise FmError("The café tab orders could not be read. Please refresh the page and try again.")
    if sorted(sent) != sorted(o.id for o in orders):
        raise TabNeedsAnswer("The café tab changed while this screen was open, because an order was added "
                             "or paid. Please check the tab and confirm again.", orders)
    if not orders:
        return None
    total = round(sum(money(o.total) for o in orders), 2)
    action = tab_request.get("action")
    if action == "settle":
        parts = payments_from_picker(tab_request, total)
        settle_tab(firm, {"orderIds": [o.id for o in orders],
                          "payments": [{"method": m, "amount": a} for m, a in parts]})
        return {"action": "settled", "count": len(orders), "total": total}
    if action == "leave":
        reason = _clean_text(tab_request.get("reason"), "reason for leaving the tab unpaid", 200, required=True)
        return {"action": "left", "count": len(orders), "total": total, "reason": reason}
    raise FmError("Please choose whether the café tab is paid now or left unpaid.")


def party_tab(booking, lock=False):
    """Unpaid café orders put on a party's bill: collected when the party is
    marked completed."""
    q = PosOrder.query.filter(PosOrder.firm_id == booking.firm_id, PosOrder.status == "tab",
                              PosOrder.party_booking_id == booking.id)
    if lock:
        q = q.with_for_update()
    return q.order_by(PosOrder.created_at).all()


def note_unpaid_tab(orders, note):
    """Says how a kid (or party) left with these orders unpaid when nobody was
    asked -- auto check-out, the gate, the app. Never replaces a reason staff
    gave. Returns how many were noted (the caller commits)."""
    noted = 0
    for o in orders:
        if not o.unpaid_note:
            o.unpaid_note = note[:200]
            noted += 1
    return noted


def leave_tab_unpaid(orders, reason, child_name=""):
    """Records that a kid left without paying these tab orders. They stay
    owed (status "tab") and show on the unpaid tabs list with the reason."""
    for o in orders:
        o.unpaid_note = reason[:200]
    fm.audit("pos.tab_left_unpaid", "pos_order", orders[0].id,
             orders=[o.order_number for o in orders], total=round(sum(money(o.total) for o in orders), 2),
             reason=reason, child=child_name)


def write_off_order(firm, order, reason):
    """A tab the family will never pay: closed as a loss. Nothing goes back to
    stock — unlike void, which is for an order rung up by mistake."""
    if order.status != "tab":
        raise FmError("Only an unpaid tab order can be written off.", 409)
    reason = _clean_text(reason, "reason", 200, required=True)
    order.status = "written_off"
    order.unpaid_note = reason
    fm.audit("pos.write_off", "pos_order", order.id, orderNumber=order.order_number,
             total=money(order.total), reason=reason)
    return order


# ─────────────────────────── unpaid tabs report ──────────────────────────

REMINDER_GAP = timedelta(hours=12)


def _age_bucket(order_day, today):
    days = (today - order_day).days
    if days <= 0:
        return "today"
    return "week" if days <= 7 else "older"


def last_reminders(firm_id, customer_ids):
    if not customer_ids:
        return {}
    rows = (db.session.query(NotificationLog.related_id, db.func.max(NotificationLog.created_at))
            .filter(NotificationLog.firm_id == firm_id, NotificationLog.event == "tab_reminder",
                    NotificationLog.related_type == "customer", NotificationLog.related_id.in_(customer_ids))
            .group_by(NotificationLog.related_id).all())
    return dict(rows)


def unpaid_report(firm_id, day=None):
    """Every unpaid tab, one row per family, oldest debt first, grouped by
    age: today, 1–7 days, older. ``day`` keeps only orders rung up that IST
    day (the Daily Summary's "collect before closing" line)."""
    q = PosOrder.query.filter(PosOrder.firm_id == firm_id, PosOrder.status == "tab")
    if day is not None:
        start, end = fm.ist_day_bounds(day)
        q = q.filter(PosOrder.created_at >= start, PosOrder.created_at < end)
    orders = q.order_by(PosOrder.created_at).all()
    today = fm.ist_today()
    customer_ids = sorted({o.customer_id for o in orders if o.customer_id})
    playing = {cid for (cid,) in playing_query(firm_id).filter(
        CheckinSession.customer_id.in_(customer_ids or [0])).with_entities(CheckinSession.customer_id).distinct()}
    reminded = last_reminders(firm_id, customer_ids)
    families = {}
    for o in orders:
        fam = families.setdefault(o.customer_id, {
            "customerId": o.customer_id, "customerName": o.customer_name, "phone": o.phone,
            "orders": [], "stillPlaying": o.customer_id in playing,
            "lastReminderAt": reminded[o.customer_id].isoformat() + "Z" if reminded.get(o.customer_id) else None,
        })
        fam["orders"].append(o)
    rows = []
    buckets = {k: {"count": 0, "total": 0.0} for k in ("today", "week", "older")}
    for fam in families.values():
        summary = tab_summary(fam.pop("orders"))
        oldest = (datetime.fromisoformat(summary["orders"][0]["createdAt"][:-1]) + fm.IST_OFFSET).date()
        bucket = _age_bucket(oldest, today)
        notes = [o["unpaidNote"] for o in summary["orders"] if o["unpaidNote"]]
        rows.append({**fam, **summary, "oldestDay": oldest.isoformat(), "age": bucket,
                     "daysOld": max(0, (today - oldest).days), "note": notes[-1] if notes else ""})
        buckets[bucket]["count"] += 1
        buckets[bucket]["total"] = round(buckets[bucket]["total"] + summary["total"], 2)
    rows.sort(key=lambda r: (r["oldestDay"], -r["total"]))
    return {"families": rows, "buckets": buckets,
            "count": sum(r["count"] for r in rows), "total": round(sum(r["total"] for r in rows), 2)}


def remind_family(firm_id, customer_id, now=None):
    """Sends the family a WhatsApp reminder of what they owe. Refused when
    there is nothing owed or a reminder already went in the last 12 hours."""
    from .notify import notify

    now = now or datetime.utcnow()
    customer = db.session.get(Customer, customer_id) if customer_id else None
    if customer is None:
        raise FmError("This family could not be found. Please refresh the page and try again.", 404)
    tab = open_tab_summary(customer_id=customer.id, firm_id=firm_id)
    if not tab["count"]:
        raise FmError("This family has nothing on their tab, so no reminder is needed.")
    if playing_query(firm_id).filter(CheckinSession.customer_id == customer.id).count():
        raise FmError("This family has a child playing right now. Please collect the tab at check-out instead.", 409)
    last = last_reminders(firm_id, [customer.id]).get(customer.id)
    if last and now - last < REMINDER_GAP:
        raise FmError("A reminder has already been sent to this family in the last 12 hours. "
                      "Please wait before sending another one.", 409)
    since = (datetime.fromisoformat(tab["orders"][0]["createdAt"][:-1]) + fm.IST_OFFSET).strftime("%d %b")
    rows = notify("tab_reminder", firm_id=firm_id, phone=customer.phone, related_type="customer",
                  related_id=customer.id, name=customer.name or "there", amount=fm.rupees(tab["total"]),
                  since=since, orders=", ".join(o["orderNumber"] for o in tab["orders"]))
    fm.audit("pos.tab_reminder", "customer", customer.id, total=tab["total"], count=tab["count"])
    return {"sentTo": customer.phone, "total": tab["total"],
            "status": rows[0].status if rows else "not_sent"}


# ──────────────────────────────── orders ─────────────────────────────────

def _is_manager():
    admin = getattr(g, "current_admin", None)
    return bool(admin and admin.role in MANAGER_ROLES)


def _discount_value(raw, base, label):
    """{type: 'percent'|'amount', value} → rupees off ``base``."""
    if not raw:
        return 0.0
    kind = (raw.get("type") or "amount").lower()
    value = _number(raw.get("value", 0) or 0, f"{label} discount", 0, 1_000_000)
    if kind == "percent":
        if value > 100:
            raise FmError("A discount cannot be more than 100%.")
        return round(base * value / 100, 2)
    if value > base:
        raise FmError(f"The {label} discount is more than the {label} amount. Please enter a smaller discount.")
    return round(value, 2)


def price_cart(firm_id, items, discount=None):
    """Prices a cart server-side. ``items`` = [{productId, quantity,
    discount?}], ``discount`` = order discount. Returns a dict with priced
    lines (product objects attached), totals and the GST breakdown. Never
    trusts a price the browser sends."""
    if not isinstance(items, list) or not items:
        raise FmError("This bill has no items. Please add at least one item.")
    if len(items) > 100:
        raise FmError("This bill has too many lines. Please split it into two bills.")
    lines, gross_total, line_disc_total = [], 0.0, 0.0
    for item in items:
        product = get_product(firm_id, (item or {}).get("productId"))
        if not product.active:
            # Same code as a price change: the till reloads its catalogue,
            # which takes the item off the bill with a message.
            raise PricesChanged(f"{product.name} is not on sale any more and has been taken off the bill. "
                                "Please check the bill and try again.", 400)
        qty = _number((item or {}).get("quantity"), "quantity", 1, 999, integer=True)
        gross = round(money(product.price) * qty, 2)
        disc = _discount_value((item or {}).get("discount"), gross, "line")
        cat = db.session.get(ProductCategory, product.category_id)
        lines.append({"product": product, "kind": cat.kind if cat else "cafe", "quantity": qty,
                      "gross": gross, "discount": disc, "net": round(gross - disc, 2)})
        gross_total += gross
        line_disc_total += disc
    net_before_order = round(gross_total - line_disc_total, 2)
    order_disc = _discount_value(discount, net_before_order, "bill")
    # Spread the bill discount over the lines in proportion to their value,
    # the last line taking the rounding remainder.
    left = order_disc
    for i, line in enumerate(lines):
        if i == len(lines) - 1:
            share = left
        else:
            share = round(order_disc * line["net"] / net_before_order, 2) if net_before_order else 0.0
            left = round(left - share, 2)
        line["net"] = round(line["net"] - share, 2)
        line["tax"] = fm.split_gst(line["net"], line["product"].gst_rate)
    discount_total = round(line_disc_total + order_disc, 2)
    total = round(gross_total - discount_total, 2)
    breakdown = fm.gst_breakdown([(l["net"], l["product"].gst_rate) for l in lines])
    return {
        "lines": lines, "subtotal": round(gross_total, 2), "discount": discount_total,
        "discountPercent": round(discount_total * 100 / gross_total, 2) if gross_total else 0.0,
        "tax": breakdown["tax"], "total": total, "gst": breakdown,
    }


def quote(firm_id, items, discount=None):
    priced = price_cart(firm_id, items, discount)
    return {
        "lines": [{"productId": l["product"].id, "name": l["product"].name, "quantity": l["quantity"],
                   "gross": l["gross"], "net": l["net"], "tax": l["tax"]} for l in priced["lines"]],
        "subtotal": priced["subtotal"], "discount": priced["discount"],
        "discountPercent": priced["discountPercent"], "tax": priced["tax"], "total": priced["total"],
        "gst": priced["gst"],
    }


def _check_discount_cap(priced, firm_id):
    if priced["discount"] <= 0 or _is_manager():
        return
    limit = fm.get_settings(firm_id).staff_discount_limit_percent
    if priced["discountPercent"] > limit + 0.001:
        raise FmError(f"Discounts above {limit}% need a manager. Please ask a manager to apply this discount.", 403)


def _read_payments(raw, total):
    """[{method, amount}] → validated list whose amounts sum to ``total``.

    A bill that comes to ₹0 (e.g. a 100% discount) is complete with no
    payment at all: nothing is collected, so no payment row is written. Rows
    of ₹0 sent with it are ignored; any money sent with it is refused."""
    if round(total, 2) <= 0:
        rows = raw if isinstance(raw, list) else []
        paid = 0.0
        for part in rows:
            value = (part or {}).get("amount")
            paid += _number(value, "payment amount", 0, 10_000_000) if value not in (None, "") else 0.0
        if paid > 0.0049:
            raise FmError(f"This bill comes to {fm.rupees(0)}, so there is nothing to collect. "
                          "Please confirm it without a payment.")
        return []
    if not isinstance(raw, list) or not raw:
        raise FmError("Please choose how the bill was paid.")
    parts, paid = [], 0.0
    for part in raw:
        method = ((part or {}).get("method") or "").strip().lower()
        if method not in POS_METHODS:
            raise FmError("Please choose cash, UPI or card as the payment method.")
        amount = _number((part or {}).get("amount"), "payment amount", 0.01, 10_000_000)
        parts.append((method, amount))
        paid += amount
    if abs(round(paid, 2) - round(total, 2)) > 0.009:
        raise FmError(f"The payments add up to {fm.rupees(paid)}, but the bill is {fm.rupees(total)}. "
                      "Please check the amounts.")
    return parts


def _payment_references(raw):
    """The card slip reference of each payment row ("" where none), in order."""
    out = []
    for part in raw if isinstance(raw, list) else []:
        ref = (part or {}).get("reference") if isinstance(part, dict) else None
        ref = str(ref or "").strip()[:40]
        if ref and not ref.replace("-", "").replace("/", "").isalnum():
            raise FmError("Please enter the card slip reference using letters and numbers only.")
        out.append(ref)
    return out


def _resolve_links(firm_id, data):
    """Validated customer / session / ticket / booking links (firm-scoped)."""
    customer_id = data.get("customerId")
    checkin_id = data.get("checkinId")
    ticket_id = data.get("gateTicketId")
    booking_id = data.get("partyBookingId")
    checkin = ticket = booking = customer = None
    if ticket_id:
        ticket = GateTicket.query.filter_by(firm_id=firm_id, id=ticket_id).first()
        if ticket is None:
            raise FmError("This ticket could not be found. Please refresh the page and try again.", 404)
        checkin_id = checkin_id or ticket.checkin_id
        customer_id = customer_id or ticket.customer_id
    if checkin_id:
        checkin = CheckinSession.query.filter_by(firm_id=firm_id, id=checkin_id).first()
        if checkin is None:
            raise FmError("This play session could not be found. Please refresh the page and try again.", 404)
        if customer_id and checkin.customer_id != customer_id:
            raise FmError("That play session belongs to another family. Please check the family linked to this bill.")
        customer_id = checkin.customer_id
        if ticket is None:
            ticket = GateTicket.query.filter_by(firm_id=firm_id, checkin_id=checkin.id).first()
    if booking_id:
        booking = PartyBooking.query.filter_by(firm_id=firm_id, id=booking_id).first()
        if booking is None:
            raise FmError("This party booking could not be found. Please refresh the page and try again.", 404)
        if customer_id and booking.customer_id and booking.customer_id != customer_id:
            raise FmError("That party booking belongs to another family. Please check the family linked to this bill.")
        customer_id = customer_id or booking.customer_id
    if customer_id:
        customer = db.session.get(Customer, customer_id)
        if customer is None:
            raise FmError("This family could not be found. Please refresh the page and try again.", 404)
    return customer, checkin, ticket, booking


class PricesChanged(FmError):
    """The till priced the bill with an older catalogue than the server's (a
    price changed, or an item was taken off sale). The blueprint adds
    ``code: "prices_changed"`` so the till reloads its catalogue."""
    code = "prices_changed"


def _check_prices_unchanged(priced, expected):
    """The till sends the total it showed the customer (``expectedTotal``).
    If a manager changed a price since the till loaded its catalogue, the
    server's total differs: refuse with a clear message rather than charge
    (or put on a tab) an amount nobody saw, or fail later with a confusing
    "payments add up to ..." error."""
    if expected in (None, "") or isinstance(expected, bool):
        return
    try:
        expected = round(float(expected), 2)
    except (TypeError, ValueError):
        return
    if expected != expected or abs(expected - priced["total"]) <= 0.009:
        return
    raise PricesChanged(f"Prices have changed since this till was loaded, so this bill is now "
                        f"{fm.rupees(priced['total'])}, not {fm.rupees(expected)}. "
                        "The till has been updated. Please check the bill and take payment again.", 409)
def _check_tab_rules(settings, firm_id, customer, amount):
    """The branch's tab rules (Waivers & Rules > Counter rules): a limit on what one
    family may owe, and optionally no new tab while an older day's is unpaid.
    The family's row is locked first, so two tills adding at the same moment
    can't both slip under the limit."""
    db.session.query(Customer).filter(Customer.id == customer.id).with_for_update().first()
    owed = open_tab_summary(customer_id=customer.id, firm_id=firm_id)
    if settings.pos_tab_block_old and owed["count"]:
        oldest = (datetime.fromisoformat(owed["orders"][0]["createdAt"][:-1]) + fm.IST_OFFSET).date()
        if oldest < fm.ist_today():
            raise FmError(f"This family still owes {fm.rupees(owed['total'])} from {oldest.strftime('%d %b')}. "
                          "Please settle that tab first, or take payment now.", 409)
    limit = settings.pos_tab_limit or 0
    if limit and owed["total"] + amount > limit + 0.009:
        raise FmError(f"This would take the family's tab to {fm.rupees(owed['total'] + amount)}, which is over "
                      f"the {fm.rupees(limit)} limit. Please take payment now, or settle the tab first.", 409)


def create_order(firm, data):
    """Rings up a sale. ``data``: items, discount?, discountReason?, mode
    ("pay"|"tab"), payments [{method, amount}] (pay mode), links
    (customerId / checkinId / gateTicketId / partyBookingId), notes."""
    priced = price_cart(firm.id, data.get("items"), data.get("discount"))
    _check_prices_unchanged(priced, data.get("expectedTotal"))
    _check_discount_cap(priced, firm.id)
    reason = _clean_text(data.get("discountReason"), "discount reason", 120)
    if priced["discount"] > 0 and not reason:
        raise FmError("Please enter a reason for the discount.")
    notes = _clean_text(data.get("notes"), "note", 300)
    customer, checkin, ticket, booking = _resolve_links(firm.id, data)

    mode = (data.get("mode") or "pay").strip().lower()
    if mode not in ("pay", "tab"):
        raise FmError("Please choose whether to take payment now or add the bill to a tab.")
    if mode == "tab":
        settings = fm.get_settings(firm.id)
        if not settings.pos_allow_tab:
            raise FmError("Tabs are switched off for this branch. Please take payment now.")
        if customer is None:
            raise FmError("Please link a family or a child who is playing before adding to a tab.")
        # A tab is collected when the kid leaves: one who already left would
        # never be asked for it.
        if checkin is not None and checkin.status != "checked_in":
            raise FmError(f"{checkin.child_name}'s visit is already closed ({checkin.status.replace('_', ' ')}). "
                          "Please take payment now.", 409)
        _check_tab_rules(settings, firm.id, customer, priced["total"])
        payments = []
    else:
        payments = _read_payments(data.get("payments"), priced["total"])
    references = _payment_references(data.get("payments"))
    settings = fm.get_settings(firm.id)

    kinds = {line["kind"] for line in priced["lines"]}
    if settings.separate_bills and len(kinds) > 1:
        raise FmError("Café and merchandise are billed separately at this branch. "
                      "Please ring up the café items and the merchandise as two bills.")
    table = data.get("tableNumber")
    if table not in (None, ""):
        if not isinstance(table, (str, int)) or isinstance(table, bool):
            raise FmError("Please enter the table number as text, for example 7 or T7.")
        table = str(table).strip()[:10]
        if not table.replace("-", "").isalnum():
            raise FmError("Please enter the table number using letters and numbers only.")
    else:
        table = None

    # Stock: lock each tracked product, check, deduct.
    needed = {}
    for line in priced["lines"]:
        if line["product"].track_stock:
            needed[line["product"].id] = needed.get(line["product"].id, 0) + line["quantity"]
    locked = {pid: get_product(firm.id, pid, lock=True) for pid in sorted(needed)}
    for pid, qty in needed.items():
        product = locked[pid]
        if product.stock_qty < qty:
            left = max(product.stock_qty, 0)
            raise FmError(f"Only {left} × {product.name} left in stock. Please reduce the quantity.", 409)

    channel = next(iter(kinds)) if len(kinds) == 1 else "mixed"
    # Each kind has its own invoice series, so café and merchandise sales
    # are counted and reported apart.
    prefix = {"cafe": "CAF", "retail": "MER"}.get(channel, "INV") if settings.separate_bills else "INV"
    order = PosOrder(
        firm_id=firm.id,
        order_number=fm.next_number(PosOrder, PosOrder.order_number, prefix, firm),
        channel=channel, table_number=table,
        status="tab" if mode == "tab" else "paid",
        customer_id=customer.id if customer else None,
        checkin_id=checkin.id if checkin else None,
        gate_ticket_id=ticket.id if ticket else None,
        party_booking_id=booking.id if booking else None,
        customer_name=(customer.name or "") if customer else "",
        phone=customer.phone if customer else "",
        subtotal=priced["subtotal"], discount_amount=priced["discount"], tax_amount=priced["tax"],
        total=priced["total"], notes=notes, created_by_name=fm.actor_name(),
        paid_at=datetime.utcnow() if mode == "pay" else None,
    )
    for line in priced["lines"]:
        p = line["product"]
        order.lines.append(PosOrderLine(
            product_id=p.id, name=p.name, kind=line["kind"], unit_price=money(p.price),
            quantity=line["quantity"], gst_rate=money(p.gst_rate), line_total=line["net"], tax_amount=line["tax"],
        ))
    db.session.add(order)
    db.session.flush()
    for pid, qty in needed.items():
        _move(locked[pid], -qty, "sale", reference=order.order_number)
    for (method, amount), ref in zip(payments, references + [""] * len(payments)):
        fm.record_payment(firm, source_type="pos_order", source_id=order.id,
                          customer_id=order.customer_id, method=method, amount=amount,
                          reference=order.order_number,
                          note=f"Card slip {ref}" if method == "card" and ref else "")
    if priced["discount"] > 0:
        fm.audit("pos.discount", "pos_order", order.id, orderNumber=order.order_number,
                 amount=priced["discount"], percent=priced["discountPercent"], reason=reason)
    if mode == "tab":
        fm.audit("pos.tab_open", "pos_order", order.id, orderNumber=order.order_number,
                 total=money(order.total), customerId=order.customer_id)
    return order


def settle_tab(firm, data):
    """Pays a set of tab orders together. ``data``: orderIds (or customerId /
    checkinId to take all of them), payments [{method, amount}] summing to
    their total. Writes Payment rows per order, so each order's money is
    traceable."""
    order_ids = data.get("orderIds")
    if order_ids:
        orders = (PosOrder.query.filter(PosOrder.firm_id == firm.id, PosOrder.id.in_(order_ids))
                  .with_for_update().order_by(PosOrder.created_at).all())
        if len(orders) != len(set(order_ids)):
            raise FmError("Some of these orders could not be found. Please refresh the page and try again.", 404)
    else:
        summary = open_tab_summary(customer_id=data.get("customerId"), checkin_id=data.get("checkinId"),
                                   firm_id=firm.id)
        orders = (PosOrder.query.filter(PosOrder.id.in_([o["id"] for o in summary["orders"]] or [0]))
                  .with_for_update().order_by(PosOrder.created_at).all())
    if not orders:
        raise FmError("There is nothing on this tab to settle.")
    for o in orders:
        if o.status != "tab":
            raise FmError(f"{o.order_number} is not an open tab (it is {o.status.replace('_', ' ')}). "
                          "Please refresh the page and try again.", 409)
    total = round(sum(money(o.total) for o in orders), 2)
    parts = _read_payments(data.get("payments"), total)

    # Allocate the payments across the orders in sequence.
    queue = [[m, a] for m, a in parts]
    now = datetime.utcnow()
    for o in orders:
        due = money(o.total)
        while due > 0.0049 and queue:
            method, available = queue[0]
            take = round(min(due, available), 2)
            fm.record_payment(firm, source_type="pos_order", source_id=o.id, customer_id=o.customer_id,
                              method=method, amount=take, reference=o.order_number, note="Tab settled")
            due = round(due - take, 2)
            queue[0][1] = round(available - take, 2)
            if queue[0][1] <= 0.0049:
                queue.pop(0)
        o.status = "paid"
        o.paid_at = now
    fm.audit("pos.tab_settle", "pos_order", orders[0].id, orders=[o.order_number for o in orders], total=total)
    return orders


def get_order(firm_id, order_id, lock=False):
    q = PosOrder.query.filter_by(firm_id=firm_id, id=order_id)
    if lock:
        q = q.with_for_update()
    order = q.first()
    if order is None:
        raise FmError("This order could not be found. Please refresh the page and try again.", 404)
    return order


def void_order(firm, order, reason):
    if order.status != "tab":
        raise FmError("Only an unpaid tab order can be voided. Please refund a paid order instead.", 409)
    reason = _clean_text(reason, "reason", 200, required=True)
    for line in order.lines:
        if line.product_id:
            product = Product.query.filter_by(id=line.product_id).with_for_update().first()
            if product and product.track_stock:
                _move(product, line.quantity, "void", reference=order.order_number, note=reason)
    order.status = "void"
    fm.audit("pos.void", "pos_order", order.id, orderNumber=order.order_number, total=money(order.total),
             reason=reason)
    return order


def _line_refund_value(line, qty):
    """The money for ``qty`` more units of ``line``: its share of what was
    charged for the line (discounts included). The last units take whatever
    is left, so refunding a line in parts adds up to exactly its total."""
    left = line.quantity - line.refunded_qty
    if qty >= left:
        return round(money(line.line_total) - line.refunded_amount, 2)
    return round(money(line.line_total) * qty / line.quantity, 2)


def _allocate(amount, values):
    """Splits ``amount`` over ``values`` in proportion, the last taking the
    rounding remainder (all zeros when the values add up to nothing)."""
    whole = round(sum(values), 2)
    if whole <= 0:
        return [0.0 for _ in values]
    parts, left = [], amount
    for i, value in enumerate(values):
        share = left if i == len(values) - 1 else round(amount * value / whole, 2)
        left = round(left - share, 2)
        parts.append(share)
    return parts


def refund_order(firm, order, data):
    """Full or partial refund of a paid order. ``data``: lines
    [{lineId, quantity}] to refund by item (restocks them when restock is
    true), full=true for everything not yet refunded, or amount for a
    goodwill refund without items; method; reason.

    Each unit sold can be refunded -- and put back in stock -- once: a line's
    refunded quantity can never pass the quantity sold. The money can never
    pass what is left of what was paid; asking for more is refused with the
    amount that is left, never quietly reduced. Item refunds are recorded per
    line (PosRefundLine) so reports book them under café or retail by the
    items actually returned."""
    if order.status not in ("paid", "partially_refunded"):
        raise FmError("Only a paid order can be refunded.", 409)
    reason = _clean_text(data.get("reason"), "reason", 200, required=True)
    method = (data.get("method") or "").strip().lower()
    if method not in POS_METHODS:
        raise FmError("Please choose cash, UPI or card as the refund method.")
    restock = bool(data.get("restock", True))
    paid = money(order.total)
    refundable = round(paid - money(order.amount_refunded), 2)
    if refundable <= 0.0049:
        if paid <= 0:
            raise FmError("Nothing was paid for this order, so there is nothing to refund.", 409)
        raise FmError("This order has already been fully refunded.", 409)
    lines_by_id = {line.id: line for line in order.lines}
    picks = []  # (line, quantity, money for them)
    if data.get("lines"):
        if not isinstance(data["lines"], list):
            raise FmError("Please choose the items to refund.")
        seen = set()
        for item in data["lines"]:
            line = lines_by_id.get((item or {}).get("lineId"))
            if line is None:
                raise FmError("That item is not on this order. Please refresh the page and try again.")
            if line.id in seen:
                raise FmError(f"{line.name} is listed twice. Please enter its quantity only once.")
            seen.add(line.id)
            left = line.quantity - line.refunded_qty
            if left <= 0:
                raise FmError(f"{line.name} has already been refunded.", 409)
            qty = _number((item or {}).get("quantity"), "quantity", 1, 999, integer=True)
            if qty > left:
                raise FmError(f"Only {left} × {line.name} can still be refunded "
                              f"({line.quantity} sold, {line.refunded_qty} already refunded).", 409)
            picks.append((line, qty, _line_refund_value(line, qty)))
        amount = round(sum(part for _, _, part in picks), 2)
        if amount > refundable + 0.0049:
            raise FmError(f"These items come to {fm.rupees(amount)}, but only {fm.rupees(refundable)} of this "
                          "bill is left to refund. Please choose fewer items.", 400)
        if amount <= 0:
            raise FmError("The items chosen were free on this bill, so there is no money to refund.")
    elif data.get("full"):
        amount = refundable
        still = [(line, line.quantity - line.refunded_qty) for line in order.lines
                 if line.quantity > line.refunded_qty]
        # What is left of the bill, spread over the items not yet returned
        # (less than their value only if an amount was refunded earlier).
        parts = _allocate(amount, [_line_refund_value(line, qty) for line, qty in still])
        picks = [(line, qty, part) for (line, qty), part in zip(still, parts)]
    else:
        amount = _number(data.get("amount"), "refund amount", 0.01, 10_000_000)
        if amount > refundable + 0.0049:
            raise FmError(f"Only {fm.rupees(refundable)} of this bill can be refunded "
                          f"({fm.rupees(paid)} paid, {fm.rupees(order.amount_refunded)} already refunded).", 400)
    amount = round(min(amount, refundable), 2)  # only ever trims float noise below a paisa
    payment = fm.record_payment(firm, source_type="pos_order", source_id=order.id, customer_id=order.customer_id,
                                method=method, amount=amount, kind="refund", reference=order.order_number,
                                note=reason)
    db.session.flush()
    for line, qty, part in picks:
        restocked = False
        if restock and line.product_id:
            product = Product.query.filter_by(id=line.product_id).with_for_update().first()
            if product and product.track_stock:
                _move(product, qty, "refund", reference=order.order_number, note=reason)
                restocked = True
        line.refunds.append(PosRefundLine(firm_id=order.firm_id, order_id=order.id, payment_id=payment.id,
                                          kind=line.kind, quantity=qty, amount=part, restocked=restocked))
        line.refunded_qty_stored = (line.refunded_qty_stored or 0) + qty
    order.amount_refunded = round(money(order.amount_refunded) + amount, 2)
    order.status = "refunded" if order.amount_refunded >= paid - 0.009 else "partially_refunded"
    fm.audit("pos.refund", "pos_order", order.id, orderNumber=order.order_number, amount=amount,
             method=method, restock=restock, reason=reason,
             items=[{"name": line.name, "quantity": qty} for line, qty, _ in picks])
    return amount


def order_payments(order):
    return (Payment.query.filter_by(source_type="pos_order", source_id=order.id)
            .order_by(Payment.created_at).all())


def order_detail(order):
    data = order.to_dict()
    data["payments"] = [p.to_dict() for p in order_payments(order)]
    data["gst"] = fm.gst_breakdown([(l.line_total, l.gst_rate) for l in order.lines])
    if order.gate_ticket_id:
        t = db.session.get(GateTicket, order.gate_ticket_id)
        data["childName"] = t.child_name if t else None
    elif order.checkin_id:
        c = db.session.get(CheckinSession, order.checkin_id)
        data["childName"] = c.child_name if c else None
    else:
        data["childName"] = None
    if order.party_booking_id:
        b = db.session.get(PartyBooking, order.party_booking_id)
        data["partyBookingNumber"] = b.booking_number if b else None
    return data


def orders_for_day(firm_id, day=None, status=None, limit=200):
    start, end = fm.ist_day_bounds(day)
    q = PosOrder.query.filter(PosOrder.firm_id == firm_id, PosOrder.created_at >= start,
                              PosOrder.created_at < end)
    if status:
        q = q.filter(PosOrder.status == status)
    return q.order_by(PosOrder.created_at.desc()).limit(limit).all()


def channel_sales(firm_id, start, end):
    """Café and retail sales in the UTC window [start, end): money taken for
    each, net of refunds, exactly as the ledger books it (a mixed bill split
    by its items, an item refund under the module of the items returned).
    The POS day summary and the Overview / Reports tiles all read this, so
    they agree with each other and with Transactions. Tabs are not sales
    until they are settled -- they are shown separately as owed."""
    out = {"cafe": 0.0, "retail": 0.0}
    for row in ledger.entries(firm_id, start, end):
        if row["module"] in out:
            out[row["module"]] += row["amount"]
    return {k: round(v, 2) for k, v in out.items()}


def day_summary(firm_id, day=None):
    """Today's POS takings by method and by channel, both net of refunds."""
    start, end = fm.ist_day_bounds(day)
    pays = Payment.query.filter(Payment.firm_id == firm_id, Payment.source_type == "pos_order",
                                Payment.status == "success", Payment.created_at >= start,
                                Payment.created_at < end).all()
    by_method = {m: 0.0 for m in POS_METHODS}
    for p in pays:
        sign = 1 if p.kind == "payment" else -1
        by_method[p.method] = round(by_method.get(p.method, 0.0) + sign * money(p.amount), 2)
    orders = orders_for_day(firm_id, day, limit=10000)
    sold = [o for o in orders if o.status != "void"]
    channel = channel_sales(firm_id, start, end)
    return {
        "collected": round(sum(by_method.values()), 2), "byMethod": by_method,
        "orders": len(sold), "cafeSales": channel["cafe"], "retailSales": channel["retail"],
        "openTabs": sum(1 for o in sold if o.status == "tab"),
        "openTabTotal": round(sum(money(o.total) for o in sold if o.status == "tab"), 2),
        "writtenOff": sum(1 for o in sold if o.status == "written_off"),
        "writtenOffTotal": round(sum(money(o.total) for o in sold if o.status == "written_off"), 2),
    }
