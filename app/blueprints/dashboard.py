"""Read-only "today" analytics endpoints backing the Manager Daily Summary
/ Daily Income Report, the Super Admin dashboard, Frequently Visited
Customers, and Daily Cancelled Bills. All aggregation logic lives in
services.analytics — these routes are thin role-gated wrappers.

Each one passes ``g.firm_id`` straight through, so a manager sees their own
zone and a super admin sees whichever zone they have selected — or the whole
chain consolidated, if they haven't selected one.
"""
from datetime import datetime

from flask import Blueprint, g, jsonify, request

from ..security import role_required
from ..services import analytics

dashboard_bp = Blueprint("dashboard", __name__, url_prefix="/api/dashboard")


def _date_problem(date_str):
    """Why ``date_str`` can't be reported on, or None. A date in the wrong
    shape and one far outside the years on record (0001-01-01) both get a
    400 here; the second used to overflow into a 500 further down."""
    try:
        day = datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return "Please enter the date in the format YYYY-MM-DD."
    try:
        analytics.check_year(day.year)
    except ValueError as exc:
        return str(exc)
    return None


@dashboard_bp.route("/manager-summary", methods=["GET"])
@role_required("super_admin", "manager")
def manager_summary():
    """Today's Daily Summary (item 4) and Daily Income Report (item 12).
    Scoped to the active branch — every role sees the same whole-firm
    totals, not just what they personally processed.

    ``date`` (YYYY-MM-DD) backs the page's ←/→ date navigation; omitted,
    this is today, exactly as before that existed.
    """
    date_str = request.args.get("date")
    if date_str:
        problem = _date_problem(date_str)
        if problem:
            return jsonify({"error": problem}), 400
    return jsonify(analytics.todays_summary(firm_id=g.firm_id, date_str=date_str))


@dashboard_bp.route("/super-admin-summary", methods=["GET"])
@role_required("super_admin")
def super_admin_summary():
    return jsonify(analytics.todays_super_admin_stats(firm_id=g.firm_id))


@dashboard_bp.route("/frequent-customers", methods=["GET"])
@role_required("super_admin")
def frequent_customers():
    return jsonify(analytics.frequent_customers(firm_id=g.firm_id))


@dashboard_bp.route("/cancellations-today", methods=["GET"])
@role_required("super_admin", "manager")
def cancellations_today():
    """Returns cancellations for the given IST date (or 'all' for all cancellations, or today if omitted).

    The Cancelled Bills screen passes ``all=true`` when its own date picker
    is empty — that screen already has a calendar to narrow down to one day,
    so there's no reason its default view should be limited to today. The
    Daily Summary calls this with neither param and always means today.
    Scoped to the current firm only — every role within that firm sees every
    cancellation processed there, not just their own.

    ``date`` accepts the two words ``all`` and ``today`` as well as a real
    date, which is what ``analytics.todays_cancellations`` has always
    understood. That was half-wired: this route skipped the strict date
    validation for those two words and then fell through to the today-only
    branch regardless, so ``?date=all`` quietly answered with *today's* rows
    while claiming to be every cancellation on record. A wrong answer that
    looks like a right one is the one failure mode a money report must not
    have, so the words are now passed through to the branch that means them.
    """
    date_str = request.args.get("date")
    requested = (date_str or "").strip().lower()

    if requested and requested not in ("all", "today"):
        problem = _date_problem(date_str)
        if problem:
            return jsonify({"error": problem}), 400
        return jsonify(analytics.todays_cancellations(date_str=date_str, firm_id=g.firm_id))

    if requested == "all" or request.args.get("all") == "true":
        return jsonify(analytics.all_cancellations(firm_id=g.firm_id))

    # `?date=today`, `?date=` or no parameters at all — the Daily Summary's meaning.
    return jsonify(analytics.todays_cancellations(firm_id=g.firm_id))


@dashboard_bp.route("/cancellations-latest", methods=["GET"])
@role_required("super_admin", "manager")
def cancellations_latest():
    """The Dashboard's cancelled-bills widget: the most recent cancellations
    regardless of date, newest first, scoped to the current firm — distinct
    from cancellations_today above, which the full date-picker browser still
    uses."""
    limit = request.args.get("limit", type=int) or 3
    return jsonify(analytics.latest_cancellations(firm_id=g.firm_id, limit=limit))


@dashboard_bp.route("/monthly-report", methods=["GET"])
@role_required("super_admin")
def monthly_report():
    now_ist = datetime.utcnow() + analytics.IST_OFFSET
    year = request.args.get("year", type=int) or now_ist.year
    month = request.args.get("month", type=int) or now_ist.month
    if month < 1 or month > 12:
        return jsonify({"error": "Please choose a month between 1 and 12."}), 400
    # year=-1 or 99999 used to reach datetime() and come back as a 500.
    if not analytics.EARLIEST_YEAR <= year <= analytics.LATEST_YEAR:
        return jsonify({"error": f"Please choose a year between {analytics.EARLIEST_YEAR} and {analytics.LATEST_YEAR}."}), 400
    return jsonify(analytics.monthly_report(year, month, firm_id=g.firm_id))
