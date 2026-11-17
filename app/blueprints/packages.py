"""Hour-based Package Plans and the purchases made against them.

A purchase is for one named kid, and check-in spends its hours (see
services.packages for the rules). The Admin and the zone's Manager run the
plans alike: add, edit, retire and delete. Every role -- Staff included --
sells packages and looks up purchase history and receipts; the revenue
summary stays with the Admin and Manager."""
import logging
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import Child, Customer, Firm, PackagePlan, PackagePurchase
from ..services import background, notifications, payments, whatsapp_budget
from ..services.defaults import get_or_create_system_config
from ..services.features import new_features_required
from ..security import role_required
from ..services.packages import (
    balances_for_children,
    find_plan,
    plan_name_taken,
    plans_for_firm,
    purchases_for_firm,
    total_revenue,
)
from ..services.receipts import build_package_receipt_pdf
from ..services.validation import has_markup_chars, markup_chars_error

packages_bp = Blueprint("packages", __name__, url_prefix="/api/packages")

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

PAYMENT_METHODS = payments.PAYMENT_METHODS

# See create_purchase: a repeat of the same sale inside this window is a
# double-tap, not a second package.
DUPLICATE_SALE_WINDOW_SECONDS = 15

# Same contract as checkins._commit_with_number_retry: the generator below
# probes for a free purchase number and then inserts, which two simultaneous
# sales can both pass before either commits. Duplicated rather than imported
# because each blueprint that mints its own document-number series (bill,
# refund, invoice, now purchase) owns that series privately.
NUMBER_ALLOCATION_ATTEMPTS = 8


def _commit_with_number_retry(assign):
    for attempt in range(NUMBER_ALLOCATION_ATTEMPTS):
        try:
            assign()
            db.session.commit()
            return True
        except IntegrityError:
            db.session.rollback()
            if attempt == NUMBER_ALLOCATION_ATTEMPTS - 1:
                raise
    return False


def _next_purchase_number(now, firm):
    stamp = int(now.timestamp() * 1000)
    while PackagePurchase.query.filter_by(
        firm_id=firm.id, purchase_number=f"PKG-{firm.code}-{stamp}"
    ).first():
        stamp += 1
    return f"PKG-{firm.code}-{stamp}"


def _plan_fields_from(data, partial=False):
    """Validates and extracts whichever of name/hours/price/validityDays/
    benefits are present in ``data``. Returns (fields_dict, error_response);
    ``partial=True`` is a PATCH -- a field simply absent from the payload is
    left alone rather than defaulted."""
    fields = {}

    if not partial or "name" in data:
        name = (data.get("name") or "").strip()
        if not name or len(name) > 60:
            return None, ("Please enter a package name of up to 60 characters.", 400)
        if has_markup_chars(name):
            return None, (markup_chars_error("Package name"), 400)
        fields["name"] = name

    if not partial or "hours" in data:
        try:
            hours = int(data.get("hours"))
        except (TypeError, ValueError):
            return None, ("Please enter the hours as a whole number.", 400)
        if hours <= 0:
            return None, ("The number of hours must be greater than zero. Please enter 1 or more.", 400)
        fields["hours"] = hours

    if not partial or "price" in data:
        try:
            price = int(data.get("price"))
        except (TypeError, ValueError):
            return None, ("Please enter the price as a whole number.", 400)
        if price < 0:
            return None, ("The price cannot be negative. Please enter 0 or more.", 400)
        fields["price"] = price

    if not partial or "validityDays" in data:
        try:
            validity_days = int(data.get("validityDays", 30))
        except (TypeError, ValueError):
            return None, ("Please enter the validity as a whole number of days.", 400)
        if validity_days <= 0:
            return None, ("The validity must be at least 1 day. Please enter 1 or more.", 400)
        fields["validityDays"] = validity_days

    if not partial or "benefits" in data:
        fields["benefits"] = (data.get("benefits") or "").strip()[:300]

    return fields, None


@packages_bp.route("/plans", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def list_plans():
    return jsonify([p.to_dict() for p in plans_for_firm(g.firm_id)])


@packages_bp.route("/plans", methods=["POST"])
@role_required("super_admin", "manager")
@new_features_required
def create_plan():
    data = request.get_json(silent=True) or {}
    fields, error = _plan_fields_from(data)
    if error:
        return jsonify({"error": error[0]}), error[1]
    if plan_name_taken(g.firm_id, fields["name"]):
        return jsonify({"error": "A package with this name already exists for this zone. Please choose a different name."}), 409

    plan = PackagePlan(
        firm_id=g.firm_id,
        name=fields["name"],
        hours=fields["hours"],
        price=fields["price"],
        validity_days=fields["validityDays"],
        benefits=fields["benefits"],
    )
    db.session.add(plan)
    db.session.commit()
    return jsonify(plan.to_dict()), 201


@packages_bp.route("/plans/<int:plan_id>", methods=["PATCH"])
@role_required("super_admin", "manager")
@new_features_required
def update_plan(plan_id):
    plan = find_plan(g.firm_id, plan_id)
    if not plan:
        return jsonify({"error": "This package could not be found. Please refresh the page and try again."}), 404
    data = request.get_json(silent=True) or {}
    fields, error = _plan_fields_from(data, partial=True)
    if error:
        return jsonify({"error": error[0]}), error[1]

    if "name" in fields and plan_name_taken(g.firm_id, fields["name"], exclude_id=plan.id):
        return jsonify({"error": "A package with this name already exists for this zone. Please choose a different name."}), 409

    if "name" in fields:
        plan.name = fields["name"]
    if "hours" in fields:
        plan.hours = fields["hours"]
    if "price" in fields:
        plan.price = fields["price"]
    if "validityDays" in fields:
        plan.validity_days = fields["validityDays"]
    if "benefits" in fields:
        plan.benefits = fields["benefits"]
    if "active" in data:
        plan.active = bool(data["active"])

    db.session.commit()
    return jsonify(plan.to_dict())


@packages_bp.route("/plans/<int:plan_id>", methods=["DELETE"])
@role_required("super_admin", "manager")
@new_features_required
def delete_plan(plan_id):
    plan = find_plan(g.firm_id, plan_id)
    if not plan:
        return jsonify({"error": "This package could not be found. Please refresh the page and try again."}), 404
    # A plan with purchases against it is retired (active=False), never
    # deleted — PackagePurchase snapshots its own name/hours/price, so the
    # purchase history would still read correctly either way, but this keeps
    # plan_id meaningful for every purchase that still has one.
    if PackagePurchase.query.filter_by(plan_id=plan.id).first():
        return jsonify({"error": "This package has already been purchased, so it cannot be deleted. Please retire it instead."}), 409
    db.session.delete(plan)
    db.session.commit()
    return jsonify({"ok": True})


@packages_bp.route("/purchases", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def list_purchases():
    phone = (request.args.get("phone") or "").strip()
    customer_id = request.args.get("customerId")
    purchases = purchases_for_firm(g.firm_id, phone=phone or None, customer_id=customer_id or None)
    return jsonify([p.to_dict() for p in purchases])


@packages_bp.route("/purchases", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def create_purchase():
    data = request.get_json(silent=True) or {}
    payment_method = (data.get("paymentMethod") or "cash").strip().lower()

    customer = None
    customer_id = data.get("customerId")
    if customer_id:
        customer = db.session.get(Customer, customer_id)
    if not customer:
        return jsonify({"error": "Please select a customer."}), 400

    # The hours are the kid's, not the family's (services.packages), so the
    # sale has to say which kid.
    child = db.session.get(Child, data.get("childId")) if data.get("childId") else None
    if not child or child.parent_id != customer.id:
        return jsonify({"error": "Please select the child this package is for."}), 400

    plan = PackagePlan.query.filter_by(firm_id=g.firm_id, id=data.get("planId"), active=True).first()
    if not plan:
        return jsonify({"error": "Please select a package."}), 400
    if payment_method not in PAYMENT_METHODS:
        return jsonify({"error": "Please choose a payment method: Cash, UPI or Cash + UPI."}), 400
    # Cash + UPI: the UPI part; the cash part is the rest of the price.
    try:
        upi_amount = payments.split_upi(payment_method, payments.read_upi_amount(data), plan.price)
    except payments.SplitAmountError as exc:
        return jsonify({"error": str(exc)}), 400

    firm = db.session.get(Firm, g.firm_id)
    now = datetime.utcnow()

    # A double-tap on Sell over a slow connection used to record two sales,
    # two receipts and twice the revenue. The same plan for the same kid twice
    # within seconds is that, never a real second sale.
    recent = PackagePurchase.query.filter(
        PackagePurchase.firm_id == g.firm_id,
        PackagePurchase.child_id == child.id,
        PackagePurchase.plan_id == plan.id,
        PackagePurchase.purchased_at >= now - timedelta(seconds=DUPLICATE_SALE_WINDOW_SECONDS),
    ).first()
    if recent:
        return jsonify({"error": "This sale has just been recorded.", "purchase": recent.to_dict()}), 409

    def assign():
        purchase = PackagePurchase(
            firm_id=g.firm_id,
            purchase_number=_next_purchase_number(now, firm),
            customer_id=customer.id,
            customer_name=customer.name,
            customer_phone=customer.phone,
            child_id=child.id,
            child_name=child.name,
            plan_id=plan.id,
            plan_name=plan.name,
            hours=plan.hours,
            price_paid=plan.price,
            payment_method=payment_method,
            upi_amount=upi_amount,
            purchased_at=now,
            expires_at=now + timedelta(days=plan.validity_days),
            created_by_name=g.current_admin.name,
        )
        db.session.add(purchase)
        assign.purchase = purchase

    _commit_with_number_retry(assign)
    purchase = assign.purchase

    # The receipt to the parent on WhatsApp, where this zone has that switched
    # on. After the sale's commit, never inside it, and never allowed to fail
    # it: a missing number or an outage at Meta leaves the sale recorded and the
    # receipt marked unsent, to be sent again by hand.
    # In the background (services.background), so the sale answers at once.
    if get_or_create_system_config(g.firm_id).whatsapp_receipts and (purchase.customer_phone or "").strip():
        purchase.receipt_queued = True
        background.run_soon(_send_package_receipt_job, purchase.id)
        db.session.refresh(purchase)
    return jsonify(purchase.to_dict()), 201


def _send_package_receipt_job(purchase_id):
    purchase = db.session.get(PackagePurchase, purchase_id)
    if not purchase or purchase.receipt_sent:
        return
    sent, _ = send_package_receipt_on_whatsapp(purchase)
    if sent:
        db.session.commit()
    else:
        db.session.rollback()


def send_package_receipt_on_whatsapp(purchase):
    """Builds this purchase's receipt and sends it to the parent. Returns
    ``(ok, error)``, the error worded for reception. Does not commit."""
    phone = (purchase.customer_phone or "").strip()
    if not phone:
        return False, "There is no mobile number on file for this purchase, so the receipt cannot be sent on WhatsApp."
    if not whatsapp_budget.can_send():
        return False, whatsapp_budget.LIMIT_REACHED_ERROR

    customer = db.session.get(Customer, purchase.customer_id)
    firm = db.session.get(Firm, purchase.firm_id)
    pdf_bytes = build_package_receipt_pdf(purchase, customer, firm)
    valid_until = (
        purchase.expires_at.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b %Y")
        if purchase.expires_at else "no expiry"
    )
    message_id = notifications.send_package_receipt_document(
        phone,
        pdf_bytes,
        f"{purchase.purchase_number}.pdf",
        package_name=purchase.plan_name,
        child_name=purchase.child_name or "your child",
        hours=purchase.hours,
        valid_until=valid_until,
        purchase_number=purchase.purchase_number,
        amount=float(purchase.price_paid or 0),
    )
    if not message_id:
        return False, "The receipt could not be sent on WhatsApp. Please try again, or share the receipt another way."

    purchase.receipt_whatsapp_message_id = message_id
    purchase.receipt_sent = True
    purchase.receipt_sent_at = datetime.utcnow()
    return True, None


@packages_bp.route("/purchases/<int:purchase_id>/send-receipt", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def send_purchase_receipt(purchase_id):
    """Sends this purchase's receipt on WhatsApp, on request -- whether or not
    the zone's automatic sending is on, and again if the first did not arrive."""
    purchase = PackagePurchase.query.filter_by(firm_id=g.firm_id, id=purchase_id).first()
    if not purchase:
        return jsonify({"error": "This purchase could not be found. Please refresh the page and try again."}), 404
    ok, error = send_package_receipt_on_whatsapp(purchase)
    if not ok:
        db.session.rollback()
        return jsonify({"error": error}), 409
    db.session.commit()
    return jsonify(purchase.to_dict())


@packages_bp.route("/balances", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def balances():
    """``?childIds=1,2`` -- for Register Kid: each listed kid's package at this
    zone that their next check-in would spend, if they have one. Open to Staff,
    who do the check-ins."""
    try:
        child_ids = [int(x) for x in (request.args.get("childIds") or "").split(",") if x.strip()]
    except ValueError:
        return jsonify({"error": "The list of children could not be read. Please refresh the page and try again."}), 400
    return jsonify(balances_for_children(g.firm_id, child_ids[:20]))


@packages_bp.route("/purchases/<int:purchase_id>/receipt.pdf", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@new_features_required
def purchase_receipt_pdf(purchase_id):
    purchase = PackagePurchase.query.filter_by(firm_id=g.firm_id, id=purchase_id).first()
    if not purchase:
        return jsonify({"error": "This purchase could not be found. Please refresh the page and try again."}), 404
    customer = db.session.get(Customer, purchase.customer_id)
    firm = db.session.get(Firm, purchase.firm_id)
    pdf_bytes = build_package_receipt_pdf(purchase, customer, firm)
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"inline; filename={purchase.purchase_number}.pdf"},
    )


@packages_bp.route("/summary", methods=["GET"])
@role_required("super_admin", "manager")
@new_features_required
def summary():
    return jsonify({
        "totalRevenue": total_revenue(g.firm_id),
        "totalPurchases": PackagePurchase.query.filter_by(firm_id=g.firm_id).count(),
    })
