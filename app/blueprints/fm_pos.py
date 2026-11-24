"""Funkey Monkey — unified café & retail POS and inventory.

Pages:  /admin/pos (till), /admin/products (catalogue & stock).
API:    /api/pos/* — see docs/FUNKEY_MONKEY_API.md (POS section).

Revenue rule: only ``payments`` rows with source_type="pos_order" are money
received. A "tab" order is owed, not revenue, until it is settled.
"""
from datetime import datetime

from flask import Blueprint, g, jsonify, render_template, request

from ..extensions import db
from ..fm_models import Product, ProductCategory, StockMovement
from ..models import Firm
from ..security import firm_required, role_required
from ..services import fm_common as fm
from ..services import ledger, pos
from ..services.fm_common import FmError, money
from ..services.notify import notify

pos_bp = Blueprint("pos", __name__)

# Orders, receipts, tabs and the day's takings: the till's own roles plus the
# accountant (finance oversight). Not the gate operator -- the exit check's
# tab warning is worked out server-side by the gate scan (services.gate), so
# the gate needs none of these, and they hold every family's bills and phone
# numbers and the branch's takings.
TAB_VIEW = fm.POS + ("accountant",)
REPORT_VIEW = tuple(dict.fromkeys(fm.STOCK + fm.FINANCE))


def _fail(exc):
    db.session.rollback()
    body = {"error": exc.message}
    if getattr(exc, "code", None):
        body["code"] = exc.code  # e.g. "prices_changed": the till reloads its catalogue
    return jsonify(body), exc.status


def _day_arg():
    """?date=YYYY-MM-DD → (day or None for today, error response or None)."""
    raw = request.args.get("date")
    if not raw:
        return None, None
    day, error = ledger.parse_day(raw)
    if error:
        return None, (jsonify({"error": error}), 400)
    return day, None


def _firm():
    return db.session.get(Firm, g.firm_id)


# ─────────────────────────────── pages ───────────────────────────────────

@pos_bp.route("/admin/pos")
def pos_page():
    return render_template("admin/pos.html", active_page="pos")


@pos_bp.route("/admin/products")
def products_page():
    return render_template("admin/products.html", active_page="products")


# ───────────────────────────── catalogue ─────────────────────────────────

@pos_bp.route("/api/pos/catalog", methods=["GET"])
@role_required(*fm.POS)
@firm_required
def catalog():
    """Everything the till needs in one call: active categories and
    products, and the rules that shape the screen."""
    settings = fm.get_settings(g.firm_id)
    db.session.commit()
    return jsonify({
        "categories": [c.to_dict() for c in pos.categories(g.firm_id, include_inactive=False)],
        "products": [p.to_dict() for p in pos.products(g.firm_id, include_inactive=False)],
        "posAllowTab": settings.pos_allow_tab,
        "separateBills": bool(settings.separate_bills),
        "staffDiscountLimitPercent": settings.staff_discount_limit_percent,
        "isManager": g.current_admin.role in pos.MANAGER_ROLES,
        "role": g.current_admin.role,
    })


@pos_bp.route("/api/pos/categories", methods=["GET"])
@role_required(*REPORT_VIEW)
@firm_required
def list_categories():
    counts = dict(db.session.query(Product.category_id, db.func.count(Product.id))
                  .filter(Product.firm_id == g.firm_id).group_by(Product.category_id).all())
    return jsonify([{**c.to_dict(), "productCount": counts.get(c.id, 0)} for c in pos.categories(g.firm_id)])


@pos_bp.route("/api/pos/categories", methods=["POST"])
@role_required(*fm.CATALOG_ADMIN)
@firm_required
def create_category():
    try:
        category = pos.save_category(g.firm_id, request.get_json(silent=True) or {})
        fm.audit("category.create", "product_category", category.id, name=category.name)
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(category.to_dict()), 201


@pos_bp.route("/api/pos/categories/<int:category_id>", methods=["PATCH"])
@role_required(*fm.CATALOG_ADMIN)
@firm_required
def update_category(category_id):
    category = ProductCategory.query.filter_by(firm_id=g.firm_id, id=category_id).first()
    if category is None:
        return jsonify({"error": "This category could not be found. Please refresh the page and try again."}), 404
    try:
        pos.save_category(g.firm_id, request.get_json(silent=True) or {}, category)
        fm.audit("category.update", "product_category", category.id, name=category.name)
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(category.to_dict())


@pos_bp.route("/api/pos/products", methods=["GET"])
@role_required(*REPORT_VIEW)
@firm_required
def list_products():
    return jsonify([p.to_dict() for p in pos.products(g.firm_id)])


@pos_bp.route("/api/pos/products", methods=["POST"])
@role_required(*fm.CATALOG_ADMIN)
@firm_required
def create_product():
    try:
        product = pos.save_product(g.firm_id, request.get_json(silent=True) or {})
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(product.to_dict()), 201


@pos_bp.route("/api/pos/products/<int:product_id>", methods=["PATCH"])
@role_required(*fm.CATALOG_ADMIN)
@firm_required
def update_product(product_id):
    try:
        product = pos.get_product(g.firm_id, product_id)
        pos.save_product(g.firm_id, request.get_json(silent=True) or {}, product)
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(product.to_dict())


@pos_bp.route("/api/pos/products/lookup", methods=["GET"])
@role_required(*fm.POS)
@firm_required
def lookup_product():
    product = pos.lookup_product(g.firm_id, request.args.get("code"))
    if product is None:
        return jsonify({"error": "No product has this barcode or SKU. Please check the code and try again."}), 404
    try:
        pos.refuse_if_off_sale(product)
    except FmError as exc:
        return _fail(exc)
    return jsonify(product.to_dict())


# ─────────────────────────────── stock ───────────────────────────────────

@pos_bp.route("/api/pos/stock", methods=["POST"])
@role_required(*fm.STOCK)
@firm_required
def stock_entry():
    try:
        row = pos.stock_entry(g.firm_id, request.get_json(silent=True) or {})
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    product = db.session.get(Product, row.product_id)
    return jsonify({"movement": row.to_dict(), "product": product.to_dict()}), 201


@pos_bp.route("/api/pos/stock/movements", methods=["GET"])
@role_required(*REPORT_VIEW)
@firm_required
def stock_movements():
    q = StockMovement.query.filter_by(firm_id=g.firm_id)
    product_id = request.args.get("productId", type=int)
    if product_id:
        q = q.filter_by(product_id=product_id)
    reason = request.args.get("reason")
    if reason:
        q = q.filter_by(reason=reason)
    rows = q.order_by(StockMovement.created_at.desc(), StockMovement.id.desc()).limit(300).all()
    names = {p.id: p.name for p in Product.query.filter_by(firm_id=g.firm_id).all()}
    return jsonify([{**r.to_dict(), "productName": names.get(r.product_id, "")} for r in rows])


@pos_bp.route("/api/pos/low-stock", methods=["GET"])
@role_required(*tuple(dict.fromkeys(fm.POS + fm.STOCK + fm.FINANCE)))
@firm_required
def low_stock():
    rows = [p.to_dict() for p in pos.products(g.firm_id, include_inactive=False)
            if p.track_stock and p.stock_qty <= p.low_stock_level]
    rows.sort(key=lambda r: r["stockQty"])
    return jsonify(rows)


@pos_bp.route("/api/pos/inventory-report", methods=["GET"])
@role_required(*REPORT_VIEW)
@firm_required
def inventory_report():
    return jsonify(pos.inventory_report(g.firm_id))


# ───────────────────────────── linking ───────────────────────────────────

@pos_bp.route("/api/pos/resolve", methods=["GET"])
@role_required(*fm.POS)
@firm_required
def resolve():
    """A scanned or typed code: product barcode/SKU, wristband/ticket QR,
    ticket number, band code, party booking number or mobile number."""
    try:
        return jsonify(pos.resolve_code(g.firm_id, request.args.get("code")))
    except FmError as exc:
        return _fail(exc)


@pos_bp.route("/api/pos/customers/search", methods=["GET"])
@role_required(*fm.POS)
@firm_required
def search_customers():
    return jsonify(pos.search_customers(request.args.get("q")))


@pos_bp.route("/api/pos/context/<int:customer_id>", methods=["GET"])
@role_required(*fm.POS)
@firm_required
def context(customer_id):
    try:
        return jsonify(pos.link_context(g.firm_id, customer_id))
    except FmError as exc:
        return _fail(exc)


# ─────────────────────────────── orders ──────────────────────────────────

@pos_bp.route("/api/pos/quote", methods=["POST"])
@role_required(*fm.POS)
@firm_required
def quote():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(pos.quote(g.firm_id, data.get("items"), data.get("discount")))
    except FmError as exc:
        return _fail(exc)


@pos_bp.route("/api/pos/orders", methods=["POST"])
@role_required(*fm.POS)
@firm_required
def create_order():
    data = request.get_json(silent=True) or {}
    try:
        order = pos.create_order(_firm(), data)
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    if data.get("sendReceipt") and order.phone and order.status in RECEIPT_STATUSES:
        _send_receipt(order)
    return jsonify(pos.order_detail(order)), 201


# A receipt says the money was received: only for orders that were paid. An
# unpaid tab is a bill (printed as "payment due"; the family gets a tab
# reminder, not a receipt), and a void or written-off order has no receipt.
RECEIPT_STATUSES = ("paid", "partially_refunded", "refunded")
NO_RECEIPT_REASONS = {
    "tab": "This order is on a tab and has not been paid yet. Please send a tab reminder from Open tabs instead.",
    "void": "This order was voided, so there is no receipt to send.",
    "written_off": "This order was written off unpaid, so there is no receipt to send.",
}


def _send_receipt(order):
    notify("pos_receipt", firm_id=order.firm_id, phone=order.phone, related_type="pos_order",
           related_id=order.id, commit=True, name=order.customer_name or "there",
           number=order.order_number, amount=fm.rupees(order.total))


@pos_bp.route("/api/pos/orders", methods=["GET"])
@role_required(*TAB_VIEW)
@firm_required
def list_orders():
    day, error = _day_arg()
    if error:
        return error
    rows = pos.orders_for_day(g.firm_id, day, status=request.args.get("status") or None)
    return jsonify([pos.order_detail(o) for o in rows])


@pos_bp.route("/api/pos/orders/<int:order_id>", methods=["GET"])
@role_required(*TAB_VIEW)
@firm_required
def get_order(order_id):
    try:
        return jsonify(pos.order_detail(pos.get_order(g.firm_id, order_id)))
    except FmError as exc:
        return _fail(exc)


@pos_bp.route("/api/pos/orders/<int:order_id>/receipt.html", methods=["GET"])
@role_required(*TAB_VIEW)
@firm_required
def receipt(order_id):
    """Printable 80 mm receipt (opened by the till in a new tab)."""
    try:
        order = pos.get_order(g.firm_id, order_id)
    except FmError as exc:
        return _fail(exc)
    firm = _firm()
    settings = fm.get_settings(g.firm_id)
    db.session.commit()
    detail = pos.order_detail(order)
    created_ist = order.created_at + fm.IST_OFFSET
    return render_template("admin/pos-receipt.html", order=detail, firm=firm, settings=settings,
                           created=created_ist.strftime("%d %b %Y, %I:%M %p"),
                           method_label={"cash": "Cash", "upi": "UPI", "card": "Card", "online": "Online"})


@pos_bp.route("/api/pos/orders/<int:order_id>/send-receipt", methods=["POST"])
@role_required(*fm.POS)
@firm_required
def send_receipt(order_id):
    try:
        order = pos.get_order(g.firm_id, order_id)
    except FmError as exc:
        return _fail(exc)
    if order.status not in RECEIPT_STATUSES:
        return jsonify({"error": NO_RECEIPT_REASONS.get(order.status, "This order has no receipt to send.")}), 409
    if not order.phone:
        return jsonify({"error": "Please link a family to send the receipt."}), 400
    _send_receipt(order)
    return jsonify({"ok": True})


@pos_bp.route("/api/pos/orders/<int:order_id>/void", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def void_order(order_id):
    try:
        order = pos.get_order(g.firm_id, order_id, lock=True)
        pos.void_order(_firm(), order, (request.get_json(silent=True) or {}).get("reason"))
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(pos.order_detail(order))


@pos_bp.route("/api/pos/orders/<int:order_id>/write-off", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def write_off_order(order_id):
    """A tab the family never paid for: closed as a loss, nothing restocked."""
    try:
        order = pos.get_order(g.firm_id, order_id, lock=True)
        pos.write_off_order(_firm(), order, (request.get_json(silent=True) or {}).get("reason"))
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(pos.order_detail(order))


@pos_bp.route("/api/pos/orders/<int:order_id>/refund", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def refund_order(order_id):
    try:
        order = pos.get_order(g.firm_id, order_id, lock=True)
        amount = pos.refund_order(_firm(), order, request.get_json(silent=True) or {})
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    if order.phone:
        notify("refund_processed", firm_id=order.firm_id, phone=order.phone, related_type="pos_order",
               related_id=order.id, commit=True, name=order.customer_name or "there",
               amount=fm.rupees(amount), number=order.order_number, method="original payment method")
    return jsonify({**pos.order_detail(order), "refunded": money(amount)})


# ──────────────────────────────── tabs ───────────────────────────────────

@pos_bp.route("/api/pos/tabs", methods=["GET"])
@role_required(*TAB_VIEW)
@firm_required
def tabs():
    """Open tab for ?customerId= / ?checkinId= / ?gateTicketId=; with none,
    every open tab in the branch (for the till's "open tabs" list)."""
    customer_id = request.args.get("customerId", type=int)
    checkin_id = request.args.get("checkinId", type=int)
    ticket_id = request.args.get("gateTicketId", type=int)
    if any(request.args.get(k) and v is None for k, v in
           (("customerId", customer_id), ("checkinId", checkin_id), ("gateTicketId", ticket_id))):
        return jsonify({"error": "The family, play session or ticket reference is not valid. "
                                 "Please refresh the page and try again."}), 400
    if customer_id or checkin_id or ticket_id:
        return jsonify(pos.open_tab_summary(customer_id=customer_id, checkin_id=checkin_id,
                                            gate_ticket_id=ticket_id, firm_id=g.firm_id))
    from ..fm_models import PosOrder

    rows = (PosOrder.query.filter_by(firm_id=g.firm_id, status="tab")
            .order_by(PosOrder.created_at).all())
    families = {}
    for o in rows:
        fam = families.setdefault(o.customer_id, {"customerId": o.customer_id, "customerName": o.customer_name,
                                                  "phone": o.phone, "count": 0, "total": 0.0})
        fam["count"] += 1
        fam["total"] = round(fam["total"] + money(o.total), 2)
    return jsonify(list(families.values()))


@pos_bp.route("/api/pos/tabs/unpaid", methods=["GET"])
@role_required(*TAB_VIEW)
@firm_required
def unpaid_tabs():
    """Every unpaid tab by family and age (?date=YYYY-MM-DD: only that day's)."""
    day = None
    raw = request.args.get("date")
    if raw:
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"error": "Please enter the date in the format YYYY-MM-DD."}), 400
    return jsonify(pos.unpaid_report(g.firm_id, day))


@pos_bp.route("/api/pos/tabs/remind", methods=["POST"])
@role_required(*fm.POS)
@firm_required
def remind_tab():
    """WhatsApp reminder to a family of what is on their tab."""
    try:
        result = pos.remind_family(g.firm_id, (request.get_json(silent=True) or {}).get("customerId"))
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    return jsonify(result)


@pos_bp.route("/api/pos/tabs/settle", methods=["POST"])
@role_required(*fm.POS)
@firm_required
def settle_tab():
    data = request.get_json(silent=True) or {}
    try:
        orders = pos.settle_tab(_firm(), data)
        db.session.commit()
    except FmError as exc:
        return _fail(exc)
    # Now paid: the bills become receipts, sent as one message (every bill
    # number, one total) if the till asked for it.
    first = orders[0]
    if data.get("sendReceipt") and first.phone:
        notify("pos_receipt", firm_id=first.firm_id, phone=first.phone, related_type="pos_order",
               related_id=first.id, commit=True, name=first.customer_name or "there",
               number=", ".join(o.order_number for o in orders),
               amount=fm.rupees(sum(money(o.total) for o in orders)))
    return jsonify({"orders": [pos.order_detail(o) for o in orders],
                    "total": round(sum(money(o.total) for o in orders), 2)})


@pos_bp.route("/api/pos/summary", methods=["GET"])
@role_required(*TAB_VIEW)
@firm_required
def summary():
    day, error = _day_arg()
    if error:
        return error
    return jsonify(pos.day_summary(g.firm_id, day))
