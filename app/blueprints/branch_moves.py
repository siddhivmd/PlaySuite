"""The Super Admin's All Branches home: every branch's numbers, and moving
party bookings and stock between branches (services.branch_moves).

Super Admin only. None of these reads the branch selected on the login
session: the home page sits outside any one branch, and each request names the
branches it is about.
"""
from flask import Blueprint, jsonify, request

from ..extensions import db
from ..security import role_required
from ..services import branch_moves
from ..services.fm_common import FmError

branch_moves_bp = Blueprint("branch_moves", __name__, url_prefix="/api/branches")

admin_only = role_required("super_admin", firm_optional=True)


def _refused(exc):
    db.session.rollback()
    return jsonify({"error": exc.message}), exc.status


@branch_moves_bp.route("/summary", methods=["GET"])
@admin_only
def summary():
    return jsonify(branch_moves.summary())


@branch_moves_bp.route("/party-bookings", methods=["GET"])
@admin_only
def party_bookings():
    return jsonify(branch_moves.movable_bookings(request.args.get("q"), request.args.get("firmId", type=int)))


@branch_moves_bp.route("/party-bookings/<int:booking_id>/options", methods=["GET"])
@admin_only
def party_booking_options(booking_id):
    try:
        return jsonify(branch_moves.move_options(booking_id, request.args.get("firmId"), request.args.get("date")))
    except FmError as exc:
        return _refused(exc)


@branch_moves_bp.route("/party-bookings/<int:booking_id>/move", methods=["POST"])
@admin_only
def move_party_booking(booking_id):
    try:
        return jsonify(branch_moves.move_booking(booking_id, request.get_json(silent=True)))
    except FmError as exc:
        return _refused(exc)


@branch_moves_bp.route("/<int:firm_id>/stock", methods=["GET"])
@admin_only
def stock(firm_id):
    try:
        return jsonify(branch_moves.stock_products(firm_id))
    except FmError as exc:
        return _refused(exc)


@branch_moves_bp.route("/stock-transfer", methods=["POST"])
@admin_only
def stock_transfer():
    try:
        return jsonify(branch_moves.transfer_stock(request.get_json(silent=True))), 201
    except FmError as exc:
        return _refused(exc)
