"""Phase 3 of the proposal: payments and bills.

UPI QR for the exact amount (the branch's HDFC merchant UPI ID), split and
card payments at the Ticket Counter, card slip references, and café /
merchandise billed separately (own series, one kind per bill, table number)."""
from app.extensions import db
from app.fm_models import Payment, PosOrder, Product, ProductCategory, TicketOrder
from tests.test_fm_gate import fkm, manager, pass_id, staff  # noqa: F401 (fixtures)


def sale(**extra):
    return {"phone": "9876543210", "parentName": "Rahul Sharma", "kids": [{"name": "Aarav"}], **extra}


# ── UPI QR ──────────────────────────────────────────────────────────────

def test_upi_qr_needs_the_branch_upi_id(client, staff, manager, fkm):
    assert client.get("/api/payments/upi-qr?amount=500", headers=staff).get_json()["configured"] is False
    bad = client.patch("/api/fm/settings", json={"upiVpa": "not a upi id"}, headers=manager)
    assert bad.status_code == 400
    ok = client.patch("/api/fm/settings", json={"upiVpa": "funkeymonkey@hdfcbank", "upiPayeeName": "Funkey Monkey"},
                      headers=manager)
    assert ok.status_code == 200, ok.get_json()
    qr = client.get("/api/payments/upi-qr?amount=499.5&note=Play tickets", headers=staff).get_json()
    assert qr["configured"] and qr["svg"].startswith("<?xml") or "<svg" in qr["svg"]
    assert qr["payload"] == "upi://pay?pa=funkeymonkey@hdfcbank&pn=Funkey%20Monkey&am=499.50&cu=INR&tn=Play%20tickets"
    assert client.get("/api/payments/upi-qr?amount=0", headers=staff).status_code == 400


# ── Ticket Counter: split and card ──────────────────────────────────────

def test_a_ticket_sale_split_across_methods(client, staff, fkm):
    body = sale(ticketTypeId=pass_id(fkm), payments=[])
    total = client.post("/api/tickets/quote", json={"ticketTypeId": body["ticketTypeId"], "kidsCount": 1},
                        headers=staff).get_json()["total"]
    body["payments"] = [{"method": "cash", "amount": 100}, {"method": "upi", "amount": total - 150},
                        {"method": "card", "amount": 50, "reference": "SLIP-7781"}]
    res = client.post("/api/tickets/orders", json=body, headers=staff)
    assert res.status_code == 201, res.get_json()
    order = TicketOrder.query.one()
    assert order.payment_method == "split"
    rows = Payment.query.filter_by(source_type="ticket_order", source_id=order.id).order_by(Payment.id).all()
    assert [(r.method, float(r.amount)) for r in rows] == [("cash", 100), ("upi", total - 150), ("card", 50)]
    assert rows[2].note == "Card slip SLIP-7781"


def test_split_amounts_must_add_up(client, staff, fkm):
    res = client.post("/api/tickets/orders", json=sale(ticketTypeId=pass_id(fkm),
                                                       payments=[{"method": "cash", "amount": 1}]), headers=staff)
    assert res.status_code == 400 and "add up" in res.get_json()["error"]


def test_a_card_sale_keeps_its_slip_reference(client, staff, fkm):
    res = client.post("/api/tickets/orders", json=sale(ticketTypeId=pass_id(fkm), paymentMethod="card",
                                                       cardReference="4321"), headers=staff)
    assert res.status_code == 201, res.get_json()
    assert Payment.query.filter_by(source_type="ticket_order").one().note == "Card slip 4321"


# ── Café and merchandise billed separately ──────────────────────────────

def products(fkm):
    cafe = ProductCategory(firm_id=fkm.id, name="Drinks", kind="cafe")
    shop = ProductCategory(firm_id=fkm.id, name="Merchandise", kind="retail")
    db.session.add_all([cafe, shop])
    db.session.flush()
    juice = Product(firm_id=fkm.id, category_id=cafe.id, name="Juice", sku="T-JUICE", price=99, gst_rate=5, track_stock=False)
    socks = Product(firm_id=fkm.id, category_id=shop.id, name="Grip socks", sku="T-SOCKS", price=60, gst_rate=12, track_stock=False)
    db.session.add_all([juice, socks])
    db.session.commit()
    return juice, socks


def pos_sale(client, auth, items, **extra):
    total = sum(price * qty for _, price, qty in items)
    return client.post("/api/pos/orders", json={
        "mode": "pay", "items": [{"productId": pid, "quantity": qty} for pid, _, qty in items],
        "payments": [{"method": "cash", "amount": total}], **extra}, headers=auth)


def test_separate_bills_numbering_and_no_mixing(client, staff, manager, fkm):
    juice, socks = products(fkm)
    client.patch("/api/fm/settings", json={"separateBills": True}, headers=manager)
    mixed = pos_sale(client, staff, [(juice.id, 99, 1), (socks.id, 60, 1)])
    assert mixed.status_code == 400 and "separately" in mixed.get_json()["error"]
    cafe = pos_sale(client, staff, [(juice.id, 99, 2)], tableNumber="7")
    assert cafe.status_code == 201, cafe.get_json()
    shop = pos_sale(client, staff, [(socks.id, 60, 1)])
    numbers = {o.channel: o.order_number for o in PosOrder.query.all()}
    assert numbers["cafe"].startswith(f"CAF-{fkm.code}-") and numbers["retail"].startswith(f"MER-{fkm.code}-")
    assert cafe.get_json()["tableNumber"] == "7" and shop.status_code == 201
    assert pos_sale(client, staff, [(juice.id, 99, 1)], tableNumber="<7>").status_code == 400


def test_without_separate_bills_mixed_orders_still_work(client, staff, fkm):
    juice, socks = products(fkm)
    res = pos_sale(client, staff, [(juice.id, 99, 1), (socks.id, 60, 1)])
    assert res.status_code == 201 and res.get_json()["orderNumber"].startswith("INV-")


def test_a_pos_card_payment_keeps_its_slip(client, staff, fkm):
    juice, _ = products(fkm)
    res = client.post("/api/pos/orders", json={"mode": "pay", "items": [{"productId": juice.id, "quantity": 1}],
                                               "payments": [{"method": "card", "amount": 99, "reference": "AB12"}]},
                      headers=staff)
    assert res.status_code == 201, res.get_json()
    assert Payment.query.filter_by(source_type="pos_order").one().note == "Card slip AB12"
