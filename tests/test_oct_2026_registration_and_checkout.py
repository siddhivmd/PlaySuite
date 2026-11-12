"""The Oct 2026 batch, registration and check-out side:

  * An optional alternate mobile number finds the family exactly as the main
    one does -- type-ahead, exact lookup, and the offline bootstrap.
  * Siblings on one bill may each have their own plan (30 / 60), priced per
    kid, still one booking.
  * Socks sizes are optional at check-in and print on the receipt.
  * An extra gift at check-out: name and price required once sent, Rs. 0
    allowed, added to the bill by its own payment method, off the refundable
    amount, and taken off the shelf when Inventory tracks it.
  * A package allows one return gift per hour it was sold with.
"""
import pytest

from app.extensions import db
from app.models import CheckinSession, GiftOption, Invoice
from app.services.defaults import get_or_create_system_config
from conftest import headers, login, make_family, make_user, stock_gifts
from test_package_redemption import add_plan, sell
from test_socks_line_item import receipt_text


@pytest.fixture
def auth(app, firms):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return headers(login(app.test_client(), "owner@x.in"), firms[0].id)


def check_in(client, auth, customer_id, child_ids, **extra):
    body = {"customerId": customer_id, "childIds": child_ids, "plannedDuration": 30, "paymentMethod": "cash"}
    body.update(extra)
    return client.post("/api/checkins", json=body, headers=auth)


# ------------------------------------------------------------ alternate mobile


def test_a_family_is_found_by_its_alternate_number(client, auth):
    created = client.post("/api/customers", json={"phone": "9800000001", "altPhone": "9800000002"}, headers=auth)
    assert created.status_code == 201, created.get_json()
    assert created.get_json()["altPhone"] == "9800000002"

    by_alt = client.get("/api/customers?phone=9800000002", headers=auth).get_json()
    assert by_alt["id"] == created.get_json()["id"]
    typed = client.get("/api/customers/search?q=980000000", headers=auth).get_json()
    assert [c["id"] for c in typed] == [created.get_json()["id"]]


def test_the_main_number_wins_over_someone_elses_alternate(client, auth):
    """A grandparent's number can be one family's own and another's alternate;
    looking it up finds the family whose own number it is."""
    owner = client.post("/api/customers", json={"phone": "9800000011"}, headers=auth).get_json()
    client.post("/api/customers", json={"phone": "9800000012", "altPhone": "9800000011"}, headers=auth)

    assert client.get("/api/customers?phone=9800000011", headers=auth).get_json()["id"] == owner["id"]


@pytest.mark.parametrize("alt, expected", [
    ("12345", "alternate mobile"),
    ("9800000021", "different"),
])
def test_a_bad_alternate_number_is_refused(client, auth, alt, expected):
    response = client.post("/api/customers", json={"phone": "9800000021", "altPhone": alt}, headers=auth)
    assert response.status_code == 400
    assert expected in response.get_json()["error"]


def test_a_returning_family_gets_an_alternate_number_added_and_removed(client, auth):
    customer = client.post("/api/customers", json={"phone": "9800000031"}, headers=auth).get_json()

    added = client.patch(f"/api/customers/{customer['id']}", json={"altPhone": "9800000032"}, headers=auth)
    assert added.status_code == 200, added.get_json()
    assert added.get_json()["altPhone"] == "9800000032"
    assert added.get_json()["phone"] == "9800000031", "the main number is never changed here"

    removed = client.patch(f"/api/customers/{customer['id']}", json={"altPhone": ""}, headers=auth)
    assert removed.get_json()["altPhone"] is None


def test_a_family_registered_offline_keeps_its_alternate_number(client, auth):
    import uuid
    from datetime import datetime
    response = client.post("/api/sync/action", json={
        "clientId": str(uuid.uuid4()),
        "type": "register_and_checkin",
        "happenedAt": datetime.utcnow().isoformat() + "Z",
        "payload": {
            "customer": {"name": "Riya Shah", "phone": "9800000041", "altPhone": "9800000042"},
            "newKids": [{"name": "Kabir", "visitClientId": str(uuid.uuid4())}],
            "plannedDuration": 30,
            "paymentMethod": "cash",
        },
    }, headers=auth)
    assert response.status_code in (200, 201), response.get_json()
    assert response.get_json()["customer"]["altPhone"] == "9800000042"
    kid = response.get_json()["checkins"][0]
    assert kid["childName"] == "Kabir", "a kid with no DOB or gender is checked in"

    bootstrap = client.get("/api/sync/bootstrap", headers=auth).get_json()
    family = next(f for f in bootstrap["families"] if f["phone"] == "9800000041")
    assert family["altPhone"] == "9800000042"


# ------------------------------------------------------------ a plan per kid


def test_siblings_on_one_bill_can_each_have_their_own_plan(client, auth, firms):
    config = get_or_create_system_config(firms[0].id)
    config.plan_30_price, config.plan_60_price = 250, 300
    db.session.commit()
    customer, first = make_family("9800000051", kid_name="Aarav")
    from app.models import Child
    second = Child(parent_id=customer.id, name="Anaya", gender="Female")
    db.session.add(second)
    db.session.commit()

    response = check_in(
        client, auth, customer.id, [first.id, second.id],
        plannedDurations=[30, 60], expectedAmount=550,
    )

    assert response.status_code == 201, response.get_json()
    rows = {r["childName"]: r for r in response.get_json()}
    assert (rows["Aarav"]["plannedDuration"], rows["Aarav"]["baseAmount"]) == (30, 250)
    assert (rows["Anaya"]["plannedDuration"], rows["Anaya"]["baseAmount"]) == (60, 300)


@pytest.mark.parametrize("plans", [[30], [30, 45], "60", [True, 30]])
def test_a_plan_list_that_does_not_fit_the_kids_is_refused(client, auth, plans):
    customer, first = make_family("9800000061")
    from app.models import Child
    second = Child(parent_id=customer.id, name="Anaya", gender="Female")
    db.session.add(second)
    db.session.commit()

    response = check_in(client, auth, customer.id, [first.id, second.id], plannedDurations=plans)

    assert response.status_code == 400
    assert CheckinSession.query.count() == 0


# ------------------------------------------------------------ socks sizes


def test_socks_sizes_are_kept_and_printed(client, auth, firms):
    get_or_create_system_config(firms[0].id).socks_stock = 50
    db.session.commit()
    customer, child = make_family("9800000071")

    response = check_in(client, auth, customer.id, [child.id], socksQuantity=2, socksSizes=["3-7", "L"])

    assert response.status_code == 201, response.get_json()
    session = response.get_json()[0]
    assert session["socksSizes"] == ["3-7", "L"]
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    pdf = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert "size 3-7, L" in receipt_text(pdf.data)


@pytest.mark.parametrize("sizes", [["XL"], ["1-3", "1-3", "1-3"], "L"])
def test_unknown_or_too_many_socks_sizes_are_refused(client, auth, firms, sizes):
    get_or_create_system_config(firms[0].id).socks_stock = 50
    db.session.commit()
    customer, child = make_family("9800000081")

    response = check_in(client, auth, customer.id, [child.id], socksQuantity=2, socksSizes=sizes)

    assert response.status_code == 400


# ------------------------------------------------------------ extra gift


def test_an_extra_gift_is_added_to_the_bill_by_its_own_method(client, auth):
    customer, child = make_family("9800000091")
    session = check_in(client, auth, customer.id, [child.id], paymentMethod="cash").get_json()[0]

    response = client.patch(f"/api/checkins/{session['id']}", json={
        "returnGift": False,
        "extraGift": {"name": "Teddy", "price": 120, "paymentMethod": "upi"},
    }, headers=auth)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["extraGiftName"] == "Teddy"
    assert body["totalAmount"] == session["paidAmount"] + 120
    assert body["paidAmount"] == session["paidAmount"] + 120
    assert (body["cashAmount"], body["upiAmount"]) == (session["paidAmount"], 120)
    assert body["refundableAmount"] == session["paidAmount"], "a gift that left with the kid is not refunded"
    invoice = Invoice.query.filter_by(checkin_id=session["id"]).one()
    assert float(invoice.amount) == session["paidAmount"] + 120
    assert float(invoice.upi_amount) == 120
    pdf = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert "Extra gift: Teddy" in receipt_text(pdf.data)


def test_a_free_extra_gift_is_recorded_and_taken_off_the_shelf(client, auth, firms):
    stock_gifts("Teddy", stock=5)
    customer, child = make_family("9800000101")
    session = check_in(client, auth, customer.id, [child.id]).get_json()[0]

    response = client.patch(f"/api/checkins/{session['id']}", json={
        "extraGift": {"name": "teddy", "price": 0},
    }, headers=auth)

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["extraGiftPrice"] == 0
    assert response.get_json()["totalAmount"] == session["paidAmount"]
    db.session.expire_all()
    assert GiftOption.query.filter_by(name="Teddy", firm_id=firms[0].id).one().stock_quantity == 4


@pytest.mark.parametrize("gift, expected", [
    ({"price": 10}, "name"),
    ({"name": "Teddy"}, "price"),
    ({"name": "Teddy", "price": -1}, "between"),
    ({"name": "<b>", "price": 10}, "<"),
    ({"name": "Teddy", "price": 100, "paymentMethod": "split", "upiAmount": 100}, "UPI part"),
])
def test_an_incomplete_extra_gift_checks_nobody_out(client, auth, gift, expected):
    customer, child = make_family("9800000111")
    session = check_in(client, auth, customer.id, [child.id]).get_json()[0]

    response = client.patch(f"/api/checkins/{session['id']}", json={"extraGift": gift}, headers=auth)

    assert response.status_code == 400
    assert expected in response.get_json()["error"]
    assert db.session.get(CheckinSession, session["id"]).status == "checked_in"


# ------------------------------------------------------------ package gift limit


def test_a_package_allows_one_return_gift_per_hour(client, auth):
    stock_gifts("Ball")
    customer, child = make_family("9800000121")
    plan = add_plan(client, auth, name="1 Hour Pass", hours=1)
    purchase = sell(client, auth, customer.id, child.id, plan["id"])

    first = check_in(client, auth, customer.id, [child.id], usePackage=True).get_json()[0]
    assert first["packagePurchaseId"] == purchase["id"]
    assert first["packageGiftsLeft"] == 1
    given = client.patch(f"/api/checkins/{first['id']}",
                         json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    assert given.status_code == 200, given.get_json()

    second = check_in(client, auth, customer.id, [child.id], usePackage=True).get_json()[0]
    assert second["packageGiftsLeft"] == 0
    refused = client.patch(f"/api/checkins/{second['id']}",
                           json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    assert refused.status_code == 409
    assert "all its return gifts" in refused.get_json()["error"]

    without = client.patch(f"/api/checkins/{second['id']}", json={"returnGift": False}, headers=auth)
    assert without.status_code == 200, "the kid still checks out, without a gift"
    changed = client.patch(f"/api/checkins/{second['id']}/return-gift",
                           json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    assert changed.status_code == 409, "a correction can't add a gift past the limit either"

    taken_back = client.patch(f"/api/checkins/{first['id']}/return-gift", json={"returnGift": False}, headers=auth)
    assert taken_back.status_code == 200, taken_back.get_json()
    changed = client.patch(f"/api/checkins/{second['id']}/return-gift",
                           json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    assert changed.status_code == 200, "a gift corrected away frees its place"
