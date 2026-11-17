"""Shared "today" aggregations backing the Manager Daily Summary, the Super
Admin dashboard, the Daily Income Report, Frequently Visited Customers and
Daily Cancelled Bills. All of these agree on the same IST calendar-day
boundary so a bill checked in at 11:58pm and one at 12:02am the same IST
night never land in different "today"s.

Every function takes ``firm_id``: one branch's numbers when given, and the
whole chain's consolidated totals when None. The IST boundary itself is
unaffected — all three zones share a timezone.
"""
from datetime import datetime, time, timedelta

from ..extensions import db
from ..models import Cancellation, CheckinSession, Event, PackagePurchase, to_iso_utc
from .payments import cash_upi, purchase_cash_upi

IST_OFFSET = timedelta(hours=5, minutes=30)

# The years a report can be asked about. Anything outside is a typo, and the
# extremes used to overflow the IST -> UTC arithmetic (0001-01-01 minus 5h30,
# 9999-12-31 plus a day) into a 500 instead of an answer.
EARLIEST_YEAR = 2000
LATEST_YEAR = 2099
YEAR_RANGE_ERROR = f"Please choose a date between {EARLIEST_YEAR} and {LATEST_YEAR}."


def check_year(year):
    """Raises ValueError (with a message fit for the screen) for a year the
    reports don't cover."""
    if not EARLIEST_YEAR <= year <= LATEST_YEAR:
        raise ValueError(YEAR_RANGE_ERROR)


def _by_firm(query, model, firm_id):
    """Scopes an aggregation to one firm, or leaves it consolidated."""
    if firm_id is None:
        return query
    return query.filter(model.firm_id == firm_id)


def ist_date_utc_bounds(ist_date):
    """Returns (start, end) as naive UTC datetimes spanning the given IST
    calendar day — the same window every stored `datetime.utcnow()` value
    should be compared against. ValueError for a date outside the years the
    reports cover (see check_year)."""
    check_year(ist_date.year)
    start_utc = datetime.combine(ist_date, time.min) - IST_OFFSET
    return start_utc, start_utc + timedelta(days=1)


def ist_today_utc_bounds():
    now_ist = datetime.utcnow() + IST_OFFSET
    return ist_date_utc_bounds(now_ist.date())


def _resolve_ist_date_bounds(date_str):
    """(start, end, ist_date) for the given IST calendar date string, or for
    today when ``date_str`` is None. Returns the date actually resolved
    alongside its bounds, so a caller that needs to report "which day is
    this" (the Daily Summary's date header) doesn't parse date_str twice."""
    if date_str:
        ist_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    else:
        ist_date = (datetime.utcnow() + IST_OFFSET).date()
    start, end = ist_date_utc_bounds(ist_date)
    return start, end, ist_date


def todays_checkins(firm_id=None, date_str=None):
    """``date_str`` (YYYY-MM-DD, IST calendar date) picks a specific day for
    the Daily Summary's back/forward navigation; omitted, this is today,
    exactly as every existing caller already expects."""
    start, end, _ = _resolve_ist_date_bounds(date_str)
    query = CheckinSession.query.filter(
        CheckinSession.check_in_time >= start,
        CheckinSession.check_in_time < end,
        CheckinSession.status != "cancelled",
    )
    return (
        _by_firm(query, CheckinSession, firm_id)
        .order_by(CheckinSession.check_in_time)
        .all()
    )


def _socks_and_gifts_totals(checkins):
    """Socks sold and return gifts given across a set of checkins for one
    day — shown on both the Dashboard and the Daily Summary. Socks figures
    use the same `checkins` list revenue is summed from (scoped by
    check-in time, like everything else "today" already is); gifts are
    counted from whichever of those have already checked out and answered
    the question, since a still-playing kid has no answer yet.
    """
    socks_quantity = sum(c.socks_quantity or 0 for c in checkins)
    socks_amount = sum(float(c.socks_amount or 0) for c in checkins)
    given = [c for c in checkins if c.return_gift]
    breakdown = {}
    for c in given:
        name = (c.return_gift_name or "").strip() or "Not specified"
        breakdown[name] = breakdown.get(name, 0) + 1
    gift_breakdown = sorted(
        ({"name": name, "count": count} for name, count in breakdown.items()),
        key=lambda row: row["count"],
        reverse=True,
    )
    return {
        "socksQuantity": socks_quantity,
        "socksAmount": round(socks_amount, 2),
        "giftsGiven": len(given),
        "giftBreakdown": gift_breakdown,
    }


def _package_totals(checkins, start, end, firm_id=None):
    """Packages sold that day (their own money, collected at the sale, cash/UPI
    split so the drawer can be matched) and the visits paid from packages.
    Reported beside the visit totals, never added into them: those keep meaning
    exactly what they always have."""
    query = PackagePurchase.query.filter(
        PackagePurchase.purchased_at >= start,
        PackagePurchase.purchased_at < end,
    )
    sales = _by_firm(query, PackagePurchase, firm_id).all()
    parts = [purchase_cash_upi(p) for p in sales]
    cash = sum(part[0] for part in parts)
    upi = sum(part[1] for part in parts)
    paid_from_package = [c for c in checkins if (c.package_minutes or 0) > 0]
    return {
        "packagesSold": len(sales),
        "packageSalesAmount": round(cash + upi, 2),
        "packageSalesCash": round(cash, 2),
        "packageSalesUpi": round(upi, 2),
        "packageVisits": len(paid_from_package),
        "packageHoursUsed": round(sum(c.package_minutes for c in paid_from_package) / 60, 1),
    }


def _event_totals(start, end, firm_id=None):
    """Bookings in the Events section (birthday parties, school picnics,
    others) taken in the window, by when they were booked and paid -- their
    own lines in the report, and part of its total and cash / UPI collection
    (the client's decision, 2026-11-02)."""
    query = _by_firm(Event.query.filter(Event.created_at >= start, Event.created_at < end), Event, firm_id)
    rows = query.all()
    parts = [e.cash_upi() for e in rows]
    by_category = {}
    for e in rows:
        line = by_category.setdefault(e.category, {"count": 0, "amount": 0.0})
        line["count"] += 1
        line["amount"] = round(line["amount"] + float(e.amount or 0), 2)
    return {
        "eventBookings": len(rows),
        "eventAmount": round(sum(c + u for c, u in parts), 2),
        "eventCash": round(sum(c for c, _ in parts), 2),
        "eventUpi": round(sum(u for _, u in parts), 2),
        "eventsByCategory": by_category,
    }


def _revenue_totals(checkins, start, end, firm_id=None):
    """Sums cash/UPI/total revenue for a set of (non-cancelled) checkins, plus
    the *kept* — non-refunded — portion of any session cancelled within the
    same check-in window. A partial refund only takes its own amount out of
    revenue, not the whole original bill: the refund itself is already
    tracked separately (see refundToday/refundTotal) and must not also
    silently zero out money that was genuinely kept. `paid_amount` already
    includes any extension fee (extend_checkin adds it there directly), so it
    is not added again here — doing so used to double-count the extension fee
    for any extended session.

    ``firm_id`` has to be passed even though `checkins` is already scoped by
    the caller: the cancelled-session query below is this function's own, and
    scoping only the passed-in list would leave one zone's report quietly
    crediting another zone's kept revenue.
    """
    revenue = cash = upi = 0.0
    # Cash + UPI bills (and an extension paid differently from the visit) go
    # part to each, through services.payments.cash_upi.
    for c in checkins:
        revenue += float(c.paid_amount or 0)
        part_cash, part_upi = cash_upi(c)
        cash += part_cash
        upi += part_upi

    cancelled_query = CheckinSession.query.filter(
        CheckinSession.check_in_time >= start,
        CheckinSession.check_in_time < end,
        CheckinSession.status == "cancelled",
    )
    cancelled = _by_firm(cancelled_query, CheckinSession, firm_id).all()
    if cancelled:
        refunds_by_checkin = {
            row.checkin_id: float(row.refund_amount or 0)
            for row in Cancellation.query.filter(
                Cancellation.checkin_id.in_([c.id for c in cancelled])
            )
        }
        for c in cancelled:
            kept = float(c.paid_amount or 0) - refunds_by_checkin.get(c.id, 0.0)
            if kept <= 0:
                continue
            revenue += kept
            part_cash, part_upi = cash_upi(c, kept)
            cash += part_cash
            upi += part_upi

    return round(revenue, 2), round(cash, 2), round(upi, 2)


def todays_summary(firm_id=None, date_str=None):
    """Backs both the Manager Daily Summary and the Daily Income Report —
    the two are the same underlying numbers, only the presentation differs
    on the frontend. Every figure, including the cancelled/refund count,
    covers the whole day for the whole firm — a Manager sees the same totals
    a Super Admin looking at that firm would, not just what they personally
    processed themselves.

    ``date_str`` (YYYY-MM-DD) backs the Daily Summary's ←/→ date navigation;
    omitted, this is today. ``date``/``isToday`` in the response are the
    resolved day, so the frontend can show "Today" and disable the forward
    arrow without re-deriving the IST calendar date itself.
    """
    start, end, ist_date = _resolve_ist_date_bounds(date_str)
    checkins = todays_checkins(firm_id=firm_id, date_str=date_str)
    play_revenue, cash, upi = _revenue_totals(checkins, start, end, firm_id=firm_id)
    events = _event_totals(start, end, firm_id=firm_id)
    revenue = round(play_revenue + events["eventAmount"], 2)
    cash = round(cash + events["eventCash"], 2)
    upi = round(upi + events["eventUpi"], 2)

    completed = [c for c in checkins if c.status == "checked_out"]
    # Not counting tickets sold but never scanned in at the gate.
    from .visits import awaiting_gate_ids

    waiting = {row[0] for row in awaiting_gate_ids()} if any(
        c.status == "checked_in" for c in checkins) else set()
    active = [c for c in checkins if c.status == "checked_in" and c.id not in waiting]
    times = [c.check_in_time for c in checkins]
    cancellations = todays_cancellations(date_str=date_str, firm_id=firm_id)
    today_ist = (datetime.utcnow() + IST_OFFSET).date()

    return {
        "date": ist_date.isoformat(),
        "isToday": ist_date == today_ist,
        "totalBills": len(checkins),
        "totalRevenue": revenue,
        "totalKids": len(checkins),
        "cashCollection": cash,
        "upiCollection": upi,
        "totalCollection": round(cash + upi, 2),
        "kidsPaidCash": sum(1 for c in checkins if c.payment_method == "cash"),
        "kidsPaidUpi": sum(1 for c in checkins if c.payment_method == "upi"),
        "kidsPaidSplit": sum(1 for c in checkins if c.payment_method == "split"),
        # Play bills only: a party booking is not a visit's bill.
        "averageBillValue": round(play_revenue / len(checkins), 2) if checkins else 0,
        "playRevenue": play_revenue,
        **events,
        "firstBillTime": to_iso_utc(times[0]) if times else None,
        "lastBillTime": to_iso_utc(times[-1]) if times else None,
        "activeKids": len(active),
        "completedVisits": len(completed),
        "cancelledToday": len(cancellations),
        "refundToday": round(sum(float(row["refundAmount"]) for row in cancellations), 2),
        **_socks_and_gifts_totals(checkins),
        **_package_totals(checkins, start, end, firm_id=firm_id),
        # Offline mode (blueprints.sync): visits recorded on a phone without
        # internet, and those the server flagged for a Manager on the way in.
        "offlineVisits": sum(1 for c in checkins if c.offline),
        "flaggedVisits": sum(1 for c in checkins if c.sync_note),
    }


def todays_super_admin_stats(firm_id=None):
    checkins = todays_checkins(firm_id=firm_id)
    times = [c.check_in_time for c in checkins]
    return {
        "totalBillCount": len(checkins),
        "kids30Min": sum(1 for c in checkins if c.planned_duration == 30),
        "kids60Min": sum(1 for c in checkins if c.planned_duration == 60),
        "firstBillTime": to_iso_utc(times[0]) if times else None,
        "lastBillTime": to_iso_utc(times[-1]) if times else None,
        **_socks_and_gifts_totals(checkins),
    }


def frequent_customers(limit=20, firm_id=None):
    query = db.session.query(
        CheckinSession.child_id,
        CheckinSession.child_name,
        CheckinSession.phone,
        db.func.count(CheckinSession.id).label("visits"),
        db.func.max(CheckinSession.check_in_time).label("last_visit"),
        db.func.sum(CheckinSession.paid_amount).label("total_spend"),
    ).filter(CheckinSession.status != "cancelled")

    rows = (
        _by_firm(query, CheckinSession, firm_id)
        .group_by(CheckinSession.child_id, CheckinSession.child_name, CheckinSession.phone)
        .order_by(
            db.func.count(CheckinSession.id).desc(),
            db.func.max(CheckinSession.check_in_time).desc(),
        )
        .limit(limit)
        .all()
    )
    result = []
    for row in rows:
        name = (row.child_name or "").strip() or "—"
        result.append({
            "childId": row.child_id,
            "childName": name,
            "customerName": name,
            "phone": row.phone,
            "totalVisits": row.visits,
            "lastVisit": to_iso_utc(row.last_visit),
            "totalSpending": float(row.total_spend or 0),
        })
    return result


def cancellations_in_range(start=None, end=None, firm_id=None):
    """Both bounds are optional — omit both for every cancellation on record."""
    query = Cancellation.query
    if start is not None:
        query = query.filter(Cancellation.cancelled_at >= start)
    if end is not None:
        query = query.filter(Cancellation.cancelled_at < end)
    rows = (
        _by_firm(query, Cancellation, firm_id)
        .order_by(Cancellation.cancelled_at.desc())
        .all()
    )
    return [row.to_dict() for row in rows]


def all_cancellations(firm_id=None):
    """Every cancellation on record for the firm, with no date bound at all —
    the default view on the Cancelled Bills screen, which already has a date
    picker (see todays_cancellations) for narrowing to one specific day, so
    there's no reason its unfiltered state should be limited to today."""
    return cancellations_in_range(firm_id=firm_id)


def latest_cancellations(firm_id=None, limit=3):
    """The most recent cancellations regardless of date, capped at [limit] —
    kept for the still-registered `/cancellations-latest` route; no current
    client calls it (the Dashboard's own preview widget was replaced by
    linking straight to the Cancelled Bills page), but nothing here depends
    on it being gone either."""
    rows = (
        _by_firm(Cancellation.query, Cancellation, firm_id)
        .order_by(Cancellation.cancelled_at.desc())
        .limit(limit)
        .all()
    )
    return [row.to_dict() for row in rows]


def todays_cancellations(date_str=None, firm_id=None):
    """`date_str` (YYYY-MM-DD, IST calendar date) picks a specific day —
    used by the Cancelled Bills screen's date picker, and always omitted by
    the Daily Summary, which specifically means today regardless of what the
    Cancelled Bills screen is showing (see [all_cancellations] for that
    screen's own default). Every role sees every cancellation in the firm —
    a manager isn't scoped to just their own, the same way Bills/Revenue
    already covers the whole day for every staff member, not just whoever is
    looking."""
    if date_str:
        d = date_str.lower().strip()
        if d == "all":
            return cancellations_in_range(None, None, firm_id=firm_id)
        elif d == "today":
            start, end = ist_today_utc_bounds()
            return cancellations_in_range(start, end, firm_id=firm_id)
        else:
            start, end = ist_date_utc_bounds(datetime.strptime(date_str, "%Y-%m-%d").date())
            return cancellations_in_range(start, end, firm_id=firm_id)
    else:
        start, end = ist_today_utc_bounds()
        return cancellations_in_range(start, end, firm_id=firm_id)



def month_ist_utc_bounds(year, month):
    """Returns (start, end) as naive UTC datetimes spanning the given IST
    calendar month — mirrors ist_today_utc_bounds but for a whole month."""
    check_year(year)
    start_ist = datetime(year, month, 1)
    if month == 12:
        end_ist = datetime(year + 1, 1, 1)
    else:
        end_ist = datetime(year, month + 1, 1)
    return start_ist - IST_OFFSET, end_ist - IST_OFFSET


def monthly_report(year, month, firm_id=None):
    """Super Admin only — totals for the month plus the raw list of
    cancellations (each already carries managerName) so the caller can
    build a per-manager cancel/refund breakdown."""
    start, end = month_ist_utc_bounds(year, month)
    query = CheckinSession.query.filter(
        CheckinSession.check_in_time >= start,
        CheckinSession.check_in_time < end,
        CheckinSession.status != "cancelled",
    )
    checkins = _by_firm(query, CheckinSession, firm_id).all()
    play_revenue, cash, upi = _revenue_totals(checkins, start, end, firm_id=firm_id)
    events = _event_totals(start, end, firm_id=firm_id)

    cancellations = cancellations_in_range(start, end, firm_id=firm_id)
    refund_total = sum(float(row["refundAmount"]) for row in cancellations)

    return {
        "summary": {
            "totalBills": len(checkins),
            "totalRevenue": round(play_revenue + events["eventAmount"], 2),
            "cashCollection": round(cash + events["eventCash"], 2),
            "upiCollection": round(upi + events["eventUpi"], 2),
            "playRevenue": play_revenue,
            **events,
            "cancelledCount": len(cancellations),
            "refundTotal": round(refund_total, 2),
        },
        "cancellations": cancellations,
    }
