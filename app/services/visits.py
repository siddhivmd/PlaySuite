"""Everything that changes a visit: check-in, add socks, extend, check-out and
change gift.

Two callers share this module:

* the existing endpoints in ``blueprints.checkins`` -- the portal and every
  app build in use, the Play build (versionCode 16) included. They call in
  with ``sync=None`` and get exactly the behaviour they always had: the
  server's own prices, "now" as the time of everything, strict refusals.
* ``blueprints.sync`` -- the offline-capable app replaying what reception did,
  possibly hours ago without internet. It passes ``at`` (when it happened)
  and a ``SyncStamp``; for an offline action it also passes what reception
  actually collected, which is recorded as the bill and compared with the
  server's own figure rather than replaced by it (see OFFLINE-MODE-PLAN.md,
  "Billing rules for offline actions").

Validation of request bodies stays with the endpoints; this module takes
already-parsed values and raises ``VisitError`` for anything that refuses
the action. Each function commits its own transaction. ``hooks`` (only from
sync) lets the caller write its idempotency record inside that same
transaction -- see blueprints.sync._Ledger.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import Cancellation, CheckinSession, Customer, Firm, Invoice, PackagePurchase
from . import background, inventory, notifications, packages, whatsapp_budget
from .billing import get_session_price, get_socks_price
from .defaults import get_or_create_system_config
from .features import new_features_enabled
from .payments import (
    ERROR as PAYMENT_METHOD_ERROR, PAYMENT_METHODS, SplitAmountError, apportion, cash_upi, read_upi_amount, split_upi,
)
from .validation import has_markup_chars, markup_chars_error
from .receipts import build_receipt_pdf, parent_display_name


# How many times a document-number allocation may lose a race before giving up.
# Each retry re-probes and takes the next free stamp, so the only way to exhaust
# this is contention far beyond anything a reception desk produces.
NUMBER_ALLOCATION_ATTEMPTS = 8

SYNC_NOTE_MAX_LENGTH = 500

# Sent whenever a receipt is asked for on a cancelled session. It used to say
# "available after check-out", which pointed staff at a Check-Out list the
# cancelled kid is no longer in — a dead end. A cancelled session gets a
# refund slip instead (see checkins.refund_slip_pdf).
CANCELLED_RECEIPT_ERROR = "This session was cancelled, so a refund slip is issued instead of a receipt."


class VisitError(Exception):
    """The action is refused. ``error`` is the message the existing endpoints
    have always sent; ``code`` is the machine-readable reason only the sync
    endpoint adds to its body; ``extra`` are further body fields."""

    def __init__(self, status, error, code="INVALID_REQUEST", **extra):
        super().__init__(error)
        self.status = status
        self.error = error
        self.code = code
        self.extra = extra

    def body(self, with_code=False):
        result = {"error": self.error, **self.extra}
        if with_code:
            result["code"] = self.code
        return result


class QuotedAmountChanged(Exception):
    """check_in worked out a different total than the client quoted; see
    expected_amount there."""

    def __init__(self, charged):
        super().__init__(charged)
        self.charged = charged


@dataclass
class SyncStamp:
    """What an action arriving through /api/sync adds to the visit rows it
    writes. ``notes`` collects the flags raised while applying it (a price that
    differed, a package shortfall), which go on the row's sync_note and back to
    the app; ``late_note`` is added when it happened over a day ago."""
    now: datetime
    offline: bool = False
    device_id: str = None
    late_note: str = None
    notes: list = field(default_factory=list)


@dataclass
class KidLine:
    """Per-kid extras for a synced check-in: the app's id for the visit and,
    offline, what reception collected for it."""
    visit_client_id: str = None
    fee: float = None
    package_minutes: int = 0
    planned_duration: int = None


# ---------------------------------------------------------------- helpers

def money(value):
    """₹ figure for a note: whole rupees without decimals."""
    value = float(value or 0)
    return f"₹{value:.0f}" if value == int(value) else f"₹{value:.2f}"


def hours(minutes):
    value = minutes / 60
    return f"{value:g} hour" if value == 1 else f"{value:g} hours"


def differs(a, b):
    return abs(float(a or 0) - float(b or 0)) > 0.005


def append_note(existing, notes):
    """Adds ``notes`` to a stored sync_note, never past the column width."""
    parts = [p for p in [existing] + list(notes) if p]
    if not parts:
        return existing
    text = "; ".join(parts)
    if len(text) > SYNC_NOTE_MAX_LENGTH:
        text = text[: SYNC_NOTE_MAX_LENGTH - 1] + "…"
    return text


def _row_notes(sync, notes):
    return ([sync.late_note] if sync.late_note else []) + list(notes)


def _stamp_values(checkin, sync, notes):
    """Column values a synced later action (socks, extend, checkout) writes
    onto an existing visit, alongside its own."""
    if sync is None:
        return {}
    values = {}
    note = append_note(checkin.sync_note, _row_notes(sync, notes))
    if note != checkin.sync_note:
        values["sync_note"] = note
    if sync.offline:
        values["offline"] = True
        values["synced_at"] = sync.now
    if sync.device_id and not checkin.device_id:
        values["device_id"] = sync.device_id
    return values


def firm_for(row):
    """The firm a session/cancellation belongs to, for receipt branding."""
    return db.session.get(Firm, row.firm_id) if row.firm_id else None


def commit_with_number_retry(assign, on_conflict=None):
    """Commits work whose document number might be taken by a concurrent request.

    The generators below probe for a free number and then insert. Nothing holds
    the number between the probe and the insert, so two simultaneous requests can
    settle on the same one — a real collision, reproduced at 40 concurrent
    check-ins, that left two unrelated families sharing a receipt number.

    The unique constraints on those columns turn that from silent corruption into
    an IntegrityError, and this turns the IntegrityError into a retry: roll back,
    ask for the next free number, try again. `assign` does the allocation and the
    session work, and is called afresh on each attempt.

    ``on_conflict`` runs after each rolled-back attempt and may raise to stop
    retrying -- the sync endpoint's way of noticing that the IntegrityError was
    its own action id, already used by a request that got there first.
    """
    for attempt in range(NUMBER_ALLOCATION_ATTEMPTS):
        try:
            assign()
            db.session.commit()
            return True
        except IntegrityError:
            db.session.rollback()
            if on_conflict is not None:
                on_conflict()
            if attempt == NUMBER_ALLOCATION_ATTEMPTS - 1:
                raise
    return False


def next_bill_number(now, firm):
    """A bill number has to be unique across the whole table, not just unique
    per second. `receipt_pdf` looks a bill up *by number* and prints every
    session it finds on one PDF, so two unrelated families sharing a number
    would each get a receipt listing the other family's kid and amount — and
    the cancelled-vs-checked-out logic would read the wrong statuses.
    Second-resolution timestamps collided whenever two check-ins landed in the
    same second, which two staff at reception manage easily; milliseconds make
    that vanishingly unlikely, and the loop closes the gap entirely.

    The firm's code is in the number for two reasons: a printed receipt should
    say which zone issued it, and three zones minting numbers off the same
    clock would otherwise collide with each other by construction — the exact
    cross-family mix-up described above, now across firms.
    """
    stamp = int(now.timestamp() * 1000)
    while CheckinSession.query.filter_by(
        firm_id=firm.id, bill_number=f"RCPT-{firm.code}-{stamp}"
    ).first():
        stamp += 1
    return f"RCPT-{firm.code}-{stamp}"


def next_refund_number(now, firm):
    """Same contract as [next_bill_number], for a cancellation's own refund
    reference — kept in a separate RFND-prefixed series so it can never
    collide with a receipt number, including one printed for a sibling
    session that shares this cancellation's original bill_number."""
    stamp = int(now.timestamp() * 1000)
    while Cancellation.query.filter_by(
        firm_id=firm.id, refund_number=f"RFND-{firm.code}-{stamp}"
    ).first():
        stamp += 1
    return f"RFND-{firm.code}-{stamp}"


def next_invoice_number(now, firm):
    """Same contract as [next_bill_number], for the billing ledger.

    This was ``INV-{int(timestamp())}`` — second resolution with no uniqueness
    check at all, so two check-outs in the same second produced two invoices
    carrying the same number. Milliseconds plus the probe loop fixes that; the
    firm code keeps the three zones' ledgers apart.
    """
    stamp = int(now.timestamp() * 1000)
    while Invoice.query.filter_by(
        firm_id=firm.id, invoice_number=f"INV-{firm.code}-{stamp}"
    ).first():
        stamp += 1
    return f"INV-{firm.code}-{stamp}"


def awaiting_gate_ids():
    """Visits whose gate ticket was sold but never scanned in.

    A ticket sale opens the kid's session straight away (status checked_in)
    so the bill exists, but the kid is not on the floor until the gate lets
    them in -- and the gate refuses entry without a waiver, or the family may
    simply not have walked in yet. Every "who is playing" list, count and job
    leaves these out. A subquery of CheckinSession ids."""
    from ..fm_models import GateTicket

    return db.session.query(GateTicket.checkin_id).filter(
        GateTicket.checkin_id.isnot(None), GateTicket.entered_at.is_(None))


def open_session_error(child, firm):
    """A VisitError if this kid is already inside somewhere, else None.

    Deliberately NOT firm-scoped: a kid is physically in one place, so an
    open session anywhere in the chain blocks a new one. Naming the other
    zone matters — "already inside the play zone" for a kid who is at a
    different branch reads as a bug to whoever is at reception, and there
    is nothing they can do about it without knowing where to look."""
    open_session = CheckinSession.query.filter_by(child_id=child.id, status="checked_in").first()
    if not open_session:
        return None
    from ..fm_models import GateTicket

    unused = GateTicket.query.filter(GateTicket.checkin_id == open_session.id,
                                     GateTicket.entered_at.is_(None)).first()
    if unused is not None:
        return VisitError(
            409, f"{child.name} has an unused gate ticket ({unused.ticket_number}). Please use it at the gate, "
                 f"or void it before checking in another way.",
            code="KID_HAS_UNUSED_TICKET", checkinId=open_session.id,
        )
    if open_session.firm_id != firm.id:
        other = db.session.get(Firm, open_session.firm_id)
        where = other.name if other else "another branch"
        return VisitError(
            409, f"{child.name} is still checked in at {where}. Please check them out there first.",
            code="KID_ALREADY_INSIDE", checkinId=open_session.id,
        )
    return VisitError(
        409, f"{child.name} is already inside the play zone.",
        code="KID_ALREADY_INSIDE", checkinId=open_session.id,
    )


def _status_code(checkin, fallback):
    return "VISIT_CANCELLED" if checkin.status == "cancelled" else fallback


# ---------------------------------------------------------------- check-in

def check_in(
    firm, admin, *, participants, planned_duration, payment_method, notes,
    upi_amount=None,
    socks_quantity, use_package, at=None, expected_amount=None,
    lines=None, socks_collected=None, sync=None, hooks=None,
    planned_durations=None, socks_sizes=None,
):
    """Checks kids in, one session each, and returns the sessions.

    ``participants()`` returns ``(customer, children)`` and is called afresh on
    every attempt (a bill-number retry rolls everything back), so the sync
    endpoint can create a new family inside the same transaction. The kids
    must already be known not to be inside (see open_session_error).

    ``use_package`` is the caller's final answer, feature switch included.

    Offline (``sync.offline``), ``lines[i].fee`` / ``.package_minutes`` and
    ``socks_collected`` are what reception collected and are recorded as the
    bill; the package is spent for the collected minutes as far as it still
    can be at ``at``. Otherwise the server prices everything, and a given
    ``expected_amount`` that no longer holds raises QuotedAmountChanged.

    ``upi_amount`` is the UPI part of a Cash + UPI (``"split"``) bill.

    ``planned_durations`` gives each kid their own plan (30 or 60), in the
    order ``participants()`` returns them -- two siblings on one bill, one for
    half an hour and one for an hour. Absent, every kid gets
    ``planned_duration``. ``socks_sizes`` is the stored text of
    billing.parse_socks_sizes, kept on the session that carries the socks."""
    at = at or datetime.utcnow()
    offline = bool(sync and sync.offline)
    if socks_quantity and not offline:
        socks_in_stock_guard(firm.id, socks_quantity)

    # The amount is fixed by the plan and the number of kids. Reception no
    # longer types it at the payment step, and any `paidAmount` a client still
    # sends is ignored on purpose — a bill can't be edited into a different
    # figure than the one the price list says. Each zone has its own price list.
    extension_price = get_or_create_system_config(firm.id).extension_price

    def play_fee(covered, plan):
        if covered >= plan:
            return 0
        if covered:
            # 30 of a 60-minute visit covered: the other 30 cost what turning a
            # 30-minute visit into a 60-minute one costs -- the extension fee.
            return extension_price
        return get_session_price(plan, firm.id)

    # Socks are priced by the zone, never by the client -- the same rule the
    # play fee follows above. A client that sent its own price could bill a
    # family whatever it liked. (Offline, what was collected is recorded and
    # this is only what it is compared with.)
    socks_amount = get_socks_price(firm.id) * socks_quantity if socks_quantity else 0
    socks_recorded = float(socks_collected or 0) if offline else socks_amount

    # Bill numbers are minted at sync time, as now, whatever time the visit
    # itself happened -- they only have to be unique.
    number_time = sync.now if sync else at
    created = []

    def build_sessions():
        # Rebuilt on every attempt: a retry needs fresh numbers *and* fresh
        # instances, since the rolled-back ones are detached from the session.
        created.clear()
        if sync:
            sync.notes.clear()
        if hooks:
            hooks.start()
        customer, children = participants()
        # Socks are counted once for the whole booking, not once per child: a
        # family buying two pairs for two kids sets the quantity to two, and
        # charging that to each child's bill would take four pairs' worth of
        # money. So the sale lands on the first child's session and appears on
        # exactly one receipt, the way a single purchase should.
        #
        # It has to be assigned inside this callable rather than captured from
        # outside: commit_with_number_retry re-runs it, and a flag set on the
        # first attempt would leave the retry's rebuilt sessions with no socks
        # on them at all.
        socks_remaining = socks_quantity
        socks_amount_remaining = socks_recorded
        for index, child in enumerate(children):
            line = lines[index] if lines else KidLine()
            plan = planned_durations[index] if planned_durations else planned_duration
            kid_notes = []
            shortfall = 0
            # Read and spent inside this callable, so a bill-number retry rolls
            # the spend back with everything else and redoes it once.
            purchase, covered = None, 0
            if offline:
                server_cover = 0
                if use_package:
                    candidate = packages.usable_package(firm.id, child.id, at)
                    if candidate:
                        server_cover = packages.minutes_covered(plan, candidate.minutes_left)
                server_fee = play_fee(server_cover, plan)
                wanted = line.package_minutes or 0
                purchase, covered = packages.spend_up_to(firm.id, child.id, wanted, at)
                shortfall = wanted - covered
                fee = float(line.fee or 0)
                if shortfall:
                    kid_notes.append(
                        f"Package shortfall: {hours(shortfall)} for {child.name} "
                        f"(collected {money(fee)} as if covered)"
                    )
                elif differs(fee, server_fee):
                    kid_notes.append(
                        f"Price differed for {child.name}: server {money(server_fee)}, collected {money(fee)}"
                    )
            else:
                if use_package:
                    purchase = packages.usable_package(firm.id, child.id, at)
                    if purchase:
                        covered = packages.minutes_covered(plan, purchase.minutes_left)
                        packages.spend_minutes(purchase.id, covered, at)
                fee = play_fee(covered, plan)
            if offline and socks_remaining and differs(socks_recorded, socks_amount):
                kid_notes.append(
                    f"Socks price differed: server {money(socks_amount)}, collected {money(socks_recorded)}"
                )
            extra = {}
            if sync:
                extra = {
                    "client_id": line.visit_client_id,
                    "offline": offline,
                    "synced_at": sync.now if offline else None,
                    "device_id": sync.device_id,
                    "sync_note": append_note(None, _row_notes(sync, kid_notes)),
                    "package_shortfall_minutes": shortfall,
                }
                sync.notes.extend(kid_notes)
            # One number per child, not one per registration: two siblings checked
            # in together used to share a bill_number so they could be printed on
            # a single combined family receipt, but that meant the same number
            # showed up on two different Platform History rows (and, if one was
            # later cancelled, on both a refund slip and a sibling's receipt).
            # next_bill_number's own uniqueness query sees this loop's earlier
            # iterations via SQLAlchemy's autoflush, even before the batch commits,
            # so calling it once per child here can't collide within the batch.
            checkin = CheckinSession(
                firm_id=firm.id,
                customer_id=customer.id,
                child_id=child.id,
                child_name=child.name,
                # Snapshotted, so this is also what History, the invoice and the
                # receipt will show — resolve the blank-name fallback once, here.
                parent_name=parent_display_name(customer),
                phone=customer.phone,
                check_in_time=at,
                planned_duration=plan,
                base_amount=fee,
                payment_method=payment_method,
                notes=notes or None,
                bill_number=next_bill_number(number_time, firm),
                created_by_id=admin.id,
                created_by_name=admin.name or admin.email,
                status="checked_in",
                socks_quantity=socks_remaining,
                socks_amount=socks_amount_remaining,
                socks_sizes=socks_sizes if socks_remaining else None,
                # paid_amount is what analytics sums for revenue, cash/UPI
                # collection and the average bill, and it is the ceiling a
                # refund may not exceed -- so the socks money has to be in it,
                # on the one session that carries the sale.
                paid_amount=fee + socks_amount_remaining,
                package_purchase_id=purchase.id if covered else None,
                package_minutes=covered,
                package_name=purchase.plan_name if covered else None,
                package_number=purchase.purchase_number if covered else None,
                **extra,
            )
            db.session.add(checkin)
            created.append(checkin)
            socks_remaining = 0
            socks_amount_remaining = 0
        if expected_amount is not None:
            charged = sum(float(c.paid_amount) for c in created)
            if abs(charged - float(expected_amount)) > 0.005:
                raise QuotedAmountChanged(charged)
        # Cash + UPI is for the whole bill, so its UPI part is checked against
        # the whole bill and then spread over the kids' rows.
        try:
            bill_upi = split_upi(
                payment_method, upi_amount, sum(float(c.paid_amount) for c in created), lenient=offline,
            )
        except SplitAmountError as exc:
            raise VisitError(400, str(exc), code="INVALID_SPLIT")
        if bill_upi is not None:
            for c, part in zip(created, apportion(bill_upi, [c.paid_amount for c in created])):
                c.upi_amount = part
        if hooks:
            db.session.flush()
            hooks.finish(created)

    try:
        commit_with_number_retry(build_sessions, on_conflict=hooks.on_conflict if hooks else None)
    except packages.PackageBalanceChanged:
        db.session.rollback()
        raise VisitError(
            409, "This child's package balance has just changed. Please check the balance and try again.",
            code="PACKAGE_BALANCE_CHANGED",
        )
    except QuotedAmountChanged as exc:
        db.session.rollback()
        raise VisitError(
            409,
            (
                f"The amount has changed to Rs. {exc.charged:.0f} because a package balance or price was "
                "updated. Please check the amount and try again."
            ),
            code="AMOUNT_CHANGED",
            chargedAmount=exc.charged,
        )
    except VisitError:
        db.session.rollback()
        raise

    # After the commit, not inside build_sessions: that callable can run
    # more than once on a number-collision retry (see
    # commit_with_number_retry), and a decrement inside it would be
    # applied once per attempt instead of once for the sale that actually
    # landed.
    #
    # Only where Inventory is switched on (services.features), and never
    # allowed to fail the request: the check-in has already committed, so an
    # error here would show reception a failure for a sale that happened, and
    # a retry would ring the family up twice.
    if socks_quantity and new_features_enabled(firm.id):
        try:
            config = get_or_create_system_config(firm.id)
            config.socks_stock = max(0, config.socks_stock - socks_quantity)
            db.session.commit()
        except Exception:  # noqa: BLE001 -- see above
            db.session.rollback()
            current_app.logger.exception("Socks stock not decremented after check-in")

    return created


# ---------------------------------------------------------------- check-out

def check_out_guard(checkin):
    if checkin.status == "checked_out":
        raise VisitError(409, "This session has already been checked out.", code="ALREADY_CHECKED_OUT")
    if checkin.status == "cancelled":
        raise VisitError(409, "This session was cancelled, so it cannot be checked out.", code="VISIT_CANCELLED")
    # A ticket sale opens the visit before the kid is through the gate.
    # Checking that out would bill a visit that never happened, and the gate
    # would still let the kid in later: the ticket is voided instead.
    from ..fm_models import GateTicket

    waiting = GateTicket.query.filter(GateTicket.checkin_id == checkin.id, GateTicket.entered_at.is_(None),
                                      GateTicket.status != "void").first()
    if waiting is not None:
        raise VisitError(
            409, f"{checkin.child_name} has not entered through the gate yet (ticket {waiting.ticket_number}). "
                 "Please void the ticket instead: Play Sessions › Manage › Void ticket.",
            code="NOT_ENTERED_YET",
        )


def gate_exit_guard(checkin, role):
    """A kid inside on a gate ticket or wristband leaves through the gate:
    the exit scan checks them out (and asks about the return gift there).
    A check-out by hand would mark them gone while still on the floor, so
    only a manager may do it (a lost band, the scanner down).

    With no gate (play starts at the sale), the Live Floor is where every
    child is checked out, by anyone at the desk."""
    if role in ("super_admin", "manager"):
        return
    from .fm_common import get_settings

    if get_settings(checkin.firm_id).play_starts_at_sale:
        return
    from ..fm_models import GateTicket

    inside = GateTicket.query.filter(GateTicket.checkin_id == checkin.id, GateTicket.inside.is_(True),
                                     GateTicket.status != "void").first()
    if inside is not None:
        raise VisitError(
            409, f"{checkin.child_name} came in on a gate ticket ({inside.ticket_number}). "
                 "Please check them out at the gate with the parent's mobile number or the ticket number.",
            code="EXIT_AT_GATE",
        )


def gift_in_stock_guard(firm_id, name):
    """Zones with the new features give only gifts that are in Inventory with
    stock left. Callers skip it for an offline send (the gift was already
    handed over) and for a name that isn't changing."""
    if not name or not new_features_enabled(firm_id):
        return
    option = inventory.find_gift_option(firm_id, name)
    if option is None or not option.active:
        raise VisitError(
            400, f"{name} is not in Inventory. Please add it in Inventory first.", code="GIFT_NOT_IN_INVENTORY",
        )
    if option.stock_quantity <= 0:
        raise VisitError(
            400, f"{option.name} is out of stock. Please restock it in Inventory first.", code="GIFT_OUT_OF_STOCK",
        )


def package_gift_guard(checkin):
    """A package allows one return gift per hour it was sold with
    (services.packages.gifts_left). Only a visit the package paid for is
    counted against it; callers skip it for an offline send (the gift was
    already handed over)."""
    if not checkin.package_purchase_id:
        return
    if packages.gifts_left(checkin.package_purchase_id) == 0:
        raise VisitError(
            409, "This child's package has already used all its return gifts (one per hour).",
            code="PACKAGE_GIFT_LIMIT",
        )


@dataclass
class ExtraGift:
    """An extra gift sold at check-out (CheckinSession.extra_gift_*), already
    validated by the caller: a name, a price of 0 or more, and how it was paid."""
    name: str
    price: float
    payment_method: str = "cash"
    upi_amount: float = None


def parse_extra_gift(raw):
    """The ``extraGift`` of a check-out request -- ``{"name", "price",
    "paymentMethod", "upiAmount"}`` -- as an ExtraGift, or None when absent.
    Name and price are both required once it is sent; a price of 0 is valid
    (a gift handed over free still goes on the record)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise VisitError(400, "The extra gift details are not in the right format.")
    name = raw.get("name")
    name = name.strip() if isinstance(name, str) else ""
    if not name:
        raise VisitError(400, "Please enter the extra gift's name.")
    if len(name) > 120:
        raise VisitError(400, "The extra gift name must be 120 characters or fewer.")
    if has_markup_chars(name):
        raise VisitError(400, markup_chars_error("Extra gift name"))
    price = raw.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or price != price:
        raise VisitError(400, "Please enter the extra gift's price (0 is allowed).")
    if price < 0 or price > 100000:
        raise VisitError(400, "The extra gift price must be between Rs. 0 and Rs. 100000.")
    method = (raw.get("paymentMethod") or "cash")
    method = method.strip().lower() if isinstance(method, str) else ""
    if method not in PAYMENT_METHODS:
        raise VisitError(400, PAYMENT_METHOD_ERROR)
    try:
        upi_amount = read_upi_amount(raw)
    except SplitAmountError as exc:
        raise VisitError(400, str(exc))
    return ExtraGift(name=name, price=float(price), payment_method=method, upi_amount=upi_amount)


def socks_in_stock_guard(firm_id, quantity):
    """Zones with the new features sell only the socks on the shelf: more pairs
    than Inventory holds is refused. Callers skip it for an offline send (the
    socks were already handed over)."""
    if not quantity or not new_features_enabled(firm_id):
        return
    left = get_or_create_system_config(firm_id).socks_stock or 0
    if left <= 0:
        raise VisitError(
            400, "Socks are out of stock. Please restock them in Inventory first.", code="SOCKS_OUT_OF_STOCK",
        )
    if quantity > left:
        pairs = "pair of socks is" if left == 1 else "pairs of socks are"
        raise VisitError(
            400, f"Only {left} {pairs} left in Inventory.", code="SOCKS_OUT_OF_STOCK", socksStock=left,
        )


def note_uncollected_tab(checkin, note):
    """Notes how a kid left with café tab orders still owed (pos.note_unpaid_tab)."""
    try:
        from . import pos

        if pos.note_unpaid_tab(pos.checkout_tab(checkin), note):
            db.session.commit()
    except Exception:  # noqa: BLE001 -- the visit is already closed
        db.session.rollback()
        current_app.logger.exception("Could not note the uncollected café tab")


def check_out(checkin, firm, *, return_gift, return_gift_name, socks_taken, extra_gift=None,
              at=None, sync=None, hooks=None, tab_note=None, leaving_for_good=False):
    """Checks a kid out and writes the invoice; then moves gift stock and
    sends the WhatsApp receipt, both best-effort. Returns the session.

    ``extra_gift`` (an ExtraGift) is sold on the same bill: its price is added
    to what was paid and to the invoice.

    A visit checked out before and reopened by a gate re-entry keeps the
    return-gift and socks answers of its first check-out: no second gift is
    given or taken from stock. ``leaving_for_good`` closes the kid's gate
    ticket too (no re-entry)."""
    offline = bool(sync and sync.offline)
    # Reopened by a gate re-entry: already billed (and gifted) once.
    rechecked = Invoice.query.filter_by(checkin_id=checkin.id).first() is not None
    if rechecked:
        return_gift = return_gift_name = socks_taken = None
    if return_gift and not offline:
        gift_in_stock_guard(checkin.firm_id, return_gift_name)
        package_gift_guard(checkin)
    gift_price = round(float(extra_gift.price), 2) if extra_gift else 0.0
    gift_upi = None
    if extra_gift:
        try:
            gift_upi = split_upi(extra_gift.payment_method, extra_gift.upi_amount, gift_price, lenient=offline)
        except SplitAmountError as exc:
            raise VisitError(400, str(exc), code="INVALID_SPLIT")
    check_out_time = at or datetime.utcnow()
    # Floored to whole minutes, with a 1-minute floor only to avoid ever
    # printing "0 mins" for a checkout seconds after check-in — a flat 5-minute
    # floor here used to overwrite every genuinely short visit (e.g. an actual
    # 1-minute gap) with a fixed "5 mins", regardless of the real gap.
    actual_duration = max(1, int((check_out_time - checkin.check_in_time).total_seconds() // 60))
    total_amount = (
        float(checkin.base_amount)
        + float(checkin.extension_amount or 0)
        + float(checkin.socks_amount or 0)
        + gift_price
    )

    # Claim the session and bill it in one transaction. The status checks
    # (check_out_guard) read the row; this transitions it *conditionally on
    # that read still holding*, in one statement the database arbitrates. Two
    # staff tapping Check Out together (or one double-tap on a slow
    # connection) previously both passed the checks and both wrote an
    # Invoice, so a single session was billed twice — and a checkout racing a
    # cancel could file the same session as invoiced *and* refunded.
    #
    # The claim lives inside the retried callable, not before it: a retry rolls
    # the transaction back, and a claim made outside would be rolled back with it
    # — leaving the invoice written against a session still marked as playing.
    billed = {"again": False}

    def claim_and_bill():
        if sync:
            sync.notes.clear()
        if hooks:
            hooks.start()
        values = {
            "status": "checked_out",
            "check_out_time": check_out_time,
            "actual_duration": actual_duration,
            "total_amount": total_amount,
        }
        if not rechecked:
            # A second check-out keeps the first one's answers.
            values.update({"return_gift": return_gift, "return_gift_name": return_gift_name,
                           "socks_taken": socks_taken})
        if extra_gift:
            values.update({
                "extra_gift_name": extra_gift.name,
                "extra_gift_price": gift_price,
                "extra_gift_payment_method": extra_gift.payment_method,
                "extra_gift_upi_amount": gift_upi,
                # Incremented from the stored value, as add_socks does.
                "paid_amount": CheckinSession.paid_amount + gift_price,
            })
        values.update(_stamp_values(checkin, sync, []))
        won = bool(
            CheckinSession.query
            .filter(CheckinSession.id == checkin.id, CheckinSession.status == "checked_in")
            .update(values, synchronize_session=False)
        )
        if not won:
            raise VisitError(409, "This session has already been checked out.", code="ALREADY_CHECKED_OUT")
        # A visit reopened by a gate re-entry (services.gate._reopen_session)
        # was billed at its first check-out. It keeps that one invoice, brought
        # up to date (socks or a gift may have been added since), and is not
        # receipted again below.
        existing = Invoice.query.filter_by(checkin_id=checkin.id).first()
        billed["again"] = existing is not None
        if existing is not None:
            if extra_gift:
                db.session.flush()
                db.session.refresh(checkin)
            existing.amount = total_amount
            existing.upi_amount = cash_upi(checkin, total_amount)[1]
        else:
            invoice = Invoice(
                firm_id=checkin.firm_id,
                # Minted at sync time, like a bill number; dated when it happened.
                invoice_number=next_invoice_number(sync.now if sync else check_out_time, firm),
                checkin_id=checkin.id,
                customer_name=checkin.parent_name,
                child_name=checkin.child_name,
                date=check_out_time.strftime("%Y-%m-%d"),
                amount=total_amount,
                payment_method=checkin.payment_method,
                upi_amount=cash_upi(checkin, total_amount)[1],
                created_by_name=checkin.created_by_name,
            )
            if sync:
                invoice.created_at = check_out_time
            if extra_gift:
                # The row in memory predates the UPDATE above; the invoice's cash /
                # UPI split has to see the gift's own method on it.
                db.session.flush()
                db.session.refresh(checkin)
                invoice.upi_amount = cash_upi(checkin, total_amount)[1]
            db.session.add(invoice)
        # Checked out away from the gate (Live Floor, automatic check-out, the
        # phone app): the gate ticket is scanned out in the same transaction,
        # so Play Sessions agrees with the Live Floor. A no-op after a gate exit.
        from .gate import exit_ticket_for_checkout

        exit_ticket_for_checkout(checkin.id, check_out_time, final=leaving_for_good)
        if hooks:
            db.session.flush()
            db.session.refresh(checkin)
            hooks.finish(checkin)

    try:
        commit_with_number_retry(claim_and_bill, on_conflict=hooks.on_conflict if hooks else None)
    except VisitError:
        db.session.rollback()
        raise
    # The conditional UPDATE bypassed the identity map, so the in-memory row is
    # still the pre-checkout one.
    db.session.refresh(checkin)

    # After the commit: claim_and_bill can run more than once on an
    # invoice-number collision retry, and this must happen exactly once for
    # the checkout that actually landed. A no-op for a gift that was never
    # added to this zone's catalog (see inventory.find_gift_option).
    # Gated and guarded like the socks decrement in check_in.
    if new_features_enabled(checkin.firm_id) and (
        (return_gift and return_gift_name) or extra_gift
    ):
        try:
            if return_gift and return_gift_name:
                inventory.adjust_gift_stock(checkin.firm_id, return_gift_name, -1)
            # An extra gift comes off the same shelf, when it is one Inventory
            # tracks; a gift typed free-hand is recorded and priced, nothing more.
            if extra_gift:
                inventory.adjust_gift_stock(checkin.firm_id, extra_gift.name, -1)
            db.session.commit()
        except Exception:  # noqa: BLE001 -- the checkout has already landed
            db.session.rollback()
            current_app.logger.exception("Gift stock not decremented after checkout")

    # A café tab nobody collected (auto check-out, the gate, the app, an older
    # client) gets a note saying how the kid left, so the unpaid tabs list
    # explains it. A check-out that collected the tab has nothing left, and
    # one that let it go records its own reason over this. Best-effort, like
    # the stock move above.
    note_uncollected_tab(checkin, tab_note or (
        "Checked out on the app without collecting the café tab" if sync
        else "Checked out without collecting the café tab"))

    # Send the receipt to the parent, if this zone has that switched on.
    #
    # After the billing commit, never inside it: the visit is checked out and
    # invoiced by this point, and neither a missing phone number nor a WhatsApp
    # outage may undo a completed sale or block the till. Everything here is
    # best-effort — the failure is recorded as "not sent" and reception can
    # press Send Receipt by hand.
    #
    # In the background (services.background): building, uploading and sending
    # the PDF takes seconds at Meta, and the checkout must answer at once.
    # receipt_queued tells the client it is on its way, so nobody presses Send
    # on WhatsApp and pays for the same receipt twice.
    if (not billed["again"] and get_or_create_system_config(checkin.firm_id).whatsapp_receipts
            and (checkin.phone or "").strip()):
        checkin.receipt_queued = True
        background.run_soon(send_receipt_job, checkin.id)
    return checkin


def amend_auto_checkout(checkin, *, return_gift, return_gift_name, socks_taken, extra_gift=None,
                        at, sync, hooks=None):
    """Reception's own check-out of a kid the server had already checked out
    (services.auto_checkout), arriving late from a phone that was offline.

    What reception recorded is the truth, so it replaces the automatic
    answer rather than being refused: their check-out time (when earlier),
    their gift answer (stock moved back and forth to match), their socks
    answer, and an extra gift added to the bill. The visit is no longer
    marked as checked out automatically. Returns the session."""
    if not checkin.auto_checked_out or checkin.status != "checked_out":
        raise VisitError(409, "This session has already been checked out.", code="ALREADY_CHECKED_OUT")
    gift_price = round(float(extra_gift.price), 2) if extra_gift else 0.0

    def assign():
        if sync:
            sync.notes.clear()
        if hooks:
            hooks.start()
        notes = ["Checked out automatically before this phone's check-out arrived, and reception's answers were kept"]
        was_given, was_name = checkin.return_gift, checkin.return_gift_name
        values = {"auto_checked_out": False, "socks_taken": socks_taken}
        if return_gift is not None:
            values["return_gift"] = return_gift
            values["return_gift_name"] = return_gift_name if return_gift else None
        if at < checkin.check_out_time:
            values["check_out_time"] = at
            values["actual_duration"] = max(1, int((at - checkin.check_in_time).total_seconds() // 60))
        if extra_gift and not checkin.extra_gift_name:
            values.update({
                "extra_gift_name": extra_gift.name,
                "extra_gift_price": gift_price,
                "extra_gift_payment_method": extra_gift.payment_method,
                "extra_gift_upi_amount": split_upi(
                    extra_gift.payment_method, extra_gift.upi_amount, gift_price, lenient=True,
                ),
                "paid_amount": CheckinSession.paid_amount + gift_price,
                "total_amount": CheckinSession.total_amount + gift_price,
            })
        values.update(_stamp_values(checkin, sync, notes))
        claimed = (
            CheckinSession.query
            .filter(CheckinSession.id == checkin.id, CheckinSession.auto_checked_out.is_(True))
            .update(values, synchronize_session=False)
        )
        if not claimed:
            raise VisitError(409, "This session has already been checked out.", code="ALREADY_CHECKED_OUT")
        db.session.flush()
        db.session.refresh(checkin)
        invoice = Invoice.query.filter_by(checkin_id=checkin.id).first()
        if invoice is not None:
            invoice.amount = checkin.total_amount
            invoice.upi_amount = cash_upi(checkin, float(checkin.total_amount))[1]
        now_given, now_name = checkin.return_gift, checkin.return_gift_name
        if new_features_enabled(checkin.firm_id):
            if was_given and was_name and (not now_given or now_name != was_name):
                inventory.adjust_gift_stock(checkin.firm_id, was_name, +1)
            if now_given and now_name and (not was_given or now_name != was_name):
                inventory.adjust_gift_stock(checkin.firm_id, now_name, -1)
            if extra_gift and "extra_gift_name" in values:
                inventory.adjust_gift_stock(checkin.firm_id, extra_gift.name, -1)
        if sync:
            sync.notes.extend(notes)
        if hooks:
            db.session.flush()
            db.session.refresh(checkin)
            hooks.finish(checkin)

    try:
        commit_with_number_retry(assign, on_conflict=hooks.on_conflict if hooks else None)
    except VisitError:
        db.session.rollback()
        raise
    db.session.refresh(checkin)
    return checkin


def send_receipt_job(checkin_id):
    """The automatic receipt after a checkout, run by services.background."""
    checkin = db.session.get(CheckinSession, checkin_id)
    if not checkin or checkin.receipt_sent:
        return
    sent, _ = send_receipt_on_whatsapp(checkin)
    if sent:
        db.session.commit()
    else:
        db.session.rollback()


# ---------------------------------------------------------------- extend

def extend_guard(checkin, at):
    """One-time +30 minute extension for a 30-minute plan (30 -> 60 min, flat
    fee). Not available for a 60-minute plan or a session already extended —
    those need a new bill for more time instead."""
    if checkin.status != "checked_in":
        raise VisitError(409, "Only an active session can be extended.", code=_status_code(checkin, "VISIT_NOT_ACTIVE"))
    if checkin.planned_duration != 30 or checkin.extended:
        raise VisitError(
            400, "This session is not eligible for an extension. Only a 30-minute plan can be extended, and only once.",
            code="NOT_ELIGIBLE",
        )
    # Mirrors the app's own cutoff (canExtendSession in CheckinShared.kt): once
    # a session is more than 30 minutes into overtime, a new bill for more
    # time is the intended path, not an extension of a session that's been
    # over for a while.
    #
    # Zones with the new features have no cutoff: the extra 30 minutes still
    # run from the planned end (check-in + 60), so the overtime already played
    # comes out of them, and a kid far over time can still be charged the fee.
    if new_features_enabled(checkin.firm_id):
        return
    if at >= checkin.check_in_time + timedelta(minutes=checkin.planned_duration + 30):
        raise VisitError(
            400, "This session is too far into overtime to be extended. Please start a new bill for more play time.",
            code="TOO_FAR_OVERTIME",
        )


_EXTEND_ELIGIBLE = (
    CheckinSession.status == "checked_in",
    CheckinSession.planned_duration == 30,
    db.or_(CheckinSession.extended.is_(False), CheckinSession.extended.is_(None)),
)


def extend(checkin, *, payment_method, use_package, at=None, collected_amount=None, upi_amount=None,
           sync=None, hooks=None):
    """Extends a 30-minute visit to 60, paid by fee or by 30 minutes of the
    visit's own package. ``extend_guard`` must have passed. Returns the
    session.

    ``collected_amount`` (sync only): offline, it is what was recorded as the
    extension fee; online, a figure that differs from the server's refuses the
    extension with AMOUNT_CHANGED.

    ``upi_amount`` is the UPI part of a fee paid Cash + UPI (``"split"``)."""
    at = at or datetime.utcnow()
    offline = bool(sync and sync.offline)
    config = get_or_create_system_config(checkin.firm_id)
    package_on = new_features_enabled(checkin.firm_id)

    def visit_package_usable():
        if not (checkin.package_purchase_id and package_on):
            return None
        candidate = db.session.get(PackagePurchase, checkin.package_purchase_id)
        if candidate and candidate.status_at(at) == "active" \
                and candidate.minutes_left >= packages.BLOCK_MINUTES:
            return candidate
        return None

    if offline:
        return _extend_offline(checkin, payment_method, use_package is True, at,
                               float(collected_amount or 0), upi_amount, config, visit_package_usable,
                               sync, hooks)

    # A visit paid from a package takes its extra 30 minutes from the same
    # package when it still has them (services.packages) -- nothing to pay,
    # so no payment method either. Otherwise the fee, as for anyone.
    #
    # Only when the client asked for that: no payment method, or usePackage.
    # A client that sent a payment method showed the fee and reception took
    # the money (the Play build, an older portal tab, a kid whose other package
    # expires first), so the fee is what gets recorded.
    wants_package = use_package is True or not payment_method
    package = visit_package_usable() if wants_package else None
    if package is None and payment_method not in PAYMENT_METHODS:
        raise VisitError(400, PAYMENT_METHOD_ERROR)

    server_amount = 0 if package is not None else config.extension_price
    if collected_amount is not None and differs(collected_amount, server_amount):
        raise VisitError(
            409,
            f"The extension amount has changed to Rs. {server_amount:.0f}. Please check the amount and try again.",
            code="AMOUNT_CHANGED",
            chargedAmount=float(server_amount),
        )
    extension_upi = None
    if package is None:
        try:
            extension_upi = split_upi(payment_method, upi_amount, config.extension_price)
        except SplitAmountError as exc:
            raise VisitError(400, str(exc), code="INVALID_SPLIT")

    def assign():
        if hooks:
            hooks.start()
        if package is not None:
            values = {
                "planned_duration": 60,
                "extended": True,
                "extension_amount": 0,
                "package_minutes": CheckinSession.package_minutes + packages.BLOCK_MINUTES,
            }
        else:
            # Priced by the zone the session belongs to, not by whoever is
            # looking at it — the parent is charged this branch's extension fee.
            values = {
                "planned_duration": 60,
                "extended": True,
                "extension_amount": config.extension_price,
                "extension_payment_method": payment_method,
                "extension_upi_amount": extension_upi,
                "paid_amount": CheckinSession.paid_amount + config.extension_price,
            }
        values.update(_stamp_values(checkin, sync, []))
        # "One-time" is the entire rule, and the eligibility check cannot
        # enforce it on its own: simultaneous taps all read `extended` as False
        # and all proceeded. The conditions move into the UPDATE so the database
        # decides who extends. `paid_amount` is incremented from its stored
        # value rather than from the one this request read, so the fee can
        # never be applied against a stale total.
        claimed = (
            CheckinSession.query
            .filter(CheckinSession.id == checkin.id, *_EXTEND_ELIGIBLE)
            .update(values, synchronize_session=False)
        )
        if not claimed:
            raise VisitError(
                400, "This session is not eligible for an extension. Only a 30-minute plan can be extended, and only once.",
                code="NOT_ELIGIBLE",
            )
        # The spend in the same transaction as the claim: either both land or
        # neither does.
        if package is not None:
            packages.spend_minutes(package.id, packages.BLOCK_MINUTES, at)
        if hooks:
            db.session.flush()
            db.session.refresh(checkin)
            hooks.finish(checkin)

    try:
        commit_with_number_retry(assign, on_conflict=hooks.on_conflict if hooks else None)
    except VisitError:
        db.session.rollback()
        raise
    except packages.PackageBalanceChanged:
        db.session.rollback()
        raise VisitError(
            409, "This child's package balance has just changed. Please try the extension again.",
            code="PACKAGE_BALANCE_CHANGED",
        )
    db.session.refresh(checkin)
    return checkin


def _extend_offline(checkin, payment_method, from_package, at, amount, upi_amount, config, visit_package_usable,
                    sync, hooks):
    """The extension as reception recorded it offline: ``amount`` is the fee
    collected (0 when the package paid). From the package, the half hour is
    spent at ``at`` if the visit's package still has it, and recorded as a
    shortfall if not."""
    if not from_package and payment_method not in PAYMENT_METHODS:
        raise VisitError(400, PAYMENT_METHOD_ERROR)
    # The money has already changed hands, so a UPI part that doesn't fit is
    # clamped rather than refused.
    extension_upi = split_upi(payment_method, upi_amount, amount, lenient=True)

    def assign():
        sync.notes.clear()
        if hooks:
            hooks.start()
        notes = []
        shortfall = False
        if from_package:
            server_amount = 0 if visit_package_usable() is not None else config.extension_price
            if packages.spend_block_from(checkin.package_purchase_id, at):
                values = {"package_minutes": CheckinSession.package_minutes + packages.BLOCK_MINUTES}
            else:
                shortfall = True
                values = {
                    "package_shortfall_minutes":
                        CheckinSession.package_shortfall_minutes + packages.BLOCK_MINUTES,
                }
                notes.append(
                    f"Package shortfall: {hours(packages.BLOCK_MINUTES)} on the extension for "
                    f"{checkin.child_name} (collected {money(amount)} as if covered)"
                )
        else:
            server_amount = config.extension_price
            values = {}
        if not shortfall and differs(amount, server_amount):
            notes.append(
                f"Extension price differed for {checkin.child_name}: server {money(server_amount)}, "
                f"collected {money(amount)}"
            )
        values.update({
            "planned_duration": 60,
            "extended": True,
            "extension_amount": amount,
            "extension_payment_method": payment_method if (payment_method and (amount or not from_package)) else None,
            "extension_upi_amount": extension_upi if (payment_method and amount) else None,
            "paid_amount": CheckinSession.paid_amount + amount,
        })
        values.update(_stamp_values(checkin, sync, notes))
        claimed = (
            CheckinSession.query
            .filter(CheckinSession.id == checkin.id, *_EXTEND_ELIGIBLE)
            .update(values, synchronize_session=False)
        )
        if not claimed:
            raise VisitError(
                400, "This session is not eligible for an extension. Only a 30-minute plan can be extended, and only once.",
                code="NOT_ELIGIBLE",
            )
        sync.notes.extend(notes)
        if hooks:
            db.session.flush()
            db.session.refresh(checkin)
            hooks.finish(checkin)

    try:
        commit_with_number_retry(assign, on_conflict=hooks.on_conflict if hooks else None)
    except VisitError:
        db.session.rollback()
        raise
    db.session.refresh(checkin)
    return checkin


# ---------------------------------------------------------------- add socks

def add_socks_guard(checkin):
    if checkin.status != "checked_in":
        raise VisitError(
            409, "Socks can only be added to an active session.",
            code=_status_code(checkin, "VISIT_NOT_ACTIVE"),
        )


def add_socks(checkin, firm, quantity, *, collected_amount=None, sizes=None, sync=None, hooks=None):
    """Sells more socks to a kid already on the floor — the parent realising
    mid-play that they want a pair (or another pair), rather than everything
    being decided at check-in. Only ever adds to what is already on the
    session (see CheckinSession.socks_quantity), so a kid who bought socks at
    check-in and more later still has exactly one socks line, priced
    correctly, when they check out. Returns the session."""
    offline = bool(sync and sync.offline)
    if not offline:
        socks_in_stock_guard(firm.id, quantity)
    server_amount = get_socks_price(firm.id) * quantity
    if offline:
        amount = float(collected_amount or 0)
    else:
        amount = server_amount
        if collected_amount is not None and differs(collected_amount, server_amount):
            raise VisitError(
                409,
                f"The socks amount has changed to Rs. {server_amount:.0f}. Please check the amount and try again.",
                code="AMOUNT_CHANGED",
                chargedAmount=float(server_amount),
            )

    def assign():
        notes = []
        if sync:
            sync.notes.clear()
        if hooks:
            hooks.start()
        if offline and differs(amount, server_amount):
            notes.append(
                f"Socks price differed for {checkin.child_name}: server {money(server_amount)}, "
                f"collected {money(amount)}"
            )
        values = {
            "socks_quantity": CheckinSession.socks_quantity + quantity,
            "socks_amount": CheckinSession.socks_amount + amount,
            # The new pairs' sizes join any picked at check-in.
            **({"socks_sizes": ",".join(filter(None, [checkin.socks_sizes, sizes]))} if sizes else {}),
            "socks_added_after_checkin": CheckinSession.socks_added_after_checkin + quantity,
            "paid_amount": CheckinSession.paid_amount + amount,
        }
        values.update(_stamp_values(checkin, sync, notes))
        # Same "the database decides" shape as extend: the status check moves
        # into the UPDATE so a session checked out between the read and here
        # cannot have socks silently added to a bill that is already final.
        # Incremented from the stored values, not the ones this request read,
        # so a second add-socks call racing this one can't clobber the first.
        claimed = (
            CheckinSession.query
            .filter(CheckinSession.id == checkin.id, CheckinSession.status == "checked_in")
            .update(values, synchronize_session=False)
        )
        if not claimed:
            raise VisitError(409, "Socks can only be added to an active session.", code="VISIT_NOT_ACTIVE")
        config = get_or_create_system_config(firm.id)
        config.socks_stock = max(0, config.socks_stock - quantity)
        if sync:
            sync.notes.extend(notes)
        if hooks:
            db.session.flush()
            db.session.refresh(checkin)
            hooks.finish(checkin)

    try:
        commit_with_number_retry(assign, on_conflict=hooks.on_conflict if hooks else None)
    except VisitError:
        db.session.rollback()
        raise
    db.session.refresh(checkin)
    return checkin


# ---------------------------------------------------------------- change gift

def change_gift_guard(checkin):
    """Checked-out only: a session that hasn't checked out yet still has the
    original popup to answer this with, and a cancelled one was never given
    anything."""
    if checkin.status != "checked_out":
        raise VisitError(
            409, "The return gift can only be changed after check-out.",
            code=_status_code(checkin, "NOT_CHECKED_OUT"),
        )


_UNSET = object()


def change_gift(checkin, *, return_gift=_UNSET, return_gift_name=_UNSET, sync=None, hooks=None):
    """Corrects the return-gift answer after check-out — reception forgot to
    type the gift's name in the checkout popup, or typed the wrong one.
    Arguments left unset are left as they are; both are already validated
    (bool / stripped name of at most 120 characters). Returns the session."""

    def assign():
        if sync:
            sync.notes.clear()
        if hooks:
            hooks.start()
        # Captured before anything below changes them, so the stock adjustment
        # at the end can tell what was actually given before this request from
        # what it is now, and only move stock for the part that's different.
        was_given, was_name = checkin.return_gift, checkin.return_gift_name
        # Before anything below changes the row: the package's count must not
        # include the gift this very request is adding.
        if return_gift is True and not was_given and not (sync and sync.offline):
            package_gift_guard(checkin)
        if return_gift is not _UNSET:
            checkin.return_gift = return_gift
        if return_gift_name is not _UNSET:
            checkin.return_gift_name = return_gift_name or None

        # A name can only ever survive alongside True, whichever field just
        # changed — so this is checked last rather than folded into either
        # branch above, where it would depend on which of the two keys
        # happened to be processed first.
        if not checkin.return_gift:
            checkin.return_gift_name = None
        elif not checkin.return_gift_name:
            raise VisitError(400, "Please enter the name of the return gift that was given.")

        # Restock whatever was given before (if this changed what's on
        # record), then consume whatever is given now — in that order, so
        # correcting a gift back to the same name it already was is a no-op
        # rather than a pointless restock-then-reconsume of the same item.
        now_given, now_name = checkin.return_gift, checkin.return_gift_name
        if now_given and now_name and (not was_given or now_name != was_name) and not (sync and sync.offline):
            gift_in_stock_guard(checkin.firm_id, now_name)

        if was_given and was_name and (not now_given or now_name != was_name):
            inventory.adjust_gift_stock(checkin.firm_id, was_name, +1)
        if now_given and now_name and (not was_given or now_name != was_name):
            inventory.adjust_gift_stock(checkin.firm_id, now_name, -1)

        for column, value in _stamp_values(checkin, sync, []).items():
            setattr(checkin, column, value)
        if hooks:
            db.session.flush()
            hooks.finish(checkin)

    try:
        commit_with_number_retry(assign, on_conflict=hooks.on_conflict if hooks else None)
    except VisitError:
        db.session.rollback()
        raise
    return checkin


# ---------------------------------------------------------------- WhatsApp receipt

def send_receipt_on_whatsapp(checkin):
    """Builds this session's receipt and sends it to the parent.

    Returns ``(ok, error)``. ``error`` is phrased for reception to read aloud,
    because the two things that go wrong here — no number on file, and WhatsApp
    not being set up — need different people to fix them.

    Deliberately does not commit: the caller decides, because one of them is
    inside a check-out that has its own transaction to finish first.
    """
    if checkin.status == "cancelled":
        return False, CANCELLED_RECEIPT_ERROR
    if checkin.status != "checked_out":
        return False, "The receipt will be available after check-out."

    phone = (checkin.phone or "").strip()
    if not phone:
        return False, "There is no mobile number on file for this booking."
    if not whatsapp_budget.can_send():
        return False, whatsapp_budget.LIMIT_REACHED_ERROR

    customer = db.session.get(Customer, checkin.customer_id)
    pdf_bytes = build_receipt_pdf(
        [checkin], customer, checkin.created_by_name, firm_for(checkin)
    )
    total = float(checkin.total_amount if checkin.total_amount is not None else checkin.paid_amount or 0)

    message_id = notifications.send_receipt_document(
        phone,
        pdf_bytes,
        filename=f"Receipt-{checkin.bill_number}.pdf",
        child_name=checkin.child_name,
        bill_number=checkin.bill_number,
        amount=total,
    )
    if not message_id:
        # notifications logs the cause; the two it can be are "not configured"
        # and "Meta refused it", and reception can act on neither.
        return False, "The receipt could not be sent on WhatsApp. Please try again, or share the receipt another way."

    checkin.receipt_whatsapp_message_id = message_id
    # True means "the send was accepted"; the delivery webhook refines it to
    # what actually reached the phone (see webhooks._apply_status).
    checkin.receipt_sent = True
    checkin.receipt_sent_at = datetime.utcnow()
    return True, None
