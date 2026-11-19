"""Funkey Monkey core: the unified ledger, overview, families, settings, roles.

The ledger's one job is to count every rupee exactly once, whichever module
took it — these tests build the records directly so they don't depend on the
module screens."""
from datetime import date, datetime, timedelta

from app.extensions import db
from app.fm_models import GateTicket, PartyBooking, Payment, PosOrder, PosOrderLine, TicketOrder
from app.models import CheckinSession, Firm
from app.services import ledger
from app.services.fm_common import gst_breakdown, split_gst
from tests.conftest import headers, login, make_family, make_user


def _fkm():
    return Firm.query.filter_by(code="FKM").first()


def _manager(client, firm, email="mgr@fm.in", role="manager"):
    make_user(email, role, firm.id)
    return headers(login(client, email), firm.id)


def _payment(firm, source_type, source_id, amount, method="cash", kind="payment", customer_id=None, at=None):
    row = Payment(firm_id=firm.id, payment_number=f"PAY-{source_type}-{source_id}-{kind}-{amount}",
                  source_type=source_type, source_id=source_id, customer_id=customer_id, kind=kind,
                  method=method, amount=amount, status="success", created_at=at or datetime.utcnow())
    db.session.add(row)
    return row


def _ticket_with_checkin(firm, customer, child, price=499):
    now = datetime.utcnow()
    order = TicketOrder(firm_id=firm.id, order_number=f"TKO-{child.id}", customer_id=customer.id,
                        ticket_type_name="1 Hour Play Pass", kids_count=1, subtotal=price, total=price,
                        payment_method="card")
    db.session.add(order)
    db.session.flush()
    checkin = CheckinSession(firm_id=firm.id, customer_id=customer.id, child_id=child.id, child_name=child.name,
                             parent_name=customer.name, phone=customer.phone, bill_number=f"RCPT-T-{child.id}",
                             check_in_time=now, planned_duration=60, base_amount=price, paid_amount=price,
                             payment_method="card", status="checked_in")
    db.session.add(checkin)
    db.session.flush()
    db.session.add(GateTicket(firm_id=firm.id, ticket_number=f"TKT-{child.id}", token=f"tok{child.id}",
                              order_id=order.id, checkin_id=checkin.id, customer_id=customer.id, child_id=child.id,
                              child_name=child.name, minutes=60, price=price, status="active",
                              valid_until=now + timedelta(hours=12),
                              # Scanned in at the gate: "Inside now" counts the inside flag (QA-14).
                              inside=True, entered_at=now, last_entered_at=now,
                              play_ends_at=now + timedelta(minutes=60)))
    _payment(firm, "ticket_order", order.id, price, method="card", customer_id=customer.id)
    db.session.commit()
    return order, checkin


def test_gst_is_taken_out_of_inclusive_prices():
    assert split_gst(118, 18) == 18.0
    assert split_gst(105, 5) == 5.0
    assert split_gst(100, 0) == 0
    b = gst_breakdown([(118, 18), (105, 5), (236, 18)])
    assert b["tax"] == 59.0
    row18 = next(r for r in b["rows"] if r["rate"] == 18)
    assert row18["taxable"] == 300.0 and row18["cgst"] + row18["sgst"] == 54.0


def test_a_ticketed_visit_is_counted_once(app):
    firm = _fkm()
    customer, child = make_family("9811111111", "Aarav")
    _ticket_with_checkin(firm, customer, child, price=499)
    # And a plain quick check-in, which only exists as a visit.
    _, other = make_family("9822222222", "Diya")
    db.session.add(CheckinSession(firm_id=firm.id, customer_id=other.parent_id, child_id=other.id, child_name="Diya",
                                  parent_name="", phone="9822222222", bill_number="RCPT-Q-1", planned_duration=60,
                                  base_amount=300, paid_amount=300, payment_method="upi", status="checked_in"))
    db.session.commit()

    t = ledger.totals(ledger.entries(firm.id))
    assert t["byModule"]["play"] == 799.0, "499 from the ticket payment + 300 from the quick check-in"
    assert t["byMethod"]["card"] == 499.0
    assert t["byMethod"]["upi"] == 300.0
    assert t["byMethod"]["cash"] == 0.0


def test_cancelling_a_ticketed_visit_on_the_live_floor_refunds_it(app):
    from app.models import Cancellation

    firm = _fkm()
    customer, child = make_family("9812121212", "Reyansh")
    _, checkin = _ticket_with_checkin(firm, customer, child, price=499)
    checkin.status = "cancelled"
    db.session.add(Cancellation(firm_id=firm.id, checkin_id=checkin.id, bill_number=checkin.bill_number,
                                customer_name="Parent", phone=customer.phone, child_name=child.name,
                                refund_amount=499, reason="Unwell"))
    db.session.commit()
    t = ledger.totals(ledger.entries(firm.id))
    assert t["gross"] == 499.0 and t["refunds"] == 499.0 and t["net"] == 0


def test_a_tab_is_owed_not_revenue_until_settled(app):
    firm = _fkm()
    customer, _ = make_family("9833333333")
    order = PosOrder(firm_id=firm.id, order_number="INV-1", channel="mixed", status="tab",
                     customer_id=customer.id, subtotal=400, total=400)
    db.session.add(order)
    db.session.flush()
    db.session.add_all([
        PosOrderLine(order_id=order.id, name="Pizza", kind="cafe", unit_price=200, quantity=1, line_total=200),
        PosOrderLine(order_id=order.id, name="Toy", kind="retail", unit_price=200, quantity=1, line_total=200),
    ])
    db.session.commit()
    assert ledger.totals(ledger.entries(firm.id))["net"] == 0

    order.status = "paid"
    order.paid_at = datetime.utcnow()
    _payment(firm, "pos_order", order.id, 400, method="upi", customer_id=customer.id)
    db.session.commit()
    t = ledger.totals(ledger.entries(firm.id))
    assert t["net"] == 400.0
    assert t["byModule"]["cafe"] == 200.0 and t["byModule"]["retail"] == 200.0


def test_refunds_come_off_net_and_party_deposits_count(app):
    firm = _fkm()
    customer, _ = make_family("9844444444")
    booking = PartyBooking(firm_id=firm.id, booking_number="PTY-1", public_token="t1", status="partially_paid",
                           room_id=1, room_name="Jungle Hall", party_date=date.today() + timedelta(days=5),
                           slot_id=1, start_time="11:00", end_time="13:30", customer_id=customer.id,
                           total=20000, amount_paid=6000)
    db.session.add(booking)
    db.session.flush()
    _payment(firm, "party_booking", booking.id, 6000, method="online", customer_id=customer.id)
    _payment(firm, "party_booking", booking.id, 1000, method="online", kind="refund", customer_id=customer.id)
    db.session.commit()
    t = ledger.totals(ledger.entries(firm.id))
    assert t["gross"] == 6000.0 and t["refunds"] == 1000.0 and t["net"] == 5000.0
    assert t["byMethod"]["online"] == 5000.0


def test_a_family_ledger_only_shows_that_family(app):
    firm = _fkm()
    a, a_kid = make_family("9855555555", "Kabir")
    b, b_kid = make_family("9866666666", "Meera")
    _ticket_with_checkin(firm, a, a_kid)
    _ticket_with_checkin(firm, b, b_kid)
    rows = ledger.entries(firm.id, customer_id=a.id)
    assert len(rows) == 1 and rows[0]["customerId"] == a.id


def test_overview_reports_and_transactions_answer(client, app):
    firm = _fkm()
    h = _manager(client, firm)
    customer, child = make_family("9877777777", "Ishaan")
    _ticket_with_checkin(firm, customer, child, price=799)
    data = client.get("/api/fm/overview", headers=h).get_json()
    assert data["revenue"]["net"] == 799.0
    assert data["ticketsSold"] == 1
    assert data["inside"] == 1
    assert data["branch"]["code"] == "FKM"
    rep = client.get("/api/fm/reports", headers=h).get_json()
    assert rep["totals"]["byModule"]["play"] == 799.0
    tx = client.get("/api/fm/transactions?module=play", headers=h).get_json()
    assert tx["totals"]["net"] == 799.0 and len(tx["rows"]) == 1
    assert client.get("/api/fm/reports?from=2026-02-01&to=2026-01-01", headers=h).status_code == 400


def test_family_search_finds_by_ticket_and_booking(client, app):
    firm = _fkm()
    h = _manager(client, firm)
    customer, child = make_family("9888888888", "Vihaan")
    _ticket_with_checkin(firm, customer, child)
    by_ticket = client.get(f"/api/fm/families?q=TKT-{child.id}", headers=h).get_json()
    assert [f["id"] for f in by_ticket] == [customer.id]
    by_kid = client.get("/api/fm/families?q=Vihaan", headers=h).get_json()
    assert customer.id in [f["id"] for f in by_kid]
    profile = client.get(f"/api/fm/families/{customer.id}", headers=h).get_json()
    assert profile["today"]["total"] == 499.0
    assert client.get("/api/fm/families/999999", headers=h).status_code == 404


def test_settings_are_validated_and_audited(client, app):
    firm = _fkm()
    h = _manager(client, firm)
    ok = client.patch("/api/fm/settings", json={"partyDepositPercent": 40, "partyOpenTime": "09:30"}, headers=h)
    assert ok.status_code == 200 and ok.get_json()["partyDepositPercent"] == 40
    assert client.patch("/api/fm/settings", json={"partyDepositPercent": 140}, headers=h).status_code == 400
    assert client.patch("/api/fm/settings", json={"partyOpenTime": "25:00"}, headers=h).status_code == 400
    audit = client.get("/api/fm/audit", headers=h).get_json()
    assert any(r["action"] == "settings.update" for r in audit)


def test_roles_are_enforced(client, app):
    firm = _fkm()
    acc = _manager(client, firm, "acc@fm.in", "accountant")
    cafe = _manager(client, firm, "cafe@fm.in", "cafe_staff")
    gate = _manager(client, firm, "gate@fm.in", "gate_operator")
    assert client.get("/api/fm/overview", headers=acc).status_code == 200
    assert client.get("/api/fm/transactions", headers=acc).status_code == 200
    assert client.patch("/api/fm/settings", json={"playCapacity": 10}, headers=acc).status_code == 403
    assert client.get("/api/fm/overview", headers=cafe).status_code == 403
    assert client.get("/api/fm/families", headers=gate).status_code == 403
    assert client.get("/api/fm/settings", headers=gate).status_code == 200


def test_manager_can_create_operational_roles_but_not_managers(client, app):
    firm = _fkm()
    h = _manager(client, firm)
    from app.models import SystemConfig
    SystemConfig.query.update({SystemConfig.new_features: True})
    db.session.commit()
    made = client.post("/api/auth/users", json={"name": "Cafe Guy", "email": "g2@fm.in", "password": "pw12345",
                                                 "role": "cafe_staff"}, headers=h)
    assert made.status_code == 201, made.get_json()
    # Retired roles can no longer be given.
    for role in ("gate_operator", "accountant", "party_manager"):
        gone = client.post("/api/auth/users", json={"name": "X", "email": f"{role}@fm.in", "password": "pw12345",
                                                     "role": role}, headers=h)
        assert gone.status_code == 400, role
    refused = client.post("/api/auth/users", json={"name": "Other Mgr", "email": "m2@fm.in", "password": "pw12345",
                                                    "role": "manager"}, headers=h)
    assert refused.status_code == 403


def test_cash_reconciliation_records_variance(client, app):
    firm = _fkm()
    h = _manager(client, firm)
    customer, child = make_family("9899999999")
    order = TicketOrder(firm_id=firm.id, order_number="TKO-C", customer_id=customer.id, total=500)
    db.session.add(order)
    db.session.flush()
    _payment(firm, "ticket_order", order.id, 500, method="cash", customer_id=customer.id)
    db.session.commit()
    got = client.get("/api/fm/cash-reconciliation", headers=h).get_json()
    assert got["expected"]["cash"] == 500.0
    saved = client.post("/api/fm/cash-reconciliation", json={"counted": {"cash": 480}}, headers=h)
    assert saved.status_code == 201 and saved.get_json()["variance"]["cash"] == -20.0
    assert len(client.get("/api/fm/cash-reconciliation", headers=h).get_json()["counts"]) == 1


def test_public_pages_render(client):
    for path in ("/", "/privacy", "/party/book", "/waiver", "/login"):
        response = client.get(path)
        assert response.status_code == 200, path
        body = response.get_data(as_text=True)
        assert "Funkey Monkey" in body
        for banned in ("FunZone", "Sambhajinagar", "Rajdeep", "Deepraj"):
            assert banned not in body, (path, banned)
    assert client.get("/birthday").headers["Location"].endswith("/party/book")
