from datetime import datetime

from flask import Blueprint, Response, g, jsonify, request

from ..extensions import db
from ..models import Cancellation, CheckinSession, Child, Customer, Firm
from ..security import firm_required, firm_scope, get_scoped, role_required
from ..services import background, notifications, packages, pos, visits
from ..services.fm_common import FmError
from ..services.analytics import _resolve_ist_date_bounds
from ..services.billing import parse_socks_quantity, parse_socks_sizes
from ..services.features import new_features_enabled, new_features_required
from ..services.payments import ERROR as PAYMENT_METHOD_ERROR, SplitAmountError, read_upi_amount
from ..services.receipts import build_receipt_pdf, build_refund_slip_pdf
from ..services.validation import has_markup_chars, markup_chars_error
# The visit logic itself lives in services.visits, shared with the offline
# sync endpoint (blueprints.sync). These names are kept so everything that
# imported them from here still finds them.
from ..services.visits import (  # noqa: F401
    CANCELLED_RECEIPT_ERROR,
    NUMBER_ALLOCATION_ATTEMPTS,
    PAYMENT_METHODS,
    QuotedAmountChanged,
    VisitError,
    commit_with_number_retry as _commit_with_number_retry,
    firm_for as _firm_for,
    next_bill_number as _next_bill_number,
    next_invoice_number as _next_invoice_number,
    next_refund_number as _next_refund_number,
    send_receipt_on_whatsapp as _send_receipt_on_whatsapp,
)

checkins_bp = Blueprint("checkins", __name__, url_prefix="/api/checkins")


def _refused(exc):
    """A VisitError as these endpoints have always answered it: the message
    (and any extra fields), with no sync-only ``code``."""
    return jsonify(exc.body()), exc.status


def _refused_after_tab(exc, tab_done):
    """A check-out refused *after* the café tab was paid (the tab is paid
    first): staff must know the money was taken, so it isn't taken twice."""
    body = exc.body()
    if tab_done and tab_done.get("action") == "settled":
        body["error"] = (f"The café tab ({pos.fm.rupees(tab_done['total'])}) was paid, but the check-out "
                         f"could not be completed: {body.get('error', '')}")
        body["tab"] = tab_done
    return jsonify(body), exc.status


@checkins_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def list_checkins():
    query = firm_scope(CheckinSession.query, CheckinSession)
    status = request.args.get("status")
    if status:
        query = query.filter_by(status=status)
    if status == "checked_in":
        # Sold at the ticket counter but not through the gate yet (no waiver,
        # or not walked in): not playing. They are on Play Sessions as
        # "not entered" until the gate scans them in.
        query = query.filter(~CheckinSession.id.in_(visits.awaiting_gate_ids()))
    bill_number = request.args.get("billNumber")
    if bill_number:
        query = query.filter_by(bill_number=bill_number)
    if request.args.get("mine") == "true":
        query = query.filter_by(created_by_id=g.current_admin.id)
    # One IST day only ("today" or YYYY-MM-DD): what the Today's Check-ins and
    # Checked Out screens show. Without it every check-in the zone ever had is
    # sent — and those screens refresh every 15 seconds, so the list they
    # downloaded grew by a day's worth of rows every day. Checked-out rows are
    # matched on when they left, everything else on when they arrived, the
    # same day each screen has always filtered on in the client.
    day = request.args.get("date")
    if day:
        try:
            start, end, _ = _resolve_ist_date_bounds(None if day == "today" else day)
        except ValueError:
            return jsonify({"error": "The date must be today or a date in YYYY-MM-DD format."}), 400
        column = CheckinSession.check_out_time if status == "checked_out" else CheckinSession.check_in_time
        query = query.filter(column >= start, column < end)
    # Checked-out lists read best with the most recent check-OUT on top (the
    # last person to leave); every other view is ordered by check-in time.
    if status == "checked_out":
        checkins = query.order_by(CheckinSession.check_out_time.desc()).all()
    else:
        checkins = query.order_by(CheckinSession.check_in_time.desc()).all()
    # Which open visits came in through the gate: the Live Floor's check-out
    # then asks whether the kid is leaving for good or coming back.
    from ..fm_models import GateTicket

    open_ids = [c.id for c in checkins if c.status == "checked_in"]
    gated = {cid for (cid,) in db.session.query(GateTicket.checkin_id).filter(
        GateTicket.checkin_id.in_(open_ids or [0]), GateTicket.inside.is_(True))}
    return jsonify([{**c.to_dict(), "gateInside": c.id in gated} for c in checkins])


@checkins_bp.route("", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def create_checkin():
    data = request.get_json(silent=True) or {}
    customer_id = data.get("customerId")
    child_ids = data.get("childIds")
    if child_ids is None and data.get("childId") is not None:
        child_ids = [data.get("childId")]
    planned_duration = data.get("plannedDuration")
    payment_method = (data.get("paymentMethod") or "cash").strip().lower()
    notes = (data.get("notes") or "").strip()
    if has_markup_chars(notes):
        return jsonify({"error": markup_chars_error("Note")}), 400
    socks_quantity, socks_error = parse_socks_quantity(data.get("socksQuantity"))
    if socks_error:
        return jsonify({"error": socks_error}), 400

    socks_sizes, socks_error = parse_socks_sizes(data.get("socksSizes"), socks_quantity)
    if socks_error:
        return jsonify({"error": socks_error}), 400

    customer = db.session.get(Customer, customer_id) if customer_id else None
    if not customer or not child_ids or not planned_duration:
        return jsonify({"error": "Please choose a family, at least one child and a play time."}), 400
    if planned_duration not in (30, 60):
        return jsonify({"error": "Please choose a play time of 30 or 60 minutes."}), 400
    # Each kid's own plan, in childIds order -- siblings on one bill need not
    # play for the same time. Optional: absent, every kid gets plannedDuration,
    # which is all a client from before this sends.
    planned_durations = data.get("plannedDurations")
    if planned_durations is not None:
        if (
            not isinstance(planned_durations, list)
            or len(planned_durations) != len(child_ids)
            or any(isinstance(p, bool) or p not in (30, 60) for p in planned_durations)
        ):
            return jsonify({"error": "Please choose a play time of 30 or 60 minutes for each child."}), 400
    if payment_method not in PAYMENT_METHODS:
        return jsonify({"error": PAYMENT_METHOD_ERROR}), 400
    # Cash + UPI: the UPI part; the cash part is the rest of the bill.
    try:
        upi_amount = read_upi_amount(data)
    except SplitAmountError as exc:
        return jsonify({"error": str(exc)}), 400

    firm = db.session.get(Firm, g.firm_id)
    if not firm:
        return jsonify({"error": "This branch could not be found. Please refresh the page and try again."}), 404

    children = []
    for child_id in child_ids:
        child = db.session.get(Child, child_id)
        if not child or child.parent_id != customer.id:
            return jsonify({"error": "One of the selected children could not be found. "
                                     "Please refresh the page and try again."}), 400
        conflict = visits.open_session_error(child, firm)
        if conflict:
            # Only ever the message here, as before the sync endpoint existed.
            return jsonify({"error": conflict.error}), conflict.status
        children.append(child)

    # A kid checked out earlier today whose gate ticket still has play time:
    # a second visit here would charge the family again for time already paid.
    # Refused with the reason; a manager may go ahead (overrideTicket), and the
    # old ticket is then closed so the kid can't also walk back in on it.
    from ..services import gate

    held = []
    for child in children:
        found = gate.reentry_ticket(child.id)
        if found:
            held.append((child, found[0], found[1]))
    is_manager = g.current_admin.role in ("super_admin", "manager")
    if held and data.get("overrideTicket") is not True:
        child, ticket, left = held[0]
        return jsonify({
            "error": (f"{child.name} has a gate ticket ({ticket.ticket_number}) with {gate._left_text(left)} left "
                      "today. Scan it at the gate instead of checking in again."),
            "ticketTimeLeft": [{"childName": c.name, "ticketNumber": t.ticket_number, "secondsLeft": s}
                               for c, t, s in held],
            "canOverride": is_manager,
        }), 409
    if held and not is_manager:
        return jsonify({"error": "Only a manager can check in a kid whose gate ticket still has time"}), 403

    # Spend each kid's package on the visit (services.packages) -- only when
    # the client asks. A client that doesn't know about packages (the Play
    # build, a portal tab opened before them) quoted the full price, and
    # quietly billing less than reception just collected is as wrong as more.
    use_package = data.get("usePackage") is True and new_features_enabled(firm.id)

    # What reception's screen told the family to pay, when the client sends it.
    # Package cover depends on a balance that can move between that screen and
    # this request (another counter, an expiry, a price edit), so a different
    # total here is refused rather than billed -- the client re-reads and
    # quotes again.
    expected_amount = data.get("expectedAmount")
    if expected_amount is not None:
        if isinstance(expected_amount, bool) or not isinstance(expected_amount, (int, float)):
            return jsonify({"error": "The expected amount must be a number."}), 400

    try:
        created = visits.check_in(
            firm,
            g.current_admin,
            participants=lambda: (customer, children),
            planned_duration=planned_duration,
            payment_method=payment_method,
            upi_amount=upi_amount,
            notes=notes,
            socks_quantity=socks_quantity,
            use_package=use_package,
            expected_amount=expected_amount,
            planned_durations=planned_durations,
            socks_sizes=socks_sizes,
        )
    except VisitError as exc:
        return _refused(exc)

    if held:
        for _child, ticket, _left in held:
            gate.close_for_reception_checkin(ticket)
        db.session.commit()
    return jsonify([c.to_dict() for c in created]), 201


@checkins_bp.route("/<int:checkin_id>", methods=["PATCH"])
@role_required("super_admin", "manager", "staff")
@firm_required
def checkout_checkin(checkin_id):
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    try:
        visits.check_out_guard(checkin)
        visits.gate_exit_guard(checkin, g.current_admin.role)
    except VisitError as exc:
        return _refused(exc)

    firm = _firm_for(checkin)
    if not firm:
        return jsonify({"error": "This branch could not be found. Please refresh the page and try again."}), 404

    # The answer to "Return gift?" in the check-out popup.
    #
    # Optional, and absent means "not asked" (stored as NULL), not "no": the app
    # on reception's phones updates on its own schedule, and a version that does
    # not ask the question must still be able to check a kid out. Anything that
    # is present has to be a real boolean -- the string "false" is truthy, and
    # coercing it would record a gift nobody handed over.
    data = request.get_json(silent=True) or {}
    return_gift = data.get("returnGift")
    if return_gift is not None and not isinstance(return_gift, bool):
        return jsonify({"error": "Please answer Yes or No for the return gift."}), 400

    # What was actually handed over. Only meaningful alongside returnGift=True
    # — a name typed and then the toggle flipped to No before confirming must
    # not linger on the record, so anything else is dropped rather than stored.
    return_gift_name = (data.get("returnGiftName") or "").strip() or None
    if return_gift_name and len(return_gift_name) > 120:
        return jsonify({"error": "The return gift name must be 120 characters or fewer."}), 400
    if has_markup_chars(return_gift_name):
        return jsonify({"error": markup_chars_error("Return gift name")}), 400
    # Required only from a client that sends the field at all. The app build on
    # Play (versionCode 16) predates the name and sends {"returnGift": true}
    # alone; refusing that would leave reception unable to check a kid out with
    # a gift until every phone updates. The portal and newer app builds always
    # send the key, so a blank name from them is still refused.
    if not return_gift:
        return_gift_name = None
    elif not return_gift_name and "returnGiftName" in data:
        return jsonify({"error": "Please enter the name of the return gift that was given."}), 400

    # The answer to "Did they take their socks?" — same optionality as
    # returnGift, and for the same reason (an older client that doesn't ask
    # must still be able to check a kid out).
    socks_taken = data.get("socksTaken")
    if socks_taken is not None and not isinstance(socks_taken, bool):
        return jsonify({"error": "Please answer Yes or No for whether the socks were taken."}), 400

    try:
        extra_gift = visits.parse_extra_gift(data.get("extraGift"))
    except VisitError as exc:
        return _refused(exc)

    # The kid's unpaid café tab (pos.checkout_tab): collected here, or let go
    # with a reason. A client that doesn't send "tab" at all (the Android app
    # until it learns about tabs) checks out as before; the tab stays owed and
    # shows on the unpaid tabs list as left without paying.
    tab_orders = pos.checkout_tab(checkin)
    try:
        tab_done = pos.checkout_tab_answer(firm, tab_orders, data.get("tab"))
        db.session.commit()
    except pos.TabNeedsAnswer as exc:
        db.session.rollback()
        return jsonify({"error": exc.message, "openTab": exc.tab}), 409
    except FmError as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), exc.status

    # A kid who came in through the gate: "final" (leaving for good) closes the
    # gate ticket, "return" keeps the time left for a re-entry. Absent (the
    # phone app, an older page) keeps the ticket open, as before.
    leaving = data.get("leaving")
    if leaving not in (None, "final", "return"):
        return jsonify({"error": "leaving must be final or return"}), 400

    try:
        visits.check_out(
            checkin,
            firm,
            return_gift=return_gift,
            return_gift_name=return_gift_name,
            socks_taken=socks_taken,
            extra_gift=extra_gift,
            leaving_for_good=leaving == "final",
        )
    except VisitError as exc:
        return _refused_after_tab(exc, tab_done)
    body = checkin.to_dict()
    if tab_done and tab_done["action"] == "left":
        pos.leave_tab_unpaid(tab_orders, tab_done["reason"], checkin.child_name)
        db.session.commit()
    if tab_done:
        body["tab"] = tab_done
    elif tab_orders:
        body["tab"] = {"action": "unpaid", "count": len(tab_orders),
                       "total": round(sum(float(o.total) for o in tab_orders), 2)}
    return jsonify(body)


@checkins_bp.route("/<int:checkin_id>/tab", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def checkout_tab(checkin_id):
    """What the check-out screen should collect from the café tab."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    return jsonify(pos.tab_summary(pos.checkout_tab(checkin)))


@checkins_bp.route("/<int:checkin_id>/extend", methods=["PATCH"])
@role_required("super_admin", "manager", "staff")
@firm_required
def extend_checkin(checkin_id):
    """One-time +30 minute extension for a 30-minute plan (30 -> 60 min, flat
    fee), or 30 more minutes of the visit's own package -- see
    services.visits.extend."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    now = datetime.utcnow()
    try:
        visits.extend_guard(checkin, now)
    except VisitError as exc:
        return _refused(exc)

    data = request.get_json(silent=True) or {}
    payment_method = (data.get("paymentMethod") or "").strip().lower()
    try:
        upi_amount = read_upi_amount(data)
    except SplitAmountError as exc:
        return jsonify({"error": str(exc)}), 400
    try:
        visits.extend(
            checkin, payment_method=payment_method, use_package=data.get("usePackage"), at=now,
            upi_amount=upi_amount,
        )
    except VisitError as exc:
        return _refused(exc)
    return jsonify(checkin.to_dict())


@checkins_bp.route("/<int:checkin_id>/add-socks", methods=["PATCH"])
@role_required("super_admin", "manager", "staff")
@new_features_required
@firm_required
def add_socks(checkin_id):
    """Sells more socks to a kid already on the floor — the parent realising
    mid-play that they want a pair (or another pair), rather than everything
    being decided at check-in. Only ever adds to what is already on the
    session (see CheckinSession.socks_quantity), so a kid who bought socks at
    check-in and more later still has exactly one socks line, priced
    correctly, when they check out."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    try:
        visits.add_socks_guard(checkin)
    except VisitError as exc:
        return _refused(exc)

    data = request.get_json(silent=True) or {}
    quantity, error = parse_socks_quantity(data.get("quantity"))
    if error:
        return jsonify({"error": error}), 400
    if quantity < 1:
        return jsonify({"error": "Please add at least one pair of socks."}), 400
    # The new pairs' sizes, optional, as at check-in.
    sizes, error = parse_socks_sizes(data.get("sizes"), quantity)
    if error:
        return jsonify({"error": error.replace("socksSizes", "sizes")}), 400

    firm = _firm_for(checkin)
    if not firm:
        return jsonify({"error": "This branch could not be found. Please refresh the page and try again."}), 404
    try:
        visits.add_socks(checkin, firm, quantity, sizes=sizes)
    except VisitError as exc:
        return _refused(exc)
    return jsonify(checkin.to_dict())


@checkins_bp.route("/<int:checkin_id>/return-gift", methods=["PATCH"])
@role_required("super_admin", "manager", "staff")
@new_features_required
@firm_required
def update_return_gift(checkin_id):
    """Corrects the return-gift answer after check-out — reception forgot to
    type the gift's name in the checkout popup, or typed the wrong one.
    Checked-out only: a session that hasn't checked out yet still has the
    original popup to answer this with, and a cancelled one was never given
    anything."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    try:
        visits.change_gift_guard(checkin)
    except VisitError as exc:
        return _refused(exc)

    data = request.get_json(silent=True) or {}
    fields, error = parse_gift_change(data)
    if error:
        return jsonify({"error": error}), 400
    try:
        visits.change_gift(checkin, **fields)
    except VisitError as exc:
        return _refused(exc)
    return jsonify(checkin.to_dict())


def parse_gift_change(data):
    """The body of a return-gift correction as keyword arguments for
    services.visits.change_gift, or ``(None, error)``. Shared with the sync
    endpoint's change_gift action."""
    if "returnGift" not in data and "returnGiftName" not in data:
        return None, "Please say whether a return gift was given, or enter the gift's name."
    fields = {}
    if "returnGift" in data:
        return_gift = data.get("returnGift")
        if not isinstance(return_gift, bool):
            return None, "Please answer Yes or No for the return gift."
        fields["return_gift"] = return_gift
    if "returnGiftName" in data:
        name = (data.get("returnGiftName") or "").strip()
        if len(name) > 120:
            return None, "The return gift name must be 120 characters or fewer."
        if has_markup_chars(name):
            return None, markup_chars_error("Return gift name")
        fields["return_gift_name"] = name or None
    return fields, None


@checkins_bp.route("/<int:checkin_id>/cancel", methods=["POST"])
@role_required("super_admin", "manager")
@firm_required
def cancel_checkin(checkin_id):
    """Cancel/refund a session — Manager and Super Admin only. Records a
    Cancellation row (for the Super Admin dashboard) and notifies the parent
    over WhatsApp."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    if checkin.status == "cancelled":
        return jsonify({"error": "This session has already been cancelled."}), 409
    # checkout_checkin already refuses to check out a cancelled session; this
    # is the missing other direction. Without it, a stale "Currently Playing"
    # view (up to 15s old) or a double-tap could send a cancel request after
    # the same kid was already checked out elsewhere, silently overwriting a
    # completed, paid, invoiced checkout to "cancelled" — which is exactly
    # what then made its receipt 409 ("generated at check-out") even though
    # it still showed as checked out in whatever list had already been
    # fetched before the cancel landed.
    if checkin.status == "checked_out":
        return jsonify({"error": "This session has already been checked out, so it cannot be cancelled."}), 409

    firm = _firm_for(checkin)
    if not firm:
        return jsonify({"error": "This branch could not be found. Please refresh the page and try again."}), 404

    data = request.get_json(silent=True) or {}
    # Free text, not a closed vocabulary. `Cancellation.REASONS` are still offered as
    # one-tap suggestions in the apps, but forcing every refund into one of five
    # buckets meant anything else got filed under the nearest wrong label, and the
    # refund slip then told the parent something that hadn't happened. Only the
    # column width is enforced, so a long reason is rejected rather than truncated
    # into nonsense by the database.
    reason = (data.get("reason") or "").strip()
    if not reason:
        return jsonify({"error": "Please enter a reason for the cancellation."}), 400
    if len(reason) > Cancellation.REASON_MAX_LENGTH:
        return jsonify({
            "error": f"The reason must be {Cancellation.REASON_MAX_LENGTH} characters or fewer."
        }), 400
    if has_markup_chars(reason):
        return jsonify({"error": markup_chars_error("Reason")}), 400
    try:
        refund_amount = float(data.get("refundAmount"))
    except (TypeError, ValueError):
        return jsonify({"error": "Please enter the refund amount."}), 400
    if refund_amount < 0:
        return jsonify({"error": "The refund amount cannot be negative."}), 400
    # What this cancellation may give back.
    #
    # paid_amount is everything collected on the session — play fee, the
    # extension fee if it was extended, and any socks. Socks come **out** of it
    # again: a pair of socks leaves the building on the kid's feet, so there is
    # nothing to give back and the money for it was never in question. Refunding
    # it would hand back cash for goods the zone has already lost.
    #
    # The floor at zero is for the degenerate case of a zone that has priced
    # play at 0 and sold only socks — refundable must never come out negative
    # and start rejecting a perfectly valid refund of 0.
    socks_amount = float(checkin.socks_amount or 0)
    refundable = checkin.refundable_amount
    if refund_amount > refundable:
        if socks_amount > 0:
            return jsonify({
                "error": (
                    f"The refund amount cannot exceed Rs. {refundable:.0f}. Socks "
                    f"(Rs. {socks_amount:.0f}) are not refundable once taken."
                )
            }), 400
        return jsonify({"error": "The refund amount cannot exceed the amount paid for this session."}), 400

    # How many of the package minutes this visit spent go back to the package
    # — the manager's choice, like the refund: a kid who played most of the
    # visit needn't get it all back. Whole 30-minute blocks, from 0 up to what
    # the visit spent. Absent (an older client, or no package) gives back all
    # of it, as cancelling always did.
    returned_requested = None
    if data.get("packageMinutesReturned") is not None:
        raw = data.get("packageMinutesReturned")
        if isinstance(raw, bool) or not isinstance(raw, int):
            return jsonify({"error": "The package minutes to return must be a whole number."}), 400
        spent_now = checkin.package_minutes or 0
        if raw < 0 or raw > spent_now or raw % packages.BLOCK_MINUTES:
            return jsonify({
                "error": f"The package minutes to return must be between 0 and {spent_now}, "
                         f"in steps of {packages.BLOCK_MINUTES}."
            }), 400
        returned_requested = raw

    # The kid's unpaid café tab: a cancelled visit still ate what it ate. As at
    # check-out it is paid now or left unpaid with a reason; a client that
    # doesn't send "tab" (the Android app today) cancels as before and the
    # tab stays owed. Paid before the cancel is claimed, like a check-out.
    tab_orders = pos.checkout_tab(checkin)
    try:
        tab_done = pos.checkout_tab_answer(firm, tab_orders, data.get("tab"))
        db.session.commit()
    except pos.TabNeedsAnswer as exc:
        db.session.rollback()
        return jsonify({"error": exc.message, "openTab": exc.tab}), 409
    except FmError as exc:
        db.session.rollback()
        return jsonify({"error": exc.message}), exc.status

    admin = g.current_admin

    # Same claim as checkout, from the other direction: only one of the two may
    # move a session out of `checked_in`. Without it, a cancel arriving while a
    # checkout was in flight wrote a Cancellation over a completed, invoiced
    # sale — the money counted as both taken and refunded.
    claim = {"won": False}
    cancellation = None

    def claim_and_refund():
        nonlocal cancellation
        claim["won"] = bool(
            CheckinSession.query
            .filter(CheckinSession.id == checkin.id, CheckinSession.status == "checked_in")
            .update({"status": "cancelled"}, synchronize_session=False)
        )
        if not claim["won"]:
            return
        # The package minutes this visit spent go back to the package, in the
        # same transaction as the cancel -- re-run with it on a retry.
        #
        # Read again under the row lock the claim just took, not off `checkin`:
        # an extension from the package can commit between this request's first
        # read and the claim, and MySQL's REPEATABLE READ would otherwise hand
        # back the pre-extension figure -- returning 30 of the 60 minutes spent.
        purchase_id, spent = (
            db.session.query(CheckinSession.package_purchase_id, CheckinSession.package_minutes)
            .filter(CheckinSession.id == checkin.id)
            .with_for_update()
            .one()
        )
        spent = spent or 0
        # Never more than the visit spent, even if an extension changed it
        # since the request was checked.
        returned = spent if returned_requested is None else min(returned_requested, spent)
        packages.give_back_minutes(purchase_id, returned)
        cancellation = Cancellation(
            firm_id=checkin.firm_id,
            checkin_id=checkin.id,
            bill_number=checkin.bill_number,
            refund_number=_next_refund_number(datetime.utcnow(), firm),
            customer_name=checkin.parent_name,
            phone=checkin.phone,
            child_name=checkin.child_name,
            manager_id=admin.id,
            manager_name=admin.name or admin.email,
            refund_amount=refund_amount,
            package_minutes_returned=returned if purchase_id else None,
            reason=reason,
        )
        db.session.add(cancellation)
        # A visit sold at the Ticket Counter has a gate ticket: void it in the
        # same transaction (no second refund -- this cancellation is the
        # refund), so the refunded kid can't scan back in on it.
        from ..services.gate import void_for_cancelled_visit

        void_for_cancelled_visit(checkin.id, reason)

    _commit_with_number_retry(claim_and_refund)
    if not claim["won"]:
        message = "This session is no longer active, so it cannot be cancelled."
        if tab_done and tab_done["action"] == "settled":
            message = f"The café tab ({pos.fm.rupees(tab_done['total'])}) was paid, but {message[0].lower()}{message[1:]}"
        return jsonify({"error": message, **({"tab": tab_done} if tab_done else {})}), 409

    if tab_done and tab_done["action"] == "left":
        pos.leave_tab_unpaid(tab_orders, tab_done["reason"], checkin.child_name)
        db.session.commit()
    elif tab_orders and not tab_done and pos.note_unpaid_tab(
            tab_orders, "Visit cancelled without collecting the café tab"):
        db.session.commit()
    # The WhatsApp notice to the parent follows in the background
    # (services.background): the cancellation is recorded, and reception
    # shouldn't wait on Meta for it.
    background.run_soon(_send_cancellation_notice_job, cancellation.id)
    db.session.refresh(cancellation)
    body = cancellation.to_dict()
    if tab_done:
        body["tab"] = tab_done
    elif tab_orders:
        body["tab"] = {"action": "unpaid", "count": len(tab_orders),
                       "total": round(sum(float(o.total) for o in tab_orders), 2)}
    return jsonify(body)


def _send_cancellation_notice_job(cancellation_id):
    cancellation = db.session.get(Cancellation, cancellation_id)
    if not cancellation or cancellation.whatsapp_message_id:
        return
    message_id = notifications.send_cancellation_notice(
        cancellation.phone, cancellation.child_name, cancellation.reason, float(cancellation.refund_amount or 0)
    )
    cancellation.notified = bool(message_id)
    cancellation.whatsapp_message_id = message_id
    db.session.commit()


@checkins_bp.route("/<int:checkin_id>/revert", methods=["POST"])
@role_required("super_admin", "manager")
def revert_cancellation(checkin_id):
    """Reverts a previously cancelled session back to active checked_in status,
    and removes its cancellation record so analytics and accounting stay accurate."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    if checkin.status != "cancelled":
        return jsonify({"error": "This session is not cancelled, so there is nothing to revert."}), 400

    # One-time, like checkout and cancel: two taps (or two managers) must not
    # both un-cancel, or the package below would be spent twice for one visit.
    claimed = (
        CheckinSession.query
        .filter(CheckinSession.id == checkin.id, CheckinSession.status == "cancelled")
        .update({"status": "checked_in"}, synchronize_session=False)
    )
    if not claimed:
        db.session.rollback()
        return jsonify({"error": "This session is not cancelled, so there is nothing to revert."}), 409

    cancellations = (
        firm_scope(Cancellation.query, Cancellation)
        .filter_by(checkin_id=checkin.id)
        .all()
    )

    # The cancel gave some (or all) of this visit's package minutes back;
    # un-cancelling takes exactly those again -- expired or not, since the
    # visit happened before expiry -- or refuses if the package no longer has
    # them. A cancellation from before the choice existed gave back all of them.
    if checkin.package_purchase_id:
        returned = sum(
            (c.package_minutes_returned if c.package_minutes_returned is not None else (checkin.package_minutes or 0))
            for c in cancellations
        ) if cancellations else (checkin.package_minutes or 0)
        try:
            packages.spend_minutes(checkin.package_purchase_id, returned, allow_expired=True)
        except packages.PackageBalanceChanged:
            db.session.rollback()
            return jsonify({"error": "The child's package no longer has the hours this visit used, "
                                     "so the cancellation cannot be reverted."}), 409
    for cancellation in cancellations:
        db.session.delete(cancellation)
    db.session.commit()
    db.session.refresh(checkin)

    return jsonify({
        "success": True,
        "message": "The cancellation has been reverted.",
        "checkin": checkin.to_dict(),
    })



def _load_receipt_group(bill_number):
    """Every session on one bill. Firm-scoped: a bill number is only unique
    *within* a zone (see _next_bill_number), and an unscoped lookup here would
    be the one place a caller could pull another zone's receipt by guessing a
    number rather than an id."""
    checkins = (
        firm_scope(CheckinSession.query, CheckinSession)
        .filter_by(bill_number=bill_number)
        .order_by(CheckinSession.id)
        .all()
    )
    if not checkins:
        return None, None
    customer = db.session.get(Customer, checkins[0].customer_id)
    return checkins, customer


def _receipt_response(checkins, customer, filename):
    pdf_bytes = build_receipt_pdf(
        checkins, customer, checkins[0].created_by_name, _firm_for(checkins[0])
    )
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"inline; filename={filename}.pdf"},
    )


# ---------------------------------------------------------------------------
# Sending a receipt to the parent on WhatsApp
# ---------------------------------------------------------------------------

@checkins_bp.route("/<int:checkin_id>/send-receipt", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def send_receipt(checkin_id):
    """Sends this session's receipt to the parent on WhatsApp, on request.

    Always available regardless of the zone's auto-send setting — a parent who
    asks for their bill at the counter should get it whether or not the zone
    has automatic sending switched on. Re-sending is allowed on purpose: the
    usual reason anyone presses this twice is that the first one did not
    arrive.
    """
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404

    ok, error = _send_receipt_on_whatsapp(checkin)
    if not ok:
        db.session.rollback()
        return jsonify({"error": error}), 409
    db.session.commit()
    return jsonify(checkin.to_dict())


@checkins_bp.route("/<int:checkin_id>/receipt.pdf", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def receipt_pdf_for_child(checkin_id):
    """Final receipt for a single child, available only once that child has
    checked out — this is the only point a receipt is issued."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This receipt could not be found. Please refresh the page and try again."}), 404
    if checkin.status == "cancelled":
        return jsonify({"error": CANCELLED_RECEIPT_ERROR}), 409
    if checkin.status != "checked_out":
        return jsonify({"error": "The receipt will be available after check-out."}), 409

    # No ownership check here: any of the three roles can list this checkin
    # (Currently Playing / Checked Out) and check it out regardless of who
    # created it (create_checkin/checkout_checkin have no such restriction),
    # so gating the receipt to the original creator only broke a staff
    # member's own just-completed checkout when someone else had checked
    # that kid in — "My History"'s own scoping is enforced by its `mine=true`
    # list filter, not by this endpoint. The *firm* boundary is enforced,
    # though: get_scoped above is what keeps this to the caller's own zone.
    customer = db.session.get(Customer, checkin.customer_id)
    return _receipt_response([checkin], customer, checkin.bill_number)


@checkins_bp.route("/receipt/<bill_number>.pdf", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def receipt_pdf(bill_number):
    checkins, customer = _load_receipt_group(bill_number)
    if not checkins:
        return jsonify({"error": "This receipt could not be found. Please refresh the page and try again."}), 404

    # A receipt only exists once a child has checked out. Show only the
    # checked-out sessions on this bill; if none are out yet, there is no
    # receipt to print.
    checked_out = [c for c in checkins if c.status == "checked_out"]
    if not checked_out:
        # Every kid on this bill was cancelled — say so, rather than sending
        # staff to a Check-Out list none of them can appear in.
        if all(c.status == "cancelled" for c in checkins):
            return jsonify({"error": CANCELLED_RECEIPT_ERROR}), 409
        return jsonify({"error": "The receipt will be available after check-out."}), 409

    # See receipt_pdf_for_child above for why there's no ownership check here.
    return _receipt_response(checked_out, customer, bill_number)


@checkins_bp.route("/<int:checkin_id>/refund-slip.pdf", methods=["GET"])
@role_required("super_admin", "manager", "staff")
def refund_slip_pdf(checkin_id):
    """Refund slip for a cancelled session — the document that stands in for a
    receipt. A cancelled kid never checks out, so no receipt is ever issued for
    them; this gives the parent (and the day's books) proof of the refund, with
    the reason and who processed it."""
    checkin = get_scoped(CheckinSession, checkin_id)
    if not checkin:
        return jsonify({"error": "This visit could not be found. Please refresh the page and try again."}), 404
    if checkin.status != "cancelled":
        return jsonify({"error": "A refund slip is only available for a cancelled session."}), 409

    # A session is cancelled once, but order by id anyway so the newest row
    # wins if history ever holds more than one for the same check-in.
    cancellation = (
        Cancellation.query.filter_by(checkin_id=checkin.id)
        .order_by(Cancellation.id.desc())
        .first()
    )
    customer = db.session.get(Customer, checkin.customer_id)
    pdf_bytes = build_refund_slip_pdf(checkin, cancellation, customer, _firm_for(checkin))
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f"inline; filename=REFUND-{checkin.bill_number}.pdf"},
    )
