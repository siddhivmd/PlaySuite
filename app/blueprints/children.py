from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..models import CheckinSession, Child, Customer
from ..security import role_required
from ..services.validation import is_full_name, normalize_name, parse_optional_kid_details

children_bp = Blueprint("children", __name__, url_prefix="/api/children")


@children_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def list_children():
    # A single family's kids, looked up while registering them. Not firm-scoped
    # — kids belong to the parent, and the parent is shared across the chain
    # (see blueprints.customers).
    parent_id = request.args.get("parentId", type=int)
    if parent_id:
        children = Child.query.filter_by(parent_id=parent_id).all()
        return jsonify([c.to_dict() for c in children])

    admin = g.current_admin
    if admin.role not in ("super_admin", "manager"):
        return jsonify({"error": "You do not have permission to perform this action."}), 403

    # The bulk list backs the Customers screen's age/DOB column, so it is
    # scoped to match that list exactly (§ blueprints.customers.list_customers)
    # — otherwise a manager's list of families would join against every kid in
    # the chain, including branches they can't see.
    query = Child.query
    if g.firm_id is not None:
        query = query.filter(
            Child.parent_id.in_(
                db.session.query(CheckinSession.customer_id)
                .filter(CheckinSession.firm_id == g.firm_id)
            )
        )

    children = query.all()
    return jsonify([c.to_dict() for c in children])


@children_bp.route("", methods=["POST"])
@role_required("super_admin", "manager", "staff")
def create_child():
    data = request.get_json(silent=True) or {}
    parent_id = data.get("parentId")
    name = (data.get("name") or "").strip()
    dob = (data.get("dob") or "").strip()
    gender = (data.get("gender") or "").strip()

    if not parent_id:
        return jsonify({"error": "Please select a parent before adding a child."}), 400
    if not is_full_name(name):
        return jsonify({"error": "Please enter the child's name."}), 400
    # Gender and DOB are optional (Oct 2026): reception may skip either, but
    # whatever is typed must still be real.
    gender, dob_date, error = parse_optional_kid_details(gender, dob)
    if error:
        return jsonify({"error": error}), 400
    if not db.session.get(Customer, parent_id):
        return jsonify({"error": "This parent could not be found. Please search for the parent again."}), 400

    # Same name + DOB + gender under the same mobile number is the same kid
    # registered twice, not two kids — a family is identified by phone across
    # the whole chain (see blueprints.customers), so this checks every child
    # already on this parent's record regardless of which firm they've
    # visited, the same scope the phone number itself already has. Name
    # compared case-insensitively so "Aarav" and "aarav" collide too.
    duplicate = Child.query.filter(
        Child.parent_id == parent_id,
        db.func.lower(Child.name) == name.lower(),
        Child.dob == dob_date,
        Child.gender == gender,
    ).first()
    if duplicate:
        return jsonify({"error": "This child is already registered under this mobile number."}), 409

    # This firm's own name-clash problem, distinct from the check above: two
    # different DOB/gender combinations can still be a staff typo for the same
    # kid, and it's specifically *this* firm's Customers list (list_children
    # above) that goes on to show every kid belonging to a family who has ever
    # checked in here — so a same-named sibling only clutters that list once
    # the family is actually on this firm's radar. A family nobody at this
    # firm has met yet (a brand-new customer, or one who has only ever visited
    # another branch) can't trip this — there is no list for it to clutter.
    family_known_to_firm = db.session.query(CheckinSession.id).filter(
        CheckinSession.customer_id == parent_id,
        CheckinSession.firm_id == g.firm_id,
    ).first() is not None
    if family_known_to_firm:
        existing_names = [c.name for c in Child.query.filter_by(parent_id=parent_id).all()]
        if any(normalize_name(existing) == normalize_name(name) for existing in existing_names):
            return jsonify({
                "error": f'A child named "{name}" is already registered at this branch. '
                         'Please select the existing child instead.'
            }), 409

    child = Child(parent_id=parent_id, name=name, dob=dob_date, gender=gender)
    db.session.add(child)
    db.session.commit()
    return jsonify(child.to_dict()), 201
