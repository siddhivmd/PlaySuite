"""The per-zone trial switch for this week's features (services.features).

Production starts with them on for Funkey Monkey only. Every other zone
must behave as before they shipped: the new endpoints refuse, stock is never
touched, and Managers can't reach staff accounts. These tests run with the
switch at its default (off), except where a test turns it on for one zone.
"""
import pytest
from sqlalchemy import inspect, text

from app import create_app
from app.extensions import db
from app.models import AdminUser, GiftOption, SystemConfig
from app.services.defaults import get_or_create_system_config
from conftest import headers, login, make_config, make_family, make_user

pytestmark = pytest.mark.new_features_off


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def enable(firm_id):
    get_or_create_system_config(firm_id).new_features = True
    db.session.commit()


def check_in(client, auth, phone, socks=0):
    customer, child = make_family(phone)
    body = {"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash"}
    if socks:
        body["socksQuantity"] = socks
    response = client.post("/api/checkins", json=body, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


# ------------------------------------------------------------ what clients see


def test_me_says_whether_the_active_zone_has_them(client, firms, admin):
    enable(firms[0].id)
    client.post("/api/auth/active-firm", json={"firmId": firms[0].id}, headers=headers(admin))
    assert client.get("/api/auth/me", headers=headers(admin)).get_json()["newFeatures"] is True

    switched = client.post("/api/auth/active-firm", json={"firmId": firms[1].id}, headers=headers(admin))
    assert switched.get_json()["newFeatures"] is False
    assert client.get("/api/auth/me", headers=headers(admin)).get_json()["newFeatures"] is False


def test_login_answers_for_a_managers_own_zone(client, firms):
    enable(firms[0].id)
    make_user("m1@x.in", "manager", firms[0].id)
    make_user("m2@x.in", "manager", firms[1].id)
    make_user("owner@x.in", "super_admin", None)

    def login_body(email):
        return client.post("/api/auth/login", json={"email": email, "password": "pw12345"}).get_json()

    assert login_body("m1@x.in")["newFeatures"] is True
    assert login_body("m2@x.in")["newFeatures"] is False
    # No zone picked yet.
    assert login_body("owner@x.in")["newFeatures"] is False


def test_system_config_reports_and_sets_it(client, firms, admin):
    auth = headers(admin, firms[1].id)
    assert client.get("/api/system-config", headers=auth).get_json()["newFeatures"] is False

    response = client.post("/api/system-config", json={"newFeatures": True}, headers=auth)
    assert response.status_code == 200
    assert response.get_json()["newFeatures"] is True
    # Saving prices alone leaves it alone.
    client.post("/api/system-config", json={"plan30Price": 260}, headers=auth)
    assert client.get("/api/system-config", headers=auth).get_json()["newFeatures"] is True


# ------------------------------------------------------------ refused when off


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/inventory/gifts"),
    ("GET", "/api/inventory/summary"),
    ("POST", "/api/inventory/gifts"),
    ("PATCH", "/api/inventory/socks-stock"),
    ("GET", "/api/packages/plans"),
    ("POST", "/api/packages/plans"),
    ("GET", "/api/packages/purchases"),
    ("POST", "/api/packages/purchases"),
])
def test_inventory_and_packages_refuse_a_zone_without_them(client, firms, admin, method, path):
    response = client.open(path, method=method, json={}, headers=headers(admin, firms[1].id))
    assert response.status_code == 403
    assert "not enabled" in response.get_json()["error"]


def test_inventory_works_in_the_pilot_zone(client, firms, admin):
    enable(firms[0].id)
    response = client.get("/api/inventory/summary", headers=headers(admin, firms[0].id))
    assert response.status_code == 200


def test_add_socks_and_change_gift_refuse_a_zone_without_them(client, firms, admin):
    auth = headers(admin, firms[1].id)
    session = check_in(client, auth, "9700003001")

    assert client.patch(f"/api/checkins/{session['id']}/add-socks", json={"quantity": 1}, headers=auth).status_code == 403

    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    response = client.patch(f"/api/checkins/{session['id']}/return-gift", json={"returnGift": False}, headers=auth)
    assert response.status_code == 403


def test_the_old_checkout_still_works_without_them(client, firms, admin):
    """Reception at a zone without the trial answers Yes and nothing else, as
    the Play build v16 does."""
    auth = headers(admin, firms[1].id)
    session = check_in(client, auth, "9700003002")
    response = client.patch(f"/api/checkins/{session['id']}", json={"returnGift": True}, headers=auth)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["returnGift"] is True


# ------------------------------------------------------------ stock untouched when off


def test_stock_is_not_touched_in_a_zone_without_them(client, firms, admin):
    firm_id = firms[1].id
    auth = headers(admin, firm_id)
    config = get_or_create_system_config(firm_id)
    config.socks_stock = 10
    db.session.add(GiftOption(firm_id=firm_id, name="Ball", stock_quantity=5, active=True))
    db.session.commit()

    session = check_in(client, auth, "9700003003", socks=2)
    client.patch(
        f"/api/checkins/{session['id']}", json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth
    )

    db.session.expire_all()
    assert get_or_create_system_config(firm_id).socks_stock == 10
    assert GiftOption.query.filter_by(firm_id=firm_id, name="Ball").one().stock_quantity == 5


def test_stock_moves_in_the_pilot_zone(client, firms, admin):
    firm_id = firms[0].id
    enable(firm_id)
    auth = headers(admin, firm_id)
    get_or_create_system_config(firm_id).socks_stock = 10
    db.session.commit()

    check_in(client, auth, "9700003004", socks=2)

    db.session.expire_all()
    assert get_or_create_system_config(firm_id).socks_stock == 8


# ------------------------------------------------------------ accounts


def test_a_manager_cannot_reach_staff_accounts_without_them(client, firms):
    make_user("m@x.in", "manager", firms[1].id)
    staff = make_user("s@x.in", "staff", firms[1].id)
    auth = headers(login(client, "m@x.in"))

    assert client.get("/api/auth/users", headers=auth).status_code == 403
    assert client.post("/api/auth/users", json={"email": "n@x.in", "password": "pw12345", "name": "New", "role": "staff"}, headers=auth).status_code == 403
    assert client.patch(f"/api/auth/users/{staff.id}", json={"name": "Renamed"}, headers=auth).status_code == 403
    assert client.delete(f"/api/auth/users/{staff.id}", headers=auth).status_code == 403


def test_a_manager_can_in_the_pilot_zone(client, firms):
    enable(firms[0].id)
    make_user("m@x.in", "manager", firms[0].id)
    auth = headers(login(client, "m@x.in"))
    assert client.get("/api/auth/users", headers=auth).status_code == 200


def test_an_admin_can_delete_only_where_it_is_on(client, firms, admin):
    enable(firms[0].id)
    in_pilot = make_user("p@x.in", "staff", firms[0].id)
    elsewhere = make_user("e@x.in", "staff", firms[1].id)

    assert client.delete(f"/api/auth/users/{elsewhere.id}", headers=headers(admin)).status_code == 403
    assert db.session.get(AdminUser, elsewhere.id) is not None
    assert client.delete(f"/api/auth/users/{in_pilot.id}", headers=headers(admin)).status_code == 200
    # Editing stays Admin-only and ungated, as before.
    assert client.patch(f"/api/auth/users/{elsewhere.id}", json={"name": "Renamed"}, headers=headers(admin)).status_code == 200


# ------------------------------------------------------------ upgrade


def test_upgrading_turns_it_on_for_fkm_only_and_only_once(tmp_path):
    config = make_config(tmp_path / "upgrade-new-features.db")
    first = create_app(config)
    with first.app_context():
        with db.engine.begin() as conn:
            conn.execute(text("ALTER TABLE system_config DROP COLUMN new_features"))
        db.session.remove()
        db.engine.dispose()

    upgraded = create_app(config)
    with upgraded.app_context():
        assert "new_features" in {c["name"] for c in inspect(db.engine).get_columns("system_config")}
        rows = dict(db.session.execute(text(
            "SELECT f.code, s.new_features FROM system_config s JOIN firms f ON f.id = s.firm_id"
        )).all())
        assert rows == {"FKM": 1, "FM2": 0, "FM3": 0}
        # Switched off later by hand...
        SystemConfig.query.update({SystemConfig.new_features: False})
        db.session.commit()
        db.session.remove()
        db.engine.dispose()

    # ...a restart must not switch it back on.
    restarted = create_app(config)
    with restarted.app_context():
        assert db.session.execute(text("SELECT MAX(new_features) FROM system_config")).scalar() == 0
