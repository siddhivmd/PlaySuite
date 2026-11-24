"""Memberships API (the page at /admin/memberships).

    GET   /api/membership-plans             plans on sale (?all=1 every plan)
    POST  /api/membership-plans             {name, kind, days, visits?, price, gstRate, ticketTypeNames}   (Admin)
    PATCH /api/membership-plans/<id>                                                                    (Admin)
    GET   /api/memberships                  this branch's, or any branch's for ?q=<mobile or name>; ?expiring=1
    POST  /api/memberships                  sell: {phone, parentName?, childId | childName, planId, paymentMethod | payments}
    POST  /api/memberships/<id>/cancel      {reason}                                                    (Manager)
"""
from datetime import timedelta

from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..fm_models import Membership, MembershipPlan
from ..models import Customer
from ..security import firm_required, role_required
from ..services import fm_common as fm
from ..services import memberships

memberships_bp = Blueprint("memberships", __name__)


def _fail(exc):
    db.session.rollback()
    return jsonify({"error": exc.message}), exc.status


@memberships_bp.route("/api/membership-plans", methods=["GET"])
@role_required(*fm.RECEPTION, firm_optional=True)
def list_plans():
    return jsonify([p.to_dict() for p in memberships.plans(include_inactive=request.args.get("all") == "1")])


@memberships_bp.route("/api/membership-plans", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def create_plan():
    try:
        row = memberships.apply_plan(MembershipPlan(), request.get_json(silent=True) or {}, creating=True)
        db.session.add(row)
        db.session.flush()
        fm.audit("membership_plan.create", "membership_plan", row.id, **row.to_dict())
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict()), 201


@memberships_bp.route("/api/membership-plans/<int:plan_id>", methods=["PATCH"])
@role_required("super_admin", firm_optional=True)
def update_plan(plan_id):
    row = db.session.get(MembershipPlan, plan_id)
    if row is None:
        return jsonify({"error": "This plan could not be found. Please refresh the page."}), 404
    try:
        memberships.apply_plan(row, request.get_json(silent=True) or {}, creating=False)
        fm.audit("membership_plan.update", "membership_plan", row.id, **row.to_dict())
        db.session.commit()
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict())


@memberships_bp.route("/api/memberships", methods=["GET"])
@role_required(*fm.RECEPTION)
@firm_required
def list_memberships():
    """This branch's memberships; a search by mobile or child's name looks
    across every centre (a member is recognised everywhere)."""
    q = (request.args.get("q") or "").strip()[:60]
    query = Membership.query
    if q:
        digits = "".join(ch for ch in q if ch.isdigit())
        if len(digits) >= 4:
            ids = [c.id for c in Customer.query.filter(Customer.phone.like(f"%{digits}%")).limit(200)]
            query = query.filter(Membership.customer_id.in_(ids or [0]))
        else:
            query = query.filter(Membership.child_name.ilike(f"%{q}%"))
    else:
        query = query.filter(Membership.firm_id == g.firm_id)
    today = fm.ist_today()
    if request.args.get("expiring") == "1":
        query = query.filter(Membership.status == "active", Membership.ends_on >= today,
                             Membership.ends_on <= today + timedelta(days=7))
    elif request.args.get("status") == "active":
        query = query.filter(Membership.status == "active", Membership.ends_on >= today)
    rows = query.order_by(Membership.ends_on.desc(), Membership.id.desc()).limit(300).all()
    phones = {c.id: c for c in Customer.query.filter(Customer.id.in_({r.customer_id for r in rows} or {0}))}
    out = []
    for r in rows:
        row = r.to_dict()
        customer = phones.get(r.customer_id)
        row.update({"phone": customer.phone if customer else "", "parentName": (customer.name if customer else "") or "",
                    "usableToday": memberships.usable(r, today)})
        out.append(row)
    return jsonify(out)


@memberships_bp.route("/api/memberships", methods=["POST"])
@role_required(*fm.RECEPTION)
@firm_required
def sell_membership():
    from ..models import Firm

    try:
        row = memberships.sell(db.session.get(Firm, g.firm_id), request.get_json(silent=True) or {})
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict()), 201


@memberships_bp.route("/api/memberships/<int:membership_id>/cancel", methods=["POST"])
@role_required(*fm.MANAGERS)
@firm_required
def cancel_membership(membership_id):
    row = Membership.query.filter_by(id=membership_id, firm_id=g.firm_id).first()
    if row is None:
        return jsonify({"error": "This membership could not be found at this branch."}), 404
    try:
        memberships.cancel(row, (request.get_json(silent=True) or {}).get("reason"))
    except fm.FmError as exc:
        return _fail(exc)
    return jsonify(row.to_dict())
