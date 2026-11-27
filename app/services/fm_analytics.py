"""Numbers for the central dashboard, reports and the family profile.
Money always comes from services.ledger, so every screen agrees."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from ..extensions import db
from ..fm_models import (
    FmSettings, GateScan, GateTicket, NotificationLog, PartyBooking, Payment, PosOrder,
    PosOrderLine, PosRefundLine, Product, ProductCategory, TicketOrder, WaiverSignature, PARTY_ACTIVE_STATUSES,
)
from ..models import Cancellation, CheckinSession, Child, Customer, to_iso_utc
from . import ledger

IST = ledger.IST_OFFSET


def _f(v):
    return round(float(v or 0), 2)


def _ist_today():
    return (datetime.utcnow() + IST).date()


def _settings(firm_id):
    return FmSettings.query.filter_by(firm_id=firm_id).first()


def inside_now(firm_id):
    """Kids on the play floor right now: the gate's own count
    (services.gate.inside_count -- tickets scanned in and not out, overstays
    included, plus visits from the original check-in screens that are still
    open), so the Overview and the Gate always show the same figure. Counting
    only "active" tickets here left out every kid whose time was up but who
    was still inside."""
    from .gate import inside_count

    return inside_count(firm_id)


def open_tabs(firm_id):
    rows = PosOrder.query.filter_by(firm_id=firm_id, status="tab").all()
    return {"count": len(rows), "total": round(sum(_f(r.total) for r in rows), 2)}


def _pos_sales(firm_id, start, end):
    """Café and retail sales (GST inclusive) net of refunds, from the same
    function as the POS day summary (services.pos.channel_sales), so the
    Overview tiles and the till's "Today's sales" always agree. Tabs are
    reported separately as owed."""
    from .pos import channel_sales

    return channel_sales(firm_id, start, end)


def overview(firm_id, day=None, chart_days=14):
    day = day or _ist_today()
    start, end = ledger.ist_bounds(day, day)
    rows = ledger.entries(firm_id, start, end)
    t = ledger.totals(rows)
    settings = _settings(firm_id)
    capacity = settings.play_capacity if settings else 120
    inside = inside_now(firm_id)

    tickets_sold = GateTicket.query.filter(GateTicket.firm_id == firm_id, GateTicket.created_at >= start,
                                           GateTicket.created_at < end, GateTicket.status != "void").count()
    legacy_visits = CheckinSession.query.filter(
        CheckinSession.firm_id == firm_id, CheckinSession.check_in_time >= start,
        CheckinSession.check_in_time < end, CheckinSession.status != "cancelled",
        ~CheckinSession.id.in_(db.session.query(GateTicket.checkin_id).filter(GateTicket.checkin_id.isnot(None))),
    ).count()

    party_q = PartyBooking.query.filter(PartyBooking.firm_id == firm_id)
    bookings_today = party_q.filter(PartyBooking.created_at >= start, PartyBooking.created_at < end,
                                    PartyBooking.status.in_(PARTY_ACTIVE_STATUSES[1:])).count()
    upcoming = (party_q.filter(PartyBooking.party_date >= day,
                               PartyBooking.party_date <= day + timedelta(days=14),
                               PartyBooking.status.in_(("partially_paid", "confirmed")))
                .order_by(PartyBooking.party_date, PartyBooking.start_time).limit(8).all())
    upcoming_count = party_q.filter(PartyBooking.party_date >= day,
                                    PartyBooking.status.in_(("partially_paid", "confirmed"))).count()
    party_balance = sum(b.balance_due for b in party_q.filter(
        PartyBooking.party_date >= day, PartyBooking.status.in_(("partially_paid", "confirmed"))).all()
        if b.balance_due > 0)
    pending_holds = party_q.filter(PartyBooking.status == "pending").count()

    tabs = open_tabs(firm_id)
    pos = _pos_sales(firm_id, start, end)
    cancellations = (Cancellation.query.filter(Cancellation.firm_id == firm_id, Cancellation.cancelled_at >= start,
                                               Cancellation.cancelled_at < end).count()
                     + party_q.filter(PartyBooking.cancelled_at >= start, PartyBooking.cancelled_at < end).count())

    # Charts: revenue per day by module over the last `chart_days` days.
    c_from = day - timedelta(days=chart_days - 1)
    c_start, c_end = ledger.ist_bounds(c_from, day)
    by_day = defaultdict(lambda: defaultdict(float))
    for r in ledger.entries(firm_id, c_start, c_end):
        by_day[ledger.ist_day_of(r["at"])][r["module"]] += r["amount"]
    days = [c_from + timedelta(days=i) for i in range(chart_days)]
    series = {m: [round(by_day[d][m], 2) for d in days] for m in ("play", "party", "cafe", "retail")}
    series["other"] = [round(by_day[d]["package"] + by_day[d]["event"], 2) for d in days]

    # Weekly and monthly totals for the trend tiles.
    w_start, _ = ledger.ist_bounds(day - timedelta(days=6), day)
    m_start, _ = ledger.ist_bounds(day.replace(day=1), day)
    week_net = ledger.totals(ledger.entries(firm_id, w_start, end))["net"]
    month_net = ledger.totals(ledger.entries(firm_id, m_start, end))["net"]

    # Hourly entries today (gate scans that admitted someone).
    hourly = [0] * 24
    for scan in GateScan.query.filter(GateScan.firm_id == firm_id, GateScan.scanned_at >= start,
                                      GateScan.scanned_at < end,
                                      GateScan.result.in_(("valid", "reentry"))).all():
        hourly[(scan.scanned_at + IST).hour] += 1

    return {
        "date": day.isoformat(),
        "revenue": t,
        "weekNet": week_net, "monthNet": month_net,
        "ticketsSold": tickets_sold, "walkInVisits": legacy_visits,
        "inside": inside, "capacity": capacity, "available": max(capacity - inside, 0),
        "partyBookingsToday": bookings_today, "upcomingParties": upcoming_count,
        "upcoming": [b.to_dict() for b in upcoming],
        "cafeSales": round(pos["cafe"], 2), "retailSales": round(pos["retail"], 2),
        "pending": {"partyBalance": round(party_balance, 2), "openTabs": tabs, "pendingHolds": pending_holds},
        "refunds": t["refunds"], "cancellations": cancellations,
        "chart": {"days": [d.isoformat() for d in days], "series": series},
        "hourlyEntries": hourly,
        "recent": rows[:12],
        "alerts": alerts(firm_id, inside, capacity),
    }


def alerts(firm_id, inside=None, capacity=None):
    out = []
    if inside is not None and capacity:
        pct = inside / capacity * 100
        if pct >= 90:
            out.append({"level": "red", "text": f"The play floor is at {pct:.0f}% capacity ({inside} of {capacity})."})
        elif pct >= 75:
            out.append({"level": "yellow", "text": f"The play floor is filling up ({inside} of {capacity})."})
    now = datetime.utcnow()
    over = GateTicket.query.filter(GateTicket.firm_id == firm_id, GateTicket.status == "active",
                                   GateTicket.play_ends_at.isnot(None), GateTicket.play_ends_at < now).count()
    if over:
        out.append({"level": "red", "text": f"{over} {'child is' if over == 1 else 'children are'} past their "
                                            "play time and still inside."})
    low = Product.query.filter(Product.firm_id == firm_id, Product.active.is_(True), Product.track_stock.is_(True),
                               Product.stock_qty <= Product.low_stock_level).all()
    if low:
        names = ", ".join(p.name for p in low[:3]) + (f" and {len(low) - 3} more" if len(low) > 3 else "")
        out.append({"level": "yellow", "text": f"These products are running low on stock: {names}.",
                    "link": "/admin/products"})
    tabs = open_tabs(firm_id)
    if tabs["count"]:
        one = tabs["count"] == 1
        out.append({"level": "yellow", "text": f"{tabs['count']} open café {'tab' if one else 'tabs'} worth "
                                               f"₹{tabs['total']:,.0f} {'is' if one else 'are'} still to be collected.",
                    "link": "/admin/pos"})
    holds = PartyBooking.query.filter_by(firm_id=firm_id, status="pending").count()
    if holds:
        out.append({"level": "yellow", "text": f"{holds} party {'booking is' if holds == 1 else 'bookings are'} "
                                               "awaiting payment.",
                    "link": "/admin/parties"})
    failed = NotificationLog.query.filter(NotificationLog.firm_id == firm_id, NotificationLog.status == "failed",
                                          NotificationLog.created_at >= now - timedelta(days=1)).count()
    if failed:
        out.append({"level": "red", "text": f"{failed} customer {'message' if failed == 1 else 'messages'} could not "
                                            "be sent in the last 24 hours."})
    if not out:
        out.append({"level": "ok", "text": "All clear. Nothing needs attention right now."})
    return out


def reports(firm_id, day_from, day_to):
    start, end = ledger.ist_bounds(day_from, day_to)
    rows = ledger.entries(firm_id, start, end)
    t = ledger.totals(rows)
    n_days = (day_to - day_from).days + 1
    days = [day_from + timedelta(days=i) for i in range(n_days)]

    daily = {d: defaultdict(float) for d in days}
    for r in rows:
        d = ledger.ist_day_of(r["at"])
        if d in daily:
            daily[d][r["module"]] += r["amount"]
            daily[d]["net"] += r["amount"]

    # Tickets: per day and by pass
    tickets = GateTicket.query.filter(GateTicket.firm_id == firm_id, GateTicket.created_at >= start,
                                      GateTicket.created_at < end).all()
    t_by_day = Counter((tk.created_at + IST).date() for tk in tickets if tk.status != "void")
    by_pass = defaultdict(lambda: {"count": 0, "revenue": 0.0})
    for tk in tickets:
        if tk.status == "void":
            continue
        by_pass[tk.ticket_type_name]["count"] += 1
        by_pass[tk.ticket_type_name]["revenue"] += _f(tk.price)

    hourly = [0] * 24
    for scan in GateScan.query.filter(GateScan.firm_id == firm_id, GateScan.scanned_at >= start,
                                      GateScan.scanned_at < end, GateScan.result.in_(("valid", "reentry"))).all():
        hourly[(scan.scanned_at + IST).hour] += 1

    bookings = PartyBooking.query.filter(PartyBooking.firm_id == firm_id, PartyBooking.party_date >= day_from,
                                         PartyBooking.party_date <= day_to).all()
    by_status = Counter(b.status for b in bookings)
    by_package = defaultdict(lambda: {"count": 0, "value": 0.0})
    themes, addons = Counter(), Counter()
    # Private (a room each) and shared (the shared play area) parties: booked
    # count and value, as by_package (pending holds and expired ones left out).
    by_kind = {"private": {"count": 0, "value": 0.0}, "non_private": {"count": 0, "value": 0.0}}
    for b in bookings:
        if b.status in ("pending", "expired"):
            continue
        kind = "non_private" if (b.category or "private") == "non_private" else "private"
        by_kind[kind]["count"] += 1
        by_kind[kind]["value"] += _f(b.total)
        by_package[b.package_name]["count"] += 1
        by_package[b.package_name]["value"] += _f(b.total)
        if b.theme_name:
            themes[b.theme_name] += 1
        for a in b.addons:
            addons[a.get("name", "")] += 1

    sold_filter = (PosOrder.firm_id == firm_id, PosOrder.status.in_(("paid", "partially_refunded", "refunded")),
                   PosOrder.paid_at >= start, PosOrder.paid_at < end)
    lines = (db.session.query(PosOrderLine.name, PosOrderLine.kind, db.func.sum(PosOrderLine.quantity),
                              db.func.sum(PosOrderLine.line_total))
             .join(PosOrder, PosOrder.id == PosOrderLine.order_id)
             .filter(*sold_filter)
             .group_by(PosOrderLine.name, PosOrderLine.kind).all())
    # Items given back on those orders come off what was sold.
    returned = {(n, k): (int(q or 0), _f(v)) for n, k, q, v in (
        db.session.query(PosOrderLine.name, PosOrderLine.kind, db.func.sum(PosRefundLine.quantity),
                         db.func.sum(PosRefundLine.amount))
        .join(PosOrderLine, PosOrderLine.id == PosRefundLine.line_id)
        .join(PosOrder, PosOrder.id == PosOrderLine.order_id)
        .filter(*sold_filter)
        .group_by(PosOrderLine.name, PosOrderLine.kind).all())}
    products = sorted(({"name": n, "kind": k, "qty": int(q or 0) - returned.get((n, k), (0, 0.0))[0],
                        "revenue": round(_f(v) - returned.get((n, k), (0, 0.0))[1], 2)} for n, k, q, v in lines),
                      key=lambda x: -x["revenue"])
    products = [p for p in products if p["qty"] > 0 or p["revenue"] > 0]

    cats = {c.id: c for c in ProductCategory.query.filter_by(firm_id=firm_id)}
    inventory = [{
        "name": p.name, "sku": p.sku, "category": cats[p.category_id].name if p.category_id in cats else "",
        "kind": cats[p.category_id].kind if p.category_id in cats else "", "stock": p.stock_qty,
        "lowStockLevel": p.low_stock_level, "low": p.track_stock and p.stock_qty <= p.low_stock_level,
        "costValue": round(p.stock_qty * _f(p.cost_price), 2), "sellValue": round(p.stock_qty * _f(p.price), 2),
    } for p in Product.query.filter_by(firm_id=firm_id, active=True).order_by(Product.name)]

    refunds = [r for r in rows if r["kind"] == "refund"]
    spend = defaultdict(lambda: {"amount": 0.0, "visits": 0, "name": "", "phone": ""})
    for r in rows:
        if r["customerId"] is None:
            continue
        s = spend[r["customerId"]]
        s["amount"] += r["amount"]
        s["visits"] += 1 if r["kind"] == "payment" else 0
        s["name"], s["phone"] = r["customerName"], r["phone"]
    top = sorted(({"customerId": cid, **v, "amount": round(v["amount"], 2)} for cid, v in spend.items()),
                 key=lambda x: -x["amount"])[:15]

    return {
        "from": day_from.isoformat(), "to": day_to.isoformat(), "totals": t,
        "daily": [{"date": d.isoformat(), "tickets": t_by_day.get(d, 0),
                   **{m: round(daily[d][m], 2) for m in ("play", "party", "cafe", "retail", "package", "event", "net")}}
                  for d in days],
        "passes": sorted(({"name": k, **{"count": v["count"], "revenue": round(v["revenue"], 2)}} for k, v in by_pass.items()),
                         key=lambda x: -x["count"]),
        "hourlyEntries": hourly,
        "activeSessions": inside_now(firm_id),
        "parties": {
            "count": sum(by_status.values()), "byStatus": dict(by_status),
            "byPackage": sorted(({"name": k, "count": v["count"], "value": round(v["value"], 2)} for k, v in by_package.items()),
                                key=lambda x: -x["count"]),
            "byCategory": [{"name": label, "category": kind, "count": by_kind[kind]["count"],
                            "value": round(by_kind[kind]["value"], 2)}
                           for kind, label in (("private", "Private"), ("non_private", "Shared"))],
            "themes": themes.most_common(), "addons": addons.most_common(10),
        },
        "products": products[:20],
        # Net of refunds, from the ledger -- the same figures as the Overview
        # tiles and the POS day summary.
        "cafeSales": t["byModule"]["cafe"], "retailSales": t["byModule"]["retail"],
        "inventory": inventory,
        "refunds": refunds,
        "topCustomers": top,
    }


def family_profile(firm_id, customer_id):
    customer = db.session.get(Customer, customer_id)
    if customer is None:
        return None
    kids = Child.query.filter_by(parent_id=customer.id).order_by(Child.id).all()
    waivers = (WaiverSignature.query.filter_by(firm_id=firm_id)
               .filter((WaiverSignature.customer_id == customer.id) | (WaiverSignature.phone == customer.phone))
               .order_by(WaiverSignature.signed_at.desc()).all())
    tickets = (GateTicket.query.filter_by(firm_id=firm_id, customer_id=customer.id)
               .order_by(GateTicket.created_at.desc()).limit(50).all())
    ticketed = {t.checkin_id for t in tickets if t.checkin_id}
    visits = (CheckinSession.query.filter_by(firm_id=firm_id, customer_id=customer.id)
              .order_by(CheckinSession.check_in_time.desc()).limit(50).all())
    parties = (PartyBooking.query.filter_by(firm_id=firm_id, customer_id=customer.id)
               .order_by(PartyBooking.party_date.desc()).all())
    orders = (PosOrder.query.filter_by(firm_id=firm_id, customer_id=customer.id)
              .order_by(PosOrder.created_at.desc()).limit(50).all())
    rows = ledger.entries(firm_id, customer_id=customer.id)
    t = ledger.totals(rows)
    now = datetime.utcnow()
    open_tab = round(sum(_f(o.total) for o in orders if o.status == "tab"), 2)
    party_due = round(sum(b.balance_due for b in parties if b.status in ("partially_paid", "confirmed") and b.balance_due > 0), 2)

    # Today's combined bill — play + café + retail + party for this family.
    today = _ist_today()
    d_start, d_end = ledger.ist_bounds(today, today)
    today_items = []
    for o in TicketOrder.query.filter(TicketOrder.firm_id == firm_id, TicketOrder.customer_id == customer.id,
                                      TicketOrder.created_at >= d_start, TicketOrder.created_at < d_end,
                                      TicketOrder.status != "cancelled"):
        today_items.append({"module": "play", "label": f"{o.ticket_type_name} × {o.kids_count}",
                            "reference": o.order_number, "amount": _f(o.total), "status": "paid"})
    for o in orders:
        if not (d_start <= o.created_at < d_end) or o.status == "void":
            continue
        # A line's total is already what was charged for it, discounts
        # included (services.pos.price_cart) -- no separate discount line.
        # Items refunded come off; a fully refunded item is not listed.
        status = "tab" if o.status == "tab" else o.status
        for line in o.lines:
            qty = line.quantity - line.refunded_qty
            amount = round(_f(line.line_total) - line.refunded_amount, 2)
            if qty <= 0 and amount <= 0:
                continue
            today_items.append({"module": line.kind, "label": f"{line.name} × {qty}",
                                "reference": o.order_number, "amount": amount, "status": status})
        # Money refunded without items (a goodwill refund) comes off too.
        other_refunds = round(_f(o.amount_refunded) - sum(line.refunded_amount for line in o.lines), 2)
        if other_refunds > 0.0049:
            today_items.append({"module": "refund", "label": "Refund", "reference": o.order_number,
                                "amount": -other_refunds, "status": status})
    for c in visits:
        if c.id in ticketed or not (d_start <= c.check_in_time < d_end) or c.status == "cancelled":
            continue
        today_items.append({"module": "play", "label": f"Play visit · {c.child_name}", "reference": c.bill_number,
                            "amount": _f(c.paid_amount), "status": "paid"})

    # The same rule the gate admits by (services.waivers): only an in-date
    # signature of the *active* waiver version counts.
    from . import waivers as waiver_service

    waiver = waiver_service.status(firm_id, phone=customer.phone, customer_id=customer.id)
    signed_older = (not waiver["valid"] and waiver["activeVersion"] is not None
                    and any(w.expires_at > now for w in waivers))
    return {
        "customer": customer.to_dict(),
        "children": [k.to_dict() for k in kids],
        "waivers": [w.to_dict() for w in waivers],
        "waiverValid": waiver["valid"],
        "waiverRequired": waiver["required"],
        "waiverActiveVersion": waiver["activeVersion"],
        "waiverSignedOlderVersion": signed_older,
        "tickets": [t_.to_dict() for t_ in tickets],
        "visits": [{"id": v.id, "billNumber": v.bill_number, "childName": v.child_name, "status": v.status,
                    "checkInTime": to_iso_utc(v.entered_at), "checkOutTime": to_iso_utc(v.check_out_time),
                    "minutes": v.planned_duration, "amount": _f(v.paid_amount), "ticketed": v.id in ticketed}
                   for v in visits],
        "parties": [b.to_dict() for b in parties],
        "orders": [o.to_dict() for o in orders],
        "ledger": rows,
        "totals": t,
        "openTab": open_tab, "partyBalanceDue": party_due,
        "today": {"items": today_items, "total": round(sum(i["amount"] for i in today_items), 2),
                  "owed": round(sum(i["amount"] for i in today_items if i["status"] == "tab"), 2)},
    }


def search_families(firm_id, q, limit=30):
    """Families by name, mobile, ticket number, wristband code or booking number."""
    q = (q or "").strip()
    ids = []
    if q:
        from ..fm_models import Wristband

        up = q.upper()
        t = GateTicket.query.filter((GateTicket.ticket_number == up) | (GateTicket.token == q)).first()
        if t is None:
            band = Wristband.query.filter_by(band_code=up).first()
            t = db.session.get(GateTicket, band.ticket_id) if band else None
        if t is not None:
            ids.append(t.customer_id)
        b = PartyBooking.query.filter_by(booking_number=up).first()
        if b is not None and b.customer_id:
            ids.append(b.customer_id)
        o = PosOrder.query.filter_by(order_number=up).first()
        if o is not None and o.customer_id:
            ids.append(o.customer_id)
        like = f"%{q}%"
        for c in Customer.query.filter((Customer.phone.like(like)) | (Customer.name.ilike(like))
                                       | (Customer.alt_phone.like(like))).limit(limit):
            ids.append(c.id)
        for child in Child.query.filter(Child.name.ilike(like)).limit(limit):
            ids.append(child.parent_id)
        ids = list(dict.fromkeys(ids))[:limit]
        customers = [db.session.get(Customer, i) for i in ids]
    else:
        # Most recently active families at this branch.
        recent = (db.session.query(Payment.customer_id, db.func.max(Payment.created_at))
                  .filter(Payment.firm_id == firm_id, Payment.customer_id.isnot(None))
                  .group_by(Payment.customer_id).order_by(db.func.max(Payment.created_at).desc()).limit(limit).all())
        ids = [cid for cid, _ in recent]
        if len(ids) < limit:
            for c in Customer.query.order_by(Customer.created_at.desc()).limit(limit):
                if c.id not in ids:
                    ids.append(c.id)
        customers = [db.session.get(Customer, i) for i in ids[:limit]]
    out = []
    for c in customers:
        if c is None:
            continue
        kids = Child.query.filter_by(parent_id=c.id).all()
        # Net spend from the family's ledger -- refunds come off -- the same
        # figure as "Lifetime spend" on the family's profile.
        spent = ledger.totals(ledger.entries(firm_id, customer_id=c.id))["net"]
        today = _ist_today()
        details = []
        for k in kids:
            age = k.age
            if k.dob:
                age = today.year - k.dob.year - ((today.month, today.day) < (k.dob.month, k.dob.day))
            details.append({"name": k.name, "age": age})
        out.append({**c.to_dict(), "kids": [k.name for k in kids], "kidsDetail": details, "spent": _f(spent),
                    "openTab": round(sum(_f(o.total) for o in PosOrder.query.filter_by(
                        firm_id=firm_id, customer_id=c.id, status="tab")), 2)})
    return out
