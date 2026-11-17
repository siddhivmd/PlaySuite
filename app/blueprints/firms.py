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
    if "name" in data:
        name = (data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "Please enter a branch name."}), 400
        firm.name = name
    for field in ("address", "phone", "gstin"):
        if field in data:
            setattr(firm, field, (data.get(field) or "").strip())
    if "active" in data:
        firm.active = bool(data["active"])

    db.session.commit()
    return jsonify(firm.to_dict())
