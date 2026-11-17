"""Hour-based Package Plans and the purchases made against them.

The rules these pin down:

  * The catalog itself (price, hours, validity, benefits) is an Admin
    decision; Manager can read it and sell against it, but not reshape it.
  * A purchase is for one named kid; spending it at check-in is pinned by
    test_package_redemption.py.
  * A plan already sold is retired, never deleted, so a purchase's own
    snapshot of the plan's name/hours/price always has something sensible
    to point `planId` at for as long as it still can.
  * Everything is per firm, like every other priced thing in this app.
"""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import Child, PackagePlan, PackagePurchase
from conftest import headers, login, make_family, make_user


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def add_plan(client, auth, name="10 Hours Pass", hours=10, price=500, validity_days=30, benefits=""):
    response = client.post(
        "/api/packages/plans",
        json={"name": name, "hours": hours, "price": price, "validityDays": validity_days, "benefits": benefits},
        headers=auth,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def make_customer(phone="9100000001"):
    customer, _child = make_family(phone)
    return customer


def sell(client, auth, customer_id, plan_id, payment_method="cash"):
    # A package is for one kid; these tests sell to the family's first.
    child = Child.query.filter_by(parent_id=customer_id).order_by(Child.id).first()
    body = {"customerId": customer_id, "planId": plan_id, "paymentMethod": payment_method}
    if child:
        body["childId"] = child.id
    return client.post("/api/packages/purchases", json=body, headers=auth)


# ------------------------------------------------------------ plan CRUD


def test_an_admin_can_add_a_plan(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth, name="5 Hours Pass", hours=5, price=250, validity_days=15, benefits="Free locker")
    assert plan["name"] == "5 Hours Pass"
    assert plan["hours"] == 5
    assert plan["price"] == 250
    assert plan["validityDays"] == 15
    assert plan["benefits"] == "Free locker"
    assert plan["active"] is True


def test_the_same_plan_name_cannot_be_added_twice_at_one_zone(client, firms, admin):
    auth = headers(admin, firms[0].id)
    add_plan(client, auth, name="10 Hours Pass")

    response = client.post(
        "/api/packages/plans",
        json={"name": "10 hours pass", "hours": 10, "price": 500, "validityDays": 30},
        headers=auth,
    )

    assert response.status_code == 409


def test_the_same_plan_name_is_fine_at_a_different_zone(client, firms, admin):
    auth0 = headers(admin, firms[0].id)
    auth1 = headers(admin, firms[1].id)
    add_plan(client, auth0, name="10 Hours Pass")

    response = client.post(
        "/api/packages/plans",
        json={"name": "10 Hours Pass", "hours": 10, "price": 500, "validityDays": 30},
        headers=auth1,
    )

    assert response.status_code == 201, response.get_json()


@pytest.mark.parametrize("field,value,message_part", [
    ("hours", 0, "hours"),
    ("hours", -5, "hours"),
    ("price", -10, "price"),
    ("validityDays", 0, "validity"),
])
def test_a_plan_rejects_invalid_numbers(client, firms, admin, field, value, message_part):
    auth = headers(admin, firms[0].id)
    payload = {"name": "Test Pass", "hours": 10, "price": 500, "validityDays": 30}
    payload[field] = value
    response = client.post("/api/packages/plans", json=payload, headers=auth)
    assert response.status_code == 400
    assert message_part in response.get_json()["error"]


def test_a_manager_can_add_a_plan(client, firms):
    make_user("admin@x.in", "super_admin", None)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth = headers(login(client, "mgr@x.in"))

    response = client.post(
        "/api/packages/plans", json={"name": "10 Hours Pass", "hours": 10, "price": 500}, headers=auth
    )

    assert response.status_code == 201, response.get_json()
    assert PackagePlan.query.filter_by(firm_id=firms[0].id, name="10 Hours Pass").count() == 1


def test_staff_cannot_change_plans(client, firms, admin):
    plan = add_plan(client, headers(admin, firms[0].id))
    make_user("desk@x.in", "staff", firms[0].id)
    auth = headers(login(client, "desk@x.in"))
    assert client.post("/api/packages/plans", json={"name": "X", "hours": 1, "price": 1}, headers=auth).status_code == 403
    assert client.patch(f"/api/packages/plans/{plan['id']}", json={"price": 1}, headers=auth).status_code == 403
    assert client.delete(f"/api/packages/plans/{plan['id']}", headers=auth).status_code == 403


def test_a_manager_can_list_plans(client, firms, admin):
    auth_admin = headers(admin, firms[0].id)
    add_plan(client, auth_admin)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth_mgr = headers(login(client, "mgr@x.in"))

    response = client.get("/api/packages/plans", headers=auth_mgr)

    assert response.status_code == 200
    assert [p["name"] for p in response.get_json()] == ["10 Hours Pass"]


def test_staff_can_list_plans_to_sell_them(client, firms):
    make_user("admin@x.in", "super_admin", None)
    make_user("desk@x.in", "staff", firms[0].id)
    auth = headers(login(client, "desk@x.in"))

    response = client.get("/api/packages/plans", headers=auth)

    assert response.status_code == 200


def test_an_admin_can_edit_a_plan(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)

    response = client.patch(
        f"/api/packages/plans/{plan['id']}",
        json={"price": 600, "hours": 12, "validityDays": 45, "benefits": "Updated"},
        headers=auth,
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["price"] == 600
    assert body["hours"] == 12
    assert body["validityDays"] == 45
    assert body["benefits"] == "Updated"


def test_a_manager_can_edit_and_delete_a_plan(client, firms, admin):
    auth_admin = headers(admin, firms[0].id)
    plan = add_plan(client, auth_admin)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth_mgr = headers(login(client, "mgr@x.in"))

    edit_response = client.patch(f"/api/packages/plans/{plan['id']}", json={"price": 999}, headers=auth_mgr)
    assert edit_response.status_code == 200, edit_response.get_json()
    assert db.session.get(PackagePlan, plan["id"]).price == 999

    delete_response = client.delete(f"/api/packages/plans/{plan['id']}", headers=auth_mgr)
    assert delete_response.status_code == 200
    assert db.session.get(PackagePlan, plan["id"]) is None


def test_an_admin_can_delete_an_unsold_plan(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)

    response = client.delete(f"/api/packages/plans/{plan['id']}", headers=auth)

    assert response.status_code == 200
    assert db.session.get(PackagePlan, plan["id"]) is None


def test_a_plan_that_has_been_sold_cannot_be_deleted_only_retired(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)
    customer = make_customer()
    sell(client, auth, customer.id, plan["id"])

    delete_response = client.delete(f"/api/packages/plans/{plan['id']}", headers=auth)
    assert delete_response.status_code == 409
    assert db.session.get(PackagePlan, plan["id"]) is not None

    retire_response = client.patch(f"/api/packages/plans/{plan['id']}", json={"active": False}, headers=auth)
    assert retire_response.status_code == 200
    assert retire_response.get_json()["active"] is False


# ------------------------------------------------------------ selling a package


def test_selling_a_package_snapshots_the_plans_fields(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth, name="10 Hours Pass", hours=10, price=500, validity_days=30)
    customer = make_customer()

    response = sell(client, auth, customer.id, plan["id"])

    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["planName"] == "10 Hours Pass"
    assert body["hours"] == 10
    assert body["pricePaid"] == 500
    assert body["customerPhone"] == customer.phone
    assert body["purchaseNumber"].startswith(f"PKG-{firms[0].code}-")

    purchase = db.session.get(PackagePurchase, body["id"])
    expected_expiry = purchase.purchased_at.date() + timedelta(days=30)
    assert purchase.expires_at.date() == expected_expiry


def test_editing_the_plan_afterward_does_not_rewrite_an_old_purchase(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth, name="10 Hours Pass", hours=10, price=500)
    customer = make_customer()
    purchase = sell(client, auth, customer.id, plan["id"]).get_json()

    client.patch(f"/api/packages/plans/{plan['id']}", json={"price": 999, "name": "Renamed Pass"}, headers=auth)

    stored = db.session.get(PackagePurchase, purchase["id"])
    assert stored.plan_name == "10 Hours Pass"
    assert float(stored.price_paid) == 500


def test_a_manager_can_sell_a_package_too(client, firms):
    make_user("admin@x.in", "super_admin", None)
    auth_admin = headers(login(client, "admin@x.in"), firms[0].id)
    plan = add_plan(client, auth_admin)
    make_user("mgr@x.in", "manager", firms[0].id)
    auth_mgr = headers(login(client, "mgr@x.in"))
    customer = make_customer()

    response = sell(client, auth_mgr, customer.id, plan["id"])

    assert response.status_code == 201, response.get_json()


def test_staff_can_sell_a_package_and_see_the_history(client, firms, admin):
    auth_admin = headers(admin, firms[0].id)
    plan = add_plan(client, auth_admin)
    make_user("desk@x.in", "staff", firms[0].id)
    auth_staff = headers(login(client, "desk@x.in"))
    customer = make_customer()

    response = sell(client, auth_staff, customer.id, plan["id"])

    assert response.status_code == 201, response.get_json()
    purchase_id = response.get_json()["id"]
    assert client.get("/api/packages/purchases", headers=auth_staff).status_code == 200
    assert client.get(f"/api/packages/purchases/{purchase_id}/receipt.pdf", headers=auth_staff).status_code == 200
    # The zone's package revenue stays with the Admin and Manager.
    assert client.get("/api/packages/summary", headers=auth_staff).status_code == 403


def test_selling_requires_a_real_customer(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)

    response = sell(client, auth, 999999, plan["id"])

    assert response.status_code == 400


def test_a_retired_plan_cannot_be_sold(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)
    client.patch(f"/api/packages/plans/{plan['id']}", json={"active": False}, headers=auth)
    customer = make_customer()

    response = sell(client, auth, customer.id, plan["id"])

    assert response.status_code == 400


def test_an_invalid_payment_method_is_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)
    customer = make_customer()

    response = sell(client, auth, customer.id, plan["id"], payment_method="bitcoin")

    assert response.status_code == 400


# ------------------------------------------------------------ receipts, revenue, history


def test_a_purchase_receipt_pdf_can_be_downloaded(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)
    customer = make_customer()
    purchase = sell(client, auth, customer.id, plan["id"]).get_json()

    response = client.get(f"/api/packages/purchases/{purchase['id']}/receipt.pdf", headers=auth)

    assert response.status_code == 200
    assert response.content_type == "application/pdf"
    assert response.data.startswith(b"%PDF")


def test_the_summary_totals_revenue_and_purchase_count(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan_a = add_plan(client, auth, name="5 Hours Pass", hours=5, price=250)
    plan_b = add_plan(client, auth, name="10 Hours Pass", hours=10, price=500)
    sell(client, auth, make_customer("9100000010").id, plan_a["id"])
    sell(client, auth, make_customer("9100000011").id, plan_b["id"])

    summary = client.get("/api/packages/summary", headers=auth).get_json()

    assert summary["totalRevenue"] == 750
    assert summary["totalPurchases"] == 2


def test_purchase_history_can_be_searched_by_phone(client, firms, admin):
    auth = headers(admin, firms[0].id)
    plan = add_plan(client, auth)
    alice = make_customer("9100000020")
    bob = make_customer("9100000021")
    sell(client, auth, alice.id, plan["id"])
    sell(client, auth, bob.id, plan["id"])

    response = client.get(f"/api/packages/purchases?phone={alice.phone}", headers=auth)

    purchases = response.get_json()
    assert len(purchases) == 1
    assert purchases[0]["customerPhone"] == alice.phone


def test_each_zones_packages_are_its_own(client, firms, admin):
    auth0 = headers(admin, firms[0].id)
    auth1 = headers(admin, firms[1].id)
    add_plan(client, auth0, name="10 Hours Pass")

    plans_in_other_zone = client.get("/api/packages/plans", headers=auth1).get_json()

    assert plans_in_other_zone == []


def test_a_purchase_does_not_leak_across_zones(client, firms, admin):
    auth0 = headers(admin, firms[0].id)
    auth1 = headers(admin, firms[1].id)
    plan0 = add_plan(client, auth0)
    sell(client, auth0, make_customer("9100000030").id, plan0["id"])

    purchases_in_other_zone = client.get("/api/packages/purchases", headers=auth1).get_json()
    summary_in_other_zone = client.get("/api/packages/summary", headers=auth1).get_json()

    assert purchases_in_other_zone == []
    assert summary_in_other_zone["totalRevenue"] == 0
    assert summary_in_other_zone["totalPurchases"] == 0
