"""Offline mode: the Android app's outbox and its offline cache.

``POST /api/sync/action`` takes one action reception took -- a check-in, a new
family checked in, socks added, an extension, a check-out, a gift corrected --
possibly recorded hours ago with no internet, and applies it through the same
services.visits code the ordinary endpoints use. ``GET /api/sync/bootstrap``
is everything the app keeps on the phone to work offline.

The rules (OFFLINE-MODE-PLAN.md, "Server changes" and "Billing rules"):

* **Every action has the app's own id** (``clientId``). The first result is
  stored with the action's own changes, in one transaction (models.ClientAction),
  and a repeat gets that result back with ``"replayed": true`` instead of
  acting twice.
* **The time is when it happened** (``happenedAt``), not when it synced: it
  becomes the check-in / check-out time and decides package expiry and the
  extension cutoff. Bill and invoice numbers are still minted now.
* **The money in the drawer is the truth.** Offline, what reception collected
  is recorded as the bill; where it differs from the server's own price, the
  difference is flagged on the visit (sync_note), never rewritten. Online
  (``offline: false``) a figure that no longer holds is refused, like
  ``expectedAmount`` on the ordinary check-in.

Only for zones with the new features switched on (services.features).
docs/OFFLINE_SYNC_API.md is the contract the app codes against.
"""
import json
import uuid
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import CheckinSession, Child, ClientAction, Customer, Firm, PackagePurchase, to_iso_utc
from ..security import NO_FIRM_SELECTED, get_scoped, role_required
from ..services import inventory, packages, payments, visits
from ..services.analytics import ist_today_utc_bounds
from ..services.billing import parse_socks_quantity, parse_socks_sizes
from ..services.defaults import get_or_create_system_config
from ..services.features import NOT_ENABLED, new_features_enabled
from ..services.validation import (
    has_markup_chars,
    is_full_name,
    is_lookup_phone,
    alt_phone_error,
    is_valid_phone,
    markup_chars_error,
    normalize_name,
    parse_optional_kid_details,
)
from ..services.visits import KidLine, SyncStamp, VisitError
from .checkins import parse_gift_change

sync_bp = Blueprint("sync", __name__, url_prefix="/api/sync")

DEVICE_HEADER = "X-Device-Id"
DEVICE_ID_MAX_LENGTH = 64
# A phone's clock is corrected against server time, but not to the second.
FUTURE_TOLERANCE = timedelta(minutes=2)
# How far before the visit's check-in a later action may claim to be, for the
# same reason; anything inside it is treated as happening at check-in.
BEFORE_CHECKIN_TOLERANCE = timedelta(minutes=2)
# Accepted, but flagged for a Manager.
LATE_AFTER = timedelta(hours=24)
# Refused: offline login lasts 7 days, so nothing genuine is older.
MAX_AGE = timedelta(days=7)
# An online send (offline: false) is reception at the counter right now; a
# time further from the server's than this would let it backdate past the
# extension cutoff or into a closed day.
LIVE_WINDOW = timedelta(minutes=10)
# client_actions only has to outlive the app's retries; older rows go.
ACTION_RETENTION = timedelta(days=60)
PURGE_BATCH = 500
# The families the offline cache keeps for lookup.
FAMILY_WINDOW_DAYS = 90
NOTES_MAX_LENGTH = 500

ACTION_TYPES = ("checkin", "register_and_checkin", "add_socks", "extend", "checkout", "change_gift")

# Codes the app may simply send again later. Everything else is permanent:
# sending the same action again will get the same answer, so it belongs on
# the Sync problems list.
RETRYABLE_CODES = {"IN_PROGRESS", "NOT_ENABLED", "NO_FIRM_SELECTED"}

LABELS = {
    "checkin": "Check-in",
    "register_and_checkin": "Check-in",
    "add_socks": "Add socks",
    "extend": "Extension",
    "checkout": "Check-out",
    "change_gift": "Gift change",
}


def _error(status, message, code="INVALID_REQUEST", **extra):
    body = {"error": message, "code": code, "retryable": code in RETRYABLE_CODES, **extra}
    return jsonify(body), status


def _refused(exc):
    body = exc.body(with_code=True)
    body["retryable"] = exc.code in RETRYABLE_CODES
    return jsonify(body), exc.status


class _BadRequest(Exception):
    def __init__(self, message, code="INVALID_REQUEST", status=400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class _Replay(Exception):
    def __init__(self, row):
        super().__init__(row.client_id)
        self.row = row


# ---------------------------------------------------------------- the ledger

class _Ledger:
    """The ClientAction row for this request, written inside the action's own
    transaction (services.visits calls ``start`` first thing in each attempt
    and ``finish`` just before commit).

    Inserting it first makes it a lock as well as a record: on MySQL a second
    worker inserting the same client_id waits on the unique index until the
    first commits, then fails with IntegrityError; services.visits rolls back
    and calls ``on_conflict``, which finds the winner's stored result and
    raises _Replay so this request answers with it."""

    def __init__(self, client_id, action_type, render):
        self.client_id = client_id
        self.action_type = action_type
        self.render = render
        self.row = None
        self.body = None
        self.status = None

    def start(self):
        self.row = ClientAction(
            firm_id=g.firm_id,
            client_id=self.client_id,
            action_type=self.action_type,
            created_by_id=g.current_admin.id,
        )
        db.session.add(self.row)
        db.session.flush()

    def finish(self, result):
        self.status, self.body, checkin_id = self.render(result)
        self.row.status_code = self.status
        self.row.checkin_id = checkin_id
        self.row.response_json = json.dumps(self.body)

    def on_conflict(self):
        winner = _find_action(self.client_id)
        if winner is not None and winner.status_code is not None:
            raise _Replay(winner)

    def restore(self, body):
        """Updates the stored result after post-commit work changed what the
        action returns (a checkout's WhatsApp receipt). Best-effort: the
        action itself has landed whatever happens here."""
        if body == self.body or self.row is None:
            return
        try:
            row = _find_action(self.client_id)
            if row is not None:
                row.response_json = json.dumps(body)
                db.session.commit()
                self.body = body
        except Exception:  # noqa: BLE001
            db.session.rollback()


def _find_action(client_id):
    return ClientAction.query.filter_by(client_id=client_id).first()


def _replay(row, action_type):
    if row.firm_id != g.firm_id or row.action_type != action_type:
        return _error(409, "This clientId has already been used for a different action.", code="CLIENT_ID_REUSED")
    body = json.loads(row.response_json or "{}")
    body["replayed"] = True
    return jsonify(body), row.status_code


# ---------------------------------------------------------------- parsing

def _uuid(value, field):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 64:
        raise _BadRequest(f"The {field} must be a UUID string.")
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError:
        raise _BadRequest(f"The {field} must be a UUID string.")


def _parse_time(value):
    """ISO-8601 in UTC: ``2026-10-09T10:15:00Z``, with or without fractional
    seconds, or with an explicit offset (converted to UTC). Naive UTC back."""
    if not isinstance(value, str) or not value.strip():
        raise _BadRequest("The happenedAt time is required (ISO-8601, UTC).")
    text = value.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise _BadRequest("The happenedAt time must be an ISO-8601 date-time in UTC.")
    if parsed.tzinfo is not None:
        parsed = (parsed - parsed.utcoffset()).replace(tzinfo=None)
    return parsed


def _number(value, field, required=True):
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _BadRequest(f"The {field} must be a number.")
    if value < 0:
        raise _BadRequest(f"The {field} cannot be negative.")
    return float(value)


def _int(value, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise _BadRequest(f"The {field} must be a whole number.")
    return value


def _dict(value, field, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, dict):
        raise _BadRequest(f"The {field} must be an object.")
    return value


def _list(value, field):
    if value is None:
        return []
    if not isinstance(value, list):
        raise _BadRequest(f"The {field} must be a list.")
    return value


def _payment_method(payload, default):
    raw = payload.get("paymentMethod")
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        raise _BadRequest(payments.ERROR)
    method = raw.strip().lower()
    if method not in visits.PAYMENT_METHODS:
        raise _BadRequest(payments.ERROR)
    return method


def _upi_amount(payload):
    """The UPI part of a Cash + UPI payment (``upiAmount``), or None."""
    try:
        return payments.read_upi_amount(payload)
    except payments.SplitAmountError as exc:
        raise _BadRequest(str(exc))


def _late_note(action_type, at, now):
    if now - at <= LATE_AFTER:
        return None
    late_hours = int((now - at).total_seconds() // 3600)
    return f"{LABELS[action_type]} synced {late_hours} hours after it happened"


# ---------------------------------------------------------------- the endpoint

@sync_bp.route("/action", methods=["POST"])
@role_required("super_admin", "manager", "staff", firm_optional=True)
def sync_action():
    if g.firm_id is None:
        return _error(400, NO_FIRM_SELECTED, code="NO_FIRM_SELECTED")
    if not new_features_enabled(g.firm_id):
        return _error(403, NOT_ENABLED, code="NOT_ENABLED")

    data = request.get_json(silent=True)
    try:
        if not isinstance(data, dict):
            raise _BadRequest("The request body must be a JSON object.")
        client_id = _uuid(data.get("clientId"), "clientId")
        action_type = data.get("type")
        if action_type not in ACTION_TYPES:
            raise _BadRequest(f"The type must be one of: {', '.join(ACTION_TYPES)}.")
        at = _parse_time(data.get("happenedAt"))
        offline = data.get("offline", False)
        if not isinstance(offline, bool):
            raise _BadRequest("The offline flag must be true or false.")
        payload = _dict(data.get("payload"), "payload")
        device_id = (request.headers.get(DEVICE_HEADER) or "").strip() or None
        if device_id and len(device_id) > DEVICE_ID_MAX_LENGTH:
            raise _BadRequest(f"The {DEVICE_HEADER} header must be {DEVICE_ID_MAX_LENGTH} characters or fewer.")
    except _BadRequest as exc:
        return _error(exc.status, exc.message, code=exc.code)

    existing = _find_action(client_id)
    if existing is not None:
        return _replay(existing, action_type)

    now = datetime.utcnow()
    if at > now + FUTURE_TOLERANCE:
        return _error(400, "This action is dated in the future. Please check the phone's date and time.",
                      code="HAPPENED_IN_FUTURE", serverTime=to_iso_utc(now))
    if at < now - MAX_AGE:
        return _error(400, "This action happened more than 7 days ago, so it can no longer be synced.", code="TOO_OLD",
                      serverTime=to_iso_utc(now))
    if not offline and at < now - LIVE_WINDOW:
        return _error(
            400, "An online action must be within 10 minutes of the server's time. "
                 "Please send it as an offline action.", code="NOT_LIVE", serverTime=to_iso_utc(now),
        )

    sync = SyncStamp(now=now, offline=offline, device_id=device_id,
                     late_note=_late_note(action_type, at, now))
    handler = _HANDLERS[action_type]
    try:
        status, body = handler(client_id, action_type, at, payload, sync)
    except (_BadRequest, VisitError) as exc:
        db.session.rollback()
        # A copy of this very action may have landed on another worker after
        # the look-up above -- and then made this one look like a conflict
        # with itself ("already inside", "already checked out"). Its result is
        # the answer, not the refusal.
        winner = _find_action(client_id)
        if winner is not None and winner.status_code is not None:
            return _replay(winner, action_type)
        if isinstance(exc, _BadRequest):
            return _error(exc.status, exc.message, code=exc.code)
        return _refused(exc)
    except _Replay as exc:
        db.session.rollback()
        return _replay(exc.row, action_type)
    except IntegrityError:
        db.session.rollback()
        winner = _find_action(client_id)
        if winner is not None and winner.status_code is not None:
            return _replay(winner, action_type)
        return _error(409, "This action is already being processed. Please send it again shortly.", code="IN_PROGRESS")
    return jsonify(body), status


def _ok_body(client_id, action_type, sync, **fields):
    flags = ([sync.late_note] if sync.late_note else []) + list(sync.notes)
    return {"replayed": False, "clientId": client_id, "type": action_type, **fields, "flags": flags}


# ---------------------------------------------------------------- check-in

def _parse_checkin_common(payload, offline):
    planned_duration = payload.get("plannedDuration")
    if isinstance(planned_duration, bool) or planned_duration not in (30, 60):
        raise _BadRequest("Please choose a play time of 30 or 60 minutes.")
    payment_method = _payment_method(payload, "cash")
    notes = payload.get("notes") or ""
    if not isinstance(notes, str):
        raise _BadRequest("The notes must be text.")
    notes = notes.strip()
    if len(notes) > NOTES_MAX_LENGTH:
        raise _BadRequest(f"The notes must be {NOTES_MAX_LENGTH} characters or fewer.")
    if has_markup_chars(notes):
        raise _BadRequest(markup_chars_error("Note"))
    socks_quantity, socks_error = parse_socks_quantity(payload.get("socksQuantity"))
    if socks_error:
        raise _BadRequest(socks_error)
    socks_sizes, socks_error = parse_socks_sizes(payload.get("socksSizes"), socks_quantity)
    if socks_error:
        raise _BadRequest(socks_error)
    use_package = payload.get("usePackage") is True
    collected = _dict(payload.get("collected"), "collected", required=offline)
    return {
        "planned_duration": planned_duration,
        "payment_method": payment_method,
        "upi_amount": _upi_amount(payload),
        "notes": notes,
        "socks_quantity": socks_quantity,
        "socks_sizes": socks_sizes,
        "use_package": use_package,
        "collected": collected,
    }


def _kid_plan(kid, field):
    """A kid entry's own plannedDuration, or None to use the booking's."""
    plan = kid.get("plannedDuration")
    if plan is None:
        return None
    if isinstance(plan, bool) or plan not in (30, 60):
        raise _BadRequest(f"The {field} must be 30 or 60 minutes.")
    return plan


def _kid_lines(visit_client_ids, common, offline, plans=None):
    """One KidLine per kid being checked in, in the order given, with what
    was collected for each (offline). Also returns the socks amount collected
    and the total the server must match online. ``plans`` is each kid's own
    plannedDuration (None for the booking's), in the same order."""
    if len(set(visit_client_ids)) != len(visit_client_ids):
        raise _BadRequest("Each child needs their own visitClientId.")
    collected = common["collected"]
    plans = [p or common["planned_duration"] for p in (plans or [None] * len(visit_client_ids))]
    lines = [KidLine(visit_client_id=v, planned_duration=p) for v, p in zip(visit_client_ids, plans)]
    if collected is None:
        return lines, None, None

    total = _number(collected.get("total"), "collected.total")
    if not offline:
        return lines, None, total

    planned = {line.visit_client_id: line.planned_duration for line in lines}
    by_id = {}
    for entry in _list(collected.get("perKid"), "collected.perKid"):
        entry = _dict(entry, "collected.perKid[]")
        vcid = _uuid(entry.get("visitClientId"), "collected.perKid[].visitClientId")
        if vcid in by_id:
            raise _BadRequest("The collected.perKid list has the same visitClientId twice.")
        fee = _number(entry.get("fee"), "collected.perKid[].fee")
        minutes = entry.get("packageMinutes", 0)
        minutes = _int(minutes if minutes is not None else 0, "collected.perKid[].packageMinutes")
        if minutes < 0 or minutes % packages.BLOCK_MINUTES or minutes > planned.get(vcid, 60):
            raise _BadRequest("The collected.perKid[].packageMinutes must be 0, 30 or 60, and no more than the plannedDuration.")
        by_id[vcid] = (fee, minutes)
    if set(by_id) != set(visit_client_ids):
        raise _BadRequest("The collected.perKid list must include every child being checked in, by visitClientId.")
    for line in lines:
        line.fee, line.package_minutes = by_id[line.visit_client_id]

    socks_amount = _number(collected.get("socksAmount", 0) or 0, "collected.socksAmount")
    if not common["socks_quantity"] and socks_amount:
        raise _BadRequest("The collected.socksAmount must be 0 when the socksQuantity is 0.")
    if abs(sum(line.fee for line in lines) + socks_amount - total) > 0.005:
        raise _BadRequest("The collected.total must equal the perKid fees plus the socksAmount.")
    return lines, socks_amount, total


def _check_visit_client_ids_free(visit_client_ids):
    taken = CheckinSession.query.filter(CheckinSession.client_id.in_(visit_client_ids)).first()
    if taken is not None:
        raise VisitError(
            409, "A visitClientId in this check-in has already been used for another visit.",
            code="VISIT_CLIENT_ID_REUSED", checkinId=taken.id if taken.firm_id == g.firm_id else None,
        )


def _visits_rendered(created):
    return [
        {"visitClientId": c.client_id, "checkinId": c.id, "childId": c.child_id}
        for c in created
    ]


def _run_checkin(client_id, action_type, at, sync, common, lines, socks_collected, total,
                 participants, extra_fields=lambda: {}):
    firm = db.session.get(Firm, g.firm_id)
    if not firm:
        raise VisitError(404, "This branch could not be found. Please select a branch and try again.", code="FIRM_NOT_FOUND")
    _check_visit_client_ids_free([line.visit_client_id for line in lines])

    def render(created):
        body = _ok_body(
            client_id, action_type, sync,
            **extra_fields(),
            checkins=[c.to_dict() for c in created],
            visits=_visits_rendered(created),
        )
        return 201, body, created[0].id if created else None

    ledger = _Ledger(client_id, action_type, render)
    visits.check_in(
        firm,
        g.current_admin,
        participants=participants,
        planned_duration=common["planned_duration"],
        payment_method=common["payment_method"],
        upi_amount=common["upi_amount"],
        notes=common["notes"],
        socks_quantity=common["socks_quantity"],
        socks_sizes=common["socks_sizes"],
        use_package=common["use_package"],
        planned_durations=[line.planned_duration for line in lines],
        at=at,
        expected_amount=None if sync.offline else total,
        lines=lines,
        socks_collected=socks_collected,
        sync=sync,
        hooks=ledger,
    )
    return ledger.status, ledger.body


def _handle_checkin(client_id, action_type, at, payload, sync):
    common = _parse_checkin_common(payload, sync.offline)
    customer_id = payload.get("customerId")
    if isinstance(customer_id, bool) or not isinstance(customer_id, int):
        raise _BadRequest("The customerId is required.")
    kids = [_dict(k, "kids[]") for k in _list(payload.get("kids"), "kids")]
    if not kids:
        raise _BadRequest("The kids list must include at least one child.")
    child_ids = [_int(k.get("childId"), "kids[].childId") for k in kids]
    if len(set(child_ids)) != len(child_ids):
        raise _BadRequest("The same child is listed twice.")
    vcids = [_uuid(k.get("visitClientId"), "kids[].visitClientId") for k in kids]
    plans = [_kid_plan(k, "kids[].plannedDuration") for k in kids]
    lines, socks_collected, total = _kid_lines(vcids, common, sync.offline, plans)

    customer = db.session.get(Customer, customer_id)
    if not customer:
        raise VisitError(400, "The customerId does not match an existing family.", code="CUSTOMER_NOT_FOUND")
    firm = db.session.get(Firm, g.firm_id)
    children = []
    for child_id in child_ids:
        child = db.session.get(Child, child_id)
        if not child or child.parent_id != customer.id:
            raise VisitError(400, "One of the selected children could not be found.", code="KID_NOT_FOUND")
        conflict = visits.open_session_error(child, firm)
        if conflict:
            raise conflict
        children.append(child)

    return _run_checkin(
        client_id, action_type, at, sync, common, lines, socks_collected, total,
        participants=lambda: (customer, children),
    )


# ---------------------------------------------------------------- new family + check-in

def _parse_new_kid(kid):
    name = kid.get("name")
    name = name.strip() if isinstance(name, str) else ""
    gender = kid.get("gender")
    gender = gender.strip() if isinstance(gender, str) else ""
    dob = kid.get("dob")
    dob = dob.strip() if isinstance(dob, str) else ""
    # The same checks and messages as POST /api/children.
    if not is_full_name(name):
        raise _BadRequest("Please enter the child's name.")
    gender, dob_date, error = parse_optional_kid_details(gender, dob)
    if error:
        raise _BadRequest(error)
    vcid = kid.get("visitClientId")
    vcid = _uuid(vcid, "newKids[].visitClientId") if vcid is not None else None
    local_id = kid.get("localId")
    if local_id is not None and (not isinstance(local_id, str) or len(local_id) > 64):
        raise _BadRequest("The newKids[].localId must be text of 64 characters or fewer.")
    return {
        "name": name, "gender": gender, "dob": dob_date, "visit_client_id": vcid, "local_id": local_id,
        "planned_duration": _kid_plan(kid, "newKids[].plannedDuration"),
    }


def _find_or_create_kid(customer, kid, firm_id):
    """The kid as POST /api/children would leave it, except that a kid already
    registered under this number with the same name, DOB and gender (the same
    family registered on two phones offline) is reused rather than refused."""
    existing = Child.query.filter(
        Child.parent_id == customer.id,
        db.func.lower(Child.name) == kid["name"].lower(),
        Child.dob == kid["dob"],
        Child.gender == kid["gender"],
    ).first()
    if existing:
        return existing, False
    family_known_to_firm = db.session.query(CheckinSession.id).filter(
        CheckinSession.customer_id == customer.id,
        CheckinSession.firm_id == firm_id,
    ).first() is not None
    if family_known_to_firm:
        names = [c.name for c in Child.query.filter_by(parent_id=customer.id).all()]
        if any(normalize_name(n) == normalize_name(kid["name"]) for n in names):
            raise VisitError(
                409, f'A child named "{kid["name"]}" is already registered at this branch. '
                     'Please select the existing child instead.',
                code="KID_NAME_CLASH",
            )
    child = Child(parent_id=customer.id, name=kid["name"], dob=kid["dob"], gender=kid["gender"])
    db.session.add(child)
    db.session.flush()
    return child, True


def _handle_register_and_checkin(client_id, action_type, at, payload, sync):
    common = _parse_checkin_common(payload, sync.offline)
    customer_in = _dict(payload.get("customer"), "customer")
    existing_id = customer_in.get("existingId")
    name = phone = alt_phone = ""
    if existing_id is not None:
        if isinstance(existing_id, bool) or not isinstance(existing_id, int):
            raise _BadRequest("The customer.existingId must be a customer id.")
        if not db.session.get(Customer, existing_id):
            raise VisitError(400, "The customer.existingId does not match an existing family.",
                             code="CUSTOMER_NOT_FOUND")
    else:
        name = customer_in.get("name") or ""
        phone = customer_in.get("phone") or ""
        alt_phone = customer_in.get("altPhone") or ""
        if not isinstance(name, str) or not isinstance(phone, str) or not isinstance(alt_phone, str):
            raise _BadRequest("The customer.name, customer.phone and customer.altPhone must be text.")
        name, phone, alt_phone = name.strip(), phone.strip(), alt_phone.strip()
        bad_phone = "Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9."
        # Never matched blank or malformed: an empty phone would find whichever
        # customer happens to have none on file.
        if not is_lookup_phone(phone):
            raise _BadRequest(bad_phone)
        # A number already on file is reused as it is, even one saved before
        # the stricter rule; a new customer needs a valid mobile number.
        if not Customer.query.filter_by(phone=phone).first():
            if name and not is_full_name(name):
                raise _BadRequest("Please enter a valid parent's name.")
            if not is_valid_phone(phone):
                raise _BadRequest(bad_phone)
            error = alt_phone_error(alt_phone, phone)
            if error:
                raise _BadRequest(error)

    new_kids = [_parse_new_kid(_dict(k, "newKids[]")) for k in _list(payload.get("newKids"), "newKids")]
    names = [normalize_name(k["name"]) for k in new_kids]
    if len(set(names)) != len(names):
        raise _BadRequest("Two new children have the same name. Please check the names and try again.")
    existing_kids = [_dict(k, "existingKids[]") for k in _list(payload.get("existingKids"), "existingKids")]
    existing_child_ids = [_int(k.get("childId"), "existingKids[].childId") for k in existing_kids]
    if len(set(existing_child_ids)) != len(existing_child_ids):
        raise _BadRequest("The same child is listed twice.")
    existing_vcids = [_uuid(k.get("visitClientId"), "existingKids[].visitClientId") for k in existing_kids]

    # Checked in, in this order: the new kids that have a visitClientId, then
    # the existing ones.
    vcids = [k["visit_client_id"] for k in new_kids if k["visit_client_id"]] + existing_vcids
    if not vcids:
        raise _BadRequest("At least one child must be checked in (a visitClientId on a new child, or an existing child).")
    plans = (
        [k["planned_duration"] for k in new_kids if k["visit_client_id"]]
        + [_kid_plan(k, "existingKids[].plannedDuration") for k in existing_kids]
    )
    lines, socks_collected, total = _kid_lines(vcids, common, sync.offline, plans)
    firm = db.session.get(Firm, g.firm_id)

    state = {}

    def participants():
        # Inside the check-in's transaction, re-run on every attempt: a family
        # created here is rolled back with everything else if the check-in
        # fails, and a phone number taken by a concurrent request in the
        # meantime is simply found on the retry.
        created_customer = False
        if existing_id is not None:
            customer = db.session.get(Customer, existing_id)
        else:
            customer = Customer.query.filter_by(phone=phone).first()
            if customer is None:
                customer = Customer(name=name, phone=phone, alt_phone=alt_phone or None, email="", address="")
                db.session.add(customer)
                db.session.flush()
                created_customer = True
        new_rows, to_check_in = [], []
        for kid in new_kids:
            child, created = _find_or_create_kid(customer, kid, firm.id)
            new_rows.append({
                "localId": kid["local_id"],
                "visitClientId": kid["visit_client_id"],
                "childId": child.id,
                "name": child.name,
                "created": created,
            })
            if kid["visit_client_id"]:
                to_check_in.append(child)
        for child_id in existing_child_ids:
            child = db.session.get(Child, child_id)
            if not child or child.parent_id != customer.id:
                raise VisitError(400, "One of the selected children could not be found.", code="KID_NOT_FOUND")
            to_check_in.append(child)
        if len({c.id for c in to_check_in}) != len(to_check_in):
            raise VisitError(400, "The same child is listed twice.", code="INVALID_REQUEST")
        for child in to_check_in:
            conflict = visits.open_session_error(child, firm)
            if conflict:
                raise conflict
        state.update(customer=customer, created=created_customer, new_kids=new_rows)
        return customer, to_check_in

    def extra_fields():
        return {
            "customerId": state["customer"].id,
            "customer": state["customer"].to_dict(),
            "customerCreated": state["created"],
            "newKids": state["new_kids"],
        }

    return _run_checkin(
        client_id, action_type, at, sync, common, lines, socks_collected, total,
        participants=participants, extra_fields=extra_fields,
    )


# ---------------------------------------------------------------- later actions

def _resolve_visit(payload):
    """The visit a later action is about: by the app's visitClientId (a visit
    made through sync), or by checkinId (one the app learned from the server)."""
    if payload.get("visitClientId") is not None:
        vcid = _uuid(payload.get("visitClientId"), "visitClientId")
        checkin = CheckinSession.query.filter_by(client_id=vcid).first()
        if checkin is None or checkin.firm_id != g.firm_id:
            raise VisitError(
                409, "This action depends on an earlier action that was not accepted, so the visit is not on the server.",
                code="DEPENDENCY_NOT_ACCEPTED",
            )
        return checkin
    checkin_id = payload.get("checkinId")
    if checkin_id is None:
        raise _BadRequest("A visitClientId or checkinId is required.")
    checkin_id = _int(checkin_id, "checkinId")
    checkin = get_scoped(CheckinSession, checkin_id)
    if checkin is None:
        raise VisitError(404, "This visit could not be found.", code="VISIT_NOT_FOUND")
    return checkin


def _not_before_checkin(checkin, at):
    if at < checkin.check_in_time - BEFORE_CHECKIN_TOLERANCE:
        raise VisitError(
            400, "This action is dated before the visit's check-in. Please check the phone's date and time.",
            code="HAPPENED_BEFORE_CHECKIN",
            checkInTime=to_iso_utc(checkin.check_in_time),
        )
    return max(at, checkin.check_in_time)


def _later_action(client_id, action_type, sync, apply, after=None):
    """Runs ``apply(ledger)`` for an action on an existing visit and answers
    with the visit."""
    def render(checkin):
        return 200, _ok_body(client_id, action_type, sync, checkin=checkin.to_dict()), checkin.id

    ledger = _Ledger(client_id, action_type, render)
    checkin = apply(ledger)
    if after is not None:
        ledger.restore(_ok_body(client_id, action_type, sync, checkin=checkin.to_dict()))
    return ledger.status, ledger.body


def _handle_add_socks(client_id, action_type, at, payload, sync):
    checkin = _resolve_visit(payload)
    _not_before_checkin(checkin, at)
    visits.add_socks_guard(checkin)
    quantity, error = parse_socks_quantity(payload.get("quantity"))
    if error:
        raise _BadRequest(error.replace("socksQuantity", "quantity"))
    if quantity < 1:
        raise _BadRequest("Please add at least one pair of socks.")
    sizes, error = parse_socks_sizes(payload.get("sizes"), quantity)
    if error:
        raise _BadRequest(error.replace("socksSizes", "sizes"))
    collected = _dict(payload.get("collected"), "collected", required=sync.offline)
    amount = _number(collected.get("amount"), "collected.amount") if collected is not None else None
    firm = visits.firm_for(checkin)
    return _later_action(client_id, action_type, sync, lambda ledger: visits.add_socks(
        checkin, firm, quantity, collected_amount=amount, sizes=sizes, sync=sync, hooks=ledger,
    ))


def _handle_extend(client_id, action_type, at, payload, sync):
    checkin = _resolve_visit(payload)
    at = _not_before_checkin(checkin, at)
    visits.extend_guard(checkin, at)
    payment_method = _payment_method(payload, "")
    upi_amount = _upi_amount(payload)
    collected = _dict(payload.get("collected"), "collected", required=sync.offline)
    amount = _number(collected.get("amount"), "collected.amount") if collected is not None else None
    return _later_action(client_id, action_type, sync, lambda ledger: visits.extend(
        checkin, payment_method=payment_method, use_package=payload.get("usePackage"), at=at,
        collected_amount=amount, upi_amount=upi_amount, sync=sync, hooks=ledger,
    ))


def _handle_checkout(client_id, action_type, at, payload, sync):
    checkin = _resolve_visit(payload)
    at = _not_before_checkin(checkin, at)
    # A kid the server checked out on its own (services.auto_checkout) while
    # this phone was offline: reception's check-out is kept, not refused.
    auto = checkin.status == "checked_out" and checkin.auto_checked_out
    if not auto:
        visits.check_out_guard(checkin)
        visits.gate_exit_guard(checkin, g.current_admin.role)
    firm = visits.firm_for(checkin)
    # Same rules as PATCH /api/checkins/<id>.
    return_gift = payload.get("returnGift")
    if return_gift is not None and not isinstance(return_gift, bool):
        raise _BadRequest("Please answer Yes or No for the return gift.")
    raw_name = payload.get("returnGiftName")
    if raw_name is not None and not isinstance(raw_name, str):
        raise _BadRequest("The return gift name must be text.")
    return_gift_name = (raw_name or "").strip() or None
    if return_gift_name and len(return_gift_name) > 120:
        raise _BadRequest("The return gift name must be 120 characters or fewer.")
    if has_markup_chars(return_gift_name):
        raise _BadRequest(markup_chars_error("Return gift name"))
    if not return_gift:
        return_gift_name = None
    elif not return_gift_name and "returnGiftName" in payload:
        raise _BadRequest("Please enter the name of the return gift that was given.")
    socks_taken = payload.get("socksTaken")
    if socks_taken is not None and not isinstance(socks_taken, bool):
        raise _BadRequest("Please answer Yes or No for whether the socks were taken.")
    extra_gift = visits.parse_extra_gift(payload.get("extraGift"))
    if auto:
        return _later_action(client_id, action_type, sync, lambda ledger: visits.amend_auto_checkout(
            checkin, return_gift=return_gift, return_gift_name=return_gift_name,
            socks_taken=socks_taken, extra_gift=extra_gift, at=at, sync=sync, hooks=ledger,
        ))
    return _later_action(client_id, action_type, sync, lambda ledger: visits.check_out(
        checkin, firm, return_gift=return_gift, return_gift_name=return_gift_name,
        socks_taken=socks_taken, extra_gift=extra_gift, at=at, sync=sync, hooks=ledger,
    ), after=True)


def _handle_change_gift(client_id, action_type, at, payload, sync):
    checkin = _resolve_visit(payload)
    _not_before_checkin(checkin, at)
    visits.change_gift_guard(checkin)
    fields, error = parse_gift_change(payload)
    if error:
        raise _BadRequest(error)
    return _later_action(client_id, action_type, sync, lambda ledger: visits.change_gift(
        checkin, sync=sync, hooks=ledger, **fields,
    ))


_HANDLERS = {
    "checkin": _handle_checkin,
    "register_and_checkin": _handle_register_and_checkin,
    "add_socks": _handle_add_socks,
    "extend": _handle_extend,
    "checkout": _handle_checkout,
    "change_gift": _handle_change_gift,
}


# ---------------------------------------------------------------- bootstrap

def _chunks(items, size=500):
    for start in range(0, len(items), size):
        yield items[start:start + size]


@sync_bp.route("/bootstrap", methods=["GET"])
@role_required("super_admin", "manager", "staff", firm_optional=True)
def bootstrap():
    """Everything the app keeps on the phone to work offline, for this zone.
    A fixed handful of queries however many families there are."""
    if g.firm_id is None:
        return _error(400, NO_FIRM_SELECTED, code="NO_FIRM_SELECTED")
    if not new_features_enabled(g.firm_id):
        return _error(403, NOT_ENABLED, code="NOT_ENABLED")
    firm_id = g.firm_id
    firm = db.session.get(Firm, firm_id)
    now = datetime.utcnow()
    config = get_or_create_system_config(firm_id)

    gifts = inventory.gift_options_for_firm(firm_id, include_inactive=False)

    since = now - timedelta(days=FAMILY_WINDOW_DAYS)
    visited = db.session.query(CheckinSession.customer_id).filter(
        CheckinSession.firm_id == firm_id,
        CheckinSession.check_in_time >= since,
    )
    with_package = db.session.query(PackagePurchase.customer_id).filter(
        PackagePurchase.firm_id == firm_id,
        PackagePurchase.child_id.isnot(None),
        PackagePurchase.minutes_used < PackagePurchase.hours * 60,
        db.or_(PackagePurchase.expires_at.is_(None), PackagePurchase.expires_at > now),
    )
    # Two plain id lists rather than one `IN (...) OR IN (...)`, which MySQL
    # can only answer by scanning customers.
    customer_ids = sorted(
        {row[0] for row in visited.distinct().all()} | {row[0] for row in with_package.distinct().all()}
    )
    customers = []
    for chunk in _chunks(customer_ids):
        customers.extend(Customer.query.filter(Customer.id.in_(chunk)).order_by(Customer.id).all())
    kids_by_parent = {}
    for chunk in _chunks(customer_ids):
        for child in Child.query.filter(Child.parent_id.in_(chunk)).order_by(Child.id).all():
            kids_by_parent.setdefault(child.parent_id, []).append({
                "id": child.id,
                "name": child.name,
                "dob": child.dob.strftime("%Y-%m-%d") if child.dob else None,
                "gender": child.gender,
            })
    families = [
        {
            "id": c.id,
            "name": c.to_dict()["name"],
            "phone": c.phone,
            # So the offline search finds a family by either number.
            "altPhone": c.alt_phone or None,
            "kids": kids_by_parent.get(c.id, []),
        }
        for c in customers
    ]

    today_start, _ = ist_today_utc_bounds()
    visit_rows = (
        CheckinSession.query.filter(
            CheckinSession.firm_id == firm_id,
            db.or_(
                CheckinSession.status == "checked_in",
                CheckinSession.check_in_time >= today_start,
                CheckinSession.check_out_time >= today_start,
            ),
        )
        .order_by(CheckinSession.check_in_time.desc())
        .all()
    )

    body = {
        "serverTime": to_iso_utc(now),
        "firm": {"id": firm.id, "code": firm.code, "name": firm.name} if firm else None,
        "systemConfig": config.to_dict(),
        "gifts": [{"id": gift.id, "name": gift.name, "stockQuantity": gift.stock_quantity} for gift in gifts],
        "familyWindowDays": FAMILY_WINDOW_DAYS,
        "families": families,
        "visits": [v.to_dict() for v in visit_rows],
        "packageBalances": packages.balances_for_firm(firm_id, now),
    }
    purge_old_actions(now)
    return jsonify(body)


def purge_old_actions(now=None):
    """Deletes up to PURGE_BATCH client_actions rows older than
    ACTION_RETENTION, oldest first, in a transaction of its own (never inside
    an action's). The app retries for hours, not months, so nothing still
    being retried is this old. Called on every bootstrap, which every phone
    makes several times a day, so the table stays small without a cron job.
    Best-effort: a failure here never affects the response."""
    cutoff = (now or datetime.utcnow()) - ACTION_RETENTION
    try:
        ids = [
            row[0] for row in db.session.query(ClientAction.id)
            .filter(ClientAction.created_at < cutoff)
            .order_by(ClientAction.id)
            .limit(PURGE_BATCH)
            .all()
        ]
        if ids:
            ClientAction.query.filter(ClientAction.id.in_(ids)).delete(synchronize_session=False)
            db.session.commit()
        return len(ids)
    except Exception:  # noqa: BLE001
        db.session.rollback()
        return 0
