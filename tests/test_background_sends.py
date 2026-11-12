"""Automatic WhatsApp sends don't hold up the counter (services.background).

In production they run in a background thread; the tests run them inline. Both
paths: a checkout, sale or cancellation answers with its result even when the
send fails, and the checkout says the receipt is on its way.
"""
import threading
from unittest.mock import patch

import pytest

from app.extensions import db
from app.models import Cancellation, CheckinSession
from app.services import background
from conftest import headers, login, make_family, make_user


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def check_in(client, auth, phone="9610000001"):
    customer, child = make_family(phone)
    return client.post("/api/checkins", json={"customerId": customer.id, "childIds": [child.id],
                                              "plannedDuration": 30, "paymentMethod": "cash"},
                       headers=auth).get_json()[0]


def test_a_checkout_says_its_receipt_is_on_the_way(client, firms, admin):
    auth = headers(admin, firms[0].id)
    client.post("/api/system-config", json={"whatsappReceipts": True}, headers=auth)
    row = check_in(client, auth)
    with patch("app.services.visits.notifications.send_receipt_document", return_value="wamid.Q"):
        out = client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth).get_json()
    assert out["receiptQueued"] is True
    assert db.session.get(CheckinSession, row["id"]).receipt_whatsapp_message_id == "wamid.Q"


def test_no_queue_when_receipts_are_off(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, "9610000002")
    out = client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth).get_json()
    assert out["receiptQueued"] is False


def test_a_cancellation_notice_is_still_recorded(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, "9610000003")
    with patch("app.blueprints.checkins.notifications.send_cancellation_notice", return_value="wamid.C"):
        out = client.post(f"/api/checkins/{row['id']}/cancel", json={"reason": "x", "refundAmount": 0},
                          headers=auth)
    assert out.status_code == 200
    db.session.expire_all()
    cancellation = Cancellation.query.filter_by(checkin_id=row["id"]).one()
    assert cancellation.whatsapp_message_id == "wamid.C" and cancellation.notified is True


def test_a_failing_notice_does_not_fail_the_cancellation(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth, "9610000004")
    with patch("app.blueprints.checkins.notifications.send_cancellation_notice",
               side_effect=RuntimeError("Meta is down")):
        out = client.post(f"/api/checkins/{row['id']}/cancel", json={"reason": "x", "refundAmount": 0},
                          headers=auth)
    assert out.status_code == 200
    assert db.session.get(CheckinSession, row["id"]).status == "cancelled"


def test_in_production_the_job_runs_in_its_own_thread(app):
    app.config["WHATSAPP_SEND_IN_BACKGROUND"] = True
    ran = threading.Event()
    seen = {}

    def job(value):
        seen["value"] = value
        seen["thread"] = threading.current_thread().name
        ran.set()

    with app.test_request_context():
        background.run_soon(job, 42)
    assert ran.wait(5), "the job ran"
    assert seen["value"] == 42 and seen["thread"] != threading.main_thread().name
