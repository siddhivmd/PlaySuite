"""A return gift has to be on the shelf: in a zone with the new features, a gift
can only be given at checkout (or by Change Gift) if it is in that zone's
Inventory with stock left. An offline send is never refused for it — the gift
was already handed over at the counter."""
import pytest

from app.extensions import db
from app.models import CheckinSession, GiftOption
from conftest import headers, login, make_family, make_user


def admin_in(client, firm):
    make_user("admin@fkm.in", "super_admin", None)
    return headers(login(client, "admin@fkm.in"), firm.id)


def add_gift(firm, name, stock):
    db.session.add(GiftOption(firm_id=firm.id, name=name, stock_quantity=stock, active=True))
    db.session.commit()


def stock(firm, name):
    return GiftOption.query.filter_by(firm_id=firm.id, name=name).one().stock_quantity


def check_in(client, auth, phone="9000000001"):
    customer, child = make_family(phone)
    response = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash",
    }, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def checkout(client, auth, checkin_id, name):
    return client.patch(f"/api/checkins/{checkin_id}",
                        json={"returnGift": True, "returnGiftName": name}, headers=auth)


def change_gift(client, auth, checkin_id, name):
    return client.patch(f"/api/checkins/{checkin_id}/return-gift",
                        json={"returnGift": True, "returnGiftName": name}, headers=auth)


def test_a_gift_in_stock_is_given_and_stock_goes_down(client, firms):
    auth = admin_in(client, firms[0])
    add_gift(firms[0], "Key chain", 3)
    session = check_in(client, auth)
    assert checkout(client, auth, session["id"], "Key chain").status_code == 200
    assert stock(firms[0], "Key chain") == 2


def test_a_gift_not_in_inventory_is_refused(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    response = checkout(client, auth, session["id"], "Ball")
    assert response.status_code == 400
    assert response.get_json()["error"].endswith("is not in Inventory. Please add it in Inventory first.")
    assert "add it in Inventory first" in response.get_json()["error"]
    # Refused before anything was billed: the kid is still playing.
    assert db.session.get(CheckinSession, session["id"]).status == "checked_in"


def test_a_gift_with_no_stock_left_is_refused(client, firms):
    auth = admin_in(client, firms[0])
    add_gift(firms[0], "Ball", 0)
    session = check_in(client, auth)
    response = checkout(client, auth, session["id"], "Ball")
    assert response.status_code == 400
    assert response.get_json()["error"].endswith("is out of stock. Please restock it in Inventory first.")


def test_a_retired_gift_is_refused(client, firms):
    auth = admin_in(client, firms[0])
    db.session.add(GiftOption(firm_id=firms[0].id, name="Yo-yo", stock_quantity=5, active=False))
    db.session.commit()
    session = check_in(client, auth)
    assert checkout(client, auth, session["id"], "Yo-yo").get_json()["error"].endswith("is not in Inventory. Please add it in Inventory first.")


def test_checkout_without_a_gift_needs_no_inventory(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    response = client.patch(f"/api/checkins/{session['id']}", json={"returnGift": False}, headers=auth)
    assert response.status_code == 200


def test_change_gift_to_one_out_of_stock_is_refused_and_nothing_moves(client, firms):
    auth = admin_in(client, firms[0])
    add_gift(firms[0], "Key chain", 3)
    add_gift(firms[0], "Ball", 0)
    session = check_in(client, auth)
    assert checkout(client, auth, session["id"], "Key chain").status_code == 200

    response = change_gift(client, auth, session["id"], "Ball")
    assert response.status_code == 400
    assert response.get_json()["error"].endswith("is out of stock. Please restock it in Inventory first.")
    db.session.expire_all()
    assert db.session.get(CheckinSession, session["id"]).return_gift_name == "Key chain"
    assert stock(firms[0], "Key chain") == 2


def test_change_gift_keeping_the_same_gift_is_not_refused_when_it_ran_out(client, firms):
    auth = admin_in(client, firms[0])
    add_gift(firms[0], "Key chain", 1)
    session = check_in(client, auth)
    assert checkout(client, auth, session["id"], "Key chain").status_code == 200
    assert stock(firms[0], "Key chain") == 0
    assert change_gift(client, auth, session["id"], "Key chain").status_code == 200


@pytest.mark.new_features_off
def test_zones_without_the_new_features_still_take_any_gift_name(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    assert checkout(client, auth, session["id"], "Ball").status_code == 200
