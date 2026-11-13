"""Unified café & retail POS: sales, tabs, stock, discounts, refunds, roles."""
from datetime import datetime

import pytest

from app.extensions import db
from app.fm_models import GateTicket, Payment, PosOrder, Product, StockMovement
from app.models import CheckinSession
from tests.conftest import headers, login, make_family, make_user


@pytest.fixture
def firm(firms):
    return firms[0]


@pytest.fixture
def staff(client, firm):
    make_user("pos.staff@fm.in", "staff", firm.id)
    return headers(login(client, "pos.staff@fm.in"))


@pytest.fixture
def manager(client, firm):
    make_user("pos.manager@fm.in", "manager", firm.id)
    return headers(login(client, "pos.manager@fm.in"))


def product(firm, sku):
    return Product.query.filter_by(firm_id=firm.id, sku=sku).first()


def sell(client, auth, items, **extra):
    body = {"items": items, "mode": "pay", **extra}
    if "payments" not in body and body["mode"] == "pay":
        quote = client.post("/api/pos/quote", json={"items": items, "discount": extra.get("discount")},
                            headers=auth).get_json()
        body["payments"] = [{"method": "cash", "amount": quote["total"]}]
    return client.post("/api/pos/orders", json=body, headers=auth)


def revenue(firm):
    total = 0.0
    for p in Payment.query.filter_by(firm_id=firm.id, source_type="pos_order", status="success"):
        total += float(p.amount) if p.kind == "payment" else -float(p.amount)
    return round(total, 2)


def test_catalogue_is_seeded_and_readable(client, staff):
    data = client.get("/api/pos/catalog", headers=staff).get_json()
    assert {c["kind"] for c in data["categories"]} == {"cafe", "retail"}
    assert len(data["products"]) >= 20
    assert data["posAllowTab"] is True


def test_pay_now_records_order_payment_and_deducts_stock(client, staff, firm):
    pizza = product(firm, "CF-PZ-001")
    before = pizza.stock_qty
    res = sell(client, staff, [{"productId": pizza.id, "quantity": 2}])
    assert res.status_code == 201, res.get_json()
    order = res.get_json()
    assert order["status"] == "paid"
    assert order["total"] == 498.0
    assert order["taxAmount"] == 23.72  # 5% inside 498 is 23.71; CGST = SGST = 11.86
    db.session.expire_all()
    assert product(firm, "CF-PZ-001").stock_qty == before - 2
    assert StockMovement.query.filter_by(product_id=pizza.id, reason="sale").count() == 1
    assert revenue(firm) == 498.0


def test_split_payment_must_sum_to_the_bill(client, staff, firm):
    toy = product(firm, "RT-TY-001")  # 699
    bad = sell(client, staff, [{"productId": toy.id, "quantity": 1}],
               payments=[{"method": "cash", "amount": 300}, {"method": "upi", "amount": 300}])
    assert bad.status_code == 400
    assert "add up" in bad.get_json()["error"]
    ok = sell(client, staff, [{"productId": toy.id, "quantity": 1}],
              payments=[{"method": "cash", "amount": 300}, {"method": "card", "amount": 399}])
    assert ok.status_code == 201
    methods = sorted(p["method"] for p in ok.get_json()["payments"])
    assert methods == ["card", "cash"]
    assert ok.get_json()["channel"] == "retail"


def test_tab_writes_no_payment_until_settled(client, staff, firm):
    customer, _ = make_family("9876500011")
    juice = product(firm, "CF-BV-001")
    toy = product(firm, "RT-TY-002")
    first = client.post("/api/pos/orders", json={
        "items": [{"productId": juice.id, "quantity": 2}], "mode": "tab", "customerId": customer.id,
    }, headers=staff)
    second = client.post("/api/pos/orders", json={
        "items": [{"productId": toy.id, "quantity": 1}], "mode": "tab", "customerId": customer.id,
    }, headers=staff)
    assert first.status_code == 201 and second.status_code == 201
    assert first.get_json()["status"] == "tab"
    assert revenue(firm) == 0.0

    tab = client.get(f"/api/pos/tabs?customerId={customer.id}", headers=staff).get_json()
    assert tab["count"] == 2 and tab["total"] == 198.0 + 399.0

    settle = client.post("/api/pos/tabs/settle", json={
        "customerId": customer.id, "payments": [{"method": "upi", "amount": 500}, {"method": "cash", "amount": 97}],
    }, headers=staff)
    assert settle.status_code == 200, settle.get_json()
    assert revenue(firm) == 597.0
    assert all(o["status"] == "paid" for o in settle.get_json()["orders"])
    # Settling again finds nothing: the tab cannot be collected (or counted) twice.
    again = client.post("/api/pos/tabs/settle", json={
        "customerId": customer.id, "payments": [{"method": "cash", "amount": 597}]}, headers=staff)
    assert again.status_code == 400
    assert revenue(firm) == 597.0


def test_tab_needs_a_linked_family(client, staff, firm):
    juice = product(firm, "CF-BV-001")
    res = client.post("/api/pos/orders", json={"items": [{"productId": juice.id, "quantity": 1}], "mode": "tab"},
                      headers=staff)
    assert res.status_code == 400
    assert "Link a family" in res.get_json()["error"]


def test_overselling_is_refused(client, staff, firm):
    ball = product(firm, "RT-TY-004")  # seeded with 3
    res = sell(client, staff, [{"productId": ball.id, "quantity": ball.stock_qty + 1}])
    assert res.status_code == 409
    assert "left in stock" in res.get_json()["error"]
    assert PosOrder.query.count() == 0


def test_staff_discount_is_capped_but_manager_is_not(client, staff, manager, firm):
    pizza = product(firm, "CF-PZ-002")  # 299, cap 10%
    over = sell(client, staff, [{"productId": pizza.id, "quantity": 1}],
                discount={"type": "percent", "value": 20}, discountReason="Birthday")
    assert over.status_code == 403
    within = sell(client, staff, [{"productId": pizza.id, "quantity": 1}],
                  discount={"type": "percent", "value": 10}, discountReason="Regular")
    assert within.status_code == 201
    assert within.get_json()["discountAmount"] == 29.9
    boss = sell(client, manager, [{"productId": pizza.id, "quantity": 1}],
                discount={"type": "amount", "value": 99}, discountReason="Complaint")
    assert boss.status_code == 201 and boss.get_json()["total"] == 200.0
    no_reason = sell(client, manager, [{"productId": pizza.id, "quantity": 1}], discount={"type": "amount", "value": 5})
    assert no_reason.status_code == 400


def test_refund_restocks_and_records_a_refund_payment(client, staff, manager, firm):
    shake = product(firm, "CF-BV-002")
    before = shake.stock_qty
    order = sell(client, staff, [{"productId": shake.id, "quantity": 3}]).get_json()
    refused = client.post(f"/api/pos/orders/{order['id']}/refund", json={"full": True, "method": "cash",
                                                                      "reason": "x"}, headers=staff)
    assert refused.status_code == 403
    line = order["lines"][0]
    res = client.post(f"/api/pos/orders/{order['id']}/refund", json={
        "lines": [{"lineId": line["id"], "quantity": 1}], "method": "cash", "reason": "Spilled", "restock": True,
    }, headers=manager)
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["status"] == "partially_refunded"
    assert res.get_json()["refunded"] == 149.0
    db.session.expire_all()
    assert product(firm, "CF-BV-002").stock_qty == before - 2
    assert revenue(firm) == 3 * 149.0 - 149.0
    full = client.post(f"/api/pos/orders/{order['id']}/refund", json={"full": True, "method": "cash",
                                                                   "reason": "Closed", "restock": False},
                       headers=manager)
    assert full.get_json()["status"] == "refunded"
    assert revenue(firm) == 0.0


def test_void_only_for_unpaid_tab(client, staff, manager, firm):
    customer, _ = make_family("9876500012")
    pizza = product(firm, "CF-PZ-003")
    before = pizza.stock_qty
    tab = client.post("/api/pos/orders", json={"items": [{"productId": pizza.id, "quantity": 1}], "mode": "tab",
                                                "customerId": customer.id}, headers=staff).get_json()
    res = client.post(f"/api/pos/orders/{tab['id']}/void", json={"reason": "Ordered by mistake"}, headers=manager)
    assert res.status_code == 200 and res.get_json()["status"] == "void"
    db.session.expire_all()
    assert product(firm, "CF-PZ-003").stock_qty == before
    paid = sell(client, staff, [{"productId": pizza.id, "quantity": 1}]).get_json()
    assert client.post(f"/api/pos/orders/{paid['id']}/void", json={"reason": "x"}, headers=manager).status_code == 409


def test_barcode_lookup_and_resolve(client, staff, firm):
    pizza = product(firm, "CF-PZ-001")
    found = client.get(f"/api/pos/products/lookup?code={pizza.barcode}", headers=staff).get_json()
    assert found["id"] == pizza.id
    by_sku = client.get("/api/pos/resolve?code=cf-pz-001", headers=staff).get_json()
    assert by_sku["type"] == "product" and by_sku["product"]["id"] == pizza.id
    assert client.get("/api/pos/resolve?code=NOPE-123", headers=staff).status_code == 404


def _playing(firm, customer, child):
    session = CheckinSession(firm_id=firm.id, customer_id=customer.id, child_id=child.id, child_name=child.name,
                             parent_name="Parent", phone=customer.phone, bill_number="RCPT-TEST-1",
                             planned_duration=60, base_amount=499, paid_amount=499, status="checked_in")
    db.session.add(session)
    db.session.flush()
    ticket = GateTicket(firm_id=firm.id, ticket_number="TKT-FKM-TEST-1", token="a" * 32, checkin_id=session.id,
                        customer_id=customer.id, child_id=child.id, child_name=child.name, phone=customer.phone,
                        status="active", valid_until=datetime(2099, 1, 1))
    db.session.add(ticket)
    db.session.commit()
    return session, ticket


def test_wristband_scan_links_the_active_session(client, staff, firm):
    customer, child = make_family("9876500013", kid_name="Rahul")
    session, ticket = _playing(firm, customer, child)
    res = client.get("/api/pos/resolve?code=FMK1:" + "a" * 32, headers=staff).get_json()
    assert res["type"] == "ticket" and res["checkinId"] == session.id
    assert res["context"]["activeSessions"][0]["childName"] == "Rahul"

    fries = product(firm, "CF-SN-001")
    order = client.post("/api/pos/orders", json={
        "items": [{"productId": fries.id, "quantity": 1}], "mode": "tab", "gateTicketId": ticket.id,
    }, headers=staff).get_json()
    assert order["checkinId"] == session.id and order["customerId"] == customer.id
    tab = client.get(f"/api/pos/tabs?checkinId={session.id}", headers=staff).get_json()
    assert tab["total"] == 119.0
    # The gate operator neither reads POS tabs (the exit scan works the tab
    # warning out server-side, services.gate) nor sells.
    make_user("gate.op@fm.in", "gate_operator", firm.id)
    gate = headers(login(client, "gate.op@fm.in"))
    assert client.get(f"/api/pos/tabs?gateTicketId={ticket.id}", headers=gate).status_code == 403
    assert sell(client, gate, [{"productId": fries.id, "quantity": 1}],
                payments=[{"method": "cash", "amount": 119}]).status_code == 403


def test_session_from_another_family_is_refused(client, staff, firm):
    customer, child = make_family("9876500014")
    other, _ = make_family("9876500015", kid_name="Diya")
    session, _ = _playing(firm, customer, child)
    fries = product(firm, "CF-SN-001")
    res = client.post("/api/pos/orders", json={"items": [{"productId": fries.id, "quantity": 1}], "mode": "tab",
                                                "customerId": other.id, "checkinId": session.id}, headers=staff)
    assert res.status_code == 400


def test_cafe_staff_sells_but_cannot_edit_prices(client, firm):
    make_user("cafe@fm.in", "cafe_staff", firm.id)
    cafe = headers(login(client, "cafe@fm.in"))
    pizza = product(firm, "CF-PZ-001")
    assert sell(client, cafe, [{"productId": pizza.id, "quantity": 1}]).status_code == 201
    assert client.patch(f"/api/pos/products/{pizza.id}", json={"price": 1}, headers=cafe).status_code == 403
    # but can receive stock
    res = client.post("/api/pos/stock", json={"productId": pizza.id, "type": "purchase", "quantity": 10}, headers=cafe)
    assert res.status_code == 201


def test_manager_catalogue_edits_are_validated_and_audited(client, manager, firm):
    from app.fm_models import AuditLog
    cat = client.get("/api/pos/categories", headers=manager).get_json()[0]
    created = client.post("/api/pos/products", json={
        "name": "Mango Smoothie", "categoryId": cat["id"], "sku": "cf-bv-099", "price": 159, "gstRate": 5,
        "stockQty": 12, "emoji": "🥭",
    }, headers=manager)
    assert created.status_code == 201, created.get_json()
    assert created.get_json()["sku"] == "CF-BV-099" and created.get_json()["stockQty"] == 12
    dup = client.post("/api/pos/products", json={"name": "Dup", "categoryId": cat["id"], "sku": "CF-BV-099",
                                                 "price": 1}, headers=manager)
    assert dup.status_code == 409
    bad_gst = client.patch(f"/api/pos/products/{created.get_json()['id']}", json={"gstRate": 7}, headers=manager)
    assert bad_gst.status_code == 400
    client.patch(f"/api/pos/products/{created.get_json()['id']}", json={"price": 169}, headers=manager)
    assert AuditLog.query.filter_by(action="product.price_change").count() == 1


def test_adjustment_needs_reason_and_cannot_go_negative(client, manager, firm):
    glow = product(firm, "RT-TY-004")
    assert client.post("/api/pos/stock", json={"productId": glow.id, "type": "adjustment", "quantity": -1},
                       headers=manager).status_code == 400
    assert client.post("/api/pos/stock", json={"productId": glow.id, "type": "adjustment", "quantity": -999,
                                               "note": "Damaged"}, headers=manager).status_code == 400
    ok = client.post("/api/pos/stock", json={"productId": glow.id, "type": "adjustment", "quantity": -1,
                                             "note": "Damaged"}, headers=manager)
    assert ok.status_code == 201


def test_receipt_and_summary(client, staff, firm):
    pizza = product(firm, "CF-PZ-001")
    toy = product(firm, "RT-TY-001")
    order = sell(client, staff, [{"productId": pizza.id, "quantity": 1}, {"productId": toy.id, "quantity": 1}]).get_json()
    assert order["channel"] == "mixed"
    html = client.get(f"/api/pos/orders/{order['id']}/receipt.html", headers=staff).get_data(as_text=True)
    assert order["orderNumber"] in html and "TAX INVOICE" in html and "Funkey Monkey" in html
    summary = client.get("/api/pos/summary", headers=staff).get_json()
    assert summary["cafeSales"] == 249.0 and summary["retailSales"] == 699.0
    assert summary["collected"] == 948.0


def test_pos_pages_render(client):
    assert client.get("/admin/pos").status_code == 200
    assert client.get("/admin/products").status_code == 200
