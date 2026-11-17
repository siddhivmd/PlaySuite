"""Self check-in from the tablet (services.checkin_requests).

``/api/kiosk/*`` is the tablet's side, and the only thing a kiosk account
can reach. ``/api/checkin-requests/*`` is reception's: the pending list and
the approve / reject that settle each request.
"""
from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..models import CheckinRequest, Firm
from ..security import firm_required, role_required
from ..services import checkin_requests
from ..services.defaults import get_or_create_system_config
from ..services.payments import ERROR as PAYMENT_METHOD_ERROR, PAYMENT_METHODS, SplitAmountError, read_upi_amount
from ..services.visits import VisitError

kiosk_bp = Blueprint("kiosk", __name__, url_prefix="/api/kiosk")
checkin_requests_bp = Blueprint("checkin_requests", __name__, url_prefix="/api/checkin-requests")


@kiosk_bp.route("/config", methods=["GET"])
@role_required("kiosk")
@firm_required
def kiosk_config():
    """What the tablet shows: the zone's name and its two plans' prices."""
    firm = db.session.get(Firm, g.firm_id)
    config = get_or_create_system_config(g.firm_id)
    return jsonify({
        "firmName": firm.name if firm else "",
        "plan30Price": config.plan_30_price,
        "plan60Price": config.plan_60_price,
    })


@kiosk_bp.route("/requests", methods=["POST"])
@role_required("kiosk")
@firm_required
def submit_request():
    try:
        row, created = checkin_requests.submit(g.firm_id, request.get_json(silent=True) or {})
    except checkin_requests.RequestError as exc:
        return jsonify({"error": exc.message}), exc.status
    # Only the reference: the tablet is shared, and the next parent has no
    # business reading the last one's details back.
    return jsonify({"id": row.id, "status": row.status, "duplicate": not created}), 201 if created else 200


@checkin_requests_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def list_requests():
    """``?status=pending`` (the default) for the waiting list; ``all`` for
    the day's history too."""
    status = request.args.get("status", "pending")
    query = CheckinRequest.query.filter_by(firm_id=g.firm_id)
    if status != "all":
        query = query.filter_by(status=status)
    rows = query.order_by(CheckinRequest.submitted_at.desc()).limit(200).all()
    return jsonify([r.to_dict() for r in rows])


@checkin_requests_bp.route("/count", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def pending_count():
    """For the badge on every reception screen: polled, so kept to one count."""
    count = CheckinRequest.query.filter_by(firm_id=g.firm_id, status="pending").count()
    return jsonify({"pending": count})


def _scoped(request_id):
    return CheckinRequest.query.filter_by(id=request_id, firm_id=g.firm_id).first()


@checkin_requests_bp.route("/<int:request_id>/approve", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def approve_request(request_id):
    row = _scoped(request_id)
    if not row:
        return jsonify({"error": "This check-in request could not be found. Please refresh the page and try again."}), 404
    data = request.get_json(silent=True) or {}
    payment_method = (data.get("paymentMethod") or "").strip().lower()
    if payment_method not in PAYMENT_METHODS:
        return jsonify({"error": PAYMENT_METHOD_ERROR}), 400
    try:
        upi_amount = read_upi_amount(data)
    except SplitAmountError as exc:
        return jsonify({"error": str(exc)}), 400
    expected_amount = data.get("expectedAmount")
    if expected_amount is not None and (
        isinstance(expected_amount, bool) or not isinstance(expected_amount, (int, float))
    ):
        return jsonify({"error": "The expected amount must be a number."}), 400
    # Socks are reception's to add here, with optional sizes: the parent
    # does not pick them on the tablet.
    try:
        socks_quantity, socks_sizes = checkin_requests.parse_socks(data.get("socksQuantity"), data.get("socksSizes"))
    except checkin_requests.RequestError as exc:
        return jsonify({"error": exc.message}), exc.status
    try:
        created = checkin_requests.approve(
            row, g.current_admin,
            payment_method=payment_method, upi_amount=upi_amount, expected_amount=expected_amount,
            socks_quantity=socks_quantity, socks_sizes=socks_sizes,
        )
    except checkin_requests.RequestError as exc:
        return jsonify({"error": exc.message}), exc.status
    except VisitError as exc:
        return jsonify(exc.body()), exc.status
    return jsonify({"request": row.to_dict(), "checkins": [c.to_dict() for c in created]})


@checkin_requests_bp.route("/<int:request_id>/reject", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def reject_request(request_id):
    row = _scoped(request_id)
    if not row:
        return jsonify({"error": "This check-in request could not be found. Please refresh the page and try again."}), 404
    try:
        checkin_requests.reject(row, g.current_admin, (request.get_json(silent=True) or {}).get("reason"))
    except checkin_requests.RequestError as exc:
        return jsonify({"error": exc.message}), exc.status
    return jsonify(row.to_dict())
