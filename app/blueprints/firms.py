"""The branches themselves.

Backs the super admin's zone picker (the screen shown straight after login,
listing the three firms by name) and gives a manager or staff member the name
of the one zone they belong to, so every screen can show which books they are
looking at.
"""
from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..models import Firm
from ..security import role_required

firms_bp = Blueprint("firms", __name__, url_prefix="/api/firms")


@firms_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff", firm_optional=True)
def list_firms():
    """Every firm for a super admin; only their own for a manager or staff
    member — the picker is not theirs to use, but the zone's name still has to
    reach their screen.

    Inactive firms are included for a super admin on purpose: a zone that has
    been closed still owns permanent records, and hiding it here would leave
    nothing able to reactivate it. Clients filter inactive out of the picker.
    """
    admin = g.current_admin
    if admin.role != "super_admin":
        if admin.firm_id is None:
            return jsonify([])
        firm = db.session.get(Firm, admin.firm_id)
        return jsonify([firm.to_dict()] if firm else [])

    firms = Firm.query.order_by(Firm.id).all()
    return jsonify([f.to_dict() for f in firms])


@firms_bp.route("", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def create_firm():
    """Opens a new branch, set up and ready to trade (services.branches).
    Only the Admin can; Centre Managers run one branch each."""
    from ..services import branches

    try:
        firm = branches.create(request.get_json(silent=True) or {})
    except branches.BranchError as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), exc.status
    return jsonify(firm.to_dict()), 201


@firms_bp.route("/<int:firm_id>", methods=["PATCH"])
@role_required("super_admin", firm_optional=True)
def update_firm(firm_id):
    """Edits a zone's receipt details. ``code`` is deliberately not editable —
    it is baked into every bill and invoice number already issued (see
    checkins._next_bill_number), so changing it would orphan them."""
    firm = db.session.get(Firm, firm_id)
    if not firm:
        return jsonify({"error": "This branch could not be found. Please refresh the page and try again."}), 404

    data = request.get_json(silent=True) or {}
    from ..services import branches

    try:
        if "name" in data:
            name = branches._text(data, "name", "branch name", 120, required=True)
            if Firm.query.filter(db.func.lower(Firm.name) == name.lower(), Firm.id != firm.id).first():
                return jsonify({"error": "Another branch already has this name. Please choose a different one."}), 409
            firm.name = name
        if "address" in data:
            firm.address = branches._text(data, "address", "address", 500)
        if "phone" in data:
            phone = branches._text(data, "phone", "phone number", 10)
            if phone and not branches.PHONE_RE.match(phone):
                return jsonify({"error": "Please enter a 10-digit phone number, or leave it blank."}), 400
            firm.phone = phone
        if "gstin" in data:
            firm.gstin = branches._text(data, "gstin", "GSTIN", 15).upper()
    except branches.BranchError as exc:
        return jsonify({"error": exc.message}), exc.status
    if "active" in data:
        firm.active = bool(data["active"])

    db.session.commit()
    return jsonify(firm.to_dict())
