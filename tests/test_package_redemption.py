"""Spending a kid's package at check-in (services.packages).

The rules agreed with the client on 2026-10-08, each pinned below:

  * A package is for one named kid, at the zone that sold it, until it expires.
  * Check-in takes the plan booked (30 or 60 minutes); extending 30 -> 60 takes
    another 30 from the package instead of the fee.
  * Not enough left: what is left is used and the rest is paid -- 30 of a
    60-minute visit covered costs the zone's extension fee.
  * A cancelled visit gives its minutes back -- as many as the manager chooses
    (whole half hours, up to what it spent); all of them when none is given.
  * Only when the client asks (usePackage): a client that doesn't know about
    packages quoted the full price and must be billed it.

Zone prices are the model defaults: 30 min 250, 60 min 300, extension 50,
socks 30 a pair.
"""
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import CheckinSession, Child, PackagePurchase
from app.services import packages
from app.services.defaults import get_or_create_system_config
from conftest import headers, login, make_family, make_user
from test_socks_line_item import receipt_text


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


@pytest.fixture
def auth(admin, firms):
    return headers(admin, firms[0].id)


def add_plan(client, auth, name="10 Hours Pass", hours=10, price=2000, validity_days=30):
    response = client.post(
        "/api/packages/plans",
        json={"name": name, "hours": hours, "price": price, "validityDays": validity_days},
        headers=auth,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def sell(client, auth, customer_id, child_id, plan_id):
    response = client.post(
        "/api/packages/purchases",
        json={"customerId": customer_id, "childId": child_id, "planId": plan_id, "paymentMethod": "cash"},
        headers=auth,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def family_with_package(client, auth, phone, hours=10, kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    plan = add_plan(client, auth, name=f"{hours} Hours {phone}", hours=hours)
    purchase = sell(client, auth, customer.id, child.id, plan["id"])
    return customer, child, purchase


def check_in(client, auth, customer_id, child_ids, minutes=60, use_package=True, socks=0, expect=201):
    body = {"customerId": customer_id, "childIds": child_ids, "plannedDuration": minutes, "paymentMethod": "cash"}
    if use_package is not None:
        body["usePackage"] = use_package
    if socks:
        body["socksQuantity"] = socks
    response = client.post("/api/checkins", json=body, headers=auth)
    assert response.status_code == expect, response.get_json()
    return response.get_json()


def used(purchase_id):
    db.session.expire_all()
    return db.session.get(PackagePurchase, purchase_id).minutes_used


# ------------------------------------------------------------ selling to a kid


def test_a_sale_must_name_one_of_the_familys_kids(client, auth):
    customer, _ = make_family("9800000001")
    _, stranger = make_family("9800000002", kid_name="Other")
    plan = add_plan(client, auth)

    missing = client.post("/api/packages/purchases", json={"customerId": customer.id, "planId": plan["id"]}, headers=auth)
    wrong_family = client.post(
        "/api/packages/purchases",
        json={"customerId": customer.id, "childId": stranger.id, "planId": plan["id"]},
        headers=auth,
    )
    assert missing.status_code == 400
    assert "child" in missing.get_json()["error"]
    assert wrong_family.status_code == 400


def test_a_sale_records_the_kid_and_full_balance(client, auth):
    _, child, purchase = family_with_package(client, auth, "9800000003", hours=10)
    assert purchase["childId"] == child.id
    assert purchase["childName"] == child.name
    assert purchase["minutesTotal"] == 600
    assert purchase["minutesLeft"] == 600
    assert purchase["status"] == "active"


def test_a_double_tap_records_one_sale(client, auth):
    customer, child = make_family("9800000004")
    plan = add_plan(client, auth)
    body = {"customerId": customer.id, "childId": child.id, "planId": plan["id"], "paymentMethod": "cash"}

    first = client.post("/api/packages/purchases", json=body, headers=auth)
    second = client.post("/api/packages/purchases", json=body, headers=auth)

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.get_json()["purchase"]["id"] == first.get_json()["id"]
    assert PackagePurchase.query.count() == 1


# ------------------------------------------------------------ what check-in charges


def test_a_fully_covered_visit_costs_nothing_and_spends_the_plan(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000010")

    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    assert session["baseAmount"] == 0
    assert session["paidAmount"] == 0
    assert session["packageMinutes"] == 60
    assert session["packagePurchaseId"] == purchase["id"]
    assert session["packageName"] == purchase["planName"]
    assert used(purchase["id"]) == 60


def test_a_30_minute_visit_spends_half_an_hour(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000011")
    check_in(client, auth, customer.id, [child.id], minutes=30)
    assert used(purchase["id"]) == 30


def test_socks_are_still_paid_on_a_package_visit(client, auth):
    customer, child, _ = family_with_package(client, auth, "9800000012")
    session = check_in(client, auth, customer.id, [child.id], minutes=60, socks=2)[0]
    assert session["paidAmount"] == 60
    assert session["socksAmount"] == 60
    assert session["refundableAmount"] == 0


def test_without_use_package_the_full_price_is_charged_and_nothing_spent(client, auth):
    """The Play build and older portal tabs never send usePackage."""
    customer, child, purchase = family_with_package(client, auth, "9800000013")
    session = check_in(client, auth, customer.id, [child.id], minutes=60, use_package=None)[0]
    assert session["paidAmount"] == 300
    assert session["packageMinutes"] == 0
    assert used(purchase["id"]) == 0


def test_use_package_false_pays_in_money(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000014")
    session = check_in(client, auth, customer.id, [child.id], minutes=30, use_package=False)[0]
    assert session["paidAmount"] == 250
    assert used(purchase["id"]) == 0


def test_half_an_hour_left_on_a_60_minute_visit_pays_the_extension_fee(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000015", hours=1)
    first = check_in(client, auth, customer.id, [child.id], minutes=30)[0]
    client.patch(f"/api/checkins/{first['id']}", json={}, headers=auth)  # check out

    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    assert session["packageMinutes"] == 30
    assert session["baseAmount"] == 50
    assert session["paidAmount"] == 50
    assert used(purchase["id"]) == 60
    db.session.expire_all()
    assert db.session.get(PackagePurchase, purchase["id"]).status_at(datetime.utcnow()) == "used_up"


def test_a_used_up_package_is_not_spent_again(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000016", hours=1)
    first = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    client.patch(f"/api/checkins/{first['id']}", json={}, headers=auth)

    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    assert session["paidAmount"] == 300
    assert session["packageMinutes"] == 0
    assert used(purchase["id"]) == 60


def test_an_expired_package_is_not_spent(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000017")
    row = db.session.get(PackagePurchase, purchase["id"])
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()

    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    assert session["paidAmount"] == 300
    assert used(purchase["id"]) == 0


def test_a_sibling_without_a_package_pays(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000018")
    sibling = Child(parent_id=customer.id, name="Sister", gender="Female")
    db.session.add(sibling)
    db.session.commit()

    sessions = check_in(client, auth, customer.id, [child.id, sibling.id], minutes=60)

    by_kid = {s["childId"]: s for s in sessions}
    assert by_kid[child.id]["paidAmount"] == 0
    assert by_kid[sibling.id]["paidAmount"] == 300
    assert used(purchase["id"]) == 60


def test_a_package_only_works_at_the_zone_that_sold_it(client, firms, admin):
    auth0, auth1 = headers(admin, firms[0].id), headers(admin, firms[1].id)
    customer, child, purchase = family_with_package(client, auth0, "9800000019")

    session = check_in(client, auth1, customer.id, [child.id], minutes=60)[0]

    assert session["paidAmount"] == 300
    assert used(purchase["id"]) == 0


def test_the_package_expiring_first_is_spent_first(client, auth):
    customer, child = make_family("9800000020")
    later = sell(client, auth, customer.id, child.id, add_plan(client, auth, name="Long", hours=5, validity_days=60)["id"])
    sooner = sell(client, auth, customer.id, child.id, add_plan(client, auth, name="Short", hours=5, validity_days=10)["id"])

    check_in(client, auth, customer.id, [child.id], minutes=60)

    assert used(sooner["id"]) == 60
    assert used(later["id"]) == 0


def test_a_purchase_without_a_kid_is_never_spent(client, auth):
    """Sold before packages named a kid."""
    customer, child, purchase = family_with_package(client, auth, "9800000021")
    row = db.session.get(PackagePurchase, purchase["id"])
    row.child_id = None
    db.session.commit()

    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    assert session["paidAmount"] == 300
    assert client.get("/api/packages/purchases", headers=auth).get_json()[0]["status"] == "unassigned"


@pytest.mark.new_features_off
def test_a_zone_without_the_new_features_ignores_use_package(client, firms, admin):
    auth = headers(admin, firms[0].id)
    get_or_create_system_config(firms[0].id).new_features = True
    db.session.commit()
    customer, child, purchase = family_with_package(client, auth, "9800000022")
    get_or_create_system_config(firms[0].id).new_features = False
    db.session.commit()

    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    assert session["paidAmount"] == 300
    assert used(purchase["id"]) == 0


def test_the_balance_cannot_be_spent_twice(firms):
    """What two counters racing for the last half hour come down to."""
    customer, child = make_family("9800000023")
    purchase = PackagePurchase(
        firm_id=firms[0].id, purchase_number="PKG-T-1", customer_id=customer.id, child_id=child.id,
        plan_name="Half", hours=1, minutes_used=30, expires_at=datetime.utcnow() + timedelta(days=1),
    )
    db.session.add(purchase)
    db.session.commit()

    packages.spend_minutes(purchase.id, 30)
    with pytest.raises(packages.PackageBalanceChanged):
        packages.spend_minutes(purchase.id, 30)
    db.session.commit()
    assert used(purchase.id) == 60


# ------------------------------------------------------------ extend, checkout, cancel


def test_extending_a_package_visit_takes_half_an_hour_not_the_fee(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000030")
    session = check_in(client, auth, customer.id, [child.id], minutes=30)[0]

    response = client.patch(f"/api/checkins/{session['id']}/extend", json={}, headers=auth)

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["plannedDuration"] == 60
    assert body["extensionAmount"] == 0
    assert body["packageMinutes"] == 60
    assert body["paidAmount"] == 0
    assert used(purchase["id"]) == 60


def test_extending_when_the_package_has_run_out_charges_the_fee(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000031", hours=1)
    sibling_visit = check_in(client, auth, customer.id, [child.id], minutes=30)[0]
    # Spend the other half hour elsewhere, so nothing is left.
    packages.spend_minutes(purchase["id"], 30)
    db.session.commit()

    without_method = client.patch(f"/api/checkins/{sibling_visit['id']}/extend", json={}, headers=auth)
    assert without_method.status_code == 400

    paid = client.patch(f"/api/checkins/{sibling_visit['id']}/extend", json={"paymentMethod": "upi"}, headers=auth)
    assert paid.status_code == 200
    assert paid.get_json()["extensionAmount"] == 50
    assert paid.get_json()["packageMinutes"] == 30


def test_extending_with_a_payment_method_charges_the_fee_even_on_a_package_visit(client, auth):
    """The Play build, an older portal tab, or a kid whose other package expires
    first all showed the fee and took the money: that is what gets recorded."""
    customer, child, purchase = family_with_package(client, auth, "9800000036")
    session = check_in(client, auth, customer.id, [child.id], minutes=30)[0]

    response = client.patch(f"/api/checkins/{session['id']}/extend", json={"paymentMethod": "cash"}, headers=auth)

    assert response.status_code == 200
    assert response.get_json()["extensionAmount"] == 50
    assert response.get_json()["packageMinutes"] == 30
    assert used(purchase["id"]) == 30


def test_a_quoted_total_that_no_longer_holds_is_refused_not_billed(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000037")
    body = {
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 60,
        "paymentMethod": "cash", "usePackage": True,
    }

    # Reception was shown the full price, but the package now covers it.
    stale = client.post("/api/checkins", json={**body, "expectedAmount": 300}, headers=auth)
    assert stale.status_code == 409
    assert stale.get_json()["chargedAmount"] == 0
    assert used(purchase["id"]) == 0
    assert client.get("/api/checkins?status=checked_in", headers=auth).get_json() == []

    fresh = client.post("/api/checkins", json={**body, "expectedAmount": 0}, headers=auth)
    assert fresh.status_code == 201
    assert used(purchase["id"]) == 60


def test_undoing_a_cancellation_twice_spends_the_hours_once(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000038")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    client.post(f"/api/checkins/{session['id']}/cancel", json={"reason": "x", "refundAmount": 0}, headers=auth)

    first = client.post(f"/api/checkins/{session['id']}/revert", headers=auth)
    second = client.post(f"/api/checkins/{session['id']}/revert", headers=auth)

    assert first.status_code == 200
    assert second.status_code in (400, 409)
    assert used(purchase["id"]) == 60


def test_undoing_a_cancellation_works_after_the_package_expired(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000039")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    client.post(f"/api/checkins/{session['id']}/cancel", json={"reason": "x", "refundAmount": 0}, headers=auth)
    row = db.session.get(PackagePurchase, purchase["id"])
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()

    response = client.post(f"/api/checkins/{session['id']}/revert", headers=auth)

    assert response.status_code == 200, response.get_json()
    assert used(purchase["id"]) == 60


def test_checking_out_a_package_visit_bills_only_what_was_paid(client, auth):
    customer, child, _ = family_with_package(client, auth, "9800000032")
    session = check_in(client, auth, customer.id, [child.id], minutes=60, socks=1)[0]

    response = client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)

    assert response.status_code == 200
    assert response.get_json()["totalAmount"] == 30


def test_cancelling_a_package_visit_gives_the_hours_back(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000033")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    assert used(purchase["id"]) == 60

    response = client.post(
        f"/api/checkins/{session['id']}/cancel", json={"reason": "Kid unwell", "refundAmount": 0}, headers=auth
    )

    assert response.status_code == 200, response.get_json()
    assert used(purchase["id"]) == 0


def test_a_partly_covered_visit_refunds_only_the_money_part(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000034", hours=1)
    first = check_in(client, auth, customer.id, [child.id], minutes=30)[0]
    client.patch(f"/api/checkins/{first['id']}", json={}, headers=auth)
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    assert session["refundableAmount"] == 50

    too_much = client.post(
        f"/api/checkins/{session['id']}/cancel", json={"reason": "x", "refundAmount": 300}, headers=auth
    )
    assert too_much.status_code == 400

    ok = client.post(f"/api/checkins/{session['id']}/cancel", json={"reason": "x", "refundAmount": 50}, headers=auth)
    assert ok.status_code == 200
    assert used(purchase["id"]) == 30


def test_reverting_a_cancellation_spends_the_hours_again(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000035")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    client.post(f"/api/checkins/{session['id']}/cancel", json={"reason": "x", "refundAmount": 0}, headers=auth)
    assert used(purchase["id"]) == 0

    response = client.post(f"/api/checkins/{session['id']}/revert", headers=auth)

    assert response.status_code == 200
    assert used(purchase["id"]) == 60


def cancel(client, auth, session_id, returned=None, refund=0):
    body = {"reason": "Kid unwell", "refundAmount": refund}
    if returned is not None:
        body["packageMinutesReturned"] = returned
    return client.post(f"/api/checkins/{session_id}/cancel", json=body, headers=auth)


def test_the_manager_chooses_how_many_package_minutes_go_back(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000036")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    response = cancel(client, auth, session["id"], returned=30)  # played about half of it

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["packageMinutesReturned"] == 30
    assert used(purchase["id"]) == 30


def test_none_of_the_package_minutes_can_go_back(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000037")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    assert cancel(client, auth, session["id"], returned=0).status_code == 200
    assert used(purchase["id"]) == 60


@pytest.mark.parametrize("returned", [90, -30, 45, "30", True])
def test_minutes_to_return_must_be_whole_blocks_within_what_was_spent(client, auth, returned):
    customer, child, purchase = family_with_package(client, auth, "9800000038")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]

    response = cancel(client, auth, session["id"], returned=returned)

    assert response.status_code == 400
    # Refused before anything moved: still playing, package untouched.
    db.session.expire_all()
    assert db.session.get(CheckinSession, session["id"]).status == "checked_in"
    assert used(purchase["id"]) == 60


def test_undoing_a_partial_return_takes_back_only_what_was_returned(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000039")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    cancel(client, auth, session["id"], returned=30)
    assert used(purchase["id"]) == 30

    assert client.post(f"/api/checkins/{session['id']}/revert", headers=auth).status_code == 200
    assert used(purchase["id"]) == 60


def test_the_refund_slip_says_how_many_package_hours_went_back(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000040")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    cancel(client, auth, session["id"], returned=30)

    slip = client.get(f"/api/checkins/{session['id']}/refund-slip.pdf", headers=auth)

    assert slip.status_code == 200
    assert "0.5 hours of 1 hour used" in receipt_text(slip.data)


# ------------------------------------------------------------ what people see


def test_balances_show_each_kids_usable_package_to_staff_too(client, firms, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000040")
    _, other_kid = make_family("9800000041", kid_name="NoPackage")
    make_user("desk@x.in", "staff", firms[0].id)
    staff = headers(login(client, "desk@x.in"))

    response = client.get(f"/api/packages/balances?childIds={child.id},{other_kid.id}", headers=staff)

    assert response.status_code == 200
    rows = response.get_json()
    assert [r["childId"] for r in rows] == [child.id]
    assert rows[0]["minutesLeft"] == 600
    assert rows[0]["purchaseId"] == purchase["id"]


def test_purchase_history_shows_hours_left(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000042", hours=2)
    check_in(client, auth, customer.id, [child.id], minutes=30)

    row = client.get("/api/packages/purchases", headers=auth).get_json()[0]

    assert row["minutesUsed"] == 30
    assert row["minutesLeft"] == 90


def test_receipts_print_for_package_visits_and_sales(client, auth):
    customer, child, purchase = family_with_package(client, auth, "9800000043")
    session = check_in(client, auth, customer.id, [child.id], minutes=60)[0]
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)

    visit = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    by_bill = client.get(f"/api/checkins/receipt/{session['billNumber']}.pdf", headers=auth)
    sale = client.get(f"/api/packages/purchases/{purchase['id']}/receipt.pdf", headers=auth)

    for response in (visit, by_bill, sale):
        assert response.status_code == 200, response.get_json()
        assert response.data.startswith(b"%PDF")


def test_the_balance_columns_arrive_on_an_existing_database(tmp_path):
    """The live database gets these by ALTER on tables that already hold rows;
    every existing visit and purchase must read as "nothing spent"."""
    from sqlalchemy import inspect, text

    from app import create_app
    from conftest import make_config

    config = make_config(tmp_path / "upgrade-package-balance.db")
    first = create_app(config)
    with first.app_context():
        with db.engine.begin() as conn:
            for table, column in (
                ("package_purchases", "minutes_used"),
                ("checkin_sessions", "package_minutes"),
                ("checkin_sessions", "package_name"),
                ("checkin_sessions", "package_number"),
            ):
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        db.session.remove()
        db.engine.dispose()

    upgraded = create_app(config)
    with upgraded.app_context():
        columns = {c["name"] for c in inspect(db.engine).get_columns("checkin_sessions")}
        assert {"package_minutes", "package_name", "package_number"} <= columns
        assert "minutes_used" in {c["name"] for c in inspect(db.engine).get_columns("package_purchases")}


def test_the_daily_summary_reports_package_sales_and_visits(client, auth):
    customer, child, _ = family_with_package(client, auth, "9800000044")
    check_in(client, auth, customer.id, [child.id], minutes=60)

    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()

    assert summary["packagesSold"] == 1
    assert summary["packageSalesAmount"] == 2000
    assert summary["packageSalesCash"] == 2000
    assert summary["packageVisits"] == 1
    assert summary["packageHoursUsed"] == 1
    # The visit totals are unchanged by the package: nothing was paid for it.
    assert summary["totalRevenue"] == 0
