"""Gift catalog and socks stock for the active branch.

``/gifts`` (GET) is the one route every role can reach — it's what backs the
return-gift autosuggest at checkout, which staff drive just as often as a
manager. Everything else here (restocking, adding/editing/retiring a gift,
the full low-stock summary) is the Inventory page itself, which only Admin
and Manager have a sidebar link to.
"""
from flask import Blueprint, g, jsonify, request

from ..extensions import db
from datetime import datetime, timedelta

from ..models import GiftOption, StockEntry
from ..services.features import new_features_required
from ..security import role_required
from ..services import inventory
from ..services.defaults import get_or_create_system_config
from ..services.validation import has_markup_chars, markup_chars_error

inventory_bp = Blueprint("inventory", __name__, url_prefix="/api/inventory")

GIFT_NAME_MAX_LENGTH = 60


@inventory_bp.route("/gifts", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def list_gifts():
    """Defaults to active gifts only — what the checkout autosuggest wants.
    The Inventory management table passes ?includeInactive=true to also see
    a retired gift, so it can be reactivated rather than re-typed from
    scratch under a new id."""
    include_inactive = request.args.get("includeInactive") == "true"
    gifts = inventory.gift_options_for_firm(g.firm_id, include_inactive=include_inactive)
    return jsonify([gift.to_dict() for gift in gifts])


@inventory_bp.route("/summary", methods=["GET"])
@role_required("super_admin", "manager")
@new_features_required
def summary():
    """The Inventory page itself: every gift's stock, the zone's socks
    stock, and the low-stock alert list the page's red card reads from."""
    return jsonify(inventory.inventory_summary(g.firm_id))


@inventory_bp.route("/gifts", methods=["POST"])
@role_required("super_admin", "manager")
@new_features_required
def create_gift():
    """Adding a new gift to the catalog is an Admin decision — it's a
    standing offer every till in this zone will show from now on, not a
    one-off like restocking."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Please enter the gift name."}), 400
    if len(name) > GIFT_NAME_MAX_LENGTH:
        return jsonify({"error": f"The gift name must be {GIFT_NAME_MAX_LENGTH} characters or fewer."}), 400
    if has_markup_chars(name):
        return jsonify({"error": markup_chars_error("Gift name")}), 400
    try:
        stock_quantity = int(data.get("stockQuantity") or 0)
    except (TypeError, ValueError):
        return jsonify({"error": "Please enter the stock quantity as a whole number."}), 400
    if stock_quantity < 0:
        return jsonify({"error": "The stock quantity cannot be negative. Please enter 0 or more."}), 400

    if inventory.find_gift_option(g.firm_id, name):
        return jsonify({"error": "A gift with this name already exists for this zone. "
                                 "Please choose a different name."}), 409

    option = GiftOption(firm_id=g.firm_id, name=name, stock_quantity=stock_quantity, active=True)
    db.session.add(option)
    db.session.commit()
    return jsonify(option.to_dict()), 201


@inventory_bp.route("/gifts/<int:gift_id>", methods=["PATCH"])
@role_required("super_admin", "manager")
@new_features_required
def update_gift(gift_id):
    """Restock, rename or retire a gift. The Admin and the zone's Manager run
    the zone's gift list alike (adding, editing and deleting); a Manager only
    ever reaches their own zone's gifts (g.firm_id)."""
    option = GiftOption.query.filter_by(id=gift_id, firm_id=g.firm_id).first()
    if not option:
        return jsonify({"error": "This gift could not be found. Please refresh the page and try again."}), 404

    data = request.get_json(silent=True) or {}

    if "name" in data:
        name = (data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "Please enter the gift name."}), 400
        if len(name) > GIFT_NAME_MAX_LENGTH:
            return jsonify({"error": f"The gift name must be {GIFT_NAME_MAX_LENGTH} characters or fewer."}), 400
        if has_markup_chars(name):
            return jsonify({"error": markup_chars_error("Gift name")}), 400
        existing = inventory.find_gift_option(g.firm_id, name)
        if existing and existing.id != option.id:
            return jsonify({"error": "A gift with this name already exists for this zone. "
                                     "Please choose a different name."}), 409
        option.name = name

    if "active" in data:
        option.active = bool(data.get("active"))

    if "stockQuantity" in data:
        try:
            stock_quantity = int(data.get("stockQuantity"))
        except (TypeError, ValueError):
            return jsonify({"error": "Please enter the stock quantity as a whole number."}), 400
        if stock_quantity < 0:
            return jsonify({"error": "The stock quantity cannot be negative. Please enter 0 or more."}), 400
        option.stock_quantity = stock_quantity

    db.session.commit()
    return jsonify(option.to_dict())


@inventory_bp.route("/gifts/<int:gift_id>", methods=["DELETE"])
@role_required("super_admin", "manager")
@new_features_required
def delete_gift(gift_id):
    """Hard delete — safe to do outright because CheckinSession.return_gift_name
    is free text, not a foreign key to this table (see GiftOption's own
    docstring): no past receipt or bill depends on this row continuing to
    exist. Retiring it instead (``active: false`` via update_gift) is the
    usual way to stop offering a gift while keeping it in the management
    list; this is for cleaning up an entry that should never have been
    added at all."""
    option = GiftOption.query.filter_by(id=gift_id, firm_id=g.firm_id).first()
    if not option:
        return jsonify({"error": "This gift could not be found. Please refresh the page and try again."}), 404
    db.session.delete(option)
    db.session.commit()
    return jsonify({"ok": True})


@inventory_bp.route("/socks-stock", methods=["PATCH"])
@role_required("super_admin", "manager")
@new_features_required
def update_socks_stock():
    """Restocking socks — a Manager-or-Admin operational task, same as
    restocking a gift's count."""
    data = request.get_json(silent=True) or {}
    try:
        stock_quantity = int(data.get("stockQuantity"))
    except (TypeError, ValueError):
        return jsonify({"error": "Please enter the stock quantity as a whole number."}), 400
    if stock_quantity < 0:
        return jsonify({"error": "The stock quantity cannot be negative. Please enter 0 or more."}), 400

    config = get_or_create_system_config(g.firm_id)
    config.socks_stock = stock_quantity
    db.session.commit()
    return jsonify(config.to_dict())


# ---------------------------------------------------------------- daily stock in
#
# What came in today, typed by whoever took the delivery -- staff included,
# who don't otherwise edit Inventory. Adds to the count rather than setting
# it, and leaves a line in the day's log (StockEntry).

IST_OFFSET = timedelta(hours=5, minutes=30)
MAX_STOCK_IN = 10000


def _quantity_in(data):
    quantity = data.get("quantity")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= MAX_STOCK_IN:
        return None, f"Please enter how many came in, from 1 to {MAX_STOCK_IN}."
    return quantity, None


def _log(item_type, name, quantity, stock_after, gift_id=None):
    db.session.add(StockEntry(
        firm_id=g.firm_id, item_type=item_type, gift_id=gift_id, item_name=name, quantity=quantity,
        stock_after=stock_after, added_by_name=g.current_admin.name or g.current_admin.email,
    ))


@inventory_bp.route("/gifts/<int:gift_id>/add-stock", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def add_gift_stock(gift_id):
    quantity, error = _quantity_in(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400
    # Incremented in the database, so two deliveries typed at once both count.
    updated = GiftOption.query.filter_by(id=gift_id, firm_id=g.firm_id).update(
        {"stock_quantity": GiftOption.stock_quantity + quantity}, synchronize_session=False,
    )
    if not updated:
        return jsonify({"error": "This gift could not be found. Please refresh the page and try again."}), 404
    option = db.session.get(GiftOption, gift_id)
    db.session.refresh(option)
    _log("gift", option.name, quantity, option.stock_quantity, gift_id=option.id)
    db.session.commit()
    return jsonify(option.to_dict())


@inventory_bp.route("/socks/add-stock", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def add_socks_stock():
    from ..models import SystemConfig
    quantity, error = _quantity_in(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400
    config = get_or_create_system_config(g.firm_id)
    SystemConfig.query.filter_by(id=config.id).update(
        {"socks_stock": SystemConfig.socks_stock + quantity}, synchronize_session=False,
    )
    db.session.refresh(config)
    _log("socks", "Socks", quantity, config.socks_stock)
    db.session.commit()
    return jsonify(config.to_dict())


@inventory_bp.route("/stock-entries", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def stock_entries():
    """One IST day's stock-in log, ``?date=YYYY-MM-DD`` (today by default)."""
    raw = request.args.get("date")
    try:
        day = datetime.strptime(raw, "%Y-%m-%d").date() if raw else (datetime.utcnow() + IST_OFFSET).date()
    except ValueError:
        return jsonify({"error": "Please enter the date in the format YYYY-MM-DD."}), 400
    # 0001-01-01 used to overflow the IST -> UTC subtraction into a 500.
    from ..services.analytics import YEAR_RANGE_ERROR, ist_date_utc_bounds
    try:
        start, _ = ist_date_utc_bounds(day)
    except ValueError:
        return jsonify({"error": YEAR_RANGE_ERROR}), 400
    rows = (
        StockEntry.query
        .filter(StockEntry.firm_id == g.firm_id, StockEntry.created_at >= start,
                StockEntry.created_at < start + timedelta(days=1))
        .order_by(StockEntry.created_at.desc())
        .all()
    )
    return jsonify({"date": day.isoformat(), "entries": [r.to_dict() for r in rows]})
