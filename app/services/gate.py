"""Gate validation: every rule decided here, on the server.

The gate screen only sends what the scanner read; this module resolves it to
a ticket and answers one of:

    valid         first entry — entry time recorded, play clock starts
    reentry       back in after an exit, within the re-entry policy
    exit          scanned out — exit time recorded
    already_used  inside already (duplicate scan), or re-entry not allowed
    expired       validity window passed unused, or play time is over
    no_waiver     waiver required and no valid signature names this kid
    void          the ticket was cancelled
    not_inside    an exit scan for a kid who is not inside
    unpaid_tab    exit held: the family owes on a café tab (only when the
                  branch's "hold exit" setting is on)
    invalid       nothing matches

Every scan, accepted or not, is written to ``gate_scans``.
"""
from datetime import datetime, timedelta

from ..extensions import db
from ..fm_models import GateScan, GateTicket, PosOrder, Wristband
from ..models import CheckinSession, Firm
from . import fm_common as fm
from . import visits, waivers
from .ticketing import QR_PREFIX

ACCEPTED = ("valid", "reentry", "exit")
# In Auto mode, a scan this soon after entry is a duplicate, not an exit.
DUPLICATE_WINDOW = timedelta(minutes=2)


def resolve(firm_id, code):
    """The ticket a scanned/typed code refers to, or None. Accepts the QR
    payload (FMK1:<token>), a bare token, a ticket number or a band code."""
    code = (code or "").strip()
    if not code or len(code) > 120:
        return None
    if code.upper().startswith(QR_PREFIX):
        code = code[len(QR_PREFIX):].strip()
    ticket = GateTicket.query.filter_by(firm_id=firm_id, token=code.lower()).first()
    if ticket:
        return ticket
    upper = code.upper()
    ticket = GateTicket.query.filter_by(firm_id=firm_id, ticket_number=upper).first()
    if ticket:
        return ticket
    band = Wristband.query.filter_by(firm_id=firm_id, band_code=upper).first()
    if band:
        return db.session.get(GateTicket, band.ticket_id)
    return None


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
    return max(0, int((ticket.play_ends_at - now).total_seconds()))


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
    return GateTicket.query.filter_by(firm_id=firm_id, inside=True).count()


def _close_session(ticket, now):
    """Checks the linked play session out, the way a check-out by hand does
    (services.visits.check_out writes the invoice). Re-entry later reopens
    nothing: the ticket carries on, the bill was already settled."""
    if not ticket.checkin_id:
        return
    checkin = db.session.get(CheckinSession, ticket.checkin_id)
    if checkin is None or checkin.status != "checked_in":
        return
    firm = db.session.get(Firm, ticket.firm_id)
    try:
        visits.check_out(checkin, firm, return_gift=None, return_gift_name=None, socks_taken=None, at=now,
                         tab_note="Left through the gate without paying the café tab")
    except visits.VisitError:
        db.session.rollback()


def _result(ticket, result, message, direction, operator, raw, manual=False, now=None, extra=None):
    now = now or datetime.utcnow()
    firm_id = ticket.firm_id if ticket else fm.current_firm().id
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


def scan(firm_id, code, direction="auto", operator=None, manual=False, reason=None, now=None):
    now = now or datetime.utcnow()
    direction = direction if direction in ("auto", "in", "out") else "auto"
    operator = operator or fm.actor_name()
    ticket = resolve(firm_id, code)
    if ticket is None:
        return _result(None, "invalid", "Ticket not recognised — check the code or sell a ticket",
                       "in" if direction == "auto" else direction, operator, code, manual, now)
    refresh(ticket, now)
    if ticket.status == "void":
        return _result(ticket, "void", f"Ticket cancelled{': ' + ticket.void_reason if ticket.void_reason else ''}",
                       "in" if direction == "auto" else direction, operator, code, manual, now)

    if direction == "auto":
        # Inside → this is the way out — unless they *just* came in, in which
        # case it's the same band scanned twice at the entry (duplicate).
        just_entered = ticket.last_entered_at and (now - ticket.last_entered_at) < DUPLICATE_WINDOW
        direction = "out" if ticket.inside and not just_entered else "in"
    note = f" (manual: {reason})" if manual and reason else ""

    if direction == "out":
        if not ticket.inside:
            return _result(ticket, "not_inside", f"{ticket.child_name} is not inside", "out",
                           operator, code, manual, now)
        overstay = int((now - ticket.play_ends_at).total_seconds() // 60) \
            if ticket.play_ends_at and now > ticket.play_ends_at else 0
        tab = open_tab(ticket)
        # Branch setting: no exit while the family owes on a café tab. The
        # kid stays inside until it is settled; a manager's manual exit
        # (manual=True, with a reason) still lets them out.
        if tab["amount"] > 0 and not manual and fm.get_settings(ticket.firm_id).gate_hold_unpaid_tab:
            return _result(ticket, "unpaid_tab",
                           f"{ticket.child_name} has an unpaid café tab of {fm.rupees(tab['amount'])}. "
                           "Send the parent to the café counter, then scan again.",
                           "out", operator, code, manual, now, {"tab": tab, "overstayMinutes": overstay})
        ticket.inside = False
        ticket.exited_at = now
        ticket.status = "exited"
        message = f"Goodbye {ticket.child_name}!" + (f" Overstayed {overstay} min." if overstay else "")
        if tab["amount"] > 0:
            message += f" Unpaid café tab {fm.rupees(tab['amount'])} — collect before leaving."
        _close_session(ticket, now)
        return _result(ticket, "exit", message + note, "out", operator, code, manual, now,
                       {"tab": tab, "overstayMinutes": overstay})

    # direction == "in"
    if ticket.inside:
        since = ticket.last_entered_at or ticket.entered_at
        return _result(ticket, "already_used",
                       f"Already inside since {(since + fm.IST_OFFSET).strftime('%I:%M %p').lstrip('0')} — duplicate scan",
                       "in", operator, code, manual, now)
    if ticket.status == "expired":
        why = "play time is over" if ticket.entered_at else "the ticket was not used in time"
        return _result(ticket, "expired", f"Expired — {why}", "in", operator, code, manual, now)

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
        ticket.entered_at = now
        ticket.last_entered_at = now
        ticket.play_ends_at = now + timedelta(minutes=ticket.minutes)
        ticket.status = "active"
        ticket.inside = True
        if ticket.checkin_id:
            checkin = db.session.get(CheckinSession, ticket.checkin_id)
            if checkin is not None and checkin.status == "checked_in":
                checkin.check_in_time = now  # the play clock starts at the gate
        return _result(ticket, "valid", f"Welcome {ticket.child_name}! Enjoy {fm_minutes(ticket.minutes)}." + note,
                       "in", operator, code, manual, now)

    # Has been in and out before.
    if not settings.reentry_allowed:
        return _result(ticket, "already_used", "Ticket already used — re-entry is not allowed",
                       "in", operator, code, manual, now)
    if ticket.reentry_count >= settings.max_reentries:
        return _result(ticket, "already_used",
                       f"Re-entry limit reached ({settings.max_reentries})", "in", operator, code, manual, now)
    if ticket.play_ends_at and now >= ticket.play_ends_at:
        ticket.status = "expired"
        return _result(ticket, "expired", "Expired — play time is over", "in", operator, code, manual, now)
    ticket.reentry_count += 1
    ticket.inside = True
    ticket.status = "active"
    ticket.last_entered_at = now
    return _result(ticket, "reentry",
                   f"Welcome back {ticket.child_name} — re-entry {ticket.reentry_count} of {settings.max_reentries}" + note,
                   "in", operator, code, manual, now)


def fm_minutes(minutes):
    if minutes >= 600:
        return "the full day"
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} minutes"
    return f"{h} hour{'s' if h > 1 else ''}" + (f" {m} min" if m else "")


def void_ticket(ticket, reason, refund_amount=0.0, refund_method="cash"):
    """Cancels a ticket (manager). Optional refund recorded as a payment of
    kind "refund" against the ticket's order. Does not commit."""
    # Locked: a double-click (or two managers) must not void and refund twice.
    db.session.refresh(ticket, with_for_update=True)
    if ticket.status == "void":
        raise fm.FmError("This ticket is already void", 409)
    if ticket.inside:
        raise fm.FmError("Scan the kid out before voiding the ticket", 409)
    reason = (reason or "").strip()[:200]
    if not reason:
        raise fm.FmError("Give a reason for voiding the ticket")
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
            raise fm.FmError(f"This visit was already refunded {fm.rupees(fm.money(ticket.price) - refundable)} "
                             f"when it was cancelled; at most {fm.rupees(refundable)} more can be refunded")
        raise fm.FmError(f"Refund can be up to {fm.rupees(ticket.price)}")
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
        firm = db.session.get(Firm, ticket.firm_id)
        fm.record_payment(firm, source_type="ticket_order", source_id=ticket.order_id,
                          customer_id=ticket.customer_id, method=refund_method, amount=refund_amount,
                          kind="refund", reference=ticket.ticket_number, note=reason)
    fm.audit("ticket.void", "gate_ticket", ticket.id, firm_id=ticket.firm_id, reason=reason, refund=refund_amount)
    return ticket


def entries(firm_id, day=None, status=None, q=None, now=None):
    """Tickets issued on an IST day (today by default), with live fields."""
    now = now or datetime.utcnow()
    start, end = fm.ist_day_bounds(day)
    query = GateTicket.query.filter(GateTicket.firm_id == firm_id,
                                    db.or_(db.and_(GateTicket.created_at >= start, GateTicket.created_at < end),
                                           GateTicket.inside.is_(True)))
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
