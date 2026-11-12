"""Adding socks to a kid already on the floor — the parent deciding mid-play,
rather than everything being settled at check-in.

The rules these pin down:

  * Quantity is added to whatever is already on the session, not replaced —
    a kid who bought socks at check-in and more later ends up with one
    combined socks line, not two sales fighting over the same column.
  * The money lands everywhere check-in socks already land: paid_amount (so
    it's in revenue and caps a refund one fee lower), the checkout total,
    and the receipt.
  * Priced by the zone at the moment socks are added, same as check-in.
  * Only an active (checked_in) session can have socks added.
  * Quantity follows the same validation as check-in (billing.parse_socks_quantity),
    except zero is refused here — "add zero socks" isn't a real action.
"""
import pytest

from app.extensions import db
from app.models import CheckinSession
from app.services.billing import MAX_SOCKS_QUANTITY
from conftest import headers, login, make_family, make_user

PLAN_30 = 30


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def check_in(client, auth, phone, socks=None, kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    body = {
        "customerId": customer.id,
        "childIds": [child.id],
        "plannedDuration": PLAN_30,
        "paymentMethod": "cash",
    }
    if socks is not None:
        body["socksQuantity"] = socks
    response = client.post("/api/checkins", json=body, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def add_socks(client, auth, checkin_id, quantity):
    return client.patch(f"/api/checkins/{checkin_id}/add-socks", json={"quantity": quantity}, headers=auth)


def test_socks_added_mid_play_are_billed_at_the_zones_price(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002001", socks=None)

    response = add_socks(client, auth, session["id"], 2)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["socksQuantity"] == 2
    assert body["socksAmount"] == 60
    assert body["paidAmount"] == 250 + 60


def test_adding_more_socks_twice_accumulates_rather_than_replaces(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002002", socks=1)  # one pair at check-in

    add_socks(client, auth, session["id"], 1)
    response = add_socks(client, auth, session["id"], 2)

    body = response.get_json()
    assert body["socksQuantity"] == 4  # 1 + 1 + 2
    assert body["socksAmount"] == 120


# ------------------------------------------------- the at-check-in / since split


def test_socks_bought_only_at_checkin_show_as_such(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002009", socks=3)

    assert session["socksCheckedInQuantity"] == 3
    assert session["socksAddedAfterCheckin"] == 0


def test_socks_added_mid_play_show_as_added_since_not_at_checkin(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002010", socks=None)

    response = add_socks(client, auth, session["id"], 2)

    body = response.get_json()
    assert body["socksCheckedInQuantity"] == 0
    assert body["socksAddedAfterCheckin"] == 2
    assert body["socksQuantity"] == 2


def test_the_split_still_adds_up_after_socks_from_both_moments(client, firms, admin):
    """2 at check-in, then 1 and 3 added later -- the reminder shown in the Add
    Socks modal has to separate these two origins without ever disagreeing
    with the combined total everything else bills from."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002011", socks=2)

    add_socks(client, auth, session["id"], 1)
    response = add_socks(client, auth, session["id"], 3)

    body = response.get_json()
    assert body["socksCheckedInQuantity"] == 2
    assert body["socksAddedAfterCheckin"] == 4  # 1 + 3
    assert body["socksQuantity"] == 6  # 2 + 1 + 3


def test_the_added_amount_reaches_the_checkout_total_and_receipt(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002003", socks=None)
    add_socks(client, auth, session["id"], 1)

    checkout = client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    assert checkout.status_code == 200
    body = checkout.get_json()
    assert body["totalAmount"] == 250 + 30

    receipt = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert receipt.status_code == 200


def test_only_an_active_session_can_have_socks_added(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002004", socks=None)
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)  # check out

    response = add_socks(client, auth, session["id"], 1)

    assert response.status_code == 409
    row = db.session.get(CheckinSession, session["id"])
    assert float(row.socks_amount) == 0


def test_staff_can_add_socks_too(client, firms):
    make_user("desk@x.in", "staff", firms[1].id)
    auth = headers(login(client, "desk@x.in"))
    session = check_in(client, auth, "9700002005")

    response = add_socks(client, auth, session["id"], 1)

    assert response.status_code == 200, response.get_json()


@pytest.mark.parametrize("bad", [0, -1, "two", 1.5, True, MAX_SOCKS_QUANTITY + 1])
def test_a_quantity_that_is_not_a_sane_positive_whole_number_is_refused(client, firms, admin, bad):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "97000020%02d" % (abs(hash(repr(bad))) % 90 + 6))

    response = add_socks(client, auth, session["id"], bad)

    assert response.status_code == 400, response.get_json()
    row = db.session.get(CheckinSession, session["id"])
    assert row.socks_quantity == 0


def test_each_zone_prices_its_own_socks(client, firms, admin):
    auth0 = headers(admin, firms[0].id)
    auth1 = headers(admin, firms[1].id)
    client.post("/api/system-config", json={"socksPrice": 50}, headers=auth1)

    session0 = check_in(client, auth0, "9700002007")
    session1 = check_in(client, auth1, "9700002008")

    r0 = add_socks(client, auth0, session0["id"], 1).get_json()
    r1 = add_socks(client, auth1, session1["id"], 1).get_json()

    assert r0["socksAmount"] == 30
    assert r1["socksAmount"] == 50
