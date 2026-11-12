"""Cash + UPI: a parent paying part of a bill in cash and the rest by UPI.

Offered wherever a payment method is asked — the check-in bill, the extension
fee and a package sale — and counted part to each drawer everywhere money is
reported: the Daily Summary, the monthly report, the invoice, the receipt and
the package totals. Only the UPI part is stored (services.payments); the cash
part is the rest, so the two can never stop adding up to the bill.
"""
import pytest

from app.extensions import db
from app.models import CheckinSession, Child, Invoice
from conftest import headers, login, make_family, make_user
from test_offline_sync import act, checkin_payload, uid, visit
from test_session_money import EXTENSION, PLAN_30, PLAN_60
from test_socks_line_item import receipt_text


@pytest.fixture
def admin(client):
    make_user("admin@fkm.in", "super_admin", None)
    return login(client, "admin@fkm.in")


def summary(client, auth):
    response = client.get("/api/dashboard/manager-summary", headers=auth)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def check_in(client, auth, phone="9000000001", duration=30, kids=1, **payment):
    customer, child = make_family(phone)
    ids = [child.id]
    for n in range(1, kids):
        sibling = Child(parent_id=customer.id, name=f"Kid {n}", gender="Female")
        db.session.add(sibling)
        db.session.commit()
        ids.append(sibling.id)
    body = {"customerId": customer.id, "childIds": ids, "plannedDuration": duration, **payment}
    return client.post("/api/checkins", json=body, headers=auth)


# ------------------------------------------------------------------ check-in ---

def test_a_bill_can_be_paid_part_cash_part_upi(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response = check_in(client, auth, paymentMethod="split", upiAmount=100)
    assert response.status_code == 201, response.get_json()
    row = response.get_json()[0]
    assert row["paymentMethod"] == "split"
    assert row["cashAmount"] == PLAN_30 - 100
    assert row["upiAmount"] == 100


@pytest.mark.parametrize("upi", [None, 0, -5, PLAN_30, PLAN_30 + 1, "abc"])
def test_a_split_needs_two_real_parts_that_fit_the_bill(client, firms, admin, upi):
    """Nothing by UPI is a cash bill, everything by UPI is a UPI bill — a
    split that is really one of those (or more than the bill) is refused,
    and nothing is checked in."""
    auth = headers(admin, firms[0].id)
    payment = {"paymentMethod": "split"}
    if upi is not None:
        payment["upiAmount"] = upi
    response = check_in(client, auth, **payment)
    assert response.status_code == 400
    assert CheckinSession.query.count() == 0


def test_an_unknown_method_is_still_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    assert check_in(client, auth, paymentMethod="card").status_code == 400


def test_a_family_bill_spreads_its_upi_part_over_the_kids(client, firms, admin):
    """Two kids, one bill: the UPI part is checked against the whole bill and
    each kid's row carries a share that fits inside its own amount."""
    auth = headers(admin, firms[0].id)
    upi = PLAN_30 + 50
    response = check_in(client, auth, kids=2, paymentMethod="split", upiAmount=upi)
    assert response.status_code == 201, response.get_json()
    rows = response.get_json()
    assert [r["upiAmount"] for r in rows] == [PLAN_30, 50]
    assert sum(r["cashAmount"] for r in rows) == 2 * PLAN_30 - upi


def test_the_days_books_count_each_part_in_its_own_drawer(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000001", paymentMethod="split", upiAmount=100)
    check_in(client, auth, "9000000002", paymentMethod="cash")
    check_in(client, auth, "9000000003", paymentMethod="upi")

    book = summary(client, auth)
    assert book["cashCollection"] == (PLAN_30 - 100) + PLAN_30
    assert book["upiCollection"] == 100 + PLAN_30
    assert book["totalCollection"] == book["totalRevenue"] == 3 * PLAN_30
    assert (book["kidsPaidCash"], book["kidsPaidUpi"], book["kidsPaidSplit"]) == (1, 1, 1)


def test_a_partial_refund_on_a_split_bill_comes_out_of_both_parts(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, duration=60, paymentMethod="split", upiAmount=PLAN_60 / 2).get_json()[0]
    response = client.post(
        f"/api/checkins/{row['id']}/cancel", json={"reason": "Emergency", "refundAmount": 100}, headers=auth,
    )
    assert response.status_code in (200, 201), response.get_json()

    book = summary(client, auth)
    assert book["totalRevenue"] == PLAN_60 - 100
    assert book["cashCollection"] == book["upiCollection"] == (PLAN_60 - 100) / 2


def test_the_receipt_and_invoice_show_both_parts(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, paymentMethod="split", upiAmount=100).get_json()[0]
    assert client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth).status_code == 200

    invoice = Invoice.query.filter_by(checkin_id=row["id"]).one().to_dict()
    assert invoice["paymentMethod"] == "split"
    assert (invoice["cashAmount"], invoice["upiAmount"]) == (PLAN_30 - 100, 100)

    pdf = client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth)
    assert pdf.status_code == 200
    assert f"Cash Rs. {PLAN_30 - 100} + UPI Rs. 100" in receipt_text(pdf.data)


def test_a_one_way_bill_reads_as_it_always_did(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, paymentMethod="upi").get_json()[0]
    assert (row["cashAmount"], row["upiAmount"]) == (0, PLAN_30)
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)
    pdf = client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth)
    assert "UPI" in receipt_text(pdf.data)


# ---------------------------------------------------------------- extension ---

def test_an_extension_fee_can_be_split_too(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, paymentMethod="cash").get_json()[0]
    response = client.patch(
        f"/api/checkins/{row['id']}/extend", json={"paymentMethod": "split", "upiAmount": 20}, headers=auth,
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["extensionPaymentMethod"] == "split"
    assert body["extensionUpiAmount"] == 20
    assert (body["cashAmount"], body["upiAmount"]) == (PLAN_30 + EXTENSION - 20, 20)

    book = summary(client, auth)
    assert book["upiCollection"] == 20
    assert book["cashCollection"] == PLAN_30 + EXTENSION - 20


def test_a_split_extension_must_fit_the_fee(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, paymentMethod="cash").get_json()[0]
    response = client.patch(
        f"/api/checkins/{row['id']}/extend", json={"paymentMethod": "split", "upiAmount": EXTENSION},
        headers=auth,
    )
    assert response.status_code == 400
    db.session.expire_all()
    assert db.session.get(CheckinSession, row["id"]).extended is False


# ------------------------------------------------------------------ package ---

def test_a_package_can_be_sold_part_cash_part_upi(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = client.post(
        "/api/packages/plans", json={"name": "Pass", "hours": 5, "price": 1000, "validityDays": 30}, headers=auth,
    ).get_json()
    customer, child = make_family("9100000001")
    response = client.post("/api/packages/purchases", json={
        "customerId": customer.id, "childId": child.id, "planId": plan["id"],
        "paymentMethod": "split", "upiAmount": 600,
    }, headers=auth)
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()
    assert (sale["cashAmount"], sale["upiAmount"]) == (400, 600)

    book = summary(client, auth)
    assert (book["packageSalesCash"], book["packageSalesUpi"]) == (400, 600)

    pdf = client.get(f"/api/packages/purchases/{sale['id']}/receipt.pdf", headers=auth)
    assert "Cash Rs. 400 + UPI Rs. 600" in receipt_text(pdf.data)


def test_a_package_split_must_fit_the_price(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = client.post(
        "/api/packages/plans", json={"name": "Pass", "hours": 5, "price": 1000, "validityDays": 30}, headers=auth,
    ).get_json()
    customer, child = make_family("9100000001")
    response = client.post("/api/packages/purchases", json={
        "customerId": customer.id, "childId": child.id, "planId": plan["id"],
        "paymentMethod": "split", "upiAmount": 1000,
    }, headers=auth)
    assert response.status_code == 400


# --------------------------------------------------------------------- sync ---

@pytest.fixture
def staff(client, firms):
    make_user("staff@x.in", "staff", firms[0].id, name="Desk")
    return headers(login(client, "staff@x.in"))


def test_an_offline_split_check_in_syncs_with_its_parts(client, firms, staff):
    customer, child = make_family("9200000001")
    vcid = uid()
    payload = checkin_payload(customer, [(child, vcid)], payment="split")
    payload["upiAmount"] = 120
    act(client, staff, "checkin", payload, expect=201)
    row = visit(vcid)
    assert row.payment_method == "split"
    assert float(row.upi_amount) == 120
    assert row.cash_upi == (PLAN_60 - 120, 120)


def test_an_offline_split_that_no_longer_fits_is_clamped_not_lost(client, firms, staff):
    """The money changed hands while offline, so the visit is kept: a UPI part
    bigger than what was collected is held to the bill rather than refused."""
    customer, child = make_family("9200000002")
    vcid = uid()
    payload = checkin_payload(customer, [(child, vcid)], payment="split")
    payload["upiAmount"] = 5000
    act(client, staff, "checkin", payload, expect=201)
    assert visit(vcid).cash_upi == (0, PLAN_60)


def test_an_offline_extension_can_be_split(client, firms, staff):
    customer, child = make_family("9200000003")
    vcid = uid()
    act(client, staff, "checkin", checkin_payload(customer, [(child, vcid)], minutes=30), expect=201)
    act(client, staff, "extend", {
        "visitClientId": vcid, "paymentMethod": "split", "upiAmount": 30,
        "collected": {"amount": EXTENSION},
    }, expect=200)
    row = visit(vcid)
    assert row.extension_payment_method == "split"
    assert row.cash_upi == (PLAN_30 + EXTENSION - 30, 30)
