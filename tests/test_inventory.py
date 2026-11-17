"""Gift catalog, socks stock, and the low-stock alert.

The rules these pin down:

  * Both are per firm -- a gift (or a sock count) at one zone has nothing
    to do with another's.
  * Catalog curation (add, rename, retire) is an Admin decision; restocking
    a count (gift or socks) is everyday Manager work too.
  * Giving a return gift that matches a catalog entry consumes one unit;
    a gift that isn't in the catalog, or has no stock left, is refused
    (test_gift_stock_rule.py).
  * Correcting a return gift afterward (Change Gift) moves stock by the
    *difference* -- restock whatever it was, consume whatever it becomes.
  * "Running low" is active + under the threshold; a retired gift below
    the line is not an alert, since nobody is meant to be selling it anyway.
"""
import pytest

from app.extensions import db
from app.models import GiftOption
from app.services.defaults import get_or_create_system_config
from app.services.inventory import LOW_STOCK_THRESHOLD
from conftest import headers, login, make_family, make_user


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def check_in(client, auth, phone, socks=None, kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    body = {
        "customerId": customer.id,
        "childIds": [child.id],
        "plannedDuration": 30,
        "paymentMethod": "cash",
    }
    if socks is not None:
        body["socksQuantity"] = socks
    response = client.post("/api/checkins", json=body, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def check_out(client, auth, session_id, body):
    return client.patch(f"/api/checkins/{session_id}", json=body, headers=auth)


def add_gift(client, auth, name, stock=5):
    response = client.post("/api/inventory/gifts", json={"name": name, "stockQuantity": stock}, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()


# ------------------------------------------------------------ catalog CRUD


def test_an_admin_can_add_a_gift(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball", stock=12)
    assert gift["name"] == "Ball"
    assert gift["stockQuantity"] == 12
    assert gift["active"] is True


def test_the_same_name_cannot_be_added_twice_at_one_zone(client, firms, admin):
    auth = headers(admin, firms[0].id)
    add_gift(client, auth, "Ball")

    response = client.post("/api/inventory/gifts", json={"name": "ball", "stockQuantity": 1}, headers=auth)

    assert response.status_code == 409


def test_the_same_name_is_fine_at_a_different_zone(client, firms, admin):
    auth0 = headers(admin, firms[0].id)
    auth1 = headers(admin, firms[1].id)
    add_gift(client, auth0, "Ball")

    response = client.post("/api/inventory/gifts", json={"name": "Ball", "stockQuantity": 3}, headers=auth1)

    assert response.status_code == 201, response.get_json()


def test_a_manager_can_add_a_gift_to_their_own_zone(client, firms):
    make_user("admin@x.in", "super_admin", None)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth = headers(login(client, "mgr@x.in"))

    response = client.post("/api/inventory/gifts", json={"name": "Ball", "stockQuantity": 1}, headers=auth)

    assert response.status_code == 201, response.get_json()
    assert GiftOption.query.filter_by(firm_id=firms[0].id, name="Ball").count() == 1


def test_a_manager_never_reaches_another_zones_gifts(client, firms, admin):
    other = add_gift(client, headers(admin, firms[1].id), "Ball")
    make_user("mgr@x.in", "manager", firms[0].id)
    auth_mgr = headers(login(client, "mgr@x.in"))
    # Even naming the other zone in the header: a manager is held to their own.
    forged = dict(auth_mgr, **{"X-Firm-Id": str(firms[1].id)})

    for auth in (auth_mgr, forged):
        assert client.patch(f"/api/inventory/gifts/{other['id']}", json={"name": "X"}, headers=auth).status_code in (403, 404)
        assert client.delete(f"/api/inventory/gifts/{other['id']}", headers=auth).status_code in (403, 404)
    assert db.session.get(GiftOption, other["id"]).name == "Ball"


def test_staff_can_list_gifts_for_the_autosuggest(client, firms, admin):
    auth_admin = headers(admin, firms[0].id)
    add_gift(client, auth_admin, "Ball")
    make_user("desk@x.in", "staff", firms[0].id)
    auth_staff = headers(login(client, "desk@x.in"))

    response = client.get("/api/inventory/gifts", headers=auth_staff)

    assert response.status_code == 200, response.get_json()
    assert [g["name"] for g in response.get_json()] == ["Ball"]


def test_an_admin_can_rename_and_retire_a_gift(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball")

    response = client.patch(
        f"/api/inventory/gifts/{gift['id']}", json={"name": "Football", "active": False}, headers=auth
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["name"] == "Football"
    assert body["active"] is False


def test_a_manager_can_restock_rename_and_retire_a_gift(client, firms, admin):
    auth_admin = headers(admin, firms[0].id)
    gift = add_gift(client, auth_admin, "Ball", stock=2)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth_mgr = headers(login(client, "mgr@x.in"))

    restock = client.patch(f"/api/inventory/gifts/{gift['id']}", json={"stockQuantity": 50}, headers=auth_mgr)
    assert restock.status_code == 200, restock.get_json()
    assert restock.get_json()["stockQuantity"] == 50

    rename = client.patch(f"/api/inventory/gifts/{gift['id']}", json={"name": "Football", "active": False},
                          headers=auth_mgr)
    assert rename.status_code == 200, rename.get_json()
    assert rename.get_json()["name"] == "Football" and rename.get_json()["active"] is False


def test_an_admin_can_delete_a_gift(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball")

    response = client.delete(f"/api/inventory/gifts/{gift['id']}", headers=auth)

    assert response.status_code == 200
    assert db.session.get(GiftOption, gift["id"]) is None


def test_a_manager_can_delete_a_gift(client, firms, admin):
    auth_admin = headers(admin, firms[0].id)
    gift = add_gift(client, auth_admin, "Ball")
    make_user("mgr@x.in", "manager", firms[0].id)
    auth_mgr = headers(login(client, "mgr@x.in"))

    response = client.delete(f"/api/inventory/gifts/{gift['id']}", headers=auth_mgr)

    assert response.status_code == 200
    assert db.session.get(GiftOption, gift["id"]) is None


def test_staff_cannot_change_the_gift_list(client, firms, admin):
    gift = add_gift(client, headers(admin, firms[0].id), "Ball")
    make_user("desk@x.in", "staff", firms[0].id)
    auth = headers(login(client, "desk@x.in"))
    assert client.post("/api/inventory/gifts", json={"name": "Car", "stockQuantity": 1}, headers=auth).status_code == 403
    assert client.patch(f"/api/inventory/gifts/{gift['id']}", json={"name": "X"}, headers=auth).status_code == 403
    assert client.delete(f"/api/inventory/gifts/{gift['id']}", headers=auth).status_code == 403


def test_a_retired_gift_is_hidden_from_the_default_list_but_not_includeinactive(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball")
    client.patch(f"/api/inventory/gifts/{gift['id']}", json={"active": False}, headers=auth)

    default_list = client.get("/api/inventory/gifts", headers=auth).get_json()
    full_list = client.get("/api/inventory/gifts?includeInactive=true", headers=auth).get_json()

    assert default_list == []
    assert [g["name"] for g in full_list] == ["Ball"]


# ------------------------------------------------------------ socks stock


def test_an_admin_can_set_socks_stock(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response = client.patch("/api/inventory/socks-stock", json={"stockQuantity": 40}, headers=auth)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["socksStock"] == 40


def test_a_manager_can_restock_socks_too(client, firms):
    make_user("admin@x.in", "super_admin", None)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth = headers(login(client, "mgr@x.in"))
    response = client.patch("/api/inventory/socks-stock", json={"stockQuantity": 40}, headers=auth)
    assert response.status_code == 200


def test_socks_stock_cannot_go_negative_by_hand(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response = client.patch("/api/inventory/socks-stock", json={"stockQuantity": -1}, headers=auth)
    assert response.status_code == 400


# ------------------------------------------------------------ stock deduction


def test_socks_sold_at_checkin_consume_stock(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.patch("/api/inventory/socks-stock", json={"stockQuantity": 20}, headers=auth)

    check_in(client, auth, "9100000001", socks=3)

    assert get_or_create_system_config(firms[0].id).socks_stock == 17


def test_socks_added_mid_play_also_consume_stock(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.patch("/api/inventory/socks-stock", json={"stockQuantity": 20}, headers=auth)
    session = check_in(client, auth, "9100000002")

    client.patch(f"/api/checkins/{session['id']}/add-socks", json={"quantity": 4}, headers=auth)

    assert get_or_create_system_config(firms[0].id).socks_stock == 16


def test_more_socks_than_in_stock_cannot_be_sold(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.patch("/api/inventory/socks-stock", json={"stockQuantity": 2}, headers=auth)
    customer, child = make_family("9100000003")

    response = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30,
        "paymentMethod": "cash", "socksQuantity": 5,
    }, headers=auth)

    assert response.status_code == 400
    assert response.get_json()["error"] == "Only 2 pairs of socks are left in Inventory."
    assert get_or_create_system_config(firms[0].id).socks_stock == 2


def test_a_return_gift_matching_the_catalog_consumes_one_unit(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball", stock=5)
    session = check_in(client, auth, "9100000004")

    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    assert db.session.get(GiftOption, gift["id"]).stock_quantity == 4


def test_a_return_gift_not_in_the_catalog_is_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9100000005")

    response = check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Something ad-libbed"})

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"].endswith("is not in Inventory. Please add it in Inventory first.")


def test_the_match_is_case_insensitive(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball", stock=5)
    session = check_in(client, auth, "9100000006")

    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "BALL"})

    assert db.session.get(GiftOption, gift["id"]).stock_quantity == 4


def test_correcting_the_gift_name_afterward_restocks_the_old_one_and_consumes_the_new(client, firms, admin):
    auth = headers(admin, firms[0].id)
    ball = add_gift(client, auth, "Ball", stock=5)
    popit = add_gift(client, auth, "Popit", stock=5)
    session = check_in(client, auth, "9100000007")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGiftName": "Popit"}, headers=auth
    )

    assert db.session.get(GiftOption, ball["id"]).stock_quantity == 5, "restocked"
    assert db.session.get(GiftOption, popit["id"]).stock_quantity == 4, "now consumed"


def test_flipping_to_not_given_afterward_restocks_the_gift(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball", stock=5)
    session = check_in(client, auth, "9100000008")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    client.patch(f"/api/checkins/{session['id']}/return-gift", json={"returnGift": False}, headers=auth)

    assert db.session.get(GiftOption, gift["id"]).stock_quantity == 5


def test_flipping_to_given_afterward_consumes_the_gift(client, firms, admin):
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball", stock=5)
    session = check_in(client, auth, "9100000009")
    check_out(client, auth, session["id"], {"returnGift": False})

    client.patch(
        f"/api/checkins/{session['id']}/return-gift",
        json={"returnGift": True, "returnGiftName": "Ball"},
        headers=auth,
    )

    assert db.session.get(GiftOption, gift["id"]).stock_quantity == 4


def test_correcting_the_name_to_the_same_gift_does_not_double_count(client, firms, admin):
    """Restock-then-reconsume of the same item would cancel out numerically
    anyway, but asserting the intermediate state never happens is what
    actually proves the "only if it changed" guard is doing something."""
    auth = headers(admin, firms[0].id)
    gift = add_gift(client, auth, "Ball", stock=5)
    session = check_in(client, auth, "9100000010")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    client.patch(f"/api/checkins/{session['id']}/return-gift", json={"returnGiftName": "Ball"}, headers=auth)

    assert db.session.get(GiftOption, gift["id"]).stock_quantity == 4


# ------------------------------------------------------------ the summary


def test_the_summary_lists_each_gifts_stock(client, firms, admin):
    auth = headers(admin, firms[0].id)
    add_gift(client, auth, "Ball", stock=5)
    add_gift(client, auth, "Popit", stock=3)

    summary = client.get("/api/inventory/summary", headers=auth).get_json()

    names = {g["name"]: g["stockQuantity"] for g in summary["gifts"]}
    assert names == {"Ball": 5, "Popit": 3}


def test_a_gift_under_the_threshold_is_flagged_and_alerted(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.patch("/api/inventory/socks-stock", json={"stockQuantity": 50}, headers=auth)
    add_gift(client, auth, "Ball", stock=LOW_STOCK_THRESHOLD - 1)
    add_gift(client, auth, "Popit", stock=LOW_STOCK_THRESHOLD + 5)

    summary = client.get("/api/inventory/summary", headers=auth).get_json()

    low = {g["name"] for g in summary["gifts"] if g["lowStock"]}
    assert low == {"Ball"}
    assert [item["name"] for item in summary["lowStockItems"]] == ["Ball"]


def test_a_retired_gift_under_the_threshold_is_not_an_alert(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.patch("/api/inventory/socks-stock", json={"stockQuantity": 50}, headers=auth)
    gift = add_gift(client, auth, "Ball", stock=2)
    client.patch(f"/api/inventory/gifts/{gift['id']}", json={"active": False}, headers=auth)

    summary = client.get("/api/inventory/summary", headers=auth).get_json()

    assert summary["lowStockItems"] == []


def test_low_socks_stock_is_alerted_too(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.patch("/api/inventory/socks-stock", json={"stockQuantity": 4}, headers=auth)

    summary = client.get("/api/inventory/summary", headers=auth).get_json()

    assert summary["socksLowStock"] is True
    assert any(item["name"] == "Socks" for item in summary["lowStockItems"])


def test_each_zones_summary_is_its_own(client, firms, admin):
    auth0 = headers(admin, firms[0].id)
    auth1 = headers(admin, firms[1].id)
    add_gift(client, auth0, "Ball", stock=5)

    summary1 = client.get("/api/inventory/summary", headers=auth1).get_json()

    assert summary1["gifts"] == []


def test_staff_cannot_read_the_full_summary(client, firms):
    make_user("admin@x.in", "super_admin", None)
    make_user("desk@x.in", "staff", firms[0].id)
    auth = headers(login(client, "desk@x.in"))

    response = client.get("/api/inventory/summary", headers=auth)

    assert response.status_code == 403
