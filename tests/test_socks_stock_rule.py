"""Socks come off the shelf: in a zone with the new features, a sale of more
pairs than Inventory holds is refused — at check-in and by Add Socks alike. An
offline send is never refused for it (the socks were already handed over)."""
import pytest

from app.extensions import db
from app.models import CheckinSession
from app.services.defaults import get_or_create_system_config
from conftest import headers, login, make_family, make_user
from test_offline_sync import act, checkin_payload, staff, uid, visit  # noqa: F401 -- staff is a fixture


def admin_in(client, firm):
    make_user("admin@fkm.in", "super_admin", None)
    return headers(login(client, "admin@fkm.in"), firm.id)


def set_stock(firm, pairs):
    get_or_create_system_config(firm.id).socks_stock = pairs
    db.session.commit()


def stock(firm):
    db.session.expire_all()
    return get_or_create_system_config(firm.id).socks_stock


def check_in(client, auth, socks, phone="9000000001"):
    customer, child = make_family(phone)
    return client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30,
        "paymentMethod": "cash", "socksQuantity": socks,
    }, headers=auth)


def test_socks_in_stock_are_sold_and_stock_goes_down(client, firms):
    auth = admin_in(client, firms[0])
    set_stock(firms[0], 3)
    assert check_in(client, auth, socks=2).status_code == 201
    assert stock(firms[0]) == 1


def test_no_socks_left_refuses_the_check_in(client, firms):
    auth = admin_in(client, firms[0])
    set_stock(firms[0], 0)
    response = check_in(client, auth, socks=1)
    assert response.status_code == 400
    assert response.get_json()["error"] == "Socks are out of stock. Please restock them in Inventory first."
    assert CheckinSession.query.count() == 0


def test_more_pairs_than_left_refuses_the_check_in(client, firms):
    auth = admin_in(client, firms[0])
    set_stock(firms[0], 1)
    response = check_in(client, auth, socks=2)
    assert response.status_code == 400
    assert response.get_json()["error"] == "Only 1 pair of socks is left in Inventory."
    assert response.get_json()["socksStock"] == 1


def test_a_check_in_without_socks_needs_no_stock(client, firms):
    auth = admin_in(client, firms[0])
    set_stock(firms[0], 0)
    assert check_in(client, auth, socks=0).status_code == 201


def test_add_socks_with_none_left_is_refused_and_nothing_is_billed(client, firms):
    auth = admin_in(client, firms[0])
    set_stock(firms[0], 5)
    session = check_in(client, auth, socks=0).get_json()[0]
    set_stock(firms[0], 0)

    response = client.patch(f"/api/checkins/{session['id']}/add-socks", json={"quantity": 1}, headers=auth)

    assert response.status_code == 400
    db.session.expire_all()
    row = db.session.get(CheckinSession, session["id"])
    assert row.socks_quantity == 0 and float(row.paid_amount) == 250


def test_an_offline_sale_is_recorded_even_with_no_stock(client, staff, firms):
    set_stock(firms[0], 0)
    customer, child = make_family("9800000001")
    vcid = uid()
    act(client, staff, "checkin", checkin_payload(customer, [(child, vcid)], socks=1), expect=201)
    assert visit(vcid).socks_quantity == 1
    assert stock(firms[0]) == 0  # floors at zero, never negative


def test_a_live_sync_sale_with_no_stock_is_refused_with_a_code(client, staff, firms):
    set_stock(firms[0], 0)
    customer, child = make_family("9800000001")
    response = act(client, staff, "checkin", checkin_payload(customer, [(child, uid())], socks=1),
                   offline=False, expect=400)
    assert response.get_json()["code"] == "SOCKS_OUT_OF_STOCK"


@pytest.mark.new_features_off
def test_zones_without_the_new_features_sell_socks_as_before(client, firms):
    auth = admin_in(client, firms[0])
    assert check_in(client, auth, socks=2).status_code == 201
