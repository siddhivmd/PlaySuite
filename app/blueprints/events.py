"""The Events section: Birthday Party (kids' birthdays by month, and party
bookings), School Picnic and Others -- each booking with its amount, how it
was paid and a receipt -- and the birthday wishes sent."""
from datetime import datetime

from flask import Blueprint, Response, g, jsonify, request

from ..extensions import db
from ..models import BirthdayNotice, Event, Firm
from ..security import firm_required, role_required
from ..services import background, birthdays, invitations, notifications, whatsapp_budget
from ..services.defaults import get_or_create_system_config
from ..services.payments import ERROR as PAYMENT_METHOD_ERROR, PAYMENT_METHODS, SplitAmountError, read_upi_amount, split_upi
from ..services.receipts import build_event_receipt_pdf
from ..services.validation import has_markup_chars, markup_chars_error

events_bp = Blueprint("events", __name__, url_prefix="/api/events")

CATEGORIES = ("birthday_party", "school_picnic", "other")


@events_bp.route("/birthdays", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def list_birthdays():
    """``?month=1..12`` for one month; no month for View All Birthdays."""
    month = request.args.get("month", type=int)
    if month is not None and not 1 <= month <= 12:
        return jsonify({"error": "Please choose a month between 1 and 12."}), 400
    return jsonify(birthdays.birthday_rows(g.firm_id, month=month))


@events_bp.route("/birthday-notices", methods=["GET"])
@role_required("super_admin", "manager")
@firm_required
def list_birthday_notices():
    rows = (
        BirthdayNotice.query.filter_by(firm_id=g.firm_id)
        .order_by(BirthdayNotice.created_at.desc())
        .limit(200)
        .all()
    )
    return jsonify([r.to_dict() for r in rows])


def _read_event(data, event=None):
    """Applies the request's fields to ``event`` (a new one when None).
    Returns (event, error)."""
    event = event or Event(firm_id=g.firm_id, created_by_name=g.current_admin.name or g.current_admin.email)
    if event.id is None or "category" in data:
        category = (data.get("category") or "other").strip().lower()
        if category not in CATEGORIES:
            return None, "This booking category is not recognised. Please choose Birthday Party, School Picnic or Others."
        event.category = category
    if event.id is None or "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            return None, "Please enter a title for this booking."
        if len(title) > 120:
            return None, "Please keep the title to 120 characters or fewer."
        event.title = title
    if event.id is None or "date" in data:
        try:
            event.event_date = datetime.strptime((data.get("date") or "").strip(), "%Y-%m-%d").date()
        except ValueError:
            return None, "Please choose a valid date for this booking."
    for key, attr, limit, label in (
        ("contactName", "contact_name", 120, "the contact name"),
        ("contactPhone", "contact_phone", 30, "the contact number"),
        ("notes", "notes", 1000, "the notes"),
    ):
        if key in data:
            value = (data.get(key) or "").strip()
            if len(value) > limit:
                return None, f"Please keep {label} to {limit} characters or fewer."
            setattr(event, attr, value)
    # The money: how much, and how it was paid. Asked on every booking.
    if event.id is None or "amount" in data:
        amount = data.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0:
            return None, "Please enter the amount (0 or more)."
        event.amount = amount
    if event.id is None or "paymentMethod" in data:
        method = (data.get("paymentMethod") or "").strip().lower()
        if method not in PAYMENT_METHODS:
            return None, PAYMENT_METHOD_ERROR
        event.payment_method = method
    if event.id is None or "paymentMethod" in data or "amount" in data or "upiAmount" in data:
        try:
            event.upi_amount = split_upi(event.payment_method, read_upi_amount(data), float(event.amount or 0))
        except SplitAmountError as exc:
            return None, str(exc)
    # The birthday child, for the invitation card (services.invitations).
    if "childName" in data:
        child = (data.get("childName") or "").strip() if isinstance(data.get("childName"), (str, type(None))) else None
        if child is None or len(child) > 120:
            return None, "Please enter the birthday child's name in up to 120 characters."
        event.child_name = child or None
    if "childAge" in data:
        age = data.get("childAge")
        if age in (None, ""):
            event.child_age = None
        elif isinstance(age, bool) or not str(age).strip().isdigit() or not 1 <= int(str(age).strip()) <= 18:
            return None, "Please enter the child's new age as a whole number from 1 to 18, or leave it blank."
        else:
            event.child_age = int(str(age).strip())
    if "startTime" in data:
        start = (data.get("startTime") or "").strip() if isinstance(data.get("startTime"), (str, type(None))) else None
        if start:
            try:
                start = datetime.strptime(start, "%H:%M").strftime("%H:%M")
            except ValueError:
                start = None
            if start is None:
                return None, "Please choose a valid party start time."
        elif start is None:
            return None, "Please choose a valid party start time."
        event.start_time = start or None
    if "inviteDesign" in data:
        try:
            invitations.choose_design(event, data.get("inviteDesign"))
        except invitations.DesignError as exc:
            return None, str(exc)
    for label, value in (("Title", event.title), ("Contact name", event.contact_name), ("Notes", event.notes),
                         ("Child's name", event.child_name)):
        if has_markup_chars(value):
            return None, markup_chars_error(label)
    return event, None


def _out(event):
    data = event.to_dict()
    if event.category == "birthday_party":
        data["invitation"] = invitations.summary("event", event)
    return data


# What the invitation card shows: a change to any of it sends a new one.
def _card_state(event):
    return (event.category, event.title, event.event_date, event.start_time, event.child_name, event.child_age,
            event.contact_name, event.contact_phone, event.invite_design)


@events_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def list_events():
    query = Event.query.filter_by(firm_id=g.firm_id)
    category = request.args.get("category")
    if category:
        query = query.filter_by(category=category)
    rows = query.order_by(Event.event_date.desc(), Event.id.desc()).all()
    return jsonify([_out(r) for r in rows])


@events_bp.route("", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def create_event():
    event, error = _read_event(request.get_json(silent=True) or {})
    if error:
        return jsonify({"error": error}), 400
    event.receipt_number = _next_receipt_number(db.session.get(Firm, g.firm_id))
    db.session.add(event)
    db.session.flush()
    # A birthday party: the invitation card with the child's name, to the
    # contact number on WhatsApp, for the family to forward to their guests.
    invitations.queue_for_event(event, "booked")
    db.session.commit()
    # The receipt to the contact number on WhatsApp, where this zone sends
    # receipts automatically -- in the background, after the booking has
    # landed, never able to fail it (as for a visit or a package sale).
    if get_or_create_system_config(g.firm_id).whatsapp_receipts and (event.contact_phone or "").strip():
        event.receipt_queued = True
        background.run_soon(_send_receipt_job, event.id)
    return jsonify(_out(event)), 201


def send_receipt_on_whatsapp(event):
    """Builds this booking's receipt and sends it. Returns ``(ok, error)``,
    the error worded for reception. Does not commit."""
    phone = (event.contact_phone or "").strip()
    if not phone:
        return False, "Please add the contact number to send the receipt on WhatsApp."
    if not whatsapp_budget.can_send():
        return False, whatsapp_budget.LIMIT_REACHED_ERROR
    if not event.receipt_number:
        event.receipt_number = _next_receipt_number(db.session.get(Firm, event.firm_id))
    pdf = build_event_receipt_pdf(event, db.session.get(Firm, event.firm_id))
    message_id = notifications.send_event_receipt_document(
        phone, pdf, f"{event.receipt_number}.pdf",
        booking=event.title, receipt_number=event.receipt_number, amount=float(event.amount or 0),
    )
    if not message_id:
        return False, "The receipt could not be sent on WhatsApp. Please try again, or share the receipt another way."
    event.receipt_whatsapp_message_id = message_id
    event.receipt_sent = True
    event.receipt_sent_at = datetime.utcnow()
    return True, None


def _send_receipt_job(event_id):
    event = db.session.get(Event, event_id)
    if not event or event.receipt_sent:
        return
    sent, _ = send_receipt_on_whatsapp(event)
    if sent:
        db.session.commit()
    else:
        db.session.rollback()


@events_bp.route("/<int:event_id>/send-receipt", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def send_receipt(event_id):
    """Sends this booking's receipt on WhatsApp on request -- whether or not
    the zone sends receipts automatically, and again if the first did not
    arrive."""
    event = Event.query.filter_by(id=event_id, firm_id=g.firm_id).first()
    if not event:
        return jsonify({"error": "This booking could not be found. Please refresh the page and try again."}), 404
    ok, error = send_receipt_on_whatsapp(event)
    if not ok:
        db.session.rollback()
        return jsonify({"error": error}), 409
    db.session.commit()
    return jsonify(_out(event))


@events_bp.route("/<int:event_id>/send-invitation", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def send_invitation(event_id):
    """Sends the birthday invitation card to the contact number (again)."""
    event = Event.query.filter_by(id=event_id, firm_id=g.firm_id).first()
    if not event:
        return jsonify({"error": "This booking could not be found. Please refresh the page and try again."}), 404
    if event.category != "birthday_party":
        return jsonify({"error": "Invitation cards are for Birthday Party bookings."}), 400
    if not (event.child_name or event.title or "").strip():
        return jsonify({"error": "Please add the birthday child's name to the booking first."}), 400
    if not (event.contact_phone or "").strip():
        return jsonify({"error": "Please add the contact number to send the invitation on WhatsApp."}), 400
    try:
        invitations.choose_design(event, (request.get_json(silent=True) or {}).get("design"))
    except invitations.DesignError as exc:
        return jsonify({"error": str(exc)}), 400
    invitations.queue_for_event(event, "sent by staff")
    db.session.commit()
    return jsonify(_out(event))


def _next_receipt_number(firm):
    """EVT-<zone>-<ms>, unique like a visit's bill number (see
    services.visits.next_bill_number)."""
    stamp = int(datetime.utcnow().timestamp() * 1000)
    while Event.query.filter_by(firm_id=firm.id, receipt_number=f"EVT-{firm.code}-{stamp}").first():
        stamp += 1
    return f"EVT-{firm.code}-{stamp}"


@events_bp.route("/<int:event_id>/receipt.pdf", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def event_receipt_pdf(event_id):
    event = Event.query.filter_by(id=event_id, firm_id=g.firm_id).first()
    if not event:
        return jsonify({"error": "This booking could not be found. Please refresh the page and try again."}), 404
    if not event.receipt_number:
        event.receipt_number = _next_receipt_number(db.session.get(Firm, g.firm_id))
        db.session.commit()
    pdf = build_event_receipt_pdf(event, db.session.get(Firm, event.firm_id))
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f"inline; filename={event.receipt_number}.pdf"})


@events_bp.route("/<int:event_id>", methods=["PATCH"])
@role_required("super_admin", "manager", "staff")
@firm_required
def update_event(event_id):
    event = Event.query.filter_by(id=event_id, firm_id=g.firm_id).first()
    if not event:
        return jsonify({"error": "This booking could not be found. Please refresh the page and try again."}), 404
    data = request.get_json(silent=True) or {}
    before = _card_state(event)
    event, error = _read_event(data, event)
    if error:
        db.session.rollback()
        return jsonify({"error": error}), 400
    if _card_state(event) != before and event.category == "birthday_party":
        invitations.queue_for_event(event, "details changed")
    db.session.commit()
    return jsonify(_out(event))


@events_bp.route("/<int:event_id>", methods=["DELETE"])
@role_required("super_admin", "manager")
@firm_required
def delete_event(event_id):
    Event.query.filter_by(id=event_id, firm_id=g.firm_id).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True})
