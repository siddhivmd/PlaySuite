"""Parents/guardians, and the type-ahead that finds them at reception.

Customers are deliberately **not** firm-scoped: a family is identified by phone
across the whole chain, so a parent who visits a second branch is found
rather than registered again (their kid's DOB and gender are already on file).
What *is* per-firm is the directory each zone sees — derived from where a
family actually checked in, not from a column on the customer.
"""
from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..models import CheckinSession, Child, Customer
from ..security import role_required
from ..services.validation import alt_phone_error, is_full_name, is_valid_email, is_valid_phone

customers_bp = Blueprint("customers", __name__, url_prefix="/api/customers")


@customers_bp.route("/search", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def search_customers():
    """Live type-ahead search used by Register Kid's search field as the user
    types — no explicit search button. Matches a phone prefix ("987" -> every
    number starting with 987), a parent-name substring, or a kid-name
    substring. Register Kid's field only takes digits today on both clients,
    but the name match costs nothing and is kept so any search box that does
    send a name finds the family. Capped at 10 matches.

    Searches the whole chain on purpose, not just the active zone: the point of
    a phone-first lookup is that a returning family is never registered twice,
    and scoping this would create a duplicate customer (and a second copy of
    each kid) the first time they visited a different branch."""
    query = (request.args.get("q") or "").strip()
    if len(query) < 3:
        return jsonify([])

    customers = (
        Customer.query.filter(
            db.or_(
                Customer.phone.like(f"{query}%"),
                # The alternate number finds the family just as the main one
                # does -- the point of having it is that the first is off.
                Customer.alt_phone.like(f"{query}%"),
                Customer.name.ilike(f"%{query}%"),
                Customer.children.any(Child.name.ilike(f"%{query}%")),
            )
        )
        .order_by(Customer.name)
        .limit(10)
        .all()
    )
    return jsonify([c.to_dict() for c in customers])


@customers_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def list_customers():
    phone = (request.args.get("phone") or "").strip()
    if phone:
        # The main number first: it is unique, and an alternate number shared
        # by two families (a grandparent's) must not hide the family whose own
        # number it is.
        customer = (
            Customer.query.filter_by(phone=phone).first()
            or Customer.query.filter_by(alt_phone=phone).order_by(Customer.id).first()
        )
        return jsonify(customer.to_dict() if customer else None)

    # Only Super Admin / Manager get the full directory — Staff only ever
    # looks up one phone number at a time on the Register Kid screen.
    admin = g.current_admin
    if admin.role not in ("super_admin", "manager"):
        return jsonify({"error": "You do not have permission to perform this action."}), 403

    # The directory is per zone even though the customer records are shared:
    # a manager's "Customers" list means the families who have actually been
    # to *their* branch. Derived from check-in history rather than a column,
    # which is what lets a family belong to more than one zone at once.
    query = Customer.query
    if g.firm_id is not None:
        query = query.filter(
            Customer.id.in_(
                db.session.query(CheckinSession.customer_id)
                .filter(CheckinSession.firm_id == g.firm_id)
            )
        )

    customers = query.order_by(Customer.created_at.desc()).all()
    return jsonify([c.to_dict() for c in customers])


@customers_bp.route("", methods=["POST"])
@role_required("super_admin", "manager", "staff")
def create_customer():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip()
    email = (data.get("email") or "").strip()
    address = (data.get("address") or "").strip()
    alt_phone = (data.get("altPhone") or "").strip()

    # The parent's name is optional — reception captures the kid's details
    # first and a family is identified by its phone number, so a record with
    # only a number is complete. Anything actually typed still has to look
    # like a name rather than a stray digit or symbol.
    if name and not is_full_name(name):
        return jsonify({"error": "Please enter a valid parent's name."}), 400
    if not is_valid_phone(phone):
        return jsonify({"error": "Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9."}), 400
    if email and not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    error = alt_phone_error(alt_phone, phone)
    if error:
        return jsonify({"error": error}), 400
    if Customer.query.filter_by(phone=phone).first():
        return jsonify({"error": "A customer with this mobile number already exists."}), 409

    customer = Customer(name=name, phone=phone, alt_phone=alt_phone or None, email=email, address=address)
    db.session.add(customer)
    db.session.commit()
    return jsonify(customer.to_dict()), 201


@customers_bp.route("/<int:customer_id>", methods=["PATCH"])
@role_required("super_admin", "manager", "staff")
def update_customer(customer_id):
    """Adds or changes a returning family's alternate number, or the parent's
    name, at reception. The main number is the family's key and is never
    changed here. Fields left out are left as they are; a blank altPhone
    removes it."""
    customer = db.session.get(Customer, customer_id)
    if not customer:
        return jsonify({"error": "This customer could not be found. Please search for the family again."}), 404
    data = request.get_json(silent=True) or {}
    if "name" in data:
        name = (data.get("name") or "").strip()
        if name and not is_full_name(name):
            return jsonify({"error": "Please enter a valid parent's name."}), 400
        customer.name = name
    if "altPhone" in data:
        alt_phone = (data.get("altPhone") or "").strip()
        error = alt_phone_error(alt_phone, customer.phone)
        if error:
            return jsonify({"error": error}), 400
        customer.alt_phone = alt_phone or None
    db.session.commit()
    return jsonify(customer.to_dict())
