"""Café tabs: collected (or let go with a reason) at check-out, held at the
gate when the branch asks, written off rather than voided when never paid,
listed by age with reminders, limited by the branch's tab rules, and flagged
on the Daily Summary."""
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.fm_models import AuditLog, FmSettings, NotificationLog, Payment, PosOrder, Product
from app.models import CheckinSession, Child
from tests.conftest import headers, login, make_family, make_user


@pytest.fixture
def firm(firms):
    return firms[0]


@pytest.fixture
def staff(client, firm):
    make_user("tabs.staff@fm.in", "staff", firm.id)
    return headers(login(client, "tabs.staff@fm.in"))


@pytest.fixture
def manager(client, firm):
    make_user("tabs.manager@fm.in", "manager", firm.id)
    return headers(login(client, "tabs.manager@fm.in"))


def product(firm, sku):
    return Product.query.filter_by(firm_id=firm.id, sku=sku).first()


def check_in(client, auth, customer, child, minutes=60):
    res = client.post("/api/checkins", json={"customerId": customer.id, "childIds": [child.id],
                                             "plannedDuration": minutes, "paymentMethod": "cash"}, headers=auth)
    assert res.status_code == 201, res.get_json()
    return res.get_json()[0]["id"]


def on_tab(client, auth, firm, sku="CF-BV-001", qty=1, **link):
    res = client.post("/api/pos/orders", json={
        "items": [{"productId": product(firm, sku).id, "quantity": qty}], "mode": "tab", **link}, headers=auth)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def checkout(client, auth, checkin_id, **extra):
    return client.patch(f"/api/checkins/{checkin_id}", json={"returnGift": False, **extra}, headers=auth)


def tab_revenue(firm):
    return round(sum(float(p.amount) for p in Payment.query.filter_by(
        firm_id=firm.id, source_type="pos_order", kind="payment")), 2)


def settings(firm):
    return FmSettings.query.filter_by(firm_id=firm.id).one()


# ── 1 + 2: the tab at check-out ─────────────────────────────────────────

def test_check_out_shows_and_collects_the_tab(client, staff, firm):
    customer, child = make_family("9811100001")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, qty=2, checkinId=visit)  # 2 × 99

    tab = client.get(f"/api/checkins/{visit}/tab", headers=staff).get_json()
    assert tab["count"] == 1 and tab["total"] == 198.0

    res = checkout(client, staff, visit, tab={"orderIds": [order["id"]], "action": "settle", "paymentMethod": "upi"})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["status"] == "checked_out"
    assert res.get_json()["tab"] == {"action": "settled", "count": 1, "total": 198.0}
    db.session.expire_all()
    assert db.session.get(PosOrder, order["id"]).status == "paid"
    assert tab_revenue(firm) == 198.0


def test_tab_can_be_paid_cash_plus_upi_at_check_out(client, staff, firm):
    customer, child = make_family("9811100002")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, qty=2, checkinId=visit)
    res = checkout(client, staff, visit, tab={"orderIds": [order["id"]], "action": "settle",
                                              "paymentMethod": "split", "upiAmount": 150})
    assert res.status_code == 200, res.get_json()
    methods = sorted((p.method, float(p.amount)) for p in Payment.query.filter_by(source_id=order["id"],
                                                                                    source_type="pos_order"))
    assert methods == [("cash", 48.0), ("upi", 150.0)]


def test_leaving_the_tab_unpaid_needs_a_reason_and_is_recorded(client, staff, firm):
    customer, child = make_family("9811100003")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, checkinId=visit)

    refused = checkout(client, staff, visit, tab={"orderIds": [order["id"]], "action": "leave", "reason": " "})
    assert refused.status_code == 400
    assert db.session.get(CheckinSession, visit).status == "checked_in"

    res = checkout(client, staff, visit, tab={"orderIds": [order["id"]], "action": "leave",
                                              "reason": "Dad will pay tomorrow"})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["tab"]["action"] == "left"
    db.session.expire_all()
    row = db.session.get(PosOrder, order["id"])
    assert row.status == "tab" and row.unpaid_note == "Dad will pay tomorrow"
    assert AuditLog.query.filter_by(action="pos.tab_left_unpaid").count() == 1
    assert tab_revenue(firm) == 0.0


def test_a_tab_that_changed_meanwhile_stops_the_check_out(client, staff, firm):
    customer, child = make_family("9811100004")
    visit = check_in(client, staff, customer, child)
    on_tab(client, staff, firm, checkinId=visit)
    # The screen was opened before the order was added: it sends an empty tab.
    res = checkout(client, staff, visit, tab={"orderIds": []})
    assert res.status_code == 409
    assert res.get_json()["openTab"]["count"] == 1
    assert db.session.get(CheckinSession, visit).status == "checked_in"


def test_an_older_client_still_checks_out_and_the_tab_stays_owed(client, staff, firm):
    customer, child = make_family("9811100005")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, checkinId=visit)
    res = checkout(client, staff, visit)  # no "tab" key: the Android app today
    assert res.status_code == 200
    assert res.get_json()["tab"] == {"action": "unpaid", "count": 1, "total": 99.0}
    assert db.session.get(PosOrder, order["id"]).status == "tab"
    report = client.get("/api/pos/tabs/unpaid", headers=staff).get_json()
    assert report["families"][0]["stillPlaying"] is False


def test_family_tab_waits_for_the_last_kid(client, staff, firm):
    customer, first = make_family("9811100006", kid_name="Aarav")
    second = Child(parent_id=customer.id, name="Diya", gender="Female")
    db.session.add(second)
    db.session.commit()
    visit_a = check_in(client, staff, customer, first)
    visit_b = check_in(client, staff, customer, second)
    family_order = on_tab(client, staff, firm, customerId=customer.id)  # not on either kid
    kid_order = on_tab(client, staff, firm, sku="CF-SN-001", checkinId=visit_a)

    # Diya still playing: Aarav's check-out collects only his own order.
    assert [o["id"] for o in client.get(f"/api/checkins/{visit_a}/tab", headers=staff).get_json()["orders"]] \
        == [kid_order["id"]]
    assert checkout(client, staff, visit_a, tab={"orderIds": [kid_order["id"]], "action": "settle",
                                                 "paymentMethod": "cash"}).status_code == 200
    # Diya is the last one out: the family's tab comes with her.
    tab = client.get(f"/api/checkins/{visit_b}/tab", headers=staff).get_json()
    assert [o["id"] for o in tab["orders"]] == [family_order["id"]]


# ── Cancelling a kid who has a tab ──────────────────────────────────────

def cancel(client, auth, checkin_id, **extra):
    return client.post(f"/api/checkins/{checkin_id}/cancel",
                       json={"reason": "Kid injured", "refundAmount": 0, **extra}, headers=auth)


def test_cancel_collects_the_tab_separately_from_the_refund(client, staff, manager, firm):
    customer, child = make_family("9811100020")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, qty=2, checkinId=visit)
    res = cancel(client, manager, visit, tab={"orderIds": [order["id"]], "action": "settle", "paymentMethod": "upi"})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["tab"] == {"action": "settled", "count": 1, "total": 198.0}
    db.session.expire_all()
    assert db.session.get(CheckinSession, visit).status == "cancelled"
    assert db.session.get(PosOrder, order["id"]).status == "paid"
    assert tab_revenue(firm) == 198.0


def test_cancel_can_leave_the_tab_unpaid_with_a_reason(client, staff, manager, firm):
    customer, child = make_family("9811100021")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, checkinId=visit)
    assert cancel(client, manager, visit, tab={"orderIds": [order["id"]], "action": "leave"}).status_code == 400
    assert db.session.get(CheckinSession, visit).status == "checked_in"

    res = cancel(client, manager, visit, tab={"orderIds": [order["id"]], "action": "leave",
                                              "reason": "Family rushed to the doctor"})
    assert res.status_code == 200, res.get_json()
    db.session.expire_all()
    row = db.session.get(PosOrder, order["id"])
    assert row.status == "tab" and row.unpaid_note == "Family rushed to the doctor"
    assert db.session.get(CheckinSession, visit).status == "cancelled"


def test_cancel_with_a_changed_tab_is_stopped(client, staff, manager, firm):
    customer, child = make_family("9811100022")
    visit = check_in(client, staff, customer, child)
    on_tab(client, staff, firm, checkinId=visit)
    res = cancel(client, manager, visit, tab={"orderIds": []})
    assert res.status_code == 409 and res.get_json()["openTab"]["count"] == 1
    assert db.session.get(CheckinSession, visit).status == "checked_in"


def test_cancel_from_an_older_client_leaves_the_tab_owed(client, staff, manager, firm):
    customer, child = make_family("9811100023")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, checkinId=visit)
    res = cancel(client, manager, visit)  # no "tab" key
    assert res.status_code == 200
    assert res.get_json()["tab"]["action"] == "unpaid"
    assert db.session.get(PosOrder, order["id"]).status == "tab"


# ── 3: the gate can hold the exit ───────────────────────────────────────

def test_gate_holds_the_exit_until_the_tab_is_paid(client, firm):
    from tests.test_fm_gate import scan, sell, sign_waiver

    make_user("reception@fm.in", "staff", firm.id)
    staff = headers(login(client, "reception@fm.in"))
    make_user("mgr@fm.in", "manager", firm.id)
    manager = headers(login(client, "mgr@fm.in"))
    sign_waiver(client)
    ticket = sell(client, staff, firm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    on_tab(client, staff, firm, gateTicketId=ticket["id"])

    settings(firm).gate_hold_unpaid_tab = True
    db.session.commit()
    held = scan(client, staff, ticket["qrPayload"], direction="out")
    assert held["result"] == "unpaid_tab" and held["accepted"] is False
    assert "café tab" in held["message"]
    assert held["ticket"]["inside"] is True

    # A manager can still let them out by hand, but has to say what happens
    # to the tab: without an answer the manual check-out is refused.
    url = f"/api/tickets/{ticket['id']}/override"
    asked = client.post(url, json={"action": "out", "reason": "Scanner down"}, headers=manager)
    assert asked.status_code == 409
    tab = asked.get_json()["openTab"]
    assert tab["count"] == 1
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_in"

    out = client.post(url, json={"action": "out", "reason": "Scanner down",
                                 "tab": {"orderIds": [o["id"] for o in tab["orders"]], "action": "leave",
                                         "reason": "Will pay online"}}, headers=manager).get_json()
    assert out["result"] == "exit" and out["tabDone"]["action"] == "left"
    db.session.expire_all()
    order = db.session.get(PosOrder, tab["orders"][0]["id"])
    assert order.status == "tab" and order.unpaid_note == "Will pay online"


def test_manual_check_out_can_collect_the_tab(client, firm):
    from tests.test_fm_gate import scan, sell, sign_waiver

    make_user("reception@fm.in", "staff", firm.id)
    staff = headers(login(client, "reception@fm.in"))
    make_user("mgr@fm.in", "manager", firm.id)
    manager = headers(login(client, "mgr@fm.in"))
    sign_waiver(client)
    ticket = sell(client, staff, firm).get_json()["tickets"][0]
    scan(client, staff, ticket["qrPayload"])
    order = on_tab(client, staff, firm, qty=2, gateTicketId=ticket["id"])
    res = client.post(f"/api/tickets/{ticket['id']}/override", json={
        "action": "out", "reason": "Scanner down",
        "tab": {"orderIds": [order["id"]], "action": "settle", "paymentMethod": "cash"}}, headers=manager)
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["result"] == "exit" and res.get_json()["tabDone"]["action"] == "settled"
    db.session.expire_all()
    assert db.session.get(PosOrder, order["id"]).status == "paid"
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_out"


def test_gate_lets_them_out_with_a_warning_when_the_setting_is_off(client, firm):
    from tests.test_fm_gate import scan, sell, sign_waiver

    make_user("reception@fm.in", "staff", firm.id)
    staff = headers(login(client, "reception@fm.in"))
    sign_waiver(client)
    ticket = sell(client, staff, firm).get_json()["tickets"][0]
    scan(client, staff, ticket["qrPayload"])
    on_tab(client, staff, firm, gateTicketId=ticket["id"])
    out = scan(client, staff, ticket["qrPayload"], direction="out")
    assert out["result"] == "exit" and "unpaid café tab of" in out["message"]


# ── 4: write off ────────────────────────────────────────────────────────

def test_write_off_is_manager_only_and_restocks_nothing(client, staff, manager, firm):
    customer, _ = make_family("9811100007")
    pizza = product(firm, "CF-PZ-001")
    order = on_tab(client, staff, firm, sku="CF-PZ-001", customerId=customer.id)
    stock_after_sale = product(firm, "CF-PZ-001").stock_qty

    assert client.post(f"/api/pos/orders/{order['id']}/write-off", json={"reason": "x"},
                       headers=staff).status_code == 403
    assert client.post(f"/api/pos/orders/{order['id']}/write-off", json={},
                       headers=manager).status_code == 400
    res = client.post(f"/api/pos/orders/{order['id']}/write-off", json={"reason": "Family unreachable"},
                      headers=manager)
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["status"] == "written_off"
    db.session.expire_all()
    assert db.session.get(Product, pizza.id).stock_qty == stock_after_sale
    assert tab_revenue(firm) == 0.0
    assert client.get(f"/api/pos/tabs?customerId={customer.id}", headers=staff).get_json()["count"] == 0
    summary = client.get("/api/pos/summary", headers=staff).get_json()
    assert summary["writtenOff"] == 1 and summary["writtenOffTotal"] == 249.0
    # Done once: neither written off again nor voided afterwards.
    assert client.post(f"/api/pos/orders/{order['id']}/write-off", json={"reason": "again"},
                       headers=manager).status_code == 409
    assert client.post(f"/api/pos/orders/{order['id']}/void", json={"reason": "again"},
                       headers=manager).status_code == 409
    receipt = client.get(f"/api/pos/orders/{order['id']}/receipt.html", headers=staff).get_data(as_text=True)
    assert "WRITTEN OFF" in receipt


# ── Bill, not receipt, until paid ───────────────────────────────────────

def test_an_unpaid_tab_prints_as_a_bill_and_gets_no_receipt(client, staff, firm):
    customer, _ = make_family("9811100030")
    order = client.post("/api/pos/orders", json={
        "items": [{"productId": product(firm, "CF-BV-001").id, "quantity": 1}], "mode": "tab",
        "customerId": customer.id, "sendReceipt": True}, headers=staff).get_json()
    assert NotificationLog.query.filter_by(event="pos_receipt").count() == 0

    bill = client.get(f"/api/pos/orders/{order['id']}/receipt.html", headers=staff).get_data(as_text=True)
    assert "<title>Bill " in bill and "PAYMENT DUE" in bill and "This is not a receipt" in bill

    refused = client.post(f"/api/pos/orders/{order['id']}/send-receipt", headers=staff)
    assert refused.status_code == 409 and "tab reminder" in refused.get_json()["error"]
    assert NotificationLog.query.filter_by(event="pos_receipt").count() == 0

    # Settled: the same bill number is now a receipt, sent when asked.
    settled = client.post("/api/pos/tabs/settle", json={
        "orderIds": [order["id"]], "payments": [{"method": "cash", "amount": 99}], "sendReceipt": True}, headers=staff)
    assert settled.status_code == 200, settled.get_json()
    assert NotificationLog.query.filter_by(event="pos_receipt").count() == 1
    receipt = client.get(f"/api/pos/orders/{order['id']}/receipt.html", headers=staff).get_data(as_text=True)
    assert "<title>Receipt " in receipt and "PAYMENT DUE" not in receipt
    assert client.post(f"/api/pos/orders/{order['id']}/send-receipt", headers=staff).status_code == 200


def test_no_receipt_for_a_written_off_order(client, staff, manager, firm):
    customer, _ = make_family("9811100031")
    order = on_tab(client, staff, firm, customerId=customer.id)
    client.post(f"/api/pos/orders/{order['id']}/write-off", json={"reason": "Unreachable"}, headers=manager)
    refused = client.post(f"/api/pos/orders/{order['id']}/send-receipt", headers=staff)
    assert refused.status_code == 409 and "written off" in refused.get_json()["error"]


# ── 5: the unpaid tabs list and reminders ───────────────────────────────

def _age(order_id, days):
    row = db.session.get(PosOrder, order_id)
    row.created_at = datetime.utcnow() - timedelta(days=days)
    db.session.commit()


def test_unpaid_tabs_are_grouped_by_age(client, staff, firm):
    today_family, _ = make_family("9811100008")
    week_family, _ = make_family("9811100009")
    old_family, _ = make_family("9811100010")
    on_tab(client, staff, firm, customerId=today_family.id)
    _age(on_tab(client, staff, firm, customerId=week_family.id)["id"], 3)
    _age(on_tab(client, staff, firm, customerId=old_family.id)["id"], 10)

    report = client.get("/api/pos/tabs/unpaid", headers=staff).get_json()
    assert [f["age"] for f in report["families"]] == ["older", "week", "today"]  # oldest debt first
    assert report["buckets"]["today"]["count"] == 1 and report["total"] == 297.0

    only_today = client.get(f"/api/pos/tabs/unpaid?date={datetime.utcnow() + timedelta(hours=5, minutes=30):%Y-%m-%d}",
                            headers=staff).get_json()
    assert only_today["count"] == 1
    assert client.get("/api/pos/tabs/unpaid?date=nope", headers=staff).status_code == 400


def test_reminder_is_logged_and_not_repeated_within_12_hours(client, staff, firm):
    customer, _ = make_family("9811100011")
    on_tab(client, staff, firm, customerId=customer.id)
    res = client.post("/api/pos/tabs/remind", json={"customerId": customer.id}, headers=staff)
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["total"] == 99.0
    log = NotificationLog.query.filter_by(event="tab_reminder").one()
    assert "Rs. 99" in log.body and log.recipient == "9811100011"
    assert client.post("/api/pos/tabs/remind", json={"customerId": customer.id}, headers=staff).status_code == 409
    report = client.get("/api/pos/tabs/unpaid", headers=staff).get_json()
    assert report["families"][0]["lastReminderAt"]

    nobody, _ = make_family("9811100012")
    assert client.post("/api/pos/tabs/remind", json={"customerId": nobody.id}, headers=staff).status_code == 400


# ── 6: tab rules ────────────────────────────────────────────────────────

def test_tab_rules_default_off_and_save(client, manager, firm):
    data = client.get("/api/fm/settings", headers=manager).get_json()
    assert data["posTabLimit"] == 0 and data["posTabBlockOld"] is False and data["gateHoldUnpaidTab"] is False
    saved = client.patch("/api/fm/settings", json={"posTabLimit": 500, "posTabBlockOld": True,
                                                   "gateHoldUnpaidTab": True}, headers=manager)
    assert saved.status_code == 200, saved.get_json()
    assert saved.get_json()["posTabLimit"] == 500
    assert client.patch("/api/fm/settings", json={"posTabLimit": -1}, headers=manager).status_code == 400


def test_tab_limit(client, staff, firm):
    customer, _ = make_family("9811100013")
    settings(firm).pos_tab_limit = 200
    db.session.commit()
    on_tab(client, staff, firm, qty=2, customerId=customer.id)  # 198, under the limit
    over = client.post("/api/pos/orders", json={"items": [{"productId": product(firm, "CF-BV-001").id, "quantity": 1}],
                                                "mode": "tab", "customerId": customer.id}, headers=staff)
    assert over.status_code == 409
    assert "limit" in over.get_json()["error"]


def test_no_new_tab_while_an_older_one_is_unpaid_when_switched_on(client, staff, firm):
    customer, _ = make_family("9811100014")
    _age(on_tab(client, staff, firm, customerId=customer.id)["id"], 2)
    on_tab(client, staff, firm, customerId=customer.id)  # allowed while the rule is off

    settings(firm).pos_tab_block_old = True
    db.session.commit()
    refused = client.post("/api/pos/orders", json={"items": [{"productId": product(firm, "CF-BV-001").id,
                                                              "quantity": 1}],
                                                   "mode": "tab", "customerId": customer.id}, headers=staff)
    assert refused.status_code == 409
    assert "still owes" in refused.get_json()["error"]


# ── Fixes from the scenario review ──────────────────────────────────────

def _waiting_sibling(firm, customer, name="Diya"):
    """A sibling with a ticket sold but not yet through the gate."""
    from app.fm_models import GateTicket

    child = Child(parent_id=customer.id, name=name, gender="Female")
    db.session.add(child)
    db.session.flush()
    session = CheckinSession(firm_id=firm.id, customer_id=customer.id, child_id=child.id, child_name=name,
                             parent_name="Parent", phone=customer.phone, bill_number=f"RCPT-WAIT-{child.id}",
                             planned_duration=60, base_amount=499, paid_amount=499, status="checked_in")
    db.session.add(session)
    db.session.flush()
    db.session.add(GateTicket(firm_id=firm.id, ticket_number=f"TKT-WAIT-{child.id}", token=f"{child.id:032d}",
                              checkin_id=session.id, customer_id=customer.id, child_id=child.id, child_name=name,
                              phone=customer.phone, status="not_entered", valid_until=datetime(2099, 1, 1)))
    db.session.commit()
    return session


def test_a_sibling_still_at_the_gate_does_not_hold_the_family_tab(client, staff, firm):
    customer, child = make_family("9811100040")
    visit = check_in(client, staff, customer, child)
    _waiting_sibling(firm, customer)
    family_order = on_tab(client, staff, firm, customerId=customer.id)
    tab = client.get(f"/api/checkins/{visit}/tab", headers=staff).get_json()
    assert [o["id"] for o in tab["orders"]] == [family_order["id"]]


def test_no_tab_on_a_visit_that_already_closed(client, staff, firm):
    customer, child = make_family("9811100041")
    visit = check_in(client, staff, customer, child)
    assert checkout(client, staff, visit, tab={"orderIds": []}).status_code == 200
    res = client.post("/api/pos/orders", json={"items": [{"productId": product(firm, "CF-BV-001").id, "quantity": 1}],
                                               "mode": "tab", "checkinId": visit}, headers=staff)
    assert res.status_code == 409 and "already closed" in res.get_json()["error"]
    # The family itself can still run a tab.
    on_tab(client, staff, firm, customerId=customer.id)


def test_party_cafe_tab_is_collected_when_the_party_is_completed(client, manager, firm):
    from tests.test_fm_party import _day, _hold_body

    from app.fm_models import PartyAddon, PartyBooking, PartyPackage, PartyRoom, PartySlot
    from app.services import party_booking as pb

    s = {"rooms": PartyRoom.query.filter_by(firm_id=firm.id).order_by(PartyRoom.sort_order).all(),
         "slots": sorted(PartySlot.query.filter_by(firm_id=firm.id).all(), key=lambda x: x.start_time),
         "packages": {p.name: p for p in PartyPackage.query.filter_by(firm_id=firm.id).all()},
         "addons": {a.name: a for a in PartyAddon.query.filter_by(firm_id=firm.id).all()}}
    booking = client.post("/api/party/bookings", json=_hold_body(s, _day(1), payment={"method": "card", "amount": 1000}),
                          headers=manager).get_json()
    order = on_tab(client, manager, firm, qty=2, partyBookingId=booking["id"])
    detail = client.get(f"/api/party/bookings/{booking['id']}", headers=manager).get_json()
    assert detail["cafeTab"]["total"] == 198.0

    # A party can only be marked completed on or after its day: it's today now.
    from app.fm_models import PartyBooking
    from app.services import fm_common

    PartyBooking.query.filter_by(id=booking["id"]).update({"party_date": fm_common.ist_today()})
    db.session.commit()
    url = f"/api/party/bookings/{booking['id']}/complete"
    settle = {"tab": {"orderIds": [order["id"]], "action": "settle", "paymentMethod": "card"}}
    # Before the party's day (QA-39) the date is refused first: no café tab
    # question, and an answer sent anyway collects nothing.
    early = client.post(url, headers=manager)
    assert early.status_code == 409 and "on or after" in early.get_json()["error"]
    assert "openTab" not in early.get_json()
    early = client.post(url, json=settle, headers=manager)
    assert early.status_code == 409 and "on or after" in early.get_json()["error"]
    assert db.session.get(PosOrder, order["id"]).status == "tab"
    assert Payment.query.filter_by(source_type="pos_order", source_id=order["id"]).count() == 0

    # On the day it is completed and the tab is collected.
    db.session.get(PartyBooking, booking["id"]).party_date = pb.now_ist().date()
    db.session.commit()
    asked = client.post(url, headers=manager)
    assert asked.status_code == 409 and asked.get_json()["openTab"]["count"] == 1
    done = client.post(url, json=settle, headers=manager)
    assert done.status_code == 200, done.get_json()
    assert done.get_json()["status"] == "completed" and done.get_json()["cafeTab"]["count"] == 0
    assert db.session.get(PosOrder, order["id"]).status == "paid"


def test_voiding_a_ticket_asks_about_its_tab(client, firm):
    from tests.test_fm_gate import sell

    make_user("reception@fm.in", "staff", firm.id)
    staff = headers(login(client, "reception@fm.in"))
    make_user("mgr@fm.in", "manager", firm.id)
    manager = headers(login(client, "mgr@fm.in"))
    ticket = sell(client, staff, firm).get_json()["tickets"][0]
    order = on_tab(client, staff, firm, gateTicketId=ticket["id"])
    url = f"/api/tickets/{ticket['id']}/void"
    asked = client.post(url, json={"reason": "Family left"}, headers=manager)
    assert asked.status_code == 409 and asked.get_json()["openTab"]["count"] == 1
    from app.fm_models import GateTicket
    assert db.session.get(GateTicket, ticket["id"]).status != "void"

    res = client.post(url, json={"reason": "Family left", "tab": {"orderIds": [order["id"]], "action": "leave",
                                                                   "reason": "Will pay next time"}}, headers=manager)
    assert res.status_code == 200, res.get_json()
    db.session.expire_all()
    assert db.session.get(PosOrder, order["id"]).unpaid_note == "Will pay next time"


def test_exits_nobody_was_asked_at_record_why(client, staff, firm):
    from app.models import SystemConfig
    from app.services import auto_checkout

    customer, child = make_family("9811100042")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, checkinId=visit)
    SystemConfig.query.update({SystemConfig.auto_checkout: True})
    db.session.commit()
    auto_checkout.run(now=datetime.utcnow() + timedelta(hours=6))
    db.session.expire_all()
    assert db.session.get(PosOrder, order["id"]).unpaid_note.startswith("Auto check-out")

    other, kid = make_family("9811100043")
    visit2 = check_in(client, staff, other, kid)
    order2 = on_tab(client, staff, firm, checkinId=visit2)
    checkout(client, staff, visit2)  # an older client: no "tab"
    db.session.expire_all()
    assert "without collecting" in db.session.get(PosOrder, order2["id"]).unpaid_note


def test_till_sales_count_only_paid_orders(client, staff, firm):
    customer, _ = make_family("9811100044")
    order = on_tab(client, staff, firm, sku="CF-PZ-001", customerId=customer.id)
    assert client.get("/api/pos/summary", headers=staff).get_json()["cafeSales"] == 0.0
    client.post("/api/pos/tabs/settle", json={"orderIds": [order["id"]],
                                              "payments": [{"method": "cash", "amount": 249}]}, headers=staff)
    assert client.get("/api/pos/summary", headers=staff).get_json()["cafeSales"] == 249.0


def test_settling_several_orders_sends_one_receipt(client, staff, firm):
    customer, _ = make_family("9811100045")
    first = on_tab(client, staff, firm, customerId=customer.id)
    second = on_tab(client, staff, firm, sku="CF-SN-001", customerId=customer.id)
    client.post("/api/pos/tabs/settle", json={"orderIds": [first["id"], second["id"]], "sendReceipt": True,
                                              "payments": [{"method": "cash", "amount": 218}]}, headers=staff)
    logs = NotificationLog.query.filter_by(event="pos_receipt").all()
    assert len(logs) == 1
    assert first["orderNumber"] in logs[0].body and second["orderNumber"] in logs[0].body and "218" in logs[0].body


def test_a_failed_check_out_says_the_tab_was_paid(client, staff, firm, monkeypatch):
    from app.services import visits

    customer, child = make_family("9811100046")
    visit = check_in(client, staff, customer, child)
    order = on_tab(client, staff, firm, checkinId=visit)

    def refuse(*args, **kwargs):
        raise visits.VisitError(400, "Gift is out of stock")

    monkeypatch.setattr(visits, "check_out", refuse)
    res = checkout(client, staff, visit, tab={"orderIds": [order["id"]], "action": "settle", "paymentMethod": "cash"})
    assert res.status_code == 400
    assert "was paid" in res.get_json()["error"] and "Gift is out of stock" in res.get_json()["error"]
    assert db.session.get(PosOrder, order["id"]).status == "paid"


def test_no_reminder_while_the_family_is_playing(client, staff, firm):
    customer, child = make_family("9811100047")
    visit = check_in(client, staff, customer, child)
    on_tab(client, staff, firm, checkinId=visit)
    res = client.post("/api/pos/tabs/remind", json={"customerId": customer.id}, headers=staff)
    assert res.status_code == 409 and "playing" in res.get_json()["error"]
