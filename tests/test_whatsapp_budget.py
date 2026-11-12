"""The monthly cap on WhatsApp spending, across every branch.

  * Every message Meta accepts is counted, whatever it is.
  * Past the cap nothing is sent at all — automatic or by hand — and reception
    is told why.
  * Only the Admin sees the usage and changes the cap.
  * The month is the IST calendar month.
"""
from datetime import datetime
from unittest.mock import patch

import pytest

from app.extensions import db
from app.models import WhatsAppMessage
from app.services import whatsapp_budget
from conftest import headers, login, make_family, make_user


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def fill(n, when=None):
    for i in range(n):
        db.session.add(WhatsAppMessage(template="visit_receipt", message_id=f"wamid.{i}",
                                       sent_at=when or datetime.utcnow()))
    db.session.commit()


def configured(app):
    app.config.update(WHATSAPP_TOKEN="t", WHATSAPP_PHONE_NUMBER_ID="123",
                      WHATSAPP_PRICE_PER_MESSAGE=1.0, WHATSAPP_MONTHLY_CAP=3)


def test_a_sent_message_is_counted(app):
    from app.services import notifications
    configured(app)
    with app.test_request_context(), patch("app.services.notifications.requests.post") as post:
        post.return_value.json.return_value = {"messages": [{"id": "wamid.A"}]}
        assert notifications.send_cancellation_notice("9600000001", "Aarav", "x", 0) == "wamid.A"
        db.session.commit()
    assert WhatsAppMessage.query.filter_by(message_id="wamid.A").count() == 1


def test_past_the_cap_nothing_is_sent(app):
    from app.services import notifications
    configured(app)
    fill(3)  # 3 x Rs 1 = the Rs 3 cap
    with app.test_request_context(), patch("app.services.notifications.requests.post") as post:
        assert notifications.send_cancellation_notice("9600000001", "Aarav", "x", 0) is None
        assert notifications.upload_whatsapp_document(b"%PDF", "r.pdf") is None
    post.assert_not_called()


def test_last_month_does_not_count(app):
    configured(app)
    fill(3, when=datetime(2020, 1, 15))
    with app.test_request_context():
        assert whatsapp_budget.can_send()


def test_the_month_starts_at_ist_midnight():
    # 1 Nov 00:10 IST is 31 Oct 18:40 UTC -- already November.
    start = whatsapp_budget.month_start_utc(datetime(2026, 10, 31, 18, 40))
    assert start == datetime(2026, 10, 31, 18, 30)


def test_a_manual_receipt_past_the_cap_says_why(client, firms, admin, app):
    configured(app)
    auth = headers(admin, firms[0].id)
    customer, child = make_family("9600000002")
    row = client.post("/api/checkins", json={"customerId": customer.id, "childIds": [child.id],
                                             "plannedDuration": 30, "paymentMethod": "cash"},
                      headers=auth).get_json()[0]
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)
    fill(3)
    response = client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)
    assert response.status_code == 409
    assert "limit" in response.get_json()["error"]


def test_the_admin_sees_usage_and_sets_the_cap(client, firms, admin, app):
    app.config.update(WHATSAPP_PRICE_PER_MESSAGE=0.5, WHATSAPP_MONTHLY_CAP=1000)
    fill(4)
    auth = headers(admin, firms[0].id)
    usage = client.get("/api/system-config/whatsapp-usage", headers=auth).get_json()
    assert usage["messagesSent"] == 4 and usage["estimatedSpend"] == 2.0 and usage["monthlyCap"] == 1000
    assert usage["limitReached"] is False

    saved = client.post("/api/system-config/whatsapp-usage", json={"monthlyCap": 2}, headers=auth)
    assert saved.status_code == 200
    assert saved.get_json()["monthlyCap"] == 2 and saved.get_json()["limitReached"] is True


@pytest.mark.parametrize("bad", [-1, "abc", True, None])
def test_a_bad_cap_is_refused(client, firms, admin, bad):
    response = client.post("/api/system-config/whatsapp-usage", json={"monthlyCap": bad},
                           headers=headers(admin, firms[0].id))
    assert response.status_code == 400


def test_a_manager_cannot_see_or_change_it(client, firms):
    make_user("mgr@x.in", "manager", firms[0].id)
    manager = headers(login(client, "mgr@x.in"))
    assert client.get("/api/system-config/whatsapp-usage", headers=manager).status_code == 403
    assert client.post("/api/system-config/whatsapp-usage", json={"monthlyCap": 5},
                       headers=manager).status_code == 403
