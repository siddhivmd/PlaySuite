"""Socks sold alongside a booking.

The rules these pin down, in the order they matter:

  * A booking with no socks is byte-for-byte the behaviour that shipped before
    this feature existed. That is the whole risk of adding a column to a live
    billing table, so it is tested first and from several directions.
  * The socks money reaches every figure derived from a bill: the amount taken
    at check-in, the day's revenue and cash/UPI split, the invoice written at
    check-out, and the ceiling a refund may not exceed.
  * The price comes from the branch being billed, never from the client, and
    each zone prices independently.
  * What a parent was charged is frozen on the session. Re-pricing socks in
    Settings must never rewrite a bill that has already been paid.
"""
import pytest

from app.extensions import db
from app.models import Cancellation, CheckinSession, Invoice
from app.services.billing import MAX_SOCKS_QUANTITY
from conftest import headers, login, make_family, make_user

PLAN_30 = 30


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def socks_price(client, auth):
    return client.get("/api/system-config", headers=auth).get_json()["socksPrice"]


def check_in(client, auth, phone, socks=None, kid="Aarav", duration=PLAN_30):
    customer, child = make_family(phone, kid_name=kid)
    body = {
        "customerId": customer.id,
        "childIds": [child.id],
        "plannedDuration": duration,
        "paymentMethod": "cash",
    }
    if socks is not None:
        body["socksQuantity"] = socks
    response = client.post("/api/checkins", json=body, headers=auth)
    return response, customer, child


# ---------------------------------------------------------------- defaults


def test_every_zone_starts_at_thirty_rupees(client, firms, admin):
    """No one should have to visit Settings to start selling socks."""
    for firm in firms:
        auth = headers(admin, firm.id)
        assert socks_price(client, auth) == 30


def test_a_booking_that_sends_no_socks_field_is_unchanged(client, firms, admin):
    """The old clients -- an app build that predates this, a cached script --
    send no socksQuantity at all and must keep billing exactly as before."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000001", socks=None)
    assert response.status_code == 201
    row = response.get_json()[0]
    assert row["socksQuantity"] == 0
    assert row["socksAmount"] == 0
    assert row["paidAmount"] == row["baseAmount"] == 250


@pytest.mark.parametrize("quantity", [0, None, ""])
def test_no_socks_however_it_is_spelled(client, firms, admin, quantity):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "97000000%02d" % (abs(hash(str(quantity))) % 90 + 5), socks=quantity)
    assert response.status_code == 201, response.get_json()
    assert response.get_json()[0]["paidAmount"] == 250


# ---------------------------------------------------------------- the money


def test_socks_are_added_to_what_is_collected(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000002", socks=2)
    row = response.get_json()[0]
    assert row["socksQuantity"] == 2
    assert row["socksAmount"] == 60
    # 250 play + 2 x 30 socks. paidAmount is what analytics sums and what caps
    # a refund, so this is the number that has to be right.
    assert row["paidAmount"] == 310
    assert row["baseAmount"] == 250, "the play fee itself must not move"


def test_socks_reach_the_days_revenue_and_the_cash_split(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9700000003", socks=1)

    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    assert summary["totalRevenue"] == 280
    assert summary["cashCollection"] == 280
    assert summary["upiCollection"] == 0
    assert summary["totalCollection"] == 280
    assert summary["averageBillValue"] == 280


def test_socks_reach_the_invoice_written_at_checkout(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000004", socks=3)
    checkin_id = response.get_json()[0]["id"]

    checked_out = client.patch(f"/api/checkins/{checkin_id}", json={}, headers=auth)
    assert checked_out.status_code == 200
    assert checked_out.get_json()["totalAmount"] == 340  # 250 + 90

    invoice = Invoice.query.filter_by(checkin_id=checkin_id).one()
    assert float(invoice.amount) == 340

    listed = client.get("/api/invoices", headers=auth).get_json()
    assert [row["amount"] for row in listed] == [340]


def test_socks_and_an_extension_both_land_on_the_same_bill(client, firms, admin):
    """The two optional charges have to add up together, not replace each other."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000005", socks=1)
    checkin_id = response.get_json()[0]["id"]

    extended = client.patch(
        f"/api/checkins/{checkin_id}/extend", json={"paymentMethod": "upi"}, headers=auth
    )
    assert extended.status_code == 200
    # 250 play + 30 socks + 50 extension.
    assert extended.get_json()["paidAmount"] == 330

    checked_out = client.patch(f"/api/checkins/{checkin_id}", json={}, headers=auth)
    assert checked_out.get_json()["totalAmount"] == 330


def test_socks_are_never_refundable(client, firms, admin):
    """A pair of socks leaves on the kid's feet. There is nothing to give back,
    so the refund ceiling is the play fee alone — refunding the socks would hand
    over cash for goods the zone has already lost."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000006", socks=2)
    row = response.get_json()[0]
    checkin_id = row["id"]

    assert row["paidAmount"] == 310
    assert row["refundableAmount"] == 250, "the play fee, not the socks"

    # The old full-paid figure must now be refused outright.
    too_much = client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": "Emergency", "refundAmount": 310},
        headers=auth,
    )
    assert too_much.status_code == 400
    error = too_much.get_json()["error"]
    assert "250" in error and "not refundable" in error, error
    assert Cancellation.query.count() == 0, "nothing may be recorded when refused"

    # One rupee over the play fee is still too much.
    assert client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": "Emergency", "refundAmount": 251},
        headers=auth,
    ).status_code == 400

    exact = client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": "Emergency", "refundAmount": 250},
        headers=auth,
    )
    assert exact.status_code == 200
    assert Cancellation.query.one().refund_amount == 250


def test_a_full_refund_still_leaves_the_socks_money_as_revenue(client, firms, admin):
    """The zone keeps what the socks were sold for, because it gave up the socks."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000007", socks=2)
    checkin_id = response.get_json()[0]["id"]

    client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": "Parent request", "refundAmount": 250},
        headers=auth,
    )
    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    assert summary["totalRevenue"] == 60, "the two pairs they kept"
    assert summary["refundToday"] == 250


def test_a_partial_refund_of_the_play_fee_still_works(client, firms, admin):
    """Refunding less than the ceiling is unaffected by any of this."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000020", socks=1)
    checkin_id = response.get_json()[0]["id"]

    assert client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": "Kid crying", "refundAmount": 100},
        headers=auth,
    ).status_code == 200
    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    # 250 play + 30 socks collected, 100 handed back.
    assert summary["totalRevenue"] == 180
    assert summary["refundToday"] == 100


def test_an_extension_stays_refundable_but_the_socks_do_not(client, firms, admin):
    """Extra play time can be given back; socks cannot. The ceiling has to
    separate the two rather than treating every extra the same way."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000021", socks=1)
    checkin_id = response.get_json()[0]["id"]
    client.patch(f"/api/checkins/{checkin_id}/extend", json={"paymentMethod": "upi"}, headers=auth)

    listed = next(
        row for row in client.get("/api/checkins", headers=auth).get_json()
        if row["id"] == checkin_id
    )
    assert listed["paidAmount"] == 330, "250 play + 30 socks + 50 extension"
    assert listed["refundableAmount"] == 300, "play + extension, never the socks"

    assert client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": "Emergency", "refundAmount": 300},
        headers=auth,
    ).status_code == 200


def test_a_booking_without_socks_may_still_be_refunded_in_full(client, firms, admin):
    """The rule must not quietly shrink an ordinary cancellation."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000022", socks=None)
    row = response.get_json()[0]
    assert row["refundableAmount"] == 250 == row["paidAmount"]

    assert client.post(
        f"/api/checkins/{row['id']}/cancel",
        json={"reason": "Emergency", "refundAmount": 250},
        headers=auth,
    ).status_code == 200
    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    assert summary["totalRevenue"] == 0


def test_free_socks_leave_the_whole_bill_refundable(client, firms, admin):
    """Nothing was charged for them, so nothing is withheld."""
    auth = headers(admin, firms[0].id)
    client.post("/api/system-config", json={"socksPrice": 0}, headers=auth)
    response, _, _ = check_in(client, auth, "9700000023", socks=3)
    row = response.get_json()[0]
    assert row["refundableAmount"] == 250 == row["paidAmount"]


def test_the_refund_slip_says_why_the_socks_were_withheld(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000024", socks=2)
    row = response.get_json()[0]
    client.post(
        f"/api/checkins/{row['id']}/cancel",
        json={"reason": "Emergency", "refundAmount": 250},
        headers=auth,
    )
    slip = client.get(f"/api/checkins/{row['id']}/refund-slip.pdf", headers=auth)
    assert slip.status_code == 200
    text = receipt_text(slip.data)
    assert "not refundable" in text
    assert "2 pairs" in text
    assert "250.00" in text


def test_a_refund_slip_with_no_socks_says_nothing_about_them(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000025", socks=None)
    row = response.get_json()[0]
    client.post(
        f"/api/checkins/{row['id']}/cancel",
        json={"reason": "Emergency", "refundAmount": 250},
        headers=auth,
    )
    slip = client.get(f"/api/checkins/{row['id']}/refund-slip.pdf", headers=auth)
    assert slip.status_code == 200
    assert "Socks" not in receipt_text(slip.data)


# ------------------------------------------------------- one sale, one bill


def test_two_siblings_on_one_booking_are_charged_for_the_socks_once(client, firms, admin):
    """A family buying two pairs for two kids pays for two pairs. Charging the
    quantity to each child's bill would take four pairs' worth of money."""
    auth = headers(admin, firms[0].id)
    customer, first = make_family("9700000008", kid_name="Aarav")
    from app.models import Child

    second = Child(parent_id=customer.id, name="Isha", gender="Female")
    db.session.add(second)
    db.session.commit()

    response = client.post(
        "/api/checkins",
        json={
            "customerId": customer.id,
            "childIds": [first.id, second.id],
            "plannedDuration": PLAN_30,
            "paymentMethod": "cash",
            "socksQuantity": 2,
        },
        headers=auth,
    )
    assert response.status_code == 201
    rows = response.get_json()
    assert len(rows) == 2
    assert sorted(row["socksQuantity"] for row in rows) == [0, 2]
    assert sorted(row["socksAmount"] for row in rows) == [0, 60]
    # 250 + 250 play, plus 60 of socks once.
    assert sum(row["paidAmount"] for row in rows) == 560

    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    assert summary["totalRevenue"] == 560


# ------------------------------------------------------------- per-firm price


def test_each_zone_prices_its_own_socks(client, firms, admin):
    first, second = headers(admin, firms[0].id), headers(admin, firms[1].id)
    assert client.post("/api/system-config", json={"socksPrice": 45}, headers=second).status_code == 200

    assert socks_price(client, first) == 30, "changing one zone must not touch another"
    assert socks_price(client, second) == 45

    response, _, _ = check_in(client, second, "9700000009", socks=2)
    assert response.get_json()[0]["socksAmount"] == 90


def test_a_client_cannot_name_its_own_socks_price(client, firms, admin):
    """The same rule the play fee follows: the zone prices the sale."""
    auth = headers(admin, firms[0].id)
    customer, child = make_family("9700000010")
    response = client.post(
        "/api/checkins",
        json={
            "customerId": customer.id,
            "childIds": [child.id],
            "plannedDuration": PLAN_30,
            "paymentMethod": "cash",
            "socksQuantity": 1,
            "socksAmount": 5000,
            "socksPrice": 5000,
        },
        headers=auth,
    )
    assert response.get_json()[0]["socksAmount"] == 30


def test_only_an_admin_can_reprice_socks(client, firms, admin):
    make_user("mgr@x.in", "manager", firms[0].id, name="Manager")
    manager = login(client, "mgr@x.in")
    refused = client.post(
        "/api/system-config", json={"socksPrice": 999}, headers=headers(manager, firms[0].id)
    )
    assert refused.status_code == 403
    assert socks_price(client, headers(admin, firms[0].id)) == 30


def test_repricing_socks_does_not_rewrite_a_bill_already_paid(client, firms, admin):
    """The reason socks_amount is stored rather than recomputed."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000011", socks=2)
    checkin_id = response.get_json()[0]["id"]
    client.patch(f"/api/checkins/{checkin_id}", json={}, headers=auth)

    client.post("/api/system-config", json={"socksPrice": 100}, headers=auth)

    row = db.session.get(CheckinSession, checkin_id)
    assert float(row.socks_amount) == 60, "what they actually paid"
    assert float(row.total_amount) == 310
    assert float(Invoice.query.filter_by(checkin_id=checkin_id).one().amount) == 310


# --------------------------------------------------------------- validation


@pytest.mark.parametrize("bad", [-1, "two", 1.5, True, MAX_SOCKS_QUANTITY + 1])
def test_a_quantity_that_is_not_a_sane_whole_number_is_refused(client, firms, admin, bad):
    auth = headers(admin, firms[0].id)
    customer, child = make_family("9700000012")
    response = client.post(
        "/api/checkins",
        json={
            "customerId": customer.id,
            "childIds": [child.id],
            "plannedDuration": PLAN_30,
            "paymentMethod": "cash",
            "socksQuantity": bad,
        },
        headers=auth,
    )
    assert response.status_code == 400, response.get_json()
    assert "pairs of socks" in response.get_json()["error"]
    assert CheckinSession.query.count() == 0, "nothing may be written when it is refused"


def test_a_negative_price_is_refused_but_free_socks_are_allowed(client, firms, admin):
    auth = headers(admin, firms[0].id)
    assert client.post("/api/system-config", json={"socksPrice": -5}, headers=auth).status_code == 400
    assert socks_price(client, auth) == 30

    assert client.post("/api/system-config", json={"socksPrice": 0}, headers=auth).status_code == 200
    response, _, _ = check_in(client, auth, "9700000013", socks=2)
    row = response.get_json()[0]
    assert row["socksAmount"] == 0
    assert row["paidAmount"] == 250


def test_the_maximum_quantity_itself_is_accepted(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000014", socks=MAX_SOCKS_QUANTITY)
    assert response.status_code == 201
    assert response.get_json()[0]["socksAmount"] == 30 * MAX_SOCKS_QUANTITY


# ------------------------------------------------------------------ receipt


def receipt_text(pdf_bytes):
    """The text actually drawn on a receipt.

    reportlab filters its content streams as ``[/ASCII85Decode /FlateDecode]``,
    so both layers have to come off; inflating alone yields nothing and makes
    every assertion below look like a failure. Streams that decode as neither
    (the embedded logo) are skipped.
    """
    import base64
    import re
    import zlib

    text = ""
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.S):
        raw = match.group(1).strip()
        for decode in (
            lambda b: zlib.decompress(base64.a85decode(b, adobe=True)),
            lambda b: zlib.decompress(b),
        ):
            try:
                text += decode(raw).decode("latin-1", "ignore")
                break
            except Exception:
                continue
    return text


def test_the_receipt_prices_out_the_socks_line(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000015", socks=2)
    row = response.get_json()[0]
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)

    pdf = client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth)
    assert pdf.status_code == 200
    assert pdf.data.startswith(b"%PDF")

    text = receipt_text(pdf.data)
    # Priced out per pair so a parent can check the arithmetic themselves.
    assert "Socks x 2 pairs" in text
    assert "30.00 each" in text
    assert "60.00" in text
    assert "310.00" in text, "the total has to include the socks"


def test_the_receipt_says_pair_not_pairs_for_one(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000018", socks=1)
    row = response.get_json()[0]
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)

    text = receipt_text(
        client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth).data
    )
    assert "Socks x 1 pair" in text
    assert "Socks x 1 pairs" not in text


def test_the_receipt_shows_socks_and_an_extension_as_separate_lines(client, firms, admin):
    """Two optional charges on one bill, each priced on its own line."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000019", socks=1)
    row = response.get_json()[0]
    client.patch(f"/api/checkins/{row['id']}/extend", json={"paymentMethod": "upi"}, headers=auth)
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)

    text = receipt_text(
        client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth).data
    )
    assert "Socks x 1 pair" in text
    assert "Extended play time" in text
    assert "330.00" in text, "250 play + 30 socks + 50 extension"


def test_a_receipt_with_no_socks_never_mentions_them(client, firms, admin):
    """An ordinary booking's receipt has to look exactly as it always did."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000016", socks=None)
    row = response.get_json()[0]
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)
    pdf = client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth)
    assert pdf.status_code == 200
    assert pdf.data.startswith(b"%PDF")

    text = receipt_text(pdf.data)
    assert "Socks" not in text
    assert "250.00" in text


# ------------------------------------------------------------- old rows


def test_rows_that_predate_the_columns_read_as_no_socks(client, firms, admin):
    """A live table's existing rows get the column default. Nothing about them
    may change -- not the bill, not the receipt, not the day's revenue."""
    auth = headers(admin, firms[0].id)
    response, _, _ = check_in(client, auth, "9700000017", socks=None)
    row = db.session.get(CheckinSession, response.get_json()[0]["id"])

    # Exactly what the migration leaves behind for a pre-existing booking.
    row.socks_quantity = 0
    row.socks_amount = 0
    db.session.commit()

    listed = client.get("/api/checkins", headers=auth).get_json()[0]
    assert listed["socksQuantity"] == 0
    assert listed["socksAmount"] == 0
    assert listed["paidAmount"] == 250

    checked_out = client.patch(f"/api/checkins/{row.id}", json={}, headers=auth)
    assert checked_out.get_json()["totalAmount"] == 250
