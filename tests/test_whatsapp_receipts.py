"""Sending a receipt to the parent on WhatsApp.

The rules these pin down:

  * Deploying this changes nothing. Auto-send is off on every firm until an
    admin turns it on, so no customer is messaged and no money is spent by the
    act of shipping it.
  * A send never affects the sale. The visit is checked out, billed and
    invoiced before this runs; a missing phone number, an unconfigured
    WhatsApp account or an outage at Meta must leave all of that intact.
  * The receipt PDF is uploaded to Meta, never published. A URL Meta could
    fetch is a URL anyone could fetch.
  * Delivery status flows back for receipts as well as cancellations.
"""
from unittest.mock import patch

import pytest

from app.extensions import db
from app.models import CheckinSession, Invoice, SystemConfig
from conftest import headers, login, make_family, make_user

PLAN_30 = 30


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def check_in(client, auth, phone="9600000001"):
    customer, child = make_family(phone)
    response = client.post(
        "/api/checkins",
        json={
            "customerId": customer.id,
            "childIds": [child.id],
            "plannedDuration": PLAN_30,
            "paymentMethod": "cash",
        },
        headers=auth,
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def checked_out(client, auth, phone="9600000001"):
    row = check_in(client, auth, phone)
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)
    return row


# ------------------------------------------------------------- the default


def test_auto_send_is_off_on_every_firm(client, firms, admin):
    """Shipping this must message nobody until someone decides otherwise."""
    for firm in firms:
        config = client.get("/api/system-config", headers=headers(admin, firm.id)).get_json()
        assert config["whatsappReceipts"] is False


def test_checking_out_sends_nothing_while_it_is_off(client, firms, admin):
    auth = headers(admin, firms[0].id)
    with patch("app.services.notifications.send_receipt_document") as send:
        row = checked_out(client, auth)
    send.assert_not_called()

    session = db.session.get(CheckinSession, row["id"])
    assert session.receipt_sent is False
    assert session.receipt_whatsapp_message_id is None


# ----------------------------------------------------------------- sending


def test_reception_can_send_a_receipt_by_hand(client, firms, admin):
    """Available whether or not auto-send is on: a parent asking at the counter
    should get their bill either way."""
    auth = headers(admin, firms[0].id)
    row = checked_out(client, auth)

    with patch("app.blueprints.checkins.notifications.send_receipt_document",
               return_value="wamid.TEST1") as send:
        response = client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)

    assert response.status_code == 200
    assert response.get_json()["receiptSent"] is True
    send.assert_called_once()

    session = db.session.get(CheckinSession, row["id"])
    assert session.receipt_whatsapp_message_id == "wamid.TEST1"
    assert session.receipt_sent_at is not None


def test_the_pdf_itself_is_handed_to_the_sender(client, firms, admin):
    """Not a link. A receipt URL Meta could fetch is one anyone could fetch."""
    auth = headers(admin, firms[0].id)
    row = checked_out(client, auth)

    with patch("app.blueprints.checkins.notifications.send_receipt_document",
               return_value="wamid.TEST2") as send:
        client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)

    kwargs = send.call_args.kwargs
    pdf = send.call_args.args[1]
    assert pdf.startswith(b"%PDF"), "the receipt bytes, not a URL"
    assert kwargs["bill_number"] == row["billNumber"]
    assert kwargs["filename"].endswith(".pdf")
    assert row["billNumber"] in kwargs["filename"], "the parent sees the bill number"
    assert kwargs["amount"] == 250


def test_auto_send_fires_at_checkout_once_enabled(client, firms, admin):
    auth = headers(admin, firms[0].id)
    assert client.post(
        "/api/system-config", json={"whatsappReceipts": True}, headers=auth
    ).status_code == 200

    with patch("app.blueprints.checkins.notifications.send_receipt_document",
               return_value="wamid.AUTO") as send:
        row = checked_out(client, auth)

    send.assert_called_once()
    session = db.session.get(CheckinSession, row["id"])
    assert session.receipt_sent is True
    assert session.receipt_whatsapp_message_id == "wamid.AUTO"


def test_enabling_it_for_one_zone_leaves_the_others_alone(client, firms, admin):
    client.post(
        "/api/system-config", json={"whatsappReceipts": True}, headers=headers(admin, firms[0].id)
    )
    for firm in firms[1:]:
        config = client.get("/api/system-config", headers=headers(admin, firm.id)).get_json()
        assert config["whatsappReceipts"] is False


def test_only_an_admin_can_turn_it_on(client, firms, admin):
    make_user("mgr@x.in", "manager", firms[0].id, name="Manager")
    manager = login(client, "mgr@x.in")
    refused = client.post(
        "/api/system-config", json={"whatsappReceipts": True}, headers=headers(manager, firms[0].id)
    )
    assert refused.status_code == 403
    config = client.get("/api/system-config", headers=headers(admin, firms[0].id)).get_json()
    assert config["whatsappReceipts"] is False


@pytest.mark.parametrize("sent,expected", [
    (True, True), ("true", True), (1, True), ("on", True),
    (False, False), ("false", False), (0, False), ("nonsense", False),
])
def test_the_switch_reads_off_unless_it_clearly_means_on(client, firms, admin, sent, expected):
    """A switch that read "false" as on would start messaging real customers."""
    auth = headers(admin, firms[0].id)
    client.post("/api/system-config", json={"whatsappReceipts": sent}, headers=auth)
    assert client.get("/api/system-config", headers=auth).get_json()["whatsappReceipts"] is expected


# ------------------------------------------------- a send never breaks a sale


def test_a_failed_send_leaves_the_checkout_billed(client, firms, admin):
    """The visit is already checked out and invoiced when this runs."""
    auth = headers(admin, firms[0].id)
    client.post("/api/system-config", json={"whatsappReceipts": True}, headers=auth)

    with patch("app.blueprints.checkins.notifications.send_receipt_document", return_value=None):
        row = check_in(client, auth)
        response = client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)

    assert response.status_code == 200, "the checkout must still succeed"
    assert response.get_json()["totalAmount"] == 250
    assert Invoice.query.filter_by(checkin_id=row["id"]).count() == 1

    session = db.session.get(CheckinSession, row["id"])
    assert session.status == "checked_out"
    assert session.receipt_sent is False, "and it is honest that nothing was sent"


def test_a_sender_that_raises_does_not_break_the_checkout(client, firms, admin):
    """Meta timing out, the PDF failing to build -- the till still completes."""
    auth = headers(admin, firms[0].id)
    client.post("/api/system-config", json={"whatsappReceipts": True}, headers=auth)

    with patch("app.blueprints.checkins.notifications.send_receipt_document",
               side_effect=RuntimeError("Meta is down")):
        row = check_in(client, auth)
        response = client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)

    assert response.status_code == 200
    assert Invoice.query.filter_by(checkin_id=row["id"]).count() == 1
    assert db.session.get(CheckinSession, row["id"]).status == "checked_out"


def test_a_booking_with_no_number_is_refused_clearly(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = checked_out(client, auth)
    session = db.session.get(CheckinSession, row["id"])
    session.phone = ""
    db.session.commit()

    response = client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)
    assert response.status_code == 409
    assert "mobile number" in response.get_json()["error"]


def test_a_receipt_cannot_be_sent_before_checkout(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth)
    response = client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)
    assert response.status_code == 409
    assert "check-out" in response.get_json()["error"]


def test_a_cancelled_session_gets_a_refund_slip_not_a_receipt(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = check_in(client, auth)
    client.post(
        f"/api/checkins/{row['id']}/cancel",
        json={"reason": "Emergency", "refundAmount": 250},
        headers=auth,
    )
    response = client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)
    assert response.status_code == 409
    assert "refund slip" in response.get_json()["error"]


def test_another_zone_cannot_send_this_zone_s_receipt(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = checked_out(client, auth)
    other = headers(admin, firms[1].id)
    assert client.post(f"/api/checkins/{row['id']}/send-receipt", headers=other).status_code == 404


# --------------------------------------------------------- delivery status


def test_the_webhook_confirms_a_delivered_receipt(client, firms, admin):
    auth = headers(admin, firms[0].id)
    row = checked_out(client, auth)
    with patch("app.blueprints.checkins.notifications.send_receipt_document",
               return_value="wamid.DELIVER"):
        client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)

    client.post("/webhooks/whatsapp", json={
        "entry": [{"changes": [{"value": {"statuses": [
            {"id": "wamid.DELIVER", "status": "delivered"}
        ]}}]}]
    })
    assert db.session.get(CheckinSession, row["id"]).receipt_sent is True


def test_the_webhook_marks_a_failed_receipt_as_not_sent(client, firms, admin):
    """So the counter can see it needs sending again."""
    auth = headers(admin, firms[0].id)
    row = checked_out(client, auth)
    with patch("app.blueprints.checkins.notifications.send_receipt_document",
               return_value="wamid.FAIL"):
        client.post(f"/api/checkins/{row['id']}/send-receipt", headers=auth)

    client.post("/webhooks/whatsapp", json={
        "entry": [{"changes": [{"value": {"statuses": [
            {"id": "wamid.FAIL", "status": "failed"}
        ]}}]}]
    })
    assert db.session.get(CheckinSession, row["id"]).receipt_sent is False


def test_a_failed_status_logs_meta_s_reason(client, firms, admin, caplog):
    """Without the reason, "failed" can't be told apart: number not on
    WhatsApp, a template problem, a media problem."""
    import logging

    with caplog.at_level(logging.WARNING, logger="app.blueprints.webhooks"):
        client.post("/webhooks/whatsapp", json={"entry": [{"changes": [{"value": {"statuses": [{
            "id": "wamid.WHY", "status": "failed", "recipient_id": "919800000001",
            "errors": [{"code": 131026, "title": "Message undeliverable",
                        "error_data": {"details": "Receiver is incapable of receiving this message"}}],
        }]}}]}]})
    logged = caplog.text
    assert "wamid.WHY" in logged and "131026" in logged and "Message undeliverable" in logged
    assert "919800000001" not in logged, "no phone numbers in the log"


def test_an_unknown_message_id_is_ignored(client, firms, admin):
    """Some other message on the same WhatsApp number is not an error."""
    response = client.post("/webhooks/whatsapp", json={
        "entry": [{"changes": [{"value": {"statuses": [
            {"id": "wamid.SOMEONE_ELSE", "status": "delivered"}
        ]}}]}]
    })
    assert response.status_code == 200


# ------------------------------------------------------ the sender itself


def test_nothing_is_sent_when_whatsapp_is_not_configured(app):
    """Which is the state on every install until the tokens are filled in."""
    from app.services import notifications

    app.config["WHATSAPP_TOKEN"] = ""
    app.config["WHATSAPP_PHONE_NUMBER_ID"] = ""
    with app.test_request_context():
        assert notifications.upload_whatsapp_document(b"%PDF-1.4", "r.pdf") is None
        assert notifications.send_receipt_document(
            "9600000001", b"%PDF-1.4", "r.pdf", "Aarav", "BILL-1", 250.0
        ) is None


def test_the_document_rides_as_a_media_id_and_the_header_comes_first(app):
    """Meta rejects a template whose components are out of order, and a media
    id is what keeps the PDF off the public internet."""
    from app.services import notifications

    app.config["WHATSAPP_TOKEN"] = "t"
    app.config["WHATSAPP_PHONE_NUMBER_ID"] = "123"

    with app.test_request_context():
        with patch("app.services.notifications.upload_whatsapp_document", return_value="MEDIA1"), \
             patch("app.services.notifications.requests.post") as post:
            post.return_value.json.return_value = {"messages": [{"id": "wamid.X"}]}
            post.return_value.raise_for_status.return_value = None
            message_id = notifications.send_receipt_document(
                "9600000001", b"%PDF-1.4", "Receipt-B1.pdf", "Aarav", "B1", 250.0
            )

    assert message_id == "wamid.X"
    components = post.call_args.kwargs["json"]["template"]["components"]
    assert [c["type"] for c in components] == ["header", "body"]
    document = components[0]["parameters"][0]["document"]
    assert document["id"] == "MEDIA1"
    assert document["filename"] == "Receipt-B1.pdf"
    assert "link" not in document, "a public URL would expose every customer's bill"


def test_a_failed_upload_stops_the_send(app):
    """No point sending a document template with nothing to attach."""
    from app.services import notifications

    app.config["WHATSAPP_TOKEN"] = "t"
    app.config["WHATSAPP_PHONE_NUMBER_ID"] = "123"
    with app.test_request_context():
        with patch("app.services.notifications.upload_whatsapp_document", return_value=None), \
             patch("app.services.notifications.requests.post") as post:
            assert notifications.send_receipt_document(
                "9600000001", b"%PDF", "r.pdf", "Aarav", "B1", 250.0
            ) is None
        post.assert_not_called()


def test_an_indian_number_gets_its_country_code_once(app):
    from app.services import notifications

    assert notifications._to_whatsapp_number("9876543210") == "919876543210"
    assert notifications._to_whatsapp_number("919876543210") == "919876543210"
