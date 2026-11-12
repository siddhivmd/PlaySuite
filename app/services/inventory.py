"""Gift and socks stock for one branch — backs the Inventory page and the
return-gift autosuggest's catalog.

Socks have exactly one stock count per firm (SystemConfig.socks_stock);
gifts are a small admin-managed list, each with its own count (GiftOption).
Both share the same "low stock" rule, so the Inventory page's alert card and
the per-item flag never disagree about what counts as running low.
"""
from ..extensions import db
from ..models import GiftOption
from .defaults import get_or_create_system_config

# Below this many units left, an item is "running low" — the Inventory
# page's red alert card, and the per-item flag next to its own count. Not a
# business rule so much as a sane, visible-before-you-run-out default; there
# is no Settings control for it yet because nobody has asked for one.
LOW_STOCK_THRESHOLD = 10


def gift_options_for_firm(firm_id, include_inactive=True):
    """Every gift this zone has ever offered, newest first. Includes
    retired (``active=False``) ones by default — the admin management
    table needs to see those to reactivate them; the checkout autosuggest
    (include_inactive=False) does not, since offering a gift that was
    deliberately taken off the list defeats the point of retiring it."""
    query = GiftOption.query.filter_by(firm_id=firm_id)
    if not include_inactive:
        query = query.filter_by(active=True)
    return query.order_by(GiftOption.created_at.desc(), GiftOption.id.desc()).all()


def find_gift_option(firm_id, name):
    """Case-insensitive match on name, scoped to the firm — used to resolve
    a return gift's free-typed name back to a catalog entry worth adjusting
    stock for. Returns None for a name that isn't in this zone's catalog at
    all (an ad-libbed gift that was never added to it), which is a normal,
    harmless outcome: nothing to adjust, not an error."""
    if not name:
        return None
    return GiftOption.query.filter(
        GiftOption.firm_id == firm_id,
        db.func.lower(GiftOption.name) == name.strip().lower(),
    ).first()


def adjust_gift_stock(firm_id, name, delta):
    """+1 to restock (a gift answer was undone or changed away from this
    one), -1 to consume (one was just given). A no-op, not an error, for a
    name that doesn't match any catalog entry — free-text gifts never typed
    into the catalog simply aren't tracked. Floors at 0 rather than ever
    recording a negative shelf count."""
    option = find_gift_option(firm_id, name)
    if option:
        option.stock_quantity = max(0, option.stock_quantity + delta)


def inventory_summary(firm_id):
    """Backs the Inventory page: every gift with its stock, the zone's
    socks stock, and which of those (if any) have fallen below the low-stock
    line — the red alert card reads straight off ``lowStockItems`` rather
    than recomputing the same rule a second time."""
    gifts = gift_options_for_firm(firm_id)
    socks_stock = get_or_create_system_config(firm_id).socks_stock

    gift_rows = [
        {**g.to_dict(), "lowStock": g.active and g.stock_quantity < LOW_STOCK_THRESHOLD}
        for g in gifts
    ]
    low_stock_items = [g for g in gift_rows if g["lowStock"]]
    socks_low = socks_stock < LOW_STOCK_THRESHOLD
    if socks_low:
        low_stock_items = low_stock_items + [{"name": "Socks", "stockQuantity": socks_stock}]

    return {
        "gifts": gift_rows,
        "socksStock": socks_stock,
        "socksLowStock": socks_low,
        "lowStockItems": low_stock_items,
        "lowStockThreshold": LOW_STOCK_THRESHOLD,
    }
