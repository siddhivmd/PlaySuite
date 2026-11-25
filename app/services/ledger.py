"""The unified ledger: every rupee that came in or went out, from every module.

One function, ``entries``, turns the branch's money records into a single
list of signed ledger lines. Every dashboard, report and family profile reads
money from here, which is what keeps them agreeing with each other.

Sources, and the rule that stops anything being counted twice:

* ``payments`` (new modules: gate tickets, party bookings, café & retail).
  The only money source for those modules. Orders on a tab are *owed*, not
  revenue, until a payment row settles them.
* Play visits rung up through the original check-in screens. A visit that
  was created by a gate ticket counts only what was sold on top of the ticket
  (extension, socks, gift: paid_amount - base_amount) — the ticket order's
  payment row already carries the ticket itself. Cancellation refunds are
  refund lines.
* Prepaid hour packages and staff-entered events from the original console.

Amounts are signed: payments positive, refunds negative.
"""
from collections import defaultdict
from datetime import date, datetime, timedelta

from ..extensions import db
from ..fm_models import GateTicket, PartyBooking, Payment, PosOrder, TicketOrder
from ..models import Cancellation, CheckinSession, Customer, Event, PackagePurchase, to_iso_utc
from .payments import cash_upi, purchase_cash_upi

IST_OFFSET = timedelta(hours=5, minutes=30)
METHODS = ("cash", "upi", "card", "online")
MODULES = ("play", "party", "cafe", "retail", "package", "event")
MODULE_LABELS = {
    "play": "Play tickets", "party": "Birthday parties", "cafe": "Café", "retail": "Retail",
    "package": "Hour packages", "event": "Events",
}


def _f(value):
    return round(float(value or 0), 2)


def _split(method, amount, cash=None, upi=None):
    out = {m: 0.0 for m in METHODS}
    if cash is not None or upi is not None:
        out["cash"], out["upi"] = _f(cash), _f(upi)
        other = round(amount - out["cash"] - out["upi"], 2)
        if abs(other) > 0.009:
            out["card"] += other
        return out
    out[method if method in METHODS else "cash"] = amount
    return out


def _ticketed_extras(c):
    """Money a ticketed visit took on top of its ticket: an extension, socks
    added later, an extra gift. The ticket itself is the ticket_order payment
    row; these only ever land on the session's paid_amount (base_amount is the
    ticket's share and never changes). Returns (amount, by-method split,
    label of what was sold)."""
    extra = round(_f(c.paid_amount) - _f(c.base_amount), 2)
    out = {m: 0.0 for m in METHODS}
    if extra <= 0:
        return 0.0, out, ""
    ext = min(_f(c.extension_amount) if c.extended else 0.0, extra)
    gift = min(_f(getattr(c, "extra_gift_price", 0)), round(extra - ext, 2))
    rest = round(extra - ext - gift, 2)
    parts = (
        (c.extension_payment_method or c.payment_method, ext, c.extension_upi_amount),
        (getattr(c, "extra_gift_payment_method", None) or c.payment_method, gift,
         getattr(c, "extra_gift_upi_amount", None)),
        (c.payment_method, rest, None),
    )
    for method, part, upi_part in parts:
        if part <= 0:
            continue
        if method == "split":
            upi = min(max(_f(upi_part), 0.0), part)
            out["upi"] += upi
            out["cash"] += part - upi
        else:
            out[method if method in METHODS else "cash"] += part
    labels = [name for name, part in (("extension", ext), ("gift", gift), ("socks", rest)) if part > 0]
    return extra, {m: round(v, 2) for m, v in out.items()}, " + ".join(labels)


def _pos_module_shares(order_ids):
    """For each POS order: (cafe share, retail share) of its line totals, so a
    mixed order's money is reported under the right module."""
    from ..fm_models import PosOrderLine

    shares = {}
    if not order_ids:
        return shares
    totals = defaultdict(lambda: [0.0, 0.0])
    for line in PosOrderLine.query.filter(PosOrderLine.order_id.in_(order_ids)):
        totals[line.order_id][0 if line.kind == "cafe" else 1] += _f(line.line_total)
    for oid, (cafe, retail) in totals.items():
        whole = cafe + retail
        shares[oid] = (cafe / whole, retail / whole) if whole else (1.0, 0.0)
    return shares


def _pos_refund_shares(payment_ids):
    """For each POS refund payment that gave back items: (cafe share, retail
    share) of the items it refunded. An item refund belongs to the module of
    the items returned -- refunding only the toy on a pizza + toy bill is a
    retail refund. Refunds of an amount without items have no entry and fall
    back to the order's café/retail split."""
    from ..fm_models import PosRefundLine

    shares = {}
    if not payment_ids:
        return shares
    totals = defaultdict(lambda: [0.0, 0.0])
    for row in PosRefundLine.query.filter(PosRefundLine.payment_id.in_(payment_ids)):
        totals[row.payment_id][0 if row.kind == "cafe" else 1] += _f(row.amount)
    for pid, (cafe, retail) in totals.items():
        whole = cafe + retail
        if whole > 0:
            shares[pid] = (cafe / whole, retail / whole)
    return shares


def entries(firm_id, start=None, end=None, customer_id=None):
    """Ledger lines for ``firm_id`` in the UTC window [start, end), optionally
    for one family. Newest first."""
    rows = []
    customers = {}

    def cust(cid):
        if cid is None:
            return None
        if cid not in customers:
            customers[cid] = db.session.get(Customer, cid)
        return customers[cid]

    def add(at, kind, module, ref, description, customer_id_, method, amount, split=None, source=None):
        c = cust(customer_id_)
        amount = _f(amount)
        signed = amount if kind == "payment" else -amount
        parts = split or _split(method, amount)
        sign = 1 if kind == "payment" else -1
        rows.append({
            "at": to_iso_utc(at), "_at": at, "kind": kind, "module": module,
            "moduleLabel": MODULE_LABELS.get(module, module), "reference": ref,
            "description": description, "customerId": customer_id_,
            "customerName": (c.name if c else "") or "", "phone": c.phone if c else "",
            "method": method, "amount": signed,
            "byMethod": {m: round(sign * v, 2) for m, v in parts.items()},
            "source": source or {},
        })

    def window(query, column):
        if start is not None:
            query = query.filter(column >= start)
        if end is not None:
            query = query.filter(column < end)
        return query

    # 1. Payment rows (new modules)
    q = window(Payment.query.filter_by(firm_id=firm_id, status="success"), Payment.created_at)
    if customer_id is not None:
        q = q.filter(Payment.customer_id == customer_id)
    payments = q.all()
    pos_ids = [p.source_id for p in payments if p.source_type == "pos_order"]
    shares = _pos_module_shares(pos_ids)
    refund_shares = _pos_refund_shares([p.id for p in payments
                                        if p.source_type == "pos_order" and p.kind == "refund"])
    ref_cache = {}

    def source_ref(p):
        key = (p.source_type, p.source_id)
        if key not in ref_cache:
            ref = ""
            if p.source_type == "ticket_order":
                o = db.session.get(TicketOrder, p.source_id)
                ref = (o.order_number, f"{o.ticket_type_name} × {o.kids_count}") if o else ("", "Play tickets")
            elif p.source_type == "party_booking":
                b = db.session.get(PartyBooking, p.source_id)
                ref = (b.booking_number, f"Party · {b.birthday_child or b.parent_name} · {b.party_date.strftime('%d %b %Y')}") if b else ("", "Party")
            elif p.source_type == "membership":
                from ..fm_models import Membership
                m = db.session.get(Membership, p.source_id)
                ref = (m.membership_number, f"Membership · {m.plan_name} · {m.child_name}") if m else ("", "Membership")
            elif p.source_type == "play_report":
                from ..fm_models import PlayReport
                r = db.session.get(PlayReport, p.source_id)
                ref = (r.report_number, f"Play & nutrition report · {r.child_name}") if r else ("", "Play report")
            elif p.source_type == "pos_order":
                o = db.session.get(PosOrder, p.source_id)
                ref = (o.order_number, "Café & retail" if o and o.channel == "mixed" else
                       ("Café order" if o and o.channel == "cafe" else "Retail sale")) if o else ("", "POS")
            ref_cache[key] = ref or ("", p.source_type)
        return ref_cache[key]

    for p in payments:
        number, desc = source_ref(p)
        if p.kind == "refund":
            desc = "Refund · " + desc
        source = {"type": p.source_type, "id": p.source_id, "paymentNumber": p.payment_number}
        if p.source_type == "pos_order":
            cafe_share, retail_share = refund_shares.get(p.id) or shares.get(p.source_id, (1.0, 0.0))
            amount = _f(p.amount)
            cafe_amt = round(amount * cafe_share, 2)
            if cafe_amt:
                add(p.created_at, p.kind, "cafe", number, desc, p.customer_id, p.method, cafe_amt, source=source)
            if round(amount - cafe_amt, 2):
                add(p.created_at, p.kind, "retail", number, desc, p.customer_id, p.method,
                    round(amount - cafe_amt, 2), source=source)
            continue
        # Memberships are play-time revenue (the proposal's "Play time" bill).
        module = "play" if p.source_type in ("ticket_order", "membership", "play_report") else "party"
        add(p.created_at, p.kind, module, number, desc, p.customer_id, p.method, p.amount, source=source)

    # 2. Play visits from the original check-in screens (not ticket-created)
    ticketed = db.session.query(GateTicket.checkin_id).filter(
        GateTicket.firm_id == firm_id, GateTicket.checkin_id.isnot(None))
    q = window(CheckinSession.query.filter(CheckinSession.firm_id == firm_id,
                                           ~CheckinSession.id.in_(ticketed)), CheckinSession.check_in_time)
    if customer_id is not None:
        q = q.filter(CheckinSession.customer_id == customer_id)
    for c in q.all():
        paid = _f(c.paid_amount)
        if paid <= 0:
            continue
        cash, upi = cash_upi(c)
        add(c.check_in_time, "payment", "play", c.bill_number, f"Play visit · {c.child_name} · {c.planned_duration} min",
            c.customer_id, c.payment_method, paid, split=_split(c.payment_method, paid, cash, upi),
            source={"type": "checkin", "id": c.id})
    # Ticketed visits: only what was sold on top of the ticket (the ticket's
    # own money is its payment row, counted above).
    q = window(CheckinSession.query.filter(CheckinSession.firm_id == firm_id,
                                           CheckinSession.id.in_(ticketed)), CheckinSession.check_in_time)
    if customer_id is not None:
        q = q.filter(CheckinSession.customer_id == customer_id)
    for c in q.all():
        extra, split, what = _ticketed_extras(c)
        if extra <= 0:
            continue
        main_method = max(split, key=split.get)
        add(c.check_in_time, "payment", "play", c.bill_number, f"Play extras · {c.child_name} · {what}",
            c.customer_id, main_method, extra, split=split, source={"type": "checkin", "id": c.id})
    # Every cancellation refund, ticketed visits included: a gate ticket's
    # money arrived through its payment row, but if staff cancel its visit
    # from the Live Floor, the refund they hand back is recorded here (the
    # gate's own void path writes a refund payment row instead, never both).
    q = window(Cancellation.query.filter(Cancellation.firm_id == firm_id), Cancellation.cancelled_at)
    if customer_id is not None:
        # One family's refunds only (the families list builds a ledger per
        # family, so this must not walk every cancellation in the branch).
        q = q.join(CheckinSession, CheckinSession.id == Cancellation.checkin_id).filter(
            CheckinSession.customer_id == customer_id)
    for row in q.all():
        refund = _f(row.refund_amount)
        if refund <= 0:
            continue
        checkin = db.session.get(CheckinSession, row.checkin_id)
        if customer_id is not None and (not checkin or checkin.customer_id != customer_id):
            continue
        add(row.cancelled_at, "refund", "play", row.refund_number or row.bill_number,
            f"Refund · {row.child_name} · {row.reason}", checkin.customer_id if checkin else None,
            checkin.payment_method if checkin else "cash", refund, source={"type": "cancellation", "id": row.id})

    # 3. Hour packages and staff-entered events (original console)
    q = window(PackagePurchase.query.filter_by(firm_id=firm_id), PackagePurchase.purchased_at)
    if customer_id is not None:
        q = q.filter(PackagePurchase.customer_id == customer_id)
    for p in q.all():
        price = _f(p.price_paid)
        if price > 0:
            cash, upi = purchase_cash_upi(p)
            add(p.purchased_at, "payment", "package", p.purchase_number, f"Hour package · {p.plan_name}",
                p.customer_id, p.payment_method, price, split=_split(p.payment_method, price, cash, upi),
                source={"type": "package", "id": p.id})
    if customer_id is None:
        q = window(Event.query.filter_by(firm_id=firm_id), Event.created_at)
        for e in q.all():
            amount = _f(e.amount)
            if amount > 0:
                upi = _f(e.upi_amount) if e.payment_method == "split" else (amount if e.payment_method == "upi" else 0)
                add(e.created_at, "payment", "event", e.receipt_number or "", f"Event · {e.title}", None,
                    e.payment_method, amount, split=_split(e.payment_method, amount, amount - upi, upi),
                    source={"type": "event", "id": e.id})

    rows.sort(key=lambda r: r["_at"] or datetime.min, reverse=True)
    for r in rows:
        r.pop("_at", None)
    return rows


def totals(rows):
    """Gross takings, refunds and net — overall, per module, per method."""
    out = {
        "gross": 0.0, "refunds": 0.0, "net": 0.0, "count": len(rows),
        "byModule": {m: 0.0 for m in MODULES}, "byMethod": {m: 0.0 for m in METHODS},
    }
    for r in rows:
        if r["kind"] == "payment":
            out["gross"] += r["amount"]
        else:
            out["refunds"] += -r["amount"]
        out["byModule"][r["module"]] = out["byModule"].get(r["module"], 0.0) + r["amount"]
        for m, v in r["byMethod"].items():
            out["byMethod"][m] = out["byMethod"].get(m, 0.0) + v
    out["net"] = out["gross"] - out["refunds"]
    for key in ("gross", "refunds", "net"):
        out[key] = round(out[key], 2)
    out["byModule"] = {k: round(v, 2) for k, v in out["byModule"].items()}
    out["byMethod"] = {k: round(v, 2) for k, v in out["byMethod"].items()}
    return out


# The calendar days the money screens accept. Anything outside is a typo or
# a probe (0001-01-01, 9999-12-31), and would overflow the date arithmetic.
FIRST_DAY = date(2000, 1, 1)
LAST_DAY = date(2099, 12, 31)


def parse_day(raw):
    """A ``YYYY-MM-DD`` query value → (date, None), or (None, message) when
    it is not a real date in the range the money screens cover."""
    try:
        day = datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None, "Please enter the date in the format YYYY-MM-DD."
    if not FIRST_DAY <= day <= LAST_DAY:
        return None, f"Please choose a date between {FIRST_DAY:%d %b %Y} and {LAST_DAY:%d %b %Y}."
    return day, None


def ist_bounds(day_from, day_to):
    """UTC [start, end) covering IST calendar days day_from..day_to inclusive.
    Callers validate the days first (parse_day); a day at the very ends of
    the calendar raises ValueError with a readable message, not an
    OverflowError."""
    try:
        start = datetime(day_from.year, day_from.month, day_from.day) - IST_OFFSET
        end = datetime(day_to.year, day_to.month, day_to.day) - IST_OFFSET + timedelta(days=1)
    except OverflowError:
        raise ValueError(f"Please choose dates between {FIRST_DAY:%d %b %Y} and {LAST_DAY:%d %b %Y}.") from None
    return start, end


def ist_day_of(iso_or_dt):
    if isinstance(iso_or_dt, str):
        iso_or_dt = datetime.fromisoformat(iso_or_dt.replace("Z", ""))
    return (iso_or_dt + IST_OFFSET).date()
