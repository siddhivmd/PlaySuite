"""Funkey Monkey — core: business-rule settings, and (below) the central
overview, families, ledger, reports, team, messages and audit endpoints."""
import json
import math
import re
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..fm_models import AuditLog, NotificationLog
from ..models import Customer, Firm
from ..security import firm_required, role_required
from ..services import fm_analytics, ledger
from ..services import fm_common as fm
from ..services.validation import has_markup_chars, is_full_name, is_valid_email

core_bp = Blueprint("core", __name__)

_SETTING_FIELDS = {
    # camelCase key: (attribute, type, min, max)
    "waiverRequired": ("waiver_required", bool, None, None),
    "waiverValidityDays": ("waiver_validity_days", int, 1, 3650),
    "waiverBeforeSale": ("waiver_before_sale", bool, None, None),
    "ticketValidityHours": ("ticket_validity_hours", int, 1, 72),
    "networkPassFee": ("network_pass_fee", int, 0, 100000),
    "playReportFee": ("play_report_fee", int, 0, 100000),
    "reentryAllowed": ("reentry_allowed", bool, None, None),
    "maxReentries": ("max_reentries", int, 0, 20),
    "playCapacity": ("play_capacity", int, 1, 5000),
    "staffDiscountLimitPercent": ("staff_discount_limit_percent", int, 0, 100),
    "partyDepositPercent": ("party_deposit_percent", int, 0, 100),
    "partyDepositMode": ("party_deposit_mode", str, 0, 10),
    "partyDepositAmount": ("party_deposit_amount", int, 0, 1000000),
    "partyHoldMinutes": ("party_hold_minutes", int, 2, 120),
    "partyMinDaysAhead": ("party_min_days_ahead", int, 0, 60),
    "partyMaxDaysAhead": ("party_max_days_ahead", int, 1, 730),
    "partyFreeCancelDays": ("party_free_cancel_days", int, 0, 365),
    "partyOpenTime": ("party_open_time", "time", None, None),
    "partyCloseTime": ("party_close_time", "time", None, None),
    "partySharedPerSlot": ("party_shared_per_slot", int, 1, 50),
    "posAllowTab": ("pos_allow_tab", bool, None, None),
    "posTabLimit": ("pos_tab_limit", int, 0, 100000),
    "posTabBlockOld": ("pos_tab_block_old", bool, None, None),
    "gateHoldUnpaidTab": ("gate_hold_unpaid_tab", bool, None, None),
    "upiVpa": ("upi_vpa", str, 0, 100),
    "upiPayeeName": ("upi_payee_name", str, 0, 100),
    "separateBills": ("separate_bills", bool, None, None),
    "gstin": ("gstin", str, 0, 20),
    "invoiceFooter": ("invoice_footer", str, 0, 300),
}
# What each setting is called on screen (Ticketing Setup, Party Setup →
# Rules), and its unit, for error messages: "Play arena capacity must be
# between 1 and 5000 kids", not "playCapacity must be between 1 and 5000".
_SETTING_LABELS = {
    "waiverRequired": ("Signed waiver required for entry", ""),
    "waiverValidityDays": ("Waiver validity", " days"),
    "ticketValidityHours": ("Unused ticket validity", " hours"),
    "networkPassFee": ("Network pass fee", " rupees per child"),
    "playReportFee": ("Play & nutrition report fee", " rupees"),
    "reentryAllowed": ("Allow re-entry", ""),
    "maxReentries": ("Re-entries per ticket", ""),
    "playCapacity": ("Play arena capacity", " children"),
    "staffDiscountLimitPercent": ("Reception discount limit", "%"),
    "partyDepositPercent": ("Deposit to confirm", "%"),
    "partyHoldMinutes": ("Slot hold while paying", " minutes"),
    "partyMinDaysAhead": ("Minimum notice", " days"),
    "partyMaxDaysAhead": ("Booking window", " days ahead"),
    "partyFreeCancelDays": ("Free cancellation", " days before"),
    "partyOpenTime": ("Party hours open", ""),
    "partyCloseTime": ("Party hours close", ""),
    "partySharedPerSlot": ("Shared parties per time slot", " parties"),
    "posAllowTab": ("Allow tabs at the POS", ""),
    "gstin": ("GSTIN", ""),
    "invoiceFooter": ("Invoice footer", ""),
}


@core_bp.route("/api/fm/settings", methods=["GET"])
@role_required(*fm.EVERYONE)
@firm_required
def get_settings():
    settings = fm.get_settings(g.firm_id)
    db.session.commit()
    return jsonify(settings.to_dict())


@core_bp.route("/api/fm/settings", methods=["PATCH"])
@role_required(*fm.MANAGERS, "party_manager")
@firm_required
def update_settings():
    data = request.get_json(silent=True) or {}
    # A Party Manager runs the booking rules and nothing else.
    if g.current_admin.role == "party_manager":
        others = [k for k in data if k in _SETTING_FIELDS and not k.startswith("party")]
        if others:
            return jsonify({"error": "Party managers can only change the party booking rules."}), 403
    settings = fm.get_settings(g.firm_id)
    # Everything is checked before anything is saved, so a refused request
    # changes nothing.
    clean = {}
    for key, value in data.items():
        if key not in _SETTING_FIELDS:
            continue
        attr, kind, lo, hi = _SETTING_FIELDS[key]
        label, unit = _SETTING_LABELS.get(key, (key, ""))
        if kind is bool:
            # A real true/false only: bool("false") is True.
            if not isinstance(value, bool):
                return jsonify({"error": f"{label} must be true or false."}), 400
        elif kind is int:
            # NaN / Infinity parse as JSON floats and int() can't take them.
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or (isinstance(value, float) and not (math.isfinite(value) and value.is_integer())):
                return jsonify({"error": f"{label} must be a whole number."}), 400
            value = int(value)
            if not lo <= value <= hi:
                return jsonify({"error": f"{label} must be between {lo} and {hi}{unit}."}), 400
        elif kind == "time":
            value = str(value or "").strip()
            if len(value) != 5 or value[2] != ":" or not (value[:2] + value[3:]).isdigit() \
                    or int(value[:2]) > 23 or int(value[3:]) > 59:
                return jsonify({"error": f"{label} must be a time in the format HH:MM, such as 10:00."}), 400
        else:
            value = str(value or "").strip()
            if len(value) > hi:
                return jsonify({"error": f"{label} must be {hi} characters or fewer."}), 400
            if key == "upiVpa" and value and not re.match(r"^[A-Za-z0-9._-]{2,100}@[A-Za-z][A-Za-z0-9.-]{1,60}$", value):
                return jsonify({"error": "Please enter the UPI ID in the form name@bank, for example funkeymonkey@hdfcbank."}), 400
            if key == "partyDepositMode" and value not in ("percent", "fixed"):
                return jsonify({"error": "Please choose whether the party deposit is a percentage or a fixed amount."}), 400
            if key == "upiPayeeName" and has_markup_chars(value):
                return jsonify({"error": "The name shown when paying cannot contain < or >."}), 400
        clean[key] = (attr, value)
    # Rules that only make sense together: with these the portal would offer
    # no bookable day (or slot) at all.
    final = {key: (clean[key][1] if key in clean else getattr(settings, attr))
             for key, (attr, _kind, _lo, _hi) in _SETTING_FIELDS.items()}
    sent = set(clean)
    if sent & {"partyMinDaysAhead", "partyMaxDaysAhead"} and final["partyMinDaysAhead"] > final["partyMaxDaysAhead"]:
        return jsonify({"error": f"Minimum notice ({final['partyMinDaysAhead']} days) cannot be more than the "
                                 f"booking window ({final['partyMaxDaysAhead']} days ahead)."}), 400
    if sent & {"partyOpenTime", "partyCloseTime"} and final["partyOpenTime"] >= final["partyCloseTime"]:
        return jsonify({"error": f"Party hours must close after they open (open {final['partyOpenTime']}, "
                                 f"close {final['partyCloseTime']})."}), 400
    changed = {}
    for key, (attr, value) in clean.items():
        if getattr(settings, attr) != value:
            changed[key] = {"from": getattr(settings, attr), "to": value}
            setattr(settings, attr, value)
    if changed:
        fm.audit("settings.update", "fm_settings", settings.id, changes=changed)
    db.session.commit()
    return jsonify(settings.to_dict())


# ───────────────────────── overview, ledger, reports ─────────────────────

# Dates the money screens can be asked about. 0001-01-01 or 9999-12-31 used
# to parse fine and then overflow the IST -> UTC arithmetic into a 500; the
# same 2000-2099 window as ledger's own date checks.
EARLIEST_YEAR, LATEST_YEAR = 2000, 2099
DATE_ERROR = f"Please choose a valid date (YYYY-MM-DD) between {EARLIEST_YEAR} and {LATEST_YEAR}."
RANGE_DATE_ERROR = (f"Please choose valid From and To dates (YYYY-MM-DD) between {EARLIEST_YEAR} "
                    f"and {LATEST_YEAR}.")


def _parse_day(value, default=None):
    """The date in ``value``, ``default`` when it is empty, or None when it is
    not a real date in the years the screens cover (the caller answers 400)."""
    if not value:
        return default
    if not isinstance(value, str):
        return None
    try:
        day = datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None
    return day if EARLIEST_YEAR <= day.year <= LATEST_YEAR else None


def _range_args():
    today = fm.ist_today()
    day_to = _parse_day(request.args.get("to"), today)
    day_from = _parse_day(request.args.get("from"), (day_to or today) - timedelta(days=6))
    if day_from is None or day_to is None:
        return None, None, (jsonify({"error": RANGE_DATE_ERROR}), 400)
    if day_from > day_to:
        return None, None, (jsonify({"error": "The From date must be on or before the To date."}), 400)
    if (day_to - day_from).days > 366:
        return None, None, (jsonify({"error": "Please choose a date range of one year or less."}), 400)
    return day_from, day_to, None


def _all_centres():
    """``?scope=all``: the Admin's combined view of every centre. Anyone else,
    or no scope, gets one branch (and a 400 if none is chosen)."""
    if request.args.get("scope") == "all":
        if g.current_admin.role != "super_admin":
            return None, (jsonify({"error": "Only the Admin can see all centres together."}), 403)
        return True, None
    if g.firm_id is None:
        from ..security import NO_FIRM_SELECTED
        return None, (jsonify({"error": NO_FIRM_SELECTED}), 400)
    return False, None


@core_bp.route("/api/fm/overview", methods=["GET"])
@role_required(*fm.FINANCE, firm_optional=True)
def overview():
    day = _parse_day(request.args.get("date"), fm.ist_today())
    if day is None:
        return jsonify({"error": DATE_ERROR}), 400
    everywhere, refused = _all_centres()
    if refused:
        return refused
    if everywhere:
        from ..services.combined import combine
        return jsonify(combine(lambda firm_id: fm_analytics.overview(firm_id, day)))
    data = fm_analytics.overview(g.firm_id, day)
    # The Accountant sees party money here but has no Party Bookings access
    # (test plan §8): only what the Upcoming parties table shows, never the
    # phone, email, notes, child's age or the family's pay-link token.
    if g.current_admin.role not in fm.PARTY_VIEW:
        keep = ("id", "bookingNumber", "status", "roomName", "partyDate", "startTime", "endTime",
                "packageName", "themeName", "kidsCount", "birthdayChild", "customerId", "parentName",
                "total", "amountPaid", "balanceDue")
        data["upcoming"] = [{k: b.get(k) for k in keep} for b in data["upcoming"]]
    firm = db.session.get(Firm, g.firm_id)
    data["branch"] = {"name": firm.name, "code": firm.code} if firm else None
    return jsonify(data)


@core_bp.route("/api/fm/reports", methods=["GET"])
@role_required(*fm.FINANCE, firm_optional=True)
def reports():
    day_from, day_to, error = _range_args()
    if error:
        return error
    everywhere, refused = _all_centres()
    if refused:
        return refused
    if everywhere:
        from ..services.combined import combine
        return jsonify(combine(lambda firm_id: fm_analytics.reports(firm_id, day_from, day_to)))
    return jsonify(fm_analytics.reports(g.firm_id, day_from, day_to))


@core_bp.route("/api/fm/transactions", methods=["GET"])
@role_required(*fm.FINANCE)
@firm_required
def transactions():
    day_from, day_to, error = _range_args()
    if error:
        return error
    start, end = ledger.ist_bounds(day_from, day_to)
    rows = ledger.entries(g.firm_id, start, end)
    module = request.args.get("module")
    if module:
        rows = [r for r in rows if r["module"] == module]
    method = request.args.get("method")
    if method:
        rows = [r for r in rows if r["byMethod"].get(method)]
    kind = request.args.get("kind")
    if kind in ("payment", "refund"):
        rows = [r for r in rows if r["kind"] == kind]
    q = (request.args.get("q") or "").strip().lower()
    if q:
        rows = [r for r in rows if q in (r["reference"] or "").lower() or q in (r["customerName"] or "").lower()
                or q in (r["phone"] or "") or q in (r["description"] or "").lower()]
    return jsonify({"from": day_from.isoformat(), "to": day_to.isoformat(),
                    "rows": rows, "totals": ledger.totals(rows)})


@core_bp.route("/api/fm/cash-reconciliation", methods=["GET"])
@role_required(*fm.FINANCE)
@firm_required
def cash_reconciliation():
    """Expected takings per method for one day, and the counts saved for it."""
    # 0001-01-01 used to overflow (a 500): the same 2000-2099 check and
    # message as the other money screens (_parse_day).
    day = _parse_day(request.args.get("date"), fm.ist_today())
    if day is None:
        return jsonify({"error": DATE_ERROR}), 400
    start, end = ledger.ist_bounds(day, day)
    t = ledger.totals(ledger.entries(g.firm_id, start, end))
    saved = (AuditLog.query.filter_by(firm_id=g.firm_id, action="cash.reconcile", entity_type="day")
             .order_by(AuditLog.created_at.desc()).all())
    counts = [r.to_dict() for r in saved if json.loads(r.details_json or "{}").get("date") == day.isoformat()]
    return jsonify({"date": day.isoformat(), "expected": t["byMethod"], "net": t["net"], "counts": counts})


# The most a day's count can be for one method: well above any real day's
# takings, low enough that a slipped key (1e12) is caught.
MAX_COUNTED = 10_000_000


@core_bp.route("/api/fm/cash-reconciliation", methods=["POST"])
@role_required(*fm.FINANCE)
@firm_required
def save_cash_count():
    data = request.get_json(silent=True) or {}
    try:
        day = fm.parse_ist_day(data.get("date"), fm.ist_today())
    except fm.FmError as exc:
        return jsonify({"error": exc.message}), exc.status
    if day > fm.ist_today():
        return jsonify({"error": "Takings cannot be counted for a future date. Please choose today or an earlier date."}), 400
    counted = data.get("counted") or {}
    if not isinstance(counted, dict):
        return jsonify({"error": "Please enter at least one counted amount."}), 400
    clean = {}
    for method in ("cash", "upi", "card", "online"):
        value = counted.get(method)
        if value in (None, ""):
            continue
        # NaN and Infinity passed the old "< 0" test and were saved -- NaN
        # then broke the day's reconciliation page and made the audit JSON
        # invalid. Both fail the range test below (any comparison with NaN
        # is false).
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_COUNTED:
            label = {"upi": "UPI"}.get(method, method)
            return jsonify({"error": f"The counted {label} amount must be between ₹0 and ₹{MAX_COUNTED:,}."}), 400
        clean[method] = round(float(value), 2)
    if not clean:
        return jsonify({"error": "Please enter at least one counted amount."}), 400
    start, end = ledger.ist_bounds(day, day)
    expected = ledger.totals(ledger.entries(g.firm_id, start, end))["byMethod"]
    variance = {m: round(v - expected.get(m, 0.0), 2) for m, v in clean.items()}
    note = (data.get("note") or "").strip()[:300]
    fm.audit("cash.reconcile", "day", None, date=day.isoformat(), counted=clean,
             expected={m: expected.get(m, 0.0) for m in clean}, variance=variance, note=note)
    db.session.commit()
    return jsonify({"date": day.isoformat(), "counted": clean, "variance": variance}), 201


# ─────────────────────────────── families ────────────────────────────────

@core_bp.route("/api/fm/families", methods=["GET"])
@role_required(*fm.CUSTOMER_VIEW)
@firm_required
def families():
    return jsonify(fm_analytics.search_families(g.firm_id, request.args.get("q")))


@core_bp.route("/api/fm/families/<int:customer_id>", methods=["GET"])
@role_required(*fm.CUSTOMER_VIEW)
@firm_required
def family(customer_id):
    data = fm_analytics.family_profile(g.firm_id, customer_id)
    if data is None:
        return jsonify({"error": "This family could not be found. Please search for the family again."}), 404
    return jsonify(data)


@core_bp.route("/api/fm/families/<int:customer_id>", methods=["PATCH"])
@role_required(*fm.RECEPTION)
@firm_required
def update_family(customer_id):
    customer = db.session.get(Customer, customer_id)
    if customer is None:
        return jsonify({"error": "This family could not be found. Please search for the family again."}), 404
    data = request.get_json(silent=True) or {}
    changes = {}
    if "name" in data:
        name = (data.get("name") or "").strip()
        if name and (not is_full_name(name) or has_markup_chars(name)):
            return jsonify({"error": "Please enter a valid parent's name."}), 400
        changes["name"] = name
    if "email" in data:
        email = (data.get("email") or "").strip()
        if email and not is_valid_email(email):
            return jsonify({"error": "Please enter a valid email address."}), 400
        changes["email"] = email
    for key, value in changes.items():
        setattr(customer, key, value)
    if changes:
        fm.audit("family.update", "customer", customer.id, fields=list(changes))
    db.session.commit()
    return jsonify(customer.to_dict())


# ─────────────────────────── messages, audit, roles ──────────────────────

@core_bp.route("/api/fm/messages", methods=["GET"])
@role_required(*fm.MANAGERS)
@firm_required
def messages():
    rows = (NotificationLog.query
            .filter((NotificationLog.firm_id == g.firm_id) | (NotificationLog.firm_id.is_(None)))
            .order_by(NotificationLog.created_at.desc()).limit(300).all())
    return jsonify([r.to_dict() for r in rows])


@core_bp.route("/api/fm/audit", methods=["GET"])
@role_required(*fm.MANAGERS)
@firm_required
def audit_log():
    q = AuditLog.query.filter((AuditLog.firm_id == g.firm_id) | (AuditLog.firm_id.is_(None)))
    action = (request.args.get("action") or "").strip()
    if action:
        q = q.filter(AuditLog.action.like(f"{action}%"))
    rows = q.order_by(AuditLog.created_at.desc()).limit(500).all()
    return jsonify([r.to_dict() for r in rows])


@core_bp.route("/api/fm/roles", methods=["GET"])
@role_required(*fm.EVERYONE, firm_optional=True)
def roles():
    return jsonify({"labels": fm.ROLE_LABELS})
