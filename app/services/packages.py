"""Hour-based Package Plans, the purchases made against them, and spending a
kid's package at check-in.

The rules, as agreed with the client (2026-10-08):

* A package belongs to **one named kid**, at the zone that sold it, until it
  expires.
* Check-in takes **the plan booked**: 30 or 60 minutes per visit. Extending a
  30-minute visit to 60 takes another 30 from the package instead of the fee.
* When the package has **less than the plan**, what is left is used and the
  rest is paid: a 60-minute visit with 30 minutes left pays the zone's
  extension fee, the price of turning a 30-minute visit into a 60-minute one.
* A **cancelled** visit gives its minutes back.
* A package allows **one return gift per hour** it was sold with (2026-10-30):
  a 10-hour package, ten gifts at most, over all the visits it paid for.

Balances only ever move through ``spend_minutes`` / ``give_back_minutes``,
single conditional UPDATEs the database arbitrates, inside the caller's
transaction -- so a check-in that rolls back (a bill-number retry, an error)
takes its spend back with it, and two counters can never both spend the last
hour.
"""
from datetime import datetime

from ..extensions import db
from ..models import CheckinSession, PackagePlan, PackagePurchase

# Visits are booked in 30-minute plans, so this is the smallest amount a
# package is ever spent or refunded in.
BLOCK_MINUTES = 30


class PackageBalanceChanged(Exception):
    """The package was spent elsewhere between reading the balance and
    spending it. The caller rolls back and asks reception to try again, rather
    than silently charging a family money it was told was covered."""


def plans_for_firm(firm_id):
    return (
        PackagePlan.query.filter_by(firm_id=firm_id)
        .order_by(PackagePlan.hours.asc(), PackagePlan.id.asc())
        .all()
    )


def find_plan(firm_id, plan_id):
    return PackagePlan.query.filter_by(firm_id=firm_id, id=plan_id).first()


def plan_name_taken(firm_id, name, exclude_id=None):
    query = PackagePlan.query.filter(
        PackagePlan.firm_id == firm_id, db.func.lower(PackagePlan.name) == name.strip().lower()
    )
    if exclude_id is not None:
        query = query.filter(PackagePlan.id != exclude_id)
    return query.first() is not None


def purchases_for_firm(firm_id, phone=None, customer_id=None):
    query = PackagePurchase.query.filter_by(firm_id=firm_id)
    if phone:
        query = query.filter_by(customer_phone=phone)
    if customer_id:
        query = query.filter_by(customer_id=customer_id)
    return query.order_by(PackagePurchase.purchased_at.desc()).all()


def _usable_filters(firm_id, child_id, now):
    return (
        PackagePurchase.firm_id == firm_id,
        PackagePurchase.child_id == child_id,
        PackagePurchase.minutes_used < PackagePurchase.hours * 60,
        db.or_(PackagePurchase.expires_at.is_(None), PackagePurchase.expires_at > now),
        # A package sold after the visit can't have paid for it -- matters
        # only for a visit recorded offline and synced later, where "now" is
        # when it happened rather than the present.
        PackagePurchase.purchased_at <= now,
    )


def _usable_at(purchase, firm_id, child_id, now):
    """The same test as _usable_filters, on a row just read under lock."""
    return (
        purchase is not None
        and purchase.firm_id == firm_id
        and purchase.child_id == child_id
        and purchase.minutes_left > 0
        and (purchase.expires_at is None or purchase.expires_at > now)
        and (purchase.purchased_at is None or purchase.purchased_at <= now)
    )


def _lock_by_id(purchase_id):
    """Reads one purchase ``FOR UPDATE`` by primary key -- one row locked, the
    latest committed balance, held until the caller's transaction ends.
    Locking by a range instead (firm and kid) would, without a matching
    index, lock every package in the zone for the transaction's length."""
    return (
        PackagePurchase.query.filter(PackagePurchase.id == purchase_id)
        .with_for_update()
        .populate_existing()
        .first()
    )


def usable_package(firm_id, child_id, now=None, lock=False):
    """The package this kid's next visit would spend: at this zone, sold for
    this kid (before ``now``), unexpired and not used up. With more than one,
    the one expiring first, so nothing is left to lapse while a newer one is
    spent.

    ``lock``: the candidates are listed without a lock, then the chosen one is
    locked by its primary key and checked again (see spend_up_to)."""
    now = now or datetime.utcnow()
    query = (
        PackagePurchase.query.filter(*_usable_filters(firm_id, child_id, now))
        .order_by(PackagePurchase.expires_at.asc(), PackagePurchase.id.asc())
    )
    if not lock:
        candidates = query.all()
        return candidates[0] if candidates else None
    for (purchase_id,) in query.with_entities(PackagePurchase.id).all():
        purchase = _lock_by_id(purchase_id)
        if _usable_at(purchase, firm_id, child_id, now):
            return purchase
    return None


def spend_up_to(firm_id, child_id, minutes, at):
    """Spends as much of ``minutes`` as this kid's package still has at
    ``at``, in whole 30-minute blocks, and returns ``(purchase, spent)``.

    For a visit recorded offline (blueprints.sync): the phone already told the
    family their package covered it, so a balance that has moved since (the
    same package used on another phone) is not a reason to refuse a visit
    that happened -- the caller records the part that could not be spent as a
    shortfall instead. The balance is read locked, so the spend below cannot
    lose a race; the loop is only a belt-and-braces retry."""
    if minutes <= 0:
        return None, 0
    for _ in range(3):
        purchase = usable_package(firm_id, child_id, at, lock=True)
        if not purchase:
            return None, 0
        amount = minutes_covered(minutes, purchase.minutes_left)
        if amount <= 0:
            return None, 0
        try:
            spend_minutes(purchase.id, amount, at)
        except PackageBalanceChanged:
            continue
        return purchase, amount
    return None, 0


def spend_block_from(purchase_id, at):
    """Takes one 30-minute block from this particular package if, at ``at``,
    it is unexpired and still has one. Returns whether it did. The offline
    extension's spend: the extra half hour comes from the visit's own
    package, as online."""
    if not purchase_id:
        return False
    purchase = _lock_by_id(purchase_id)
    if not purchase or purchase.status_at(at) != "active" or purchase.minutes_left < BLOCK_MINUTES             or (purchase.purchased_at is not None and purchase.purchased_at > at):
        return False
    try:
        spend_minutes(purchase.id, BLOCK_MINUTES, at)
    except PackageBalanceChanged:
        return False
    return True


def balances_for_firm(firm_id, now=None):
    """balances_for_children for every kid with a usable package at this zone,
    in one query -- the offline cache's copy (blueprints.sync.bootstrap).
    Picks the same purchase per kid usable_package would: the first by
    (expires_at, id)."""
    now = now or datetime.utcnow()
    purchases = (
        PackagePurchase.query.filter(
            PackagePurchase.firm_id == firm_id,
            PackagePurchase.child_id.isnot(None),
            PackagePurchase.minutes_used < PackagePurchase.hours * 60,
            db.or_(PackagePurchase.expires_at.is_(None), PackagePurchase.expires_at > now),
            PackagePurchase.purchased_at <= now,
        )
        .order_by(PackagePurchase.expires_at.asc(), PackagePurchase.id.asc())
        .all()
    )
    seen = set()
    result = []
    for purchase in purchases:
        if purchase.child_id in seen:
            continue
        seen.add(purchase.child_id)
        result.append(_balance_row(purchase.child_id, purchase))
    return result


def _balance_row(child_id, purchase):
    return {
        "childId": child_id,
        "purchaseId": purchase.id,
        "purchaseNumber": purchase.purchase_number,
        "planName": purchase.plan_name,
        "minutesTotal": purchase.minutes_total,
        "minutesLeft": purchase.minutes_left,
        "expiresAt": purchase.to_dict()["expiresAt"],
        "giftLimit": purchase.hours,
        "giftsGiven": gifts_given(purchase.id),
    }


def gifts_given(purchase_id):
    """Return gifts handed over on the visits this package paid for (any part
    of). Counted from the visits rather than kept as a running total, so a gift
    corrected away (services.visits.change_gift) or a visit cancelled later
    can never leave the count out of step."""
    return (
        CheckinSession.query
        .filter(
            CheckinSession.package_purchase_id == purchase_id,
            CheckinSession.return_gift.is_(True),
            CheckinSession.status != "cancelled",
        )
        .count()
    )


def gifts_left(purchase_id):
    """How many more return gifts this package allows: one per hour sold."""
    purchase = db.session.get(PackagePurchase, purchase_id)
    if purchase is None:
        return None
    return max(0, (purchase.hours or 0) - gifts_given(purchase_id))


def minutes_covered(planned_minutes, minutes_left):
    """How much of a visit the package pays for: the whole plan if it can,
    otherwise whatever whole 30-minute blocks are left."""
    usable = (minutes_left // BLOCK_MINUTES) * BLOCK_MINUTES
    return max(0, min(planned_minutes, usable))


def spend_minutes(purchase_id, minutes, now=None, allow_expired=False):
    """Takes ``minutes`` off a package, or raises PackageBalanceChanged if it no
    longer has them. Inside the caller's transaction; the caller commits.

    ``allow_expired`` is only for re-taking minutes a visit already used before
    the package expired (undoing a cancellation)."""
    if minutes <= 0:
        return
    now = now or datetime.utcnow()
    conditions = [
        PackagePurchase.id == purchase_id,
        PackagePurchase.minutes_used + minutes <= PackagePurchase.hours * 60,
    ]
    if not allow_expired:
        conditions.append(db.or_(PackagePurchase.expires_at.is_(None), PackagePurchase.expires_at > now))
    spent = (
        PackagePurchase.query.filter(*conditions)
        .update(
            {"minutes_used": PackagePurchase.minutes_used + minutes},
            synchronize_session=False,
        )
    )
    if not spent:
        raise PackageBalanceChanged()


def give_back_minutes(purchase_id, minutes):
    """Returns a cancelled visit's minutes to its package -- even an expired
    one, so the record stays true; it simply can't be spent after expiry."""
    if not purchase_id or minutes <= 0:
        return
    PackagePurchase.query.filter(PackagePurchase.id == purchase_id).update(
        {
            "minutes_used": db.case(
                (PackagePurchase.minutes_used >= minutes, PackagePurchase.minutes_used - minutes),
                else_=0,
            )
        },
        synchronize_session=False,
    )


def balances_for_children(firm_id, child_ids, now=None):
    """What Register Kid shows next to each kid: the package their next visit
    would spend, if any."""
    now = now or datetime.utcnow()
    result = []
    for child_id in child_ids:
        purchase = usable_package(firm_id, child_id, now)
        if purchase:
            result.append(_balance_row(child_id, purchase))
    return result


def total_revenue(firm_id):
    total = db.session.query(
        db.func.coalesce(db.func.sum(PackagePurchase.price_paid), 0)
    ).filter(PackagePurchase.firm_id == firm_id).scalar()
    return float(total or 0)
