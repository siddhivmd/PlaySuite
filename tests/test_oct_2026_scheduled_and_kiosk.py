"""The Oct 2026 batch, server-side jobs and new sections:

  * Auto check-out: only past play time + the grace hour, only where the zone
    switched it on, plan price only, the one gift if in stock (and the package
    allows it), never twice; and a late offline check-out from a phone
    replaces the automatic one instead of failing.
  * Daily stock in: adds to the count, logs the line, staff included.
  * Held entries: listed for 30 minutes, then gone; never a visit.
  * Events: birthdays by month and in full; events and others kept.
  * Birthday wishes: inside the window only, once per birthday, not when
    switched off; a failed send is retried the next day.
  * The tablet: a kiosk account reaches only its own routes and never lapses;
    a request is not a visit until reception approves it with the money.
"""
import json
import uuid
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest

from app.extensions import db
from app.models import (
    AuthToken, BirthdayNotice, CheckinRequest, CheckinSession, Child, GiftOption, HeldEntry, Invoice, StockEntry,
)
from app.services import auto_checkout, birthdays
from app.services.defaults import get_or_create_system_config
from conftest import headers, login, make_family, make_user, stock_gifts
from test_package_redemption import add_plan, sell


@pytest.fixture
def auth(app, firms):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return headers(login(app.test_client(), "owner@x.in"), firms[0].id)


@pytest.fixture
def staff(app, firms):
    make_user("desk@x.in", "staff", firms[0].id, name="Desk")
    return headers(login(app.test_client(), "desk@x.in"))


def check_in(client, auth, customer, child, minutes=30, **extra):
    body = {"customerId": customer.id, "childIds": [child.id], "plannedDuration": minutes, "paymentMethod": "cash"}
    body.update(extra)
    response = client.post("/api/checkins", json=body, headers=auth)
    assert response.status_code == 201, response.get_json()
    return db.session.get(CheckinSession, response.get_json()[0]["id"])


def switch_on(firm, grace=60):
    config = get_or_create_system_config(firm.id)
    config.auto_checkout = True
    config.auto_checkout_grace_minutes = grace
    db.session.commit()


# ------------------------------------------------------------ auto check-out


def test_only_a_kid_past_play_time_and_the_grace_hour_is_checked_out(client, auth, firms):
    switch_on(firms[0])
    stock_gifts("Ball", stock=3)
    customer, child = make_family("9811000001")
    visit = check_in(client, auth, customer, child, minutes=30)
    started = visit.check_in_time

    assert auto_checkout.run(now=started + timedelta(minutes=89)) == []
    done = auto_checkout.run(now=started + timedelta(minutes=95))

    assert [v.id for v in done] == [visit.id]
    db.session.refresh(visit)
    assert visit.status == "checked_out" and visit.auto_checked_out
    assert visit.check_out_time == started + timedelta(minutes=90), "the deadline, not when the job ran"
    assert float(visit.total_amount) == float(visit.base_amount), "the plan price only"
    assert (visit.return_gift, visit.return_gift_name) == (True, "Ball")
    db.session.expire_all()
    assert GiftOption.query.filter_by(firm_id=firms[0].id, name="Ball").one().stock_quantity == 2
    assert Invoice.query.filter_by(checkin_id=visit.id).count() == 1
    assert auto_checkout.run(now=started + timedelta(minutes=200)) == [], "never twice"
    assert Invoice.query.filter_by(checkin_id=visit.id).count() == 1


def test_an_extension_moves_the_deadline(client, auth, firms):
    switch_on(firms[0])
    customer, child = make_family("9811000002")
    visit = check_in(client, auth, customer, child, minutes=30)
    visit.extended = True
    db.session.commit()

    assert auto_checkout.run(now=visit.check_in_time + timedelta(minutes=95)) == []
    assert len(auto_checkout.run(now=visit.check_in_time + timedelta(minutes=121))) == 1


def test_out_of_stock_checks_out_without_a_gift(client, auth, firms):
    switch_on(firms[0])
    stock_gifts("Ball", stock=0)
    customer, child = make_family("9811000003")
    visit = check_in(client, auth, customer, child, minutes=60)

    auto_checkout.run(now=visit.check_in_time + timedelta(hours=3))

    db.session.refresh(visit)
    assert visit.status == "checked_out"
    assert visit.return_gift is False and visit.return_gift_name is None


def test_a_zone_that_has_not_switched_it_on_is_left_alone(client, auth, firms):
    customer, child = make_family("9811000004")
    visit = check_in(client, auth, customer, child)

    assert auto_checkout.run(now=visit.check_in_time + timedelta(days=1)) == []
    db.session.refresh(visit)
    assert visit.status == "checked_in"


def test_a_package_with_no_gifts_left_gets_none(client, auth, firms):
    switch_on(firms[0])
    stock_gifts("Ball")
    customer, child = make_family("9811000005")
    plan = add_plan(client, auth, name="1 Hour", hours=1)
    sell(client, auth, customer.id, child.id, plan["id"])
    first = check_in(client, auth, customer, child, minutes=30, usePackage=True)
    client.patch(f"/api/checkins/{first.id}", json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    second = check_in(client, auth, customer, child, minutes=30, usePackage=True)

    auto_checkout.run(now=second.check_in_time + timedelta(hours=2))

    db.session.refresh(second)
    assert second.status == "checked_out" and second.return_gift is False


def test_a_late_offline_check_out_replaces_the_automatic_one(client, auth, firms):
    switch_on(firms[0])
    stock_gifts("Ball", "Car", stock=5)
    customer, child = make_family("9811000006")
    visit = check_in(client, auth, customer, child, minutes=30)
    visit.check_in_time = datetime.utcnow() - timedelta(hours=3)
    db.session.commit()
    auto_checkout.run()
    at = visit.check_in_time + timedelta(minutes=35)

    response = client.post("/api/sync/action", json={
        "clientId": str(uuid.uuid4()), "type": "checkout", "offline": True,
        "happenedAt": at.isoformat() + "Z",
        "payload": {
            "checkinId": visit.id, "returnGift": True, "returnGiftName": "Car",
            "extraGift": {"name": "Teddy", "price": 50},
        },
    }, headers=auth)

    assert response.status_code == 200, response.get_json()
    db.session.expire_all()
    visit = db.session.get(CheckinSession, visit.id)
    assert not visit.auto_checked_out
    assert visit.check_out_time == at
    assert visit.return_gift_name == "Car"
    assert float(visit.total_amount) == float(visit.base_amount) + 50
    assert float(Invoice.query.filter_by(checkin_id=visit.id).one().amount) == float(visit.total_amount)
    stock = {g.name: g.stock_quantity for g in GiftOption.query.filter_by(firm_id=firms[0].id)}
    assert stock == {"Ball": 5, "Car": 4}, "the automatic gift went back on the shelf"


# ------------------------------------------------------------ daily stock in


def test_staff_add_the_days_stock_and_it_is_logged(client, staff, firms):
    stock_gifts("Ball", stock=2)
    gift = GiftOption.query.filter_by(firm_id=firms[0].id, name="Ball").one()

    added = client.post(f"/api/inventory/gifts/{gift.id}/add-stock", json={"quantity": 10}, headers=staff)
    socks = client.post("/api/inventory/socks/add-stock", json={"quantity": 5}, headers=staff)

    assert added.status_code == 200, added.get_json()
    assert added.get_json()["stockQuantity"] == 12
    assert socks.get_json()["socksStock"] == 1005
    log = client.get("/api/inventory/stock-entries", headers=staff).get_json()["entries"]
    assert {(e["itemName"], e["quantity"], e["stockAfter"], e["addedByName"]) for e in log} == {
        ("Ball", 10, 12, "Desk"), ("Socks", 5, 1005, "Desk"),
    }
    assert client.post(f"/api/inventory/gifts/{gift.id}/add-stock", json={"quantity": 0},
                       headers=staff).status_code == 400


# ------------------------------------------------------------ held entries


def test_a_held_entry_lists_for_30_minutes_and_is_never_a_visit(client, staff):
    form = {"phone": "9811000010", "parentName": "Riya", "kids": [{"name": "Kabir", "plannedDuration": 60}]}

    held = client.post("/api/held-entries", json={"form": form}, headers=staff)

    assert held.status_code == 201, held.get_json()
    listed = client.get("/api/held-entries", headers=staff).get_json()
    assert [(e["phone"], e["kidNames"], e["form"]) for e in listed] == [("9811000010", "Kabir", form)]
    assert CheckinSession.query.count() == 0

    HeldEntry.query.update({HeldEntry.expires_at: datetime.utcnow() - timedelta(seconds=1)})
    db.session.commit()
    assert client.get("/api/held-entries", headers=staff).get_json() == []


def test_a_picked_up_entry_is_released(client, staff):
    held = client.post("/api/held-entries", json={"form": {"phone": "9811000011"}}, headers=staff).get_json()

    assert client.delete(f"/api/held-entries/{held['id']}", headers=staff).status_code == 200
    assert client.get("/api/held-entries", headers=staff).get_json() == []


def test_the_same_family_is_held_once(client, staff):
    form = {"phone": "9811000012", "kids": [{"name": "Kabir"}, {"name": "Meera"}]}
    first = client.post("/api/held-entries", json={"form": form}, headers=staff)
    again = client.post("/api/held-entries", json={
        "form": {"phone": "9811000012", "kids": [{"name": "meera"}, {"name": "Kabir"}]},
    }, headers=staff)

    assert again.status_code == 409
    assert again.get_json()["heldEntryId"] == first.get_json()["id"]
    other_kids = client.post("/api/held-entries", json={"form": {"phone": "9811000012", "kids": [{"name": "Kabir"}]}},
                             headers=staff)
    assert other_kids.status_code == 201
    rehold = client.post("/api/held-entries", json={"form": form, "replaceId": first.get_json()["id"]}, headers=staff)
    assert rehold.status_code == 201, "a picked-up entry held again replaces itself"
    assert len(client.get("/api/held-entries", headers=staff).get_json()) == 2


def test_visits_carry_the_familys_alternate_number(client, auth):
    customer, child = make_family("9811000013")
    customer.alt_phone = "9811000014"
    db.session.commit()
    check_in(client, auth, customer, child)

    rows = client.get("/api/checkins?status=checked_in", headers=auth).get_json()
    assert [r["altPhone"] for r in rows] == ["9811000014"]


def test_the_app_runs_its_own_scheduled_jobs(app, client, auth, firms):
    """services.scheduler: one round checks out an overdue kid, without cron."""
    from app.services import scheduler
    switch_on(firms[0])
    customer, child = make_family("9811000015")
    visit = check_in(client, auth, customer, child)
    visit.check_in_time = datetime.utcnow() - timedelta(hours=3)
    db.session.commit()

    results = scheduler.run_once()

    assert results["auto check-out"] == 1
    assert db.session.get(CheckinSession, visit.id).status == "checked_out"


def test_an_empty_form_is_not_held(client, staff):
    assert client.post("/api/held-entries", json={"form": {}}, headers=staff).status_code == 400


# ------------------------------------------------------------ events and birthdays


def family_with_birthday(phone, kid, dob, firm, client, auth):
    customer, child = make_family(phone, kid_name=kid)
    child.dob = dob
    db.session.commit()
    visit = check_in(client, auth, customer, child)
    client.patch(f"/api/checkins/{visit.id}", json={}, headers=auth)
    return customer, child


def test_birthdays_by_month_and_all(client, auth, firms):
    family_with_birthday("9811000020", "Aarav", date(2019, 3, 14), firms[0], client, auth)
    family_with_birthday("9811000021", "Kiara", date(2020, 11, 2), firms[0], client, auth)

    march = client.get("/api/events/birthdays?month=3", headers=auth).get_json()
    everyone = client.get("/api/events/birthdays", headers=auth).get_json()

    assert [r["childName"] for r in march] == ["Aarav"]
    assert [r["childName"] for r in everyone] == ["Aarav", "Kiara"]
    assert everyone[0]["phone"] == "9811000020"
    assert client.get("/api/events/birthdays?month=13", headers=auth).status_code == 400


def test_bookings_are_kept_per_category_with_payment_and_receipt(client, auth):
    made = client.post("/api/events", json={
        "category": "school_picnic", "title": "DPS Class 3 picnic", "date": "2026-11-12",
        "contactName": "Mrs Rao", "amount": 6000, "paymentMethod": "split", "upiAmount": 4000,
    }, headers=auth)
    client.post("/api/events", json={
        "category": "birthday_party", "title": "Aarav's 6th", "date": "2026-11-02",
        "amount": 8000, "paymentMethod": "upi",
    }, headers=auth)

    assert made.status_code == 201, made.get_json()
    body = made.get_json()
    assert body["receiptNumber"].startswith("EVT-")
    assert (body["cashAmount"], body["upiAmount"]) == (2000, 4000)
    picnics = client.get("/api/events?category=school_picnic", headers=auth).get_json()
    assert [e["title"] for e in picnics] == ["DPS Class 3 picnic"]
    edited = client.patch(f"/api/events/{body['id']}", json={"notes": "Bus at 9"}, headers=auth)
    assert edited.get_json()["notes"] == "Bus at 9"

    pdf = client.get(f"/api/events/{body['id']}/receipt.pdf", headers=auth)
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf"
    from test_socks_line_item import receipt_text
    text = receipt_text(pdf.data)
    assert "School Picnic Receipt" in text and "6000.00" in text and "Cash Rs. 2000 + UPI Rs. 4000" in text


@pytest.mark.parametrize("body, expected", [
    ({"title": "", "date": "2026-10-31", "amount": 1, "paymentMethod": "cash"}, "title"),
    ({"title": "X", "date": "2026-10-31", "paymentMethod": "cash"}, "amount"),
    ({"title": "X", "date": "2026-10-31", "amount": 100}, "payment method"),
    ({"title": "X", "date": "2026-10-31", "amount": 100, "paymentMethod": "split", "upiAmount": 100}, "UPI part"),
    ({"category": "event", "title": "X", "date": "2026-10-31", "amount": 1, "paymentMethod": "cash"}, "category"),
])
def test_a_booking_needs_its_amount_and_payment(client, auth, body, expected):
    response = client.post("/api/events", json=dict({"category": "other"}, **body), headers=auth)
    assert response.status_code == 400
    assert expected in response.get_json()["error"]


def test_a_birthday_wish_goes_once_inside_the_window(client, auth, firms, app):
    now = datetime(2026, 11, 1, 6, 0)  # 11:30 IST
    family_with_birthday("9811000030", "Aarav", date(2019, 11, 10), firms[0], client, auth)
    family_with_birthday("9811000031", "Kiara", date(2019, 12, 25), firms[0], client, auth)
    config = get_or_create_system_config(firms[0].id)
    config.birthday_messages = True
    config.birthday_contact = "9822000000"
    config.birthday_website = "funkeymonkey.in"
    db.session.commit()

    with patch("app.services.notifications.send_whatsapp_template", return_value="wamid.1") as send:
        assert birthdays.run(now=now) == 1
        assert birthdays.run(now=now) == 0, "once a day"
        assert birthdays.run(now=now + timedelta(days=1)) == 0, "once per birthday"

    send.assert_called_once()
    args, kwargs = send.call_args
    assert args[0] == "9811000030"
    assert kwargs["params"] == ["Aarav", "9822000000", "funkeymonkey.in"]
    assert BirthdayNotice.query.count() == 1


def test_no_wish_when_switched_off_and_a_failed_one_is_retried(client, auth, firms):
    now = datetime(2026, 11, 1, 6, 0)
    family_with_birthday("9811000040", "Aarav", date(2019, 11, 5), firms[0], client, auth)

    with patch("app.services.notifications.send_whatsapp_template", return_value=None) as send:
        birthdays.run(now=now)
        send.assert_not_called()
        get_or_create_system_config(firms[0].id).birthday_messages = True
        db.session.commit()
        birthdays.run(now=now + timedelta(days=1))
    assert BirthdayNotice.query.count() == 0, "a send WhatsApp refused is tried again"

    with patch("app.services.notifications.send_whatsapp_template", return_value="wamid.2"):
        assert birthdays.run(now=now + timedelta(days=2)) == 1


def test_the_birthday_contact_number_defaults_to_the_clients(client, auth):
    config = client.get("/api/system-config", headers=auth).get_json()
    assert config["birthdayContact"] == "9000012345"
    assert config["birthdayWebsite"].startswith("Funkey Monkey Play Arena")

    pasted = client.post("/api/system-config", json={"birthdayWebsite": "Play Arena,\nDemo Branch"}, headers=auth)
    assert pasted.get_json()["birthdayWebsite"] == "Play Arena, Demo Branch", "kept on one line"


def test_birthday_settings_are_admin_only_and_checked(client, auth, staff):
    saved = client.post("/api/system-config", json={
        "birthdayMessages": True, "birthdayTemplate": "Birthday_Wish", "birthdayDaysAhead": 15,
        "autoCheckout": True, "autoCheckoutGraceMinutes": 60,
    }, headers=auth)
    assert saved.status_code == 200, saved.get_json()
    assert saved.get_json()["birthdayTemplate"] == "birthday_wish"
    assert saved.get_json()["autoCheckout"] is True
    assert client.post("/api/system-config", json={"birthdayTemplate": "bad name!"}, headers=auth).status_code == 400
    assert client.post("/api/system-config", json={"birthdayMessages": True}, headers=staff).status_code == 403


# ------------------------------------------------------------ the tablet


@pytest.fixture
def kiosk(app, firms):
    make_user("tablet@x.in", "kiosk", firms[0].id, name="Front Tablet")
    return headers(login(app.test_client(), "tablet@x.in"))


SUBMISSION = {
    "parentName": "Riya Shah", "phone": "9811000050", "altPhone": "9811000051",
    "kids": [
        {"name": "Kabir", "plannedDuration": 30},
        {"name": "Meera", "dob": "12/04/2019", "gender": "Female", "plannedDuration": 60},
    ],
}


def test_a_kiosk_session_does_not_lapse_and_reaches_nothing_else(client, kiosk):
    row = AuthToken.query.one()
    assert row.expires_at > datetime.utcnow() + timedelta(days=3000)
    assert client.get("/api/kiosk/config", headers=kiosk).status_code == 200
    for path in ("/api/checkins", "/api/customers/search?q=981", "/api/checkin-requests", "/api/system-config"):
        assert client.get(path, headers=kiosk).status_code == 403, path


def test_a_request_is_pending_until_reception_approves_it(client, kiosk, staff, firms):
    submitted = client.post("/api/kiosk/requests", json=SUBMISSION, headers=kiosk)
    again = client.post("/api/kiosk/requests", json=SUBMISSION, headers=kiosk)

    assert submitted.status_code == 201, submitted.get_json()
    assert again.status_code == 200 and again.get_json()["duplicate"], "a double tap is one request"
    assert set(submitted.get_json()) == {"id", "status", "duplicate"}, "the tablet never reads a family back"
    assert CheckinSession.query.count() == 0
    assert client.get("/api/checkin-requests/count", headers=staff).get_json() == {"pending": 1}

    request_id = submitted.get_json()["id"]
    refused = client.post(f"/api/checkin-requests/{request_id}/approve",
                          json={"paymentMethod": "split", "upiAmount": 1000}, headers=staff)
    assert refused.status_code == 400
    assert CheckinRequest.query.one().status == "pending", "a refused approval leaves it pending"

    config = get_or_create_system_config(firms[0].id)
    total = config.plan_30_price + config.plan_60_price
    approved = client.post(f"/api/checkin-requests/{request_id}/approve",
                           json={"paymentMethod": "split", "upiAmount": 100, "expectedAmount": total},
                           headers=staff)

    assert approved.status_code == 200, approved.get_json()
    visits = approved.get_json()["checkins"]
    assert [(v["childName"], v["plannedDuration"]) for v in visits] == [("Kabir", 30), ("Meera", 60)]
    assert sum(v["upiAmount"] for v in visits) == 100
    assert approved.get_json()["request"]["status"] == "approved"
    family = client.get("/api/customers?phone=9811000051", headers=staff).get_json()
    assert family["name"] == "Riya Shah" and family["phone"] == "9811000050"
    twice = client.post(f"/api/checkin-requests/{request_id}/approve",
                        json={"paymentMethod": "cash"}, headers=staff)
    assert twice.status_code == 409


def test_a_returning_family_and_kid_are_reused(client, kiosk, staff):
    customer, child = make_family("9811000060", kid_name="Kabir")
    body = dict(SUBMISSION, phone="9811000060", altPhone="", kids=[{"name": "kabir", "plannedDuration": 30}])
    request_id = client.post("/api/kiosk/requests", json=body, headers=kiosk).get_json()["id"]

    approved = client.post(f"/api/checkin-requests/{request_id}/approve",
                           json={"paymentMethod": "cash"}, headers=staff).get_json()

    assert approved["checkins"][0]["childId"] == child.id
    assert Child.query.count() == 1


def test_a_request_can_be_rejected(client, kiosk, staff):
    request_id = client.post("/api/kiosk/requests", json=SUBMISSION, headers=kiosk).get_json()["id"]

    rejected = client.post(f"/api/checkin-requests/{request_id}/reject", json={"reason": "Left"}, headers=staff)

    assert rejected.get_json()["status"] == "rejected"
    assert client.get("/api/checkin-requests", headers=staff).get_json() == []


@pytest.mark.parametrize("change, expected", [
    ({"phone": "123"}, "mobile"),
    ({"parentName": ""}, "name"),
    ({"kids": []}, "at least one"),
    ({"kids": [{"name": "Kabir", "plannedDuration": 45}]}, "30 or 60"),
])
def test_a_bad_submission_is_refused(client, kiosk, change, expected):
    response = client.post("/api/kiosk/requests", json=dict(SUBMISSION, **change), headers=kiosk)
    assert response.status_code == 400
    assert expected in response.get_json()["error"]


def test_only_an_admin_creates_a_kiosk_account(client, auth, firms):
    make_user("boss@x.in", "manager", firms[0].id)
    manager = headers(login(client, "boss@x.in"))
    body = {"email": "t2@x.in", "password": "pw12345", "name": "Tablet", "role": "kiosk", "firmId": firms[0].id}

    assert client.post("/api/auth/users", json=body, headers=manager).status_code == 403
    assert client.post("/api/auth/users", json=body, headers=auth).status_code == 201


# ------------------------------------------------------------ booking receipts on WhatsApp

EVENT_SENDER = "app.services.notifications.send_event_receipt_document"
BOOKING = {
    "category": "birthday_party", "title": "Aarav's 6th", "date": "2026-11-20",
    "contactName": "Riya", "contactPhone": "9811000070", "amount": 8000, "paymentMethod": "upi",
}


def test_a_booking_receipt_goes_on_whatsapp_where_receipts_are_on(client, auth, firms):
    with patch(EVENT_SENDER) as send:
        client.post("/api/events", json=BOOKING, headers=auth)
    send.assert_not_called()

    get_or_create_system_config(firms[0].id).whatsapp_receipts = True
    db.session.commit()
    with patch(EVENT_SENDER, return_value="wamid.EVT1") as send:
        made = client.post("/api/events", json=dict(BOOKING, title="Kiara's 4th"), headers=auth)

    assert made.status_code == 201
    args, kwargs = send.call_args
    assert args[0] == "9811000070" and args[2].startswith("EVT-")
    assert kwargs == {"booking": "Kiara's 4th", "receipt_number": made.get_json()["receiptNumber"], "amount": 8000.0}
    from app.models import Event
    assert db.session.get(Event, made.get_json()["id"]).receipt_sent


def test_a_booking_receipt_can_be_sent_by_hand(client, auth):
    made = client.post("/api/events", json=BOOKING, headers=auth).get_json()
    no_phone = client.post("/api/events", json=dict(BOOKING, contactPhone=""), headers=auth).get_json()

    with patch(EVENT_SENDER, return_value="wamid.EVT2"):
        sent = client.post(f"/api/events/{made['id']}/send-receipt", headers=auth)
    refused = client.post(f"/api/events/{no_phone['id']}/send-receipt", headers=auth)

    assert sent.status_code == 200 and sent.get_json()["receiptSent"] is True
    assert refused.status_code == 409 and "contact number" in refused.get_json()["error"]


# ------------------------------------------------------------ socks sizes added later, and on the tablet


def test_socks_added_mid_play_carry_their_sizes(client, auth):
    customer, child = make_family("9811000080")
    visit = check_in(client, auth, customer, child, socksQuantity=1, socksSizes=["3-7"])

    added = client.patch(f"/api/checkins/{visit.id}/add-socks", json={"quantity": 2, "sizes": ["L", "G"]}, headers=auth)
    too_many = client.patch(f"/api/checkins/{visit.id}/add-socks", json={"quantity": 1, "sizes": ["L", "G"]}, headers=auth)

    assert added.status_code == 200, added.get_json()
    assert added.get_json()["socksSizes"] == ["3-7", "L", "G"]
    assert too_many.status_code == 400


def test_reception_adds_socks_with_sizes_when_approving_a_tablet_request(client, kiosk, staff, firms):
    config = get_or_create_system_config(firms[0].id)
    body = dict(SUBMISSION, phone="9811000081", altPhone="", kids=[{"name": "Kabir", "plannedDuration": 30}])
    submitted = client.post("/api/kiosk/requests", json=body, headers=kiosk)
    assert submitted.status_code == 201, submitted.get_json()
    request_id = submitted.get_json()["id"]

    too_many = client.post(f"/api/checkin-requests/{request_id}/approve", json={
        "paymentMethod": "cash", "socksQuantity": 1, "socksSizes": ["L", "G"],
    }, headers=staff)
    approved = client.post(f"/api/checkin-requests/{request_id}/approve", json={
        "paymentMethod": "cash", "socksQuantity": 2, "socksSizes": ["1-3", "L"],
        "expectedAmount": config.plan_30_price + 2 * config.socks_price,
    }, headers=staff)

    assert too_many.status_code == 400
    assert approved.status_code == 200, approved.get_json()
    visit = approved.get_json()["checkins"][0]
    assert (visit["socksQuantity"], visit["socksSizes"]) == (2, ["1-3", "L"])


# ------------------------------------------------------------ booking money in the reports


def test_bookings_count_in_the_daily_and_monthly_totals(client, auth, firms):
    before = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    client.post("/api/events", json={
        "category": "school_picnic", "title": "DPS", "date": "2026-11-12",
        "amount": 6000, "paymentMethod": "split", "upiAmount": 4000,
    }, headers=auth)

    after = client.get("/api/dashboard/manager-summary", headers=auth).get_json()

    assert after["eventBookings"] == 1 and after["eventAmount"] == 6000
    assert after["totalRevenue"] == before["totalRevenue"] + 6000
    assert after["cashCollection"] == before["cashCollection"] + 2000
    assert after["upiCollection"] == before["upiCollection"] + 4000
    assert after["eventsByCategory"] == {"school_picnic": {"count": 1, "amount": 6000.0}}
    now = datetime.utcnow() + timedelta(hours=5, minutes=30)
    month = client.get(f"/api/dashboard/monthly-report?year={now.year}&month={now.month}", headers=auth).get_json()
    assert month["summary"]["eventAmount"] == 6000
    assert month["summary"]["totalRevenue"] == month["summary"]["playRevenue"] + 6000


def test_turning_auto_checkout_on_checks_overdue_kids_out_at_once(client, auth):
    customer, child = make_family("9811000090")
    visit = check_in(client, auth, customer, child)
    visit.check_in_time = datetime.utcnow() - timedelta(hours=3)
    db.session.commit()

    client.post("/api/system-config", json={"autoCheckout": True}, headers=auth)

    db.session.expire_all()
    assert db.session.get(CheckinSession, visit.id).status == "checked_out", "no wait for the next minute"
