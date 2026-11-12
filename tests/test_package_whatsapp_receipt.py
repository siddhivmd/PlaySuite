"""A package sale's receipt on WhatsApp.

Same rules as the visit receipt (test_whatsapp_receipts.py):

  * Automatic only where the zone has WhatsApp Receipts switched on.
  * A send never affects the sale: it runs after the sale is recorded, and a
    failure leaves the purchase in place, marked as not sent.
  * The PDF travels as an uploaded document, never a link.
  * Delivery status flows back through the webhook.
  * Template names come from config, since Meta never renames a template.
"""
from unittest.mock import patch

from app.extensions import db
from app.models import PackagePurchase
from conftest import headers, make_family
from test_package_redemption import add_plan, admin, auth, sell  # noqa: F401 -- fixtures

SENDER = "app.blueprints.packages.notifications.send_package_receipt_document"


def sale(client, auth, phone="9800000101", kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    plan = add_plan(client, auth, name=f"5 Hours {phone}", hours=5, price=1500)
    return sell(client, auth, customer.id, child.id, plan["id"])


def receipts_on(client, auth):
    assert client.post("/api/system-config", json={"whatsappReceipts": True}, headers=auth).status_code == 200


def test_a_sale_sends_nothing_while_receipts_are_off(client, auth):
    with patch(SENDER) as send:
        purchase = sale(client, auth)
    send.assert_not_called()
    assert purchase["receiptSent"] is False


def test_a_sale_sends_the_receipt_once_receipts_are_on(client, auth):
    receipts_on(client, auth)
    with patch(SENDER, return_value="wamid.PKG1") as send:
        purchase = sale(client, auth, kid="Aarav")

    send.assert_called_once()
    assert purchase["receiptSent"] is True
    row = db.session.get(PackagePurchase, purchase["id"])
    assert row.receipt_whatsapp_message_id == "wamid.PKG1"

    pdf = send.call_args.args[1]
    kwargs = send.call_args.kwargs
    assert pdf.startswith(b"%PDF"), "the receipt bytes, not a URL"
    assert send.call_args.args[2] == f"{purchase['purchaseNumber']}.pdf"
    assert kwargs["child_name"] == "Aarav"
    assert kwargs["hours"] == 5
    assert kwargs["amount"] == 1500
    assert kwargs["purchase_number"] == purchase["purchaseNumber"]


def test_a_failed_send_leaves_the_sale_recorded(client, auth):
    receipts_on(client, auth)
    with patch(SENDER, side_effect=RuntimeError("Meta is down")):
        purchase = sale(client, auth)
    row = db.session.get(PackagePurchase, purchase["id"])
    assert row is not None and row.receipt_sent is False


def test_the_receipt_can_be_sent_by_hand(client, auth):
    purchase = sale(client, auth)
    with patch(SENDER, return_value="wamid.PKG2"):
        response = client.post(f"/api/packages/purchases/{purchase['id']}/send-receipt", headers=auth)
    assert response.status_code == 200
    assert response.get_json()["receiptSent"] is True


def test_a_failed_manual_send_says_so(client, auth):
    purchase = sale(client, auth)
    with patch(SENDER, return_value=None):
        response = client.post(f"/api/packages/purchases/{purchase['id']}/send-receipt", headers=auth)
    assert response.status_code == 409
    assert "WhatsApp" in response.get_json()["error"]


def test_another_zone_cannot_send_this_zone_s_receipt(client, firms, admin):
    purchase = sale(client, headers(admin, firms[0].id))
    other = headers(admin, firms[1].id)
    assert client.post(f"/api/packages/purchases/{purchase['id']}/send-receipt", headers=other).status_code == 404


def test_the_webhook_marks_a_package_receipt_delivered_or_failed(client, auth):
    purchase = sale(client, auth)
    with patch(SENDER, return_value="wamid.PKG3"):
        client.post(f"/api/packages/purchases/{purchase['id']}/send-receipt", headers=auth)

    client.post("/webhooks/whatsapp", json={"entry": [{"changes": [{"value": {"statuses": [
        {"id": "wamid.PKG3", "status": "failed"}]}}]}]})
    db.session.expire_all()
    assert db.session.get(PackagePurchase, purchase["id"]).receipt_sent is False

    client.post("/webhooks/whatsapp", json={"entry": [{"changes": [{"value": {"statuses": [
        {"id": "wamid.PKG3", "status": "delivered"}]}}]}]})
    db.session.expire_all()
    assert db.session.get(PackagePurchase, purchase["id"]).receipt_sent is True


def test_template_names_come_from_config(app):
    """A template created as visit_receipt_ is matched by setting the name, not
    by re-submitting it for another review."""
    from app.services import notifications

    app.config.update(WHATSAPP_TOKEN="t", WHATSAPP_PHONE_NUMBER_ID="123",
                      WHATSAPP_RECEIPT_TEMPLATE="visit_receipt_",
                      WHATSAPP_PACKAGE_RECEIPT_TEMPLATE="package_receipt")
    with app.test_request_context():
        with patch("app.services.notifications.upload_whatsapp_document", return_value="MEDIA1"), \
             patch("app.services.notifications.requests.post") as post:
            post.return_value.json.return_value = {"messages": [{"id": "wamid.X"}]}
            post.return_value.raise_for_status.return_value = None
            notifications.send_receipt_document("9600000001", b"%PDF", "r.pdf", "Aarav", "B1", 250.0)
            assert post.call_args.kwargs["json"]["template"]["name"] == "visit_receipt_"

            notifications.send_package_receipt_document(
                "9600000001", b"%PDF", "PKG-1.pdf", package_name="5 Hours", child_name="Aarav",
                hours=5, valid_until="15 Nov 2026", purchase_number="PKG-1", amount=1500.0,
            )
            body = post.call_args.kwargs["json"]["template"]
            assert body["name"] == "package_receipt"
            params = [p["text"] for p in body["components"][1]["parameters"]]
            assert params == ["5 Hours", "Aarav", "5", "15 Nov 2026", "PKG-1", "1500.00"]
            assert body["components"][0]["parameters"][0]["document"]["id"] == "MEDIA1"
