"""QA run, Nov 2026 -- café & retail POS, refunds, ledger and money fixes.

One test (or a few) per QA bug id; each fails on the code before the fix.
"""
from datetime import date

import pytest

from app.extensions import db
from app.fm_models import AuditLog, Payment, PosOrder, PosRefundLine, StockMovement
from app.services import ledger
from app.services.fm_common import gst_breakdown
from tests.conftest import headers, login, make_family, make_user
from tests.test_fm_pos import product, revenue, sell

from tests.test_fm_gate import SIG  # noqa: E402  a real signature with ink


@pytest.fixture
def firm(firms):
    return firms[0]


@pytest.fixture
def staff(client, firm):
    make_user("qa.staff@fm.in", "staff", firm.id)
    return headers(login(client, "qa.staff@fm.in"))


@pytest.fixture
def manager(client, firm):
    make_user("qa.manager@fm.in", "manager", firm.id)
    return headers(login(client, "qa.manager@fm.in"))


def refund(client, auth, order_id, **body):
    body.setdefault("method", "card")
    body.setdefault("reason", "QA")
    return client.post(f"/api/pos/orders/{order_id}/refund", json=body, headers=auth)


def line_of(order, sku_name):
    return next(line for line in order["lines"] if line["name"] == sku_name)


def by_module(rows):
    return ledger.totals(rows)["byModule"]


# ───────────────────── QA-01: refunds booked to the right module ─────────────────────

def test_qa01_item_refund_is_booked_to_the_module_of_the_item(client, staff, manager, firm):
    pizza, toy = product(firm, "CF-PZ-001"), product(firm, "RT-TY-001")  # 249 café, 699 retail
    order = sell(client, staff, [{"productId": pizza.id, "quantity": 1}, {"productId": toy.id, "quantity": 1}],
                 payments=[{"method": "card", "amount": 948}]).get_json()
    res = refund(client, manager, order["id"], lines=[{"lineId": line_of(order, toy.name)["id"], "quantity": 1}])
    assert res.status_code == 200, res.get_json()

    # Transactions: the refund is one retail line of −699; café untouched.
    tx = client.get("/api/fm/transactions", headers=manager).get_json()
    refunds = [r for r in tx["rows"] if r["kind"] == "refund"]
    assert [(r["module"], r["amount"]) for r in refunds] == [("retail", -699.0)]
    assert tx["totals"]["byModule"]["cafe"] == 249.0 and tx["totals"]["byModule"]["retail"] == 0.0
    # Overview (tiles + by-module), Reports and the family ledger say the same.
    ov = client.get("/api/fm/overview", headers=manager).get_json()
    assert ov["revenue"]["byModule"]["cafe"] == 249.0 and ov["revenue"]["byModule"]["retail"] == 0.0
    assert ov["cafeSales"] == 249.0 and ov["retailSales"] == 0.0
    assert ov["chart"]["series"]["retail"][-1] == 0.0 and ov["chart"]["series"]["cafe"][-1] == 249.0
    rp = client.get("/api/fm/reports", headers=manager).get_json()
    assert rp["totals"]["byModule"]["retail"] == 0.0 and rp["cafeSales"] == 249.0 and rp["retailSales"] == 0.0
    assert rp["refunds"][0]["module"] == "retail"


def test_qa01_amount_refund_without_items_keeps_the_order_split(client, staff, manager, firm):
    pizza, toy = product(firm, "CF-PZ-001"), product(firm, "RT-TY-001")
    order = sell(client, staff, [{"productId": pizza.id, "quantity": 1}, {"productId": toy.id, "quantity": 1}]).get_json()
    assert refund(client, manager, order["id"], amount=94.8).status_code == 200
    refunds = [r for r in ledger.entries(firm.id) if r["kind"] == "refund"]
    assert sorted((r["module"], r["amount"]) for r in refunds) == [("cafe", -24.9), ("retail", -69.9)]


def test_qa01_family_ledger_books_item_refund_to_retail(client, staff, manager, firm):
    customer, _ = make_family("9876500101")
    pizza, toy = product(firm, "CF-PZ-001"), product(firm, "RT-TY-001")
    order = sell(client, staff, [{"productId": pizza.id, "quantity": 1}, {"productId": toy.id, "quantity": 1}],
                 customerId=customer.id).get_json()
    refund(client, manager, order["id"], lines=[{"lineId": line_of(order, toy.name)["id"], "quantity": 1}])
    profile = client.get(f"/api/fm/families/{customer.id}", headers=manager).get_json()
    assert [(r["module"], r["amount"]) for r in profile["ledger"] if r["kind"] == "refund"] == [("retail", -699.0)]
    assert profile["totals"]["net"] == 249.0


# ───────────────────── QA-04: a line is refunded (and restocked) once ─────────────────────

def test_qa04_same_line_cannot_be_refunded_twice(client, staff, manager, firm):
    toy, gun = product(firm, "RT-TY-001"), product(firm, "RT-TY-002")
    toy_stock = toy.stock_qty
    order = sell(client, staff, [{"productId": toy.id, "quantity": 1}, {"productId": gun.id, "quantity": 1}]).get_json()
    toy_line = line_of(order, toy.name)
    first = refund(client, manager, order["id"], lines=[{"lineId": toy_line["id"], "quantity": 1}], restock=True)
    assert first.status_code == 200 and first.get_json()["status"] == "partially_refunded"
    again = refund(client, manager, order["id"], lines=[{"lineId": toy_line["id"], "quantity": 1}], restock=True)
    assert again.status_code == 409 and "already been refunded" in again.get_json()["error"]
    db.session.expire_all()
    assert product(firm, "RT-TY-001").stock_qty == toy_stock          # sold 1, back 1 -- not 2
    order_row = db.session.get(PosOrder, order["id"])
    assert order_row.status == "partially_refunded"                    # the gun was never returned
    assert revenue(firm) == 399.0


def test_qa04_partial_then_full_restocks_each_unit_once(client, staff, manager, firm):
    shake = product(firm, "CF-BV-002")  # 149, tracked
    before = shake.stock_qty
    order = sell(client, staff, [{"productId": shake.id, "quantity": 2}]).get_json()
    line = order["lines"][0]
    part = refund(client, manager, order["id"], lines=[{"lineId": line["id"], "quantity": 1}], restock=True)
    assert part.get_json()["lines"][0]["refundedQty"] == 1
    too_many = refund(client, manager, order["id"], lines=[{"lineId": line["id"], "quantity": 2}])
    assert too_many.status_code == 409 and "Only 1" in too_many.get_json()["error"]
    full = refund(client, manager, order["id"], full=True, restock=True)
    assert full.status_code == 200 and full.get_json()["status"] == "refunded"
    assert full.get_json()["refunded"] == 149.0
    db.session.expire_all()
    assert product(firm, "CF-BV-002").stock_qty == before              # 2 sold, 2 back -- not 3
    assert sum(m.delta for m in StockMovement.query.filter_by(product_id=shake.id, reason="refund")) == 2
    assert revenue(firm) == 0.0
    assert refund(client, manager, order["id"], full=True).status_code == 409


def test_qa04_odd_split_line_refunds_add_up_to_the_line(client, staff, manager, firm):
    shake = product(firm, "CF-BV-002")
    order = sell(client, manager, [{"productId": shake.id, "quantity": 3}],
                 discount={"type": "amount", "value": 47}, discountReason="QA").get_json()  # line 400 for 3
    line = order["lines"][0]
    amounts = [refund(client, manager, order["id"], lines=[{"lineId": line["id"], "quantity": 1}]).get_json()["refunded"]
               for _ in range(3)]
    assert round(sum(amounts), 2) == line["lineTotal"] == 400.0
    assert db.session.get(PosOrder, order["id"]).status == "refunded"


# ───────────────────── QA-43: money edge cases (POS) ─────────────────────

def test_qa43_refund_above_what_is_left_is_refused_not_capped(client, staff, manager, firm):
    shake = product(firm, "CF-BV-002")
    order = sell(client, staff, [{"productId": shake.id, "quantity": 1}]).get_json()
    over = refund(client, manager, order["id"], amount=500)
    assert over.status_code == 400 and "Only Rs. 149" in over.get_json()["error"]
    assert Payment.query.filter_by(kind="refund").count() == 0
    assert refund(client, manager, order["id"], amount=100).status_code == 200
    over = refund(client, manager, order["id"], amount=50)
    assert over.status_code == 400 and "Only Rs. 49" in over.get_json()["error"]
    assert refund(client, manager, order["id"], amount=49).get_json()["status"] == "refunded"


def test_qa43_fully_discounted_bill_completes_without_a_payment(client, manager, firm):
    pizza = product(firm, "CF-PZ-001")
    items = [{"productId": pizza.id, "quantity": 1}]
    free = {"type": "percent", "value": 100}
    for payments in ([], [{"method": "cash", "amount": 0}]):
        res = client.post("/api/pos/orders", json={"items": items, "mode": "pay", "discount": free,
                                                    "discountReason": "Birthday kid", "payments": payments},
                          headers=manager)
        assert res.status_code == 201, res.get_json()
        assert res.get_json()["total"] == 0.0 and res.get_json()["status"] == "paid"
        assert res.get_json()["payments"] == []
    money_sent = client.post("/api/pos/orders", json={"items": items, "mode": "pay", "discount": free,
                                                       "discountReason": "x",
                                                       "payments": [{"method": "cash", "amount": 10}]},
                             headers=manager)
    assert money_sent.status_code == 400
    assert revenue(firm) == 0.0
    # Nothing was paid, so nothing can be refunded.
    order = PosOrder.query.filter_by(status="paid").first()
    assert refund(client, manager, order.id, full=True).status_code == 409


def test_qa43_cgst_and_sgst_are_equal_halves(client, staff, firm):
    row = gst_breakdown([(699, 12)])["rows"][0]           # GST 74.89 → two halves of 37.45
    assert row["cgst"] == row["sgst"] == 37.45
    # The row adds up: taxable + CGST + SGST is the price.
    assert row["tax"] == 74.90 and row["taxable"] == 624.10
    assert round(row["taxable"] + row["cgst"] + row["sgst"], 2) == 699
    even = gst_breakdown([(118, 18), (236, 18)])["rows"][0]
    assert even["cgst"] == even["sgst"] == 27.0
    toy = product(firm, "RT-TY-001")
    order = sell(client, staff, [{"productId": toy.id, "quantity": 1}]).get_json()
    assert order["gst"]["rows"][0]["cgst"] == order["gst"]["rows"][0]["sgst"] == 37.45
    html = client.get(f"/api/pos/orders/{order['id']}/receipt.html", headers=staff).get_data(as_text=True)
    assert "37.44" not in html and html.count("37.45") == 2


# ───────────────────── QA-05: family's combined bill ─────────────────────

def test_qa05_combined_bill_counts_discount_once_and_drops_refunded_items(client, staff, manager, firm):
    customer, _ = make_family("9876500102")
    farmhouse, toy, juice = product(firm, "CF-PZ-002"), product(firm, "RT-TY-001"), product(firm, "CF-BV-001")
    discounted = sell(client, staff, [{"productId": farmhouse.id, "quantity": 1}], customerId=customer.id,
                      discount={"type": "percent", "value": 10}, discountReason="Regular").get_json()
    assert discounted["total"] == 269.1
    mixed = sell(client, staff, [{"productId": juice.id, "quantity": 2}, {"productId": toy.id, "quantity": 1}],
                 customerId=customer.id).get_json()
    refund(client, manager, mixed["id"], lines=[{"lineId": line_of(mixed, toy.name)["id"], "quantity": 1}])
    tab = client.post("/api/pos/orders", json={
        "items": [{"productId": juice.id, "quantity": 1}], "mode": "tab", "customerId": customer.id,
        "discount": {"type": "amount", "value": 9}, "discountReason": "Regular"}, headers=staff).get_json()
    assert tab["total"] == 90.0

    today = client.get(f"/api/fm/families/{customer.id}", headers=manager).get_json()["today"]
    labels = [i["label"] for i in today["items"]]
    assert "Discount" not in labels and not any(toy.name in label for label in labels)
    assert today["total"] == round(269.1 + 198 + 90, 2)     # what was actually charged, net of the refund
    assert today["owed"] == 90.0                            # the tab's own total
    paid = round(sum(float(p.amount) * (1 if p.kind == "payment" else -1)
                     for p in Payment.query.filter_by(customer_id=customer.id)), 2)
    assert today["total"] == round(paid + today["owed"], 2)


def test_qa05_goodwill_refund_shows_on_the_combined_bill(client, staff, manager, firm):
    customer, _ = make_family("9876500103")
    pizza = product(firm, "CF-PZ-001")
    order = sell(client, staff, [{"productId": pizza.id, "quantity": 1}], customerId=customer.id).get_json()
    refund(client, manager, order["id"], amount=49)
    today = client.get(f"/api/fm/families/{customer.id}", headers=manager).get_json()["today"]
    assert [i["amount"] for i in today["items"]] == [249.0, -49.0] and today["total"] == 200.0


# ───────────────────── QA-40: family waiver follows the active version ─────────────────────

def test_qa40_family_profile_needs_the_active_waiver_version(client, manager, firm):
    signed = client.post("/api/public/waivers", json={
        "parentName": "Rahul Sharma", "phone": "9876500104", "children": ["Aarav"],
        "emergencyName": "Priya Sharma", "emergencyPhone": "9123456780", "acceptedTerms": True,
        "acceptedSafety": True, "signature": SIG})
    assert signed.status_code == 201, signed.get_json()
    customer_id = signed.get_json().get("customerId") or \
        client.get("/api/fm/families?q=9876500104", headers=manager).get_json()[0]["id"]
    profile = client.get(f"/api/fm/families/{customer_id}", headers=manager).get_json()
    assert profile["waiverValid"] is True
    published = client.post("/api/waivers/versions", json={"title": "Waiver v2", "body": "New rules. " * 10},
                            headers=manager)
    assert published.status_code == 201
    profile = client.get(f"/api/fm/families/{customer_id}", headers=manager).get_json()
    assert profile["waiverValid"] is False
    assert profile["waiverSignedOlderVersion"] is True and profile["waiverActiveVersion"] == 2


# ───────────────────── QA-06: deactivated product scanned ─────────────────────

def test_qa06_scanning_a_product_taken_off_sale_says_so(client, staff, manager, firm):
    pizza = product(firm, "CF-PZ-001")
    assert client.patch(f"/api/pos/products/{pizza.id}", json={"active": False}, headers=manager).status_code == 200
    for url in (f"/api/pos/resolve?code={pizza.barcode}", "/api/pos/resolve?code=cf-pz-001",
                f"/api/pos/products/lookup?code={pizza.barcode}"):
        res = client.get(url, headers=staff)
        assert res.status_code == 409, url
        assert "not on sale" in res.get_json()["error"]
    # A till that still shows it (catalogue loaded earlier) is told to reload.
    stale = sell(client, staff, [{"productId": pizza.id, "quantity": 1}], payments=[{"method": "cash", "amount": 249}])
    assert stale.status_code == 400 and stale.get_json()["code"] == "prices_changed"
    assert "not on sale" in stale.get_json()["error"]


def test_qa06_active_product_wins_over_an_old_clash(client, staff, firm):
    # Data from before the clash check: an inactive product's barcode is an
    # active product's SKU. The scan must ring up the product on sale.
    toy, gun = product(firm, "RT-TY-001"), product(firm, "RT-TY-002")
    toy.active = False
    toy.barcode = gun.sku
    db.session.commit()
    res = client.get(f"/api/pos/resolve?code={gun.sku}", headers=staff).get_json()
    assert res["type"] == "product" and res["product"]["id"] == gun.id


# ───────────────────── QA-23: stock-in by café / retail staff ─────────────────────

def test_qa23_counter_staff_stock_only_their_department_and_not_cost_price(client, manager, firm):
    make_user("qa.cafe@fm.in", "cafe_staff", firm.id)
    make_user("qa.shop@fm.in", "retail_staff", firm.id)
    cafe, shop = headers(login(client, "qa.cafe@fm.in")), headers(login(client, "qa.shop@fm.in"))
    toy, pizza = product(firm, "RT-TY-001"), product(firm, "CF-PZ-001")
    toy_cost, pizza_cost = float(toy.cost_price), float(pizza.cost_price)

    other = client.post("/api/pos/stock", json={"productId": toy.id, "type": "purchase", "quantity": 1,
                                                "unitCost": 1}, headers=cafe)
    assert other.status_code == 403 and "café products" in other.get_json()["error"]
    assert client.post("/api/pos/stock", json={"productId": toy.id, "type": "adjustment", "quantity": -1,
                                               "note": "Damaged"}, headers=cafe).status_code == 403
    assert client.post("/api/pos/stock", json={"productId": pizza.id, "type": "adjustment", "quantity": -1,
                                               "note": "Dropped"}, headers=shop).status_code == 403

    own = client.post("/api/pos/stock", json={"productId": pizza.id, "type": "purchase", "quantity": 5,
                                              "unitCost": 1}, headers=cafe)
    assert own.status_code == 201
    assert own.get_json()["movement"]["unitCost"] == 1.0          # kept with the entry
    assert client.post("/api/pos/stock", json={"productId": toy.id, "type": "purchase", "quantity": 2,
                                               "unitCost": 1}, headers=shop).status_code == 201
    db.session.expire_all()
    assert float(product(firm, "CF-PZ-001").cost_price) == pizza_cost   # catalogue untouched
    assert float(product(firm, "RT-TY-001").cost_price) == toy_cost
    # A manager's purchase entry still updates the cost price.
    client.post("/api/pos/stock", json={"productId": toy.id, "type": "purchase", "quantity": 1, "unitCost": 300},
                headers=manager)
    db.session.expire_all()
    assert float(product(firm, "RT-TY-001").cost_price) == 300.0


# ───────────────────── QA-24: Overview and POS summary agree, net ─────────────────────

def test_qa24_overview_tiles_and_pos_summary_are_both_net_of_refunds(client, staff, manager, firm):
    pizza, toy, juice = product(firm, "CF-PZ-001"), product(firm, "RT-TY-001"), product(firm, "CF-BV-001")
    first = sell(client, staff, [{"productId": pizza.id, "quantity": 1}, {"productId": toy.id, "quantity": 1}]).get_json()
    second = sell(client, staff, [{"productId": juice.id, "quantity": 2}]).get_json()
    refund(client, manager, first["id"], lines=[{"lineId": line_of(first, pizza.name)["id"], "quantity": 1}])
    refund(client, manager, second["id"], full=True)
    summary = client.get("/api/pos/summary", headers=staff).get_json()
    ov = client.get("/api/fm/overview", headers=manager).get_json()
    rp = client.get("/api/fm/reports", headers=manager).get_json()
    assert (summary["cafeSales"], summary["retailSales"]) == (0.0, 699.0)
    assert (ov["cafeSales"], ov["retailSales"]) == (0.0, 699.0)
    assert (rp["cafeSales"], rp["retailSales"]) == (0.0, 699.0)
    assert summary["collected"] == ov["revenue"]["net"] == 699.0
    # Reports' product table is net of items returned too.
    assert {p["name"]: (p["qty"], p["revenue"]) for p in rp["products"]} == {toy.name: (1, 699.0)}


# ───────────────────── QA-29: barcode vs SKU clash ─────────────────────

def test_qa29_barcode_may_not_be_another_products_sku(client, manager, firm):
    cat = client.get("/api/pos/categories", headers=manager).get_json()[0]
    pizza, toy = product(firm, "CF-PZ-001"), product(firm, "RT-TY-001")
    new = client.post("/api/pos/products", json={"name": "Clash", "categoryId": cat["id"], "sku": "QA-001",
                                                 "barcode": "rt-ty-001", "price": 10}, headers=manager)
    assert new.status_code == 409 and toy.name in new.get_json()["error"]
    edit = client.patch(f"/api/pos/products/{pizza.id}", json={"barcode": toy.sku}, headers=manager)
    assert edit.status_code == 409
    # And the other way: a SKU that is another product's barcode.
    sku_clash = client.post("/api/pos/products", json={"name": "Clash", "categoryId": cat["id"],
                                                       "sku": pizza.barcode, "price": 10}, headers=manager)
    assert sku_clash.status_code == 409 and pizza.name in sku_clash.get_json()["error"]
    rename = client.patch(f"/api/pos/products/{toy.id}", json={"sku": pizza.barcode}, headers=manager)
    assert rename.status_code == 409
    # A product's own barcode may equal its own SKU.
    own = client.patch(f"/api/pos/products/{toy.id}", json={"barcode": toy.sku}, headers=manager)
    assert own.status_code == 200


# ───────────────────── QA-33: receipt ─────────────────────

def test_qa33_receipt_is_80mm_and_items_add_up_to_the_subtotal(client, staff, firm):
    farmhouse, juice = product(firm, "CF-PZ-002"), product(firm, "CF-BV-001")
    order = sell(client, staff, [{"productId": farmhouse.id, "quantity": 1}, {"productId": juice.id, "quantity": 2}],
                 discount={"type": "percent", "value": 10}, discountReason="Regular").get_json()
    html = client.get(f"/api/pos/orders/{order['id']}/receipt.html", headers=staff).get_data(as_text=True)
    assert "80mm auto" not in html and "size: 80mm 297mm" in html
    # Items at list price (299.00 and 198.00) add up to the subtotal 497.00.
    assert "<td class=\"r\">299.00</td>" in html and "<td class=\"r\">198.00</td>" in html
    assert order["subtotal"] == 497.0 and "-49.70" in html and "447.30" in html


# ───────────────────── QA-44: small report inconsistencies, stale till ─────────────────────

def test_qa44_families_list_spent_is_net_like_the_profile(client, staff, manager, firm):
    customer, _ = make_family("9876500105")
    toy = product(firm, "RT-TY-001")
    order = sell(client, staff, [{"productId": toy.id, "quantity": 1}], customerId=customer.id).get_json()
    refund(client, manager, order["id"], full=True)
    listed = client.get("/api/fm/families?q=9876500105", headers=manager).get_json()[0]
    profile = client.get(f"/api/fm/families/{customer.id}", headers=manager).get_json()
    assert listed["spent"] == profile["totals"]["net"] == 0.0


def test_qa44_inventory_totals_are_the_sum_of_the_rows(client, manager, firm):
    glow = product(firm, "RT-TY-004")
    client.patch(f"/api/pos/products/{glow.id}", json={"active": False}, headers=manager)
    report = client.get("/api/pos/inventory-report", headers=manager).get_json()
    rows = [r for r in report["rows"] if r["trackStock"]]
    assert any(not r["active"] for r in rows)
    assert report["totals"]["units"] == sum(r["stockQty"] for r in rows)
    assert report["totals"]["costValue"] == round(sum(r["costValue"] for r in rows), 2)
    assert report["totals"]["sellValue"] == round(sum(r["sellValue"] for r in rows), 2)


def test_qa44_a_price_change_since_the_till_loaded_is_reported(client, staff, manager, firm):
    sandwich = product(firm, "CF-SW-002")  # 139
    client.patch(f"/api/pos/products/{sandwich.id}", json={"price": 149}, headers=manager)
    stale = client.post("/api/pos/orders", json={
        "items": [{"productId": sandwich.id, "quantity": 1}], "mode": "pay", "expectedTotal": 139,
        "payments": [{"method": "cash", "amount": 139}]}, headers=staff)
    assert stale.status_code == 409
    assert stale.get_json()["code"] == "prices_changed" and "Rs. 149" in stale.get_json()["error"]
    tab = client.post("/api/pos/orders", json={
        "items": [{"productId": sandwich.id, "quantity": 1}], "mode": "tab", "expectedTotal": 139,
        "customerId": make_family("9876500106")[0].id}, headers=staff)
    assert tab.status_code == 409
    assert PosOrder.query.count() == 0
    fresh = client.post("/api/pos/orders", json={
        "items": [{"productId": sandwich.id, "quantity": 1}], "mode": "pay", "expectedTotal": 149,
        "payments": [{"method": "cash", "amount": 149}]}, headers=staff)
    assert fresh.status_code == 201


# ───────────────────── QA-19: gate operator and POS money ─────────────────────

def test_qa19_gate_operator_cannot_read_pos_orders_or_takings(client, staff, firm):
    make_user("qa.gate@fm.in", "gate_operator", firm.id)
    make_user("qa.accounts@fm.in", "accountant", firm.id)
    gate, accounts = headers(login(client, "qa.gate@fm.in")), headers(login(client, "qa.accounts@fm.in"))
    pizza = product(firm, "CF-PZ-001")
    order = sell(client, staff, [{"productId": pizza.id, "quantity": 1}]).get_json()
    urls = ["/api/pos/orders", "/api/pos/summary", "/api/pos/tabs", f"/api/pos/orders/{order['id']}",
            f"/api/pos/orders/{order['id']}/receipt.html"]
    for url in urls:
        assert client.get(url, headers=gate).status_code == 403, url
        assert client.get(url, headers=accounts).status_code == 200, url   # finance oversight stays


# ───────────────────── QA-41: bad query values ─────────────────────

def test_qa41_out_of_range_dates_are_a_400_not_a_500(client, staff):
    for url in ("/api/pos/orders?date=0001-01-01", "/api/pos/summary?date=9999-12-31",
                "/api/pos/orders?date=2026-02-30", "/api/pos/summary?date=abc"):
        res = client.get(url, headers=staff)
        assert res.status_code == 400, url
        assert res.get_json()["error"]
    assert client.get("/api/pos/summary?date=2026-11-13", headers=staff).status_code == 200
    assert client.get("/api/pos/tabs?customerId=abc", headers=staff).status_code == 400
    assert ledger.parse_day("0001-01-01")[0] is None and ledger.parse_day("2026-11-13")[0] == date(2026, 11, 13)
    with pytest.raises(ValueError):
        ledger.ist_bounds(date(1, 1, 1), date(1, 1, 1))


def test_refund_records_lines_and_audit(client, staff, manager, firm):
    """The refund rows behind QA-01/QA-04: one per line, linked to the payment."""
    toy = product(firm, "RT-TY-001")
    order = sell(client, staff, [{"productId": toy.id, "quantity": 1}]).get_json()
    refund(client, manager, order["id"], lines=[{"lineId": order["lines"][0]["id"], "quantity": 1}])
    row = PosRefundLine.query.one()
    pay = Payment.query.filter_by(kind="refund").one()
    assert (row.payment_id, row.kind, row.quantity, float(row.amount), row.restocked) == (pay.id, "retail", 1, 699.0, True)
    assert AuditLog.query.filter_by(action="pos.refund").count() == 1
