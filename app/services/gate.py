"""Gate validation: every rule decided here, on the server.

The gate screen only sends what the scanner read; this module resolves it to
a ticket and answers one of:

    valid         first entry — entry time recorded, play clock starts
    reentry       back in after an exit, within the re-entry policy; the
                  play clock resumes with the time that was left at the exit
    exit          scanned out — exit time recorded, play clock paused
    already_used  inside already (duplicate scan), or re-entry not allowed
    expired       validity window passed unused, or play time is over
    no_waiver     waiver required and no valid signature names this kid
    void          the ticket was cancelled, or the band scanned was replaced
    already_used  also: checked out for good on the Live Floor (status
                  "closed"), or the kid is checked in on another visit
    not_inside    an exit scan for a kid who is not inside
    unpaid_tab    exit held: the family owes on a café tab (only when the
                  branch's "hold exit" setting is on)
    invalid       nothing matches

Every scan, accepted or not, is written to ``gate_scans``. So are two things
that happen away from the gate: a visit cancelled on the Live Floor
("cancelled", void_for_cancelled_visit) and the end-of-day close of kids
never scanned out (close_previous_days).
"""
import math
from datetime import datetime, timedelta

from flask import g, has_request_context

from ..extensions import db
from ..fm_models import GateScan, GateTicket, PosOrder, Wristband
from ..models import CheckinSession, Firm
from . import fm_common as fm
from . import visits, waivers
from .ticketing import QR_PREFIX

ACCEPTED = ("valid", "reentry", "exit")
# Gate-log rows that are neither an admission nor a refusal at the gate: a
# visit cancelled on the Live Floor. Kept out of "Refused today".
NOT_REFUSALS = ACCEPTED + ("cancelled",)
# In Auto mode, a scan this soon after entry is a duplicate, not an exit.
DUPLICATE_WINDOW = timedelta(minutes=2)
# Refused for expiry: what the gate operator does next.
NEW_TICKET = "Please send the family to the counter for a new ticket."
REPLACED_BAND_MESSAGE = "This old code no longer works. Please use the parent's mobile number or the ticket number."


def _lookup(firm_id, code):
    """(ticket, band) for a scanned/typed code; band is the Wristband when the
    code was a band code, else None. (None, None) when nothing matches."""
    code = (code or "").strip()
    if not code or len(code) > 120:
        return None, None
    if code.upper().startswith(QR_PREFIX):
        code = code[len(QR_PREFIX):].strip()
    ticket = GateTicket.query.filter_by(firm_id=firm_id, token=code.lower()).first()
    if ticket:
        return ticket, None
    upper = code.upper()
    ticket = GateTicket.query.filter_by(firm_id=firm_id, ticket_number=upper).first()
    if ticket:
        return ticket, None
    band = Wristband.query.filter_by(firm_id=firm_id, band_code=upper).first()
    if band:
        return db.session.get(GateTicket, band.ticket_id), band
    return None, None


def _lookup_network(code):
    """A network pass (sold at any centre) for a scanned/typed code, as
    _lookup. (None, None) when the code is not one."""
    code = (code or "").strip()
    if not code or len(code) > 120:
        return None, None
    if code.upper().startswith(QR_PREFIX):
        code = code[len(QR_PREFIX):].strip()
    ticket = (GateTicket.query.filter_by(network=True, token=code.lower()).first()
              or GateTicket.query.filter_by(network=True, ticket_number=code.upper()).first())
    if ticket:
        return ticket, None
    band = Wristband.query.filter_by(band_code=code.upper()).first()
    if band:
        ticket = db.session.get(GateTicket, band.ticket_id)
        if ticket is not None and ticket.network:
            return ticket, band
    return None, None


def redeem_network(ticket, firm_id, now):
    """First use of a network pass: it moves to this centre, where its play
    session opens (Live Floor, exits, re-entry and the day close all work as
    for any ticket here). The money stays with the centre that sold it: the
    session here is at ₹0, so this centre's takings only count what it sells
    on top (an extension, socks). Does not commit."""
    from ..services.visits import next_bill_number

    firm = db.session.get(Firm, firm_id)
    ticket.firm_id = firm_id
    ticket.redeemed_at = now
    for band in Wristband.query.filter_by(ticket_id=ticket.id).all():
        band.firm_id = firm_id
    sold = db.session.get(Firm, ticket.sold_firm_id) if ticket.sold_firm_id else None
    checkin = CheckinSession(
        firm_id=firm_id, customer_id=ticket.customer_id, child_id=ticket.child_id, child_name=ticket.child_name,
        parent_name=ticket.parent_name or "", phone=ticket.phone, bill_number=next_bill_number(now, firm),
        created_by_name=fm.actor_name(), check_in_time=now, planned_duration=ticket.minutes, base_amount=0,
        paid_amount=0, payment_method="cash", status="checked_in",
        notes=(f"{ticket.ticket_type_name} · network pass {ticket.ticket_number}"
               + (f" sold at {sold.name}" if sold else ""))[:500],
    )
    db.session.add(checkin)
    db.session.flush()
    ticket.checkin_id = checkin.id
    fm.audit("ticket.network_redeem", "gate_ticket", ticket.id, firm_id=firm_id,
             ticketNumber=ticket.ticket_number, soldAt=sold.name if sold else None)
    if sold is not None and sold.id != firm_id:
        fm.audit("ticket.network_redeem", "gate_ticket", ticket.id, firm_id=sold.id,
                 ticketNumber=ticket.ticket_number, usedAt=firm.name if firm else None)
    return checkin


def resolve(firm_id, code):
    """The ticket a scanned/typed code refers to, or None. Accepts the QR
    payload (FMK1:<token>), a bare token, a ticket number or a band code."""
    return _lookup(firm_id, code)[0]


def close_unused_session(ticket, at):
    """A ticket that never got through the gate: its play session (opened at
    the sale) is closed as a visit that didn't happen, so the kid stops
    looking "inside" anywhere and can be sold a new ticket. Same shape as a
    void. The money stays where it is -- the ticket's payment row -- and a
    refund, if one is due, is still a manager's void. Does not commit."""
    if not ticket.checkin_id or ticket.entered_at is not None:
        return
    checkin = db.session.get(CheckinSession, ticket.checkin_id)
    if checkin is None or checkin.status != "checked_in":
        return
    checkin.status = "checked_out"
    checkin.check_out_time = at
    checkin.actual_duration = 0
    checkin.total_amount = checkin.base_amount
    checkin.notes = ((checkin.notes or "") + " · Ticket expired unused")[:500]


def refresh(ticket, now=None):
    """Applies time-based expiry. Returns True when the status changed."""
    now = now or datetime.utcnow()
    if ticket.status == "not_entered" and now > ticket.valid_until:
        ticket.status = "expired"
        close_unused_session(ticket, ticket.valid_until)
        return True
    if ticket.status == "active" and ticket.play_ends_at and now > ticket.play_ends_at:
        ticket.status = "expired"  # still physically inside until scanned out ("overstay")
        return True
    return False


def expire_unused_tickets(now=None):
    """Scheduled job: tickets past their validity that nobody scanned in are
    expired and their play sessions closed (close_unused_session). Without
    it a kid sold a ticket but never let in stays "playing" until somebody
    happens to scan the band again. Returns the tickets it expired."""
    now = now or datetime.utcnow()
    done = []
    for ticket in GateTicket.query.filter(GateTicket.status == "not_entered",
                                          GateTicket.valid_until < now).all():
        if refresh(ticket, now):
            done.append(ticket)
    if done:
        db.session.commit()
    return done


def seconds_left(ticket, now=None):
    now = now or datetime.utcnow()
    if not ticket.play_ends_at:
        return ticket.minutes * 60
    if ticket.status == "exited" and not ticket.inside and ticket.exited_at:
        return _seconds_left_at_exit(ticket)  # paused while they are outside
    return max(0, int((ticket.play_ends_at - now).total_seconds()))


def _seconds_left_at_exit(ticket):
    """Play time the kid still had when last scanned out. The clock stops at
    the exit and resumes at the next re-entry, so time spent outside (lunch,
    the car park) is not taken off the pass."""
    return max(0, int((ticket.play_ends_at - ticket.exited_at).total_seconds()))


def _left_text(seconds):
    minutes = max(1, -(-seconds // 60))
    hours, minutes = divmod(minutes, 60)
    hour_text = f"{hours} hour{'s' if hours != 1 else ''}"
    minute_text = f"{minutes} minute{'s' if minutes != 1 else ''}"
    if not hours:
        return minute_text
    return hour_text + (f" {minute_text}" if minutes else "")


def exit_tab_orders(ticket):
    """The unpaid café/retail orders this kid's exit should collect -- the
    same ones a check-out at reception collects (pos.checkout_tab: this
    session's, and the family's when it is the last kid playing). Once the
    session is closed, whatever is still owed on the ticket or family."""
    from . import pos

    checkin = db.session.get(CheckinSession, ticket.checkin_id) if ticket.checkin_id else None
    if checkin is not None and checkin.status == "checked_in":
        return pos.checkout_tab(checkin)
    conditions = [PosOrder.gate_ticket_id == ticket.id, PosOrder.customer_id == ticket.customer_id]
    if ticket.checkin_id:
        conditions.append(PosOrder.checkin_id == ticket.checkin_id)
    return (PosOrder.query.filter(PosOrder.firm_id == ticket.firm_id, PosOrder.status == "tab",
                                  db.or_(*conditions)).order_by(PosOrder.created_at).all())


def open_tab(ticket):
    """What the gate screen shows of the tab: count, amount, order numbers."""
    rows = exit_tab_orders(ticket)
    return {"count": len(rows), "amount": round(sum(fm.money(r.total) for r in rows), 2),
            "orders": [r.order_number for r in rows]}


def inside_count(firm_id):
    """Kids on the play floor right now -- the one "Inside now" figure the
    Gate, Play Sessions and the Overview all show:

    * every gate ticket scanned in and not out, overstays included (a kid
      whose time is up is still physically inside until scanned out; kids
      left over from a previous day are closed by close_previous_days), and
    * visits from the original check-in screens that are still open and have
      no gate ticket (a ticketed visit counts through its ticket: a kid sold
      a ticket but not yet through the gate is not inside)."""
    ticketed = db.session.query(GateTicket.checkin_id).filter(
        GateTicket.firm_id == firm_id, GateTicket.checkin_id.isnot(None))
    tickets = GateTicket.query.filter_by(firm_id=firm_id, inside=True).count()
    other_visits = CheckinSession.query.filter(
        CheckinSession.firm_id == firm_id, CheckinSession.status == "checked_in",
        ~CheckinSession.id.in_(ticketed)).count()
    return tickets + other_visits


def _close_session(ticket, now):
    """Checks the linked play session out, the way a check-out by hand does
    (services.visits.check_out writes the invoice on the first exit only), so
    the kid moves from the Live Floor to Checked Out Today. A re-entry reopens
    it (_reopen_session). Returns the checked-out session, or None."""
    if not ticket.checkin_id:
        return None
    checkin = db.session.get(CheckinSession, ticket.checkin_id)
    if checkin is None or checkin.status != "checked_in":
        return None
    firm = db.session.get(Firm, ticket.firm_id)
    try:
        visits.check_out(checkin, firm, return_gift=None, return_gift_name=None, socks_taken=None, at=now,
                         tab_note="Left through the gate without paying the café tab")
    except visits.VisitError:
        db.session.rollback()
        return None
    if ticket.reentry_count and ticket.entered_at:
        # After a re-entry the check-in time was the floor's countdown base
        # (_reopen_session). Checked Out Today shows the real first entry;
        # the duration check_out recorded stays the minutes actually played.
        checkin.check_in_time = ticket.entered_at
    return checkin


FREE_RETURN_GIFTS = False


def gift_question(checkin):
    """The "Give a return gift?" question the gate asks after a kid's exit
    closed their visit -- ticket kids leave through the gate, not the Live
    Floor's check-out, so this is where it is answered (answer_gift). None
    once it is answered (a re-entry's later exit keeps the first answer).

    Return gifts are no longer handed out free at exit: they are sold at the
    till under Retail -> "Merchandise & gifts". So the gate never asks.
    (The rest is kept in case the centre brings free gifts back.)"""
    if not FREE_RETURN_GIFTS:
        return None
    if checkin is None or checkin.status != "checked_out" or checkin.return_gift is not None:
        return None
    from ..models import GiftOption
    from . import packages
    from .features import new_features_enabled

    used_up = bool(checkin.package_purchase_id) and packages.gifts_left(checkin.package_purchase_id) == 0
    options = []
    if not used_up:
        query = GiftOption.query.filter(GiftOption.firm_id == checkin.firm_id, GiftOption.active.is_(True))
        if new_features_enabled(checkin.firm_id):
            query = query.filter(GiftOption.stock_quantity > 0)  # only gifts on the shelf
        options = [o.name for o in query.order_by(GiftOption.name)]
    return {"checkinId": checkin.id, "options": options, "packageUsedUp": used_up}


def answer_gift(firm_id, checkin_id, given, name):
    """Records the gate's answer to gift_question. Only for a visit that came
    in on a gate ticket and hasn't been answered yet; a correction later goes
    through reception's return-gift edit. Raises visits.VisitError."""
    checkin = CheckinSession.query.filter_by(id=checkin_id, firm_id=firm_id).first()
    if checkin is None or GateTicket.query.filter_by(checkin_id=checkin_id).first() is None:
        raise visits.VisitError(404, "Visit not found")
    visits.change_gift_guard(checkin)
    if checkin.return_gift is not None:
        raise visits.VisitError(409, "The return gift for this visit is already answered")
    if given:
        return visits.change_gift(checkin, return_gift=True, return_gift_name=name)
    return visits.change_gift(checkin, return_gift=False)


def exit_ticket_for_checkout(checkin_id, at, final=False):
    """The visit was checked out away from the gate -- the Live Floor's Check
    Out, the automatic check-out, or the phone app. The kid's gate ticket is
    scanned out as well, so Play Sessions and the Gate show the kid as gone
    too, and the play clock pauses at that moment (seconds_left): a re-entry
    at the gate later carries on with the time that was left.

    ``final`` (the Live Floor's "Leaving for good") closes the ticket instead:
    status "closed", and the gate refuses any re-entry on it.

    Written to the gate log as a manual exit. Called from
    services.visits.check_out; after a gate exit the ticket is no longer
    inside and nothing happens. Does not commit."""
    ticket = GateTicket.query.filter_by(checkin_id=checkin_id, inside=True).first()
    if ticket is None:
        return None
    ticket.inside = False
    ticket.exited_at = at
    ticket.status = "closed" if final else "exited"
    # A staff member when this comes from a request; the scheduler has none.
    staff = getattr(g, "current_admin", None) if has_request_context() else None
    where = "The child was checked out on the Live Floor" if staff else "The child was checked out automatically"
    db.session.add(GateScan(
        firm_id=ticket.firm_id, ticket_id=ticket.id, raw_code=ticket.ticket_number, direction="out",
        result="exit", message=where + (". The child has left for the day, so re-entry is closed." if final else "."),
        manual=True, operator_name=(staff.name or staff.email) if staff else "Automatic check-out",
        scanned_at=at,
    ))
    if ticket.reentry_count and ticket.entered_at:
        # As _close_session: Checked Out Today shows the real first entry.
        CheckinSession.query.filter_by(id=checkin_id).update(
            {"check_in_time": ticket.entered_at}, synchronize_session=False)
    return ticket


def _reopen_session(ticket):
    """Back on the floor after a re-entry: the play session the exit checked
    out is reopened, so the kid is on the Live Floor again (and off Checked
    Out Today) counting down the time they have left.

    The floor counts down from check-in time + planned minutes, so the check-in
    time becomes the moment the pass would have started had the kid never left
    (play_ends_at - planned minutes). That makes the countdown end exactly at
    the ticket's play_ends_at, and the next check-out records only the minutes
    actually played. The visit was billed at its first exit; check_out keeps
    that one invoice, so nothing is charged or receipted twice. Does not commit.

    A cancelled visit stays cancelled, and a kid checked in some other way in
    the meantime keeps that visit (one open visit per kid)."""
    if not ticket.checkin_id:
        return
    checkin = db.session.get(CheckinSession, ticket.checkin_id)
    if checkin is None or checkin.status != "checked_out":
        return
    if other_open_visit(ticket) is not None:
        return
    checkin.status = "checked_in"
    # check_in_time is the countdown base (the Android app counts down from
    # it too); first_entry_at keeps the real first entry for every list,
    # export and report (CheckinSession.entered_at).
    checkin.first_entry_at = ticket.entered_at
    checkin.check_in_time = ticket.play_ends_at - timedelta(minutes=checkin.planned_duration)
    checkin.check_out_time = None
    checkin.actual_duration = None
    checkin.auto_checked_out = False


def other_open_visit(ticket):
    """Another visit of this kid that is open right now (checked in at
    reception, say), or None: the kid is already inside on that one."""
    if not ticket.child_id:
        return None
    query = CheckinSession.query.filter(CheckinSession.child_id == ticket.child_id,
                                        CheckinSession.status == "checked_in")
    # An unused network pass has no visit of its own yet ("id != NULL" would
    # match nothing at all).
    if ticket.checkin_id is not None:
        query = query.filter(CheckinSession.id != ticket.checkin_id)
    return query.first()


def _reopen_unentered_session(ticket, now):
    """First entry for a ticket whose visit was closed before the kid ever
    came in (a check-out from an older client, or a void undone): the visit
    is opened again from now, so the kid is on the Live Floor like any other.
    A cancelled visit stays cancelled. Does not commit."""
    if not ticket.checkin_id:
        return
    checkin = db.session.get(CheckinSession, ticket.checkin_id)
    if checkin is None or checkin.status != "checked_out" or other_open_visit(ticket) is not None:
        return
    checkin.status = "checked_in"
    checkin.check_in_time = now
    checkin.first_entry_at = now
    checkin.check_out_time = None
    checkin.actual_duration = None
    checkin.auto_checked_out = False


def reentry_ticket(child_id, now=None):
    """A gate ticket this kid can still walk back in on today -- scanned in
    before, out now (not closed for good), a re-entry allowed and left, and
    play time left -- as ``(ticket, seconds_left)``, or None."""
    now = now or datetime.utcnow()
    today = (now + fm.IST_OFFSET).date()
    rows = (GateTicket.query
            .filter(GateTicket.child_id == child_id, GateTicket.status == "exited",
                    GateTicket.inside.is_(False), GateTicket.entered_at.isnot(None),
                    GateTicket.exited_at.isnot(None))
            .order_by(GateTicket.id.desc()).all())
    for ticket in rows:
        if (ticket.entered_at + fm.IST_OFFSET).date() != today:
            continue
        settings = fm.get_settings(ticket.firm_id)
        if not settings.reentry_allowed or ticket.reentry_count >= settings.max_reentries:
            continue
        left = _seconds_left_at_exit(ticket)
        if left > 0:
            return ticket, left
    return None


def close_for_reception_checkin(ticket, by_name=None):
    """A manager checked the kid in again at reception although this ticket
    still had time: the ticket is closed (void, no refund) so the kid can't
    also walk back in on it -- one visit, one bill. Logged at the gate and in
    the audit log. Does not commit."""
    reason = "Checked in again at reception (manager override)"
    ticket.status = "void"
    ticket.void_reason = reason
    ticket.inside = False
    for band in Wristband.query.filter_by(ticket_id=ticket.id, status="active"):
        band.status = "void"
    db.session.add(GateScan(
        firm_id=ticket.firm_id, ticket_id=ticket.id, raw_code=ticket.ticket_number, direction="out",
        result="cancelled", message=f"Ticket closed: {reason}", manual=True,
        operator_name=by_name or _staff_name() or "Reception", scanned_at=datetime.utcnow(),
    ))
    fm.audit("ticket.void", "gate_ticket", ticket.id, firm_id=ticket.firm_id, reason=reason, refund=0,
             source="reception check-in")


def _result(ticket, result, message, direction, operator, raw, manual=False, now=None, extra=None,
            firm_id=None):
    now = now or datetime.utcnow()
    # The centre where the scan happened: for a network pass not yet used,
    # not the centre that sold it.
    firm_id = firm_id or (ticket.firm_id if ticket else fm.current_firm().id)
    db.session.add(GateScan(
        firm_id=firm_id, ticket_id=ticket.id if ticket else None,
        raw_code=(raw or "")[:120], direction=direction, result=result, message=message[:200],
        manual=manual, operator_name=operator, scanned_at=now,
    ))
    db.session.commit()
    payload = {"result": result, "accepted": result in ACCEPTED, "message": message, "direction": direction,
               "scannedAt": now.isoformat() + "Z"}
    if ticket:
        payload["ticket"] = {**ticket.to_dict(), "secondsLeft": seconds_left(ticket, now)}
        payload["ticket"].pop("token", None)
    if extra:
        payload.update(extra)
    payload["insideNow"] = inside_count(firm_id)
    return payload


def tickets_for_phone(firm_id, phone, direction="auto", now=None):
    """A family's tickets the gate can act on now, found by the parent's mobile
    (no wristbands: the parent gives their number at the gate). For "out",
    the kids inside; for "in", the kids not inside with a ticket still good;
    for "auto", both."""
    now = now or datetime.utcnow()
    since = now - timedelta(days=1)
    here = (GateTicket.firm_id == firm_id) & (GateTicket.created_at >= since)
    # A network pass bought at any centre and not used yet.
    unused_network = (GateTicket.network.is_(True)) & (GateTicket.redeemed_at.is_(None)) \
        & (GateTicket.valid_until >= now)
    rows = (GateTicket.query.filter(GateTicket.phone == phone, here | unused_network,
                                    GateTicket.status.notin_(("void", "closed")))
            .order_by(GateTicket.created_at.desc(), GateTicket.id.desc()).all())
    out = []
    for ticket in rows:
        refresh(ticket, now)
        if ticket.inside and direction in ("auto", "out"):
            out.append(ticket)
        elif not ticket.inside and direction in ("auto", "in") and ticket.status in ("not_entered", "exited", "active"):
            out.append(ticket)
    return out


def _phone_from(code):
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    return digits if len(digits) == 10 and digits[0] in "6789" and len(str(code).strip()) <= 16 else None


def scan(firm_id, code, direction="auto", operator=None, manual=False, reason=None, now=None):
    now = now or datetime.utcnow()
    direction = direction if direction in ("auto", "in", "out") else "auto"
    operator = operator or fm.actor_name()
    ticket, band = _lookup(firm_id, code)
    if ticket is None:
        ticket, band = _lookup_network(code)
    phone = _phone_from(code) if ticket is None else None
    if phone:
        # The parent's mobile instead of a ticket: one child's ticket is used
        # straight away; with several, the gate asks which child.
        found = tickets_for_phone(firm_id, phone, direction, now)
        if len(found) == 1:
            ticket = found[0]
        elif len(found) > 1:
            db.session.commit()
            return {"result": "choose", "accepted": False, "direction": direction, "phone": phone,
                    "message": "This family has more than one ticket. Please choose the child.",
                    "options": [{"ticketNumber": t.ticket_number, "childName": t.child_name,
                                 "ticketTypeName": t.ticket_type_name, "inside": bool(t.inside)} for t in found],
                    "insideNow": inside_count(firm_id)}
        else:
            return _result(None, "invalid",
                           "No ticket was found for this mobile number today. Please check the number, "
                           "or sell a ticket at the counter.",
                           "in" if direction == "auto" else direction, operator, code, manual, now)
    if ticket is None:
        return _result(None, "invalid",
                       "This ticket was not recognised. Please check the code, or sell a ticket at the counter.",
                       "in" if direction == "auto" else direction, operator, code, manual, now)
    refresh(ticket, now)
    if ticket.status == "void":
        return _result(ticket, "void",
                       f"This ticket has been cancelled{' (' + ticket.void_reason + ')' if ticket.void_reason else ''}. "
                       "Please send the family to the counter.",
                       "in" if direction == "auto" else direction, operator, code, manual, now)
    if band is not None and band.status != "active":
        # A lost or torn band that was replaced: the kid wears a new code now,
        # and whoever finds the old one must not get in with it.
        return _result(ticket, "void", REPLACED_BAND_MESSAGE,
                       "in" if direction == "auto" else direction, operator, code, manual, now)

    if ticket.network and ticket.firm_id != firm_id and ticket.redeemed_at is not None:
        # Already used at another centre: it stays there.
        used = db.session.get(Firm, ticket.firm_id)
        return _result(ticket, "already_used",
                       f"This network pass was already used at {used.name if used else 'another centre'}, so it "
                       "cannot be used here. " + NEW_TICKET, "in" if direction == "auto" else direction,
                       operator, code, manual, now, firm_id=firm_id)

    if direction == "auto":
        # Inside → this is the way out — unless they *just* came in, in which
        # case it's the same band scanned twice at the entry (duplicate).
        just_entered = ticket.last_entered_at and (now - ticket.last_entered_at) < DUPLICATE_WINDOW
        direction = "out" if ticket.inside and not just_entered else "in"
    note = f" (Manual override: {reason})" if manual and reason else ""

    if direction == "out":
        if not ticket.inside:
            return _result(ticket, "not_inside", f"{ticket.child_name} is not inside, so the exit was not recorded.",
                           "out", operator, code, manual, now)
        overstay = int((now - ticket.play_ends_at).total_seconds() // 60) \
            if ticket.play_ends_at and now > ticket.play_ends_at else 0
        tab = open_tab(ticket)
        # Branch setting: no exit while the family owes on a café tab. The
        # kid stays inside until it is settled; a manager's manual exit
        # (manual=True, with a reason) still lets them out.
        if tab["amount"] > 0 and not manual and fm.get_settings(ticket.firm_id).gate_hold_unpaid_tab:
            return _result(ticket, "unpaid_tab",
                           f"{ticket.child_name} has an unpaid café tab of {fm.rupees(tab['amount'])}. "
                           "Please send the parent to the café counter to pay, then check them again.",
                           "out", operator, code, manual, now, {"tab": tab, "overstayMinutes": overstay})
        ticket.inside = False
        ticket.exited_at = now
        ticket.status = "exited"
        message = f"Goodbye, {ticket.child_name}."
        if overstay:
            message += f" The play time was exceeded by {overstay} minute{'s' if overstay != 1 else ''}."
        if tab["amount"] > 0:
            message += (f" There is an unpaid café tab of {fm.inr(tab['amount'])}. "
                        "Please collect it before the family leaves.")
        closed = _close_session(ticket, now)
        return _result(ticket, "exit", message + note, "out", operator, code, manual, now,
                       {"tab": tab, "overstayMinutes": overstay, "giftQuestion": gift_question(closed)})

    # direction == "in"
    if ticket.inside:
        since = ticket.last_entered_at or ticket.entered_at
        return _result(ticket, "already_used",
                       f"{ticket.child_name} has been inside since "
                       f"{(since + fm.IST_OFFSET).strftime('%I:%M %p').lstrip('0')}. They have already come in.",
                       "in", operator, code, manual, now)
    if ticket.status == "expired":
        why = "the play time is over" if ticket.entered_at else "it was not used in time"
        return _result(ticket, "expired", f"This ticket has expired because {why}. {NEW_TICKET}",
                       "in", operator, code, manual, now)
    if ticket.status == "closed":
        return _result(ticket, "already_used",
                       f"{ticket.child_name} was checked out for the day on the Live Floor, so re-entry is closed.",
                       "in", operator, code, manual, now)
    other = other_open_visit(ticket)
    if other is not None:
        # One visit per kid: already checked in some other way (reception).
        return _result(ticket, "already_used",
                       f"{ticket.child_name} is already checked in on another visit ({other.bill_number}). "
                       "Please check that visit out first.", "in", operator, code, manual, now)

    settings = fm.get_settings(firm_id)
    # The waiver must name *this* kid (waivers.covers). A kid who already went
    # in on this ticket with a waiver checked isn't turned away on re-entry
    # because the text was updated or the waiver lapsed since that entry.
    rechecked = ticket.entered_at is not None and ticket.waiver_signature_id is not None
    if settings.waiver_required and waivers.active_version(firm_id) is not None and not rechecked:
        signature = waivers.valid_signature(firm_id, phone=ticket.phone, customer_id=ticket.customer_id, now=now,
                                            child_id=ticket.child_id, child_name=ticket.child_name)
        if signature is None:
            message = waivers.refusal_message(firm_id, ticket.phone, ticket.customer_id, ticket.child_name, now)
            link = waivers.request_for_ticket(ticket, now)
            return _result(ticket, "no_waiver", message, "in", operator, code, manual, now,
                           {"waiverUrl": f"/waiver?r={link.token}"})
        ticket.waiver_signature_id = signature.id

    if ticket.entered_at is None:
        if ticket.network and ticket.redeemed_at is None:
            redeem_network(ticket, firm_id, now)
        ticket.entered_at = now
        ticket.last_entered_at = now
        ticket.play_ends_at = now + timedelta(minutes=ticket.minutes)
        ticket.status = "active"
        ticket.inside = True
        if ticket.checkin_id:
            checkin = db.session.get(CheckinSession, ticket.checkin_id)
            if checkin is not None and checkin.status == "checked_in":
                checkin.check_in_time = now  # the play clock starts at the gate
            else:
                # Closed before the kid ever came in: open it again so the kid
                # is on the Live Floor (check-out now refuses this, but an
                # older phone app may still have done it).
                _reopen_unentered_session(ticket, now)
        return _result(ticket, "valid",
                       f"Welcome, {ticket.child_name}. Enjoy {fm_minutes(ticket.minutes)} of play." + note,
                       "in", operator, code, manual, now)

    # Has been in and out before.
    if not settings.reentry_allowed:
        return _result(ticket, "already_used",
                       "This ticket has already been used, and re-entry is not allowed at this branch.",
                       "in", operator, code, manual, now)
    if ticket.reentry_count >= settings.max_reentries:
        return _result(ticket, "already_used",
                       f"This ticket has reached its re-entry limit of {settings.max_reentries}.",
                       "in", operator, code, manual, now)
    # The clock was paused at the exit: they come back with what they had left.
    # (The ticket keeps its "exited" status when refused -- it is not rewritten.)
    if ticket.exited_at is not None:
        left = _seconds_left_at_exit(ticket)
    else:
        left = max(0, int((ticket.play_ends_at - now).total_seconds())) if ticket.play_ends_at else 0
    if left <= 0:
        return _result(ticket, "expired", f"This ticket has expired because the play time is over. {NEW_TICKET}",
                       "in", operator, code, manual, now)
    if ticket.entered_at and (now + fm.IST_OFFSET).date() != (ticket.entered_at + fm.IST_OFFSET).date():
        return _result(ticket, "expired", "This ticket has expired. Re-entry is only allowed on the day of the visit.",
                       "in", operator, code, manual, now)
    ticket.reentry_count += 1
    ticket.inside = True
    ticket.status = "active"
    ticket.last_entered_at = now
    ticket.play_ends_at = now + timedelta(seconds=left)
    _reopen_session(ticket)
    return _result(ticket, "reentry",
                   f"Welcome back, {ticket.child_name}. This is re-entry {ticket.reentry_count} of "
                   f"{settings.max_reentries}, with {_left_text(left)} of play time left." + note,
                   "in", operator, code, manual, now)


def fm_minutes(minutes):
    if minutes >= 600:
        return "the full day"
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} minute{'s' if m != 1 else ''}"
    return f"{h} hour{'s' if h > 1 else ''}" + (f" {m} minute{'s' if m != 1 else ''}" if m else "")


def void_ticket(ticket, reason, refund_amount=0.0, refund_method="cash"):
    """Cancels a ticket (manager). Optional refund recorded as a payment of
    kind "refund" against the ticket's order. Does not commit."""
    # Locked: a double-click (or two managers) must not void and refund twice.
    db.session.refresh(ticket, with_for_update=True)
    if ticket.status == "void":
        raise fm.FmError("This ticket has already been voided. Please refresh the page.", 409)
    if ticket.inside:
        raise fm.FmError("Please check the child out at the gate before voiding the ticket.", 409)
    reason = (reason or "").strip()[:200]
    if not reason:
        raise fm.FmError("Please enter a reason for voiding the ticket.")
    # NaN slipped past both comparisons below (every comparison with NaN is
    # false) and voided the ticket with no refund row at all.
    if isinstance(refund_amount, bool) or not isinstance(refund_amount, (int, float)) \
            or not math.isfinite(refund_amount):
        raise fm.FmError("Please enter the refund amount as a number.")
    refund_amount = fm.money(refund_amount)
    # A visit cancelled on the Live Floor was already refunded there (a
    # Cancellation row, counted by the ledger); only what is left may be
    # refunded again here.
    refundable = fm.money(ticket.price)
    if ticket.checkin_id:
        from ..models import Cancellation
        already = sum(fm.money(c.refund_amount)
                      for c in Cancellation.query.filter_by(checkin_id=ticket.checkin_id))
        refundable = max(fm.money(refundable - already), 0.0)
    if refund_amount < 0 or refund_amount > refundable:
        if refundable < fm.money(ticket.price):
            raise fm.FmError(f"This visit was already refunded {fm.inr(fm.money(ticket.price) - refundable)} "
                             f"when it was cancelled. At most {fm.inr(refundable)} more can be refunded.")
        raise fm.FmError(f"Please enter a refund amount of up to {fm.inr(ticket.price)}.")
    ticket.status = "void"
    ticket.void_reason = reason
    for band in Wristband.query.filter_by(ticket_id=ticket.id, status="active"):
        band.status = "void"
    if ticket.checkin_id:
        checkin = db.session.get(CheckinSession, ticket.checkin_id)
        if checkin is not None and checkin.status == "checked_in":
            # Not a play visit any more: kept off the live floor. The money
            # side is in payments (the refund below), not on this row.
            checkin.status = "checked_out"
            checkin.check_out_time = datetime.utcnow()
            checkin.actual_duration = 0
            checkin.total_amount = checkin.base_amount
            checkin.notes = ((checkin.notes or "") + f" · VOID: {reason}")[:500]
    if refund_amount > 0 and ticket.order_id:
        # A network pass is refunded by the centre that sold it (its order).
        firm = db.session.get(Firm, ticket.sold_firm_id or ticket.firm_id)
        fm.record_payment(firm, source_type="ticket_order", source_id=ticket.order_id,
                          customer_id=ticket.customer_id, method=refund_method, amount=refund_amount,
                          kind="refund", reference=ticket.ticket_number, note=reason)
    fm.audit("ticket.void", "gate_ticket", ticket.id, firm_id=ticket.firm_id, reason=reason, refund=refund_amount)
    return ticket


def _staff_name():
    """The signed-in staff member, or None (the scheduler has no request)."""
    staff = getattr(g, "current_admin", None) if has_request_context() else None
    return (staff.name or staff.email) if staff else None


def void_for_cancelled_visit(checkin_id, reason, at=None):
    """A visit cancelled (and refunded) on the Live Floor: its gate ticket is
    voided too, so the refunded kid can't walk back in on it. The ticket goes
    void and not inside, its bands void, with the cancellation's reason; the
    money is not touched -- the cancellation is the refund, and a second one
    here would pay the family back twice. Written to the gate log
    ("cancelled") and the audit log. Called from the cancel endpoint
    (blueprints.checkins) in the cancel's own transaction. Does not commit."""
    ticket = GateTicket.query.filter(GateTicket.checkin_id == checkin_id, GateTicket.status != "void").first()
    if ticket is None:
        return None
    at = at or datetime.utcnow()
    reason = (reason or "").strip()[:200] or "Visit cancelled"
    if ticket.inside:
        ticket.exited_at = at
    ticket.inside = False
    ticket.status = "void"
    ticket.void_reason = reason
    for band in Wristband.query.filter_by(ticket_id=ticket.id, status="active"):
        band.status = "void"
    db.session.add(GateScan(
        firm_id=ticket.firm_id, ticket_id=ticket.id, raw_code=ticket.ticket_number, direction="out",
        result="cancelled",
        message=f"The visit was cancelled on the Live Floor and the ticket was voided ({reason})."[:200],
        manual=True, operator_name=_staff_name() or "Live Floor", scanned_at=at,
    ))
    fm.audit("ticket.void", "gate_ticket", ticket.id, firm_id=ticket.firm_id, reason=reason, refund=0,
             source="visit cancelled")
    return ticket


def close_previous_days(now=None):
    """End-of-day close (a scheduled job, services.scheduler): a kid still
    "inside" from a previous IST day whose play time is over was never
    scanned out -- the family left without passing the gate. Each is scanned
    out at the moment their play time ended, and the Live Floor visit is
    checked out the normal way (_close_session), so they stop counting as
    inside now. Safe from several processes at once: a conditional UPDATE
    decides which one closes a ticket. Commits; returns the tickets closed."""
    now = now or datetime.utcnow()
    today_start, _ = fm.ist_day_bounds((now + fm.IST_OFFSET).date())
    stale = (GateTicket.query
             .filter(GateTicket.inside.is_(True), GateTicket.entered_at < today_start,
                     GateTicket.play_ends_at <= now)
             .order_by(GateTicket.id).all())
    closed = []
    for ticket in stale:
        ticket_id, exit_at = ticket.id, ticket.play_ends_at

        def scan_out():
            won = GateTicket.query.filter_by(id=ticket_id, inside=True).update(
                {"inside": False, "exited_at": exit_at, "status": "exited"}, synchronize_session=False)
            if won:
                db.session.add(GateScan(
                    firm_id=ticket.firm_id, ticket_id=ticket_id, raw_code=ticket.ticket_number, direction="out",
                    result="exit",
                    message="The child was not checked out at the gate, so the visit was closed at the end of the play time.",
                    manual=True, operator_name="End-of-day close", scanned_at=exit_at,
                ))
            return bool(won)

        if not scan_out():
            db.session.rollback()
            continue
        _close_session(ticket, exit_at)
        if GateTicket.query.filter_by(id=ticket_id, inside=True).count():
            # Closing the visit failed and rolled the scan-out back with it:
            # the ticket is still closed, without the visit.
            if not scan_out():
                db.session.rollback()
                continue
        db.session.commit()
        closed.append(ticket)
    return closed


def entries(firm_id, day=None, status=None, q=None, now=None):
    """Tickets issued on an IST day (today by default), with live fields.
    Today's list also carries every kid still inside from an earlier sale
    (they are on the floor now); a past day's list is that day's tickets only."""
    now = now or datetime.utcnow()
    today = (now + fm.IST_OFFSET).date()
    start, end = fm.ist_day_bounds(day or today)
    issued = db.and_(GateTicket.created_at >= start, GateTicket.created_at < end)
    if (day or today) == today:
        issued = db.or_(issued, GateTicket.inside.is_(True))
    query = GateTicket.query.filter(GateTicket.firm_id == firm_id, issued)
    rows = query.order_by(GateTicket.created_at.desc()).all()
    changed = False
    for row in rows:
        changed = refresh(row, now) or changed
    if changed:
        db.session.commit()
    q = (q or "").strip().lower()
    out = []
    for row in rows:
        if status and status != "all":
            if status == "inside" and not row.inside:
                continue
            if status != "inside" and row.status != status:
                continue
        if q and q not in " ".join([row.child_name, row.parent_name, row.phone, row.ticket_number]).lower():
            continue
        data = row.to_dict()
        data.pop("token", None)
        band = Wristband.query.filter_by(ticket_id=row.id, status="active").order_by(Wristband.id.desc()).first()
        data.update({"secondsLeft": seconds_left(row, now) if row.entered_at else None,
                     "bandCode": band.band_code if band else None,
                     "bandPrints": band.print_count if band else 0})
        out.append(data)
    return out
