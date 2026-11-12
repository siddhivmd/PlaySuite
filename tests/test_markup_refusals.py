"""Free text that other people read on the portal refuses '<' and '>'.

A Manager names a staff account and an Admin later sees that name in the
accounts table; a gift, a package, a note or a cancellation reason is typed by
one login and shown to another. The portal escapes all of it on output, and the
server refuses text that could read as an HTML tag in the first place, so a
rendering slip can never become script in somebody else's session.

Each refusal is a 400 with a message naming the field, and writes nothing.
Ordinary text, punctuation included, is still accepted.
"""
import pytest

from app.extensions import db
from app.models import AdminUser, CheckinSession, GiftOption, PackagePlan
from conftest import headers, login, make_family, make_user, stock_gifts
from test_offline_sync import act, checked_in

HOSTILE = "<img src=x onerror=alert(1)>"


@pytest.fixture
def admin(client, firms):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return headers(login(client, "owner@x.in"), firms[0].id)


@pytest.fixture
def manager(client, firms):
    make_user("mgr@x.in", "manager", firms[0].id, name="Boss")
    return headers(login(client, "mgr@x.in"))


@pytest.fixture
def staff(client, firms):
    make_user("staff@x.in", "staff", firms[0].id, name="Desk")
    return headers(login(client, "staff@x.in"))


def refused(response, label):
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["error"] == f"{label} cannot contain < or >."


def check_in(client, auth, phone="9700002001", notes=None):
    customer, child = make_family(phone)
    body = {"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash"}
    if notes is not None:
        body["notes"] = notes
    return client.post("/api/checkins", json=body, headers=auth)


# ------------------------------------------------------------ account names


@pytest.mark.parametrize("name", [HOSTILE, "Ravi <b>", "Ravi > Kumar"])
def test_a_manager_cannot_create_staff_with_markup_in_the_name(client, manager, name):
    response = client.post("/api/auth/users", json={
        "email": "new@x.in", "password": "pw12345", "name": name, "role": "staff",
    }, headers=manager)
    refused(response, "Name")
    assert AdminUser.query.filter_by(email="new@x.in").first() is None


def test_an_admin_cannot_create_a_manager_with_markup_in_the_name(client, admin, firms):
    response = client.post("/api/auth/users", json={
        "email": "new@x.in", "password": "pw12345", "name": HOSTILE, "role": "manager", "firmId": firms[0].id,
    }, headers=admin)
    refused(response, "Name")


def test_a_rename_with_markup_is_refused_and_changes_nothing(client, manager, firms):
    user = make_user("desk2@x.in", "staff", firms[0].id, name="Desk Two")
    response = client.patch(f"/api/auth/users/{user.id}", json={"name": HOSTILE, "active": False},
                            headers=manager)
    refused(response, "Name")
    db.session.expire_all()
    stored = db.session.get(AdminUser, user.id)
    assert stored.name == "Desk Two" and stored.active is True


def test_ordinary_account_names_still_work(client, manager, firms):
    response = client.post("/api/auth/users", json={
        "email": "new@x.in", "password": "pw12345", "name": "Ravi O'Neil-Kumar", "role": "staff",
    }, headers=manager)
    assert response.status_code == 201, response.get_json()
    user_id = response.get_json()["id"]
    response = client.patch(f"/api/auth/users/{user_id}", json={"name": "Ravi K."}, headers=manager)
    assert response.status_code == 200, response.get_json()


# ------------------------------------------------------------ gift catalog


def test_a_gift_name_with_markup_is_refused(client, admin):
    refused(client.post("/api/inventory/gifts", json={"name": HOSTILE, "stockQuantity": 5}, headers=admin),
            "Gift name")
    assert GiftOption.query.count() == 0


def test_a_gift_rename_with_markup_is_refused(client, admin):
    created = client.post("/api/inventory/gifts", json={"name": "Ball", "stockQuantity": 5}, headers=admin)
    assert created.status_code == 201
    gift_id = created.get_json()["id"]
    refused(client.patch(f"/api/inventory/gifts/{gift_id}", json={"name": "Ball >"}, headers=admin), "Gift name")
    db.session.expire_all()
    assert db.session.get(GiftOption, gift_id).name == "Ball"


# ------------------------------------------------------------ package plans


def test_a_package_name_with_markup_is_refused(client, admin):
    response = client.post("/api/packages/plans", json={
        "name": HOSTILE, "hours": 10, "price": 500, "validityDays": 30,
    }, headers=admin)
    refused(response, "Package name")
    assert PackagePlan.query.count() == 0


def test_a_package_rename_with_markup_is_refused(client, admin):
    created = client.post("/api/packages/plans", json={
        "name": "10 Hours Pass", "hours": 10, "price": 500, "validityDays": 30,
    }, headers=admin)
    assert created.status_code == 201, created.get_json()
    plan_id = created.get_json()["id"]
    refused(client.patch(f"/api/packages/plans/{plan_id}", json={"name": "<b>Pass</b>"}, headers=admin),
            "Package name")
    db.session.expire_all()
    assert db.session.get(PackagePlan, plan_id).name == "10 Hours Pass"


# ------------------------------------------------------------ check-in, check-out, cancel


def test_a_note_with_markup_is_refused_at_check_in(client, staff):
    refused(check_in(client, staff, notes="Allergic <script>"), "Note")
    assert CheckinSession.query.count() == 0


def test_an_ordinary_note_is_still_accepted(client, staff):
    response = check_in(client, staff, notes="Pickup by uncle; allergic to nuts & dairy")
    assert response.status_code == 201, response.get_json()


def test_a_return_gift_name_with_markup_is_refused_at_check_out(client, staff):
    session = check_in(client, staff).get_json()[0]
    response = client.patch(f"/api/checkins/{session['id']}", json={
        "returnGift": True, "returnGiftName": HOSTILE,
    }, headers=staff)
    refused(response, "Return gift name")
    db.session.expire_all()
    assert db.session.get(CheckinSession, session["id"]).status == "checked_in"


def test_a_changed_gift_name_with_markup_is_refused(client, staff):
    stock_gifts("Ball")
    session = check_in(client, staff).get_json()[0]
    out = client.patch(f"/api/checkins/{session['id']}", json={"returnGift": True, "returnGiftName": "Ball"},
                       headers=staff)
    assert out.status_code == 200, out.get_json()
    response = client.patch(f"/api/checkins/{session['id']}/return-gift",
                            json={"returnGift": True, "returnGiftName": HOSTILE}, headers=staff)
    refused(response, "Return gift name")
    db.session.expire_all()
    assert db.session.get(CheckinSession, session["id"]).return_gift_name == "Ball"


def test_a_cancellation_reason_with_markup_is_refused(client, manager):
    session = check_in(client, manager).get_json()[0]
    response = client.post(f"/api/checkins/{session['id']}/cancel",
                           json={"reason": "Other: <b>left</b>", "refundAmount": 0}, headers=manager)
    refused(response, "Reason")
    db.session.expire_all()
    assert db.session.get(CheckinSession, session["id"]).status == "checked_in"


# ------------------------------------------------------------ offline sync


def test_a_synced_note_with_markup_is_refused(client, staff):
    from test_offline_sync import checkin_payload, uid
    customer, child = make_family("9800002001")
    payload = checkin_payload(customer, [(child, uid())], minutes=30)
    payload["notes"] = HOSTILE
    response = act(client, staff, "checkin", payload, expect=400)
    assert response.get_json()["error"] == "Note cannot contain < or >."
    assert CheckinSession.query.count() == 0


def test_a_synced_checkout_gift_name_with_markup_is_refused(client, staff):
    _, _, vcid = checked_in(client, staff)
    response = act(client, staff, "checkout",
                   {"visitClientId": vcid, "returnGift": True, "returnGiftName": HOSTILE}, expect=400)
    assert response.get_json()["error"] == "Return gift name cannot contain < or >."


def test_a_synced_gift_change_with_markup_is_refused(client, staff):
    stock_gifts("Ball")
    _, _, vcid = checked_in(client, staff)
    act(client, staff, "checkout", {"visitClientId": vcid, "returnGift": True, "returnGiftName": "Ball"},
        expect=200)
    response = act(client, staff, "change_gift", {"visitClientId": vcid, "returnGiftName": HOSTILE}, expect=400)
    assert response.get_json()["error"] == "Return gift name cannot contain < or >."


def test_parent_and_kid_names_cannot_carry_markup():
    """is_full_name backs parent and kid names (customers, children, sync)."""
    from app.services.validation import is_full_name

    assert is_full_name("Aarav Sharma")
    assert not is_full_name("Aarav<img src=x onerror=alert(1)>")
    assert not is_full_name("Aarav >")
