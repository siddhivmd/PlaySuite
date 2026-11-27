"""Birthday invitation cards: drawn with the child's name, sent to the family's
WhatsApp when a party is booked, reachable by its own link (never the
booking's payment page), and sent again when the party changes."""
import io
from unittest.mock import patch

from PIL import Image

from app.extensions import db
from app.fm_models import NotificationLog, PartyBooking
from app.models import Event
from app.services import invitations
from tests.conftest import headers, login, make_user
from tests.test_fm_party import _day, _hold_body, setup  # noqa: F401


def _cards(related_type=None, related_id=None):
    q = NotificationLog.query.filter_by(event="party_invitation")
    if related_type:
        q = q.filter_by(related_type=related_type, related_id=related_id)
    return q.order_by(NotificationLog.id).all()


def _manager(client, firm):
    make_user("mgr@fm.in", "manager", firm.id)
    return headers(login(client, "mgr@fm.in"))


def _paid(client, setup, manager, day=None, **extra):  # noqa: F811
    body = _hold_body(setup, day or _day(1), payment={"method": "card", "amount": 1000}, **extra)
    r = client.post("/api/party/bookings", json=body, headers=manager)
    assert r.status_code == 201, r.get_json()
    return r.get_json()


def test_the_card_is_a_portrait_png_with_the_childs_details():
    png = invitations.render_card({"child": "Aarav", "age": 6, "date": _day(5), "start": "16:00", "end": "18:00",
                                   "venue": "Funkey Monkey · Jungle Hall", "address": "Viman Nagar, Pune",
                                   "host": "Rahul", "phone": "9876543210", "cancelled": False})
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG" and image.size == invitations.CARD_SIZE
    # A very long name, no age and no time still draw.
    assert invitations.render_card({"child": "A" * 120, "age": None, "date": None, "start": None, "end": None,
                                    "venue": "", "address": "", "host": "", "phone": "", "cancelled": False})


def test_a_paid_party_sends_its_invitation_card(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    booking = _paid(client, setup, manager)
    rows = _cards("party_booking", booking["id"])
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "simulated" and row.recipient == "9876543210" and "Aarav" in row.body
    stored = db.session.get(PartyBooking, booking["id"])
    assert stored.invite_token and stored.invite_token != stored.public_token
    assert f"/invite/{stored.invite_token}" in row.body
    # The booking's detail shows it to staff.
    detail = client.get(f"/api/party/bookings/{booking['id']}", headers=manager).get_json()
    assert detail["invitation"]["available"] and detail["invitation"]["last"]["status"] == "simulated"

    page = client.get(f"/invite/{stored.invite_token}")
    assert page.status_code == 200 and "Aarav" in page.get_data(as_text=True)
    # The guests' page never leads to the family's booking and payment page.
    assert stored.public_token not in page.get_data(as_text=True)
    image = client.get(f"/invite/{stored.invite_token}.png")
    assert image.status_code == 200 and image.mimetype == "image/png"
    assert client.get("/invite/not-a-real-token").status_code == 404
    assert client.get("/invite/not-a-real-token.png").status_code == 404


def test_an_unpaid_hold_sends_nothing_until_staff_send_it(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    r = client.post("/api/party/bookings", json=_hold_body(setup, _day(1)), headers=manager)
    booking = r.get_json()
    assert booking["status"] == "pending" and not _cards()
    sent = client.post(f"/api/party/bookings/{booking['id']}/send-invitation", headers=manager)
    assert sent.status_code == 200 and sent.get_json()["invitation"]["available"]
    assert len(_cards("party_booking", booking["id"])) == 1


def test_a_rescheduled_party_gets_a_new_card_and_a_cancelled_one_says_so(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    booking = _paid(client, setup, manager)
    new_day = _day(2)
    r = client.post(f"/api/party/bookings/{booking['id']}/reschedule", headers=manager,
                    json={"date": new_day.isoformat(), "roomId": setup["rooms"][0].id, "slotId": setup["slots"][1].id})
    assert r.status_code == 200, r.get_json()
    assert len(_cards("party_booking", booking["id"])) == 2
    # Changing the child's name sends one more.
    client.patch(f"/api/party/bookings/{booking['id']}", json={"childName": "Aarav Sharma"}, headers=manager)
    rows = _cards("party_booking", booking["id"])
    assert len(rows) == 3 and "Aarav Sharma" in rows[-1].body

    token = db.session.get(PartyBooking, booking["id"]).invite_token
    client.post(f"/api/party/bookings/{booking['id']}/cancel", headers=manager,
                json={"reason": "Family travelling", "refundAmount": 0})
    assert client.get(f"/invite/{token}.png").status_code == 410
    assert "cancelled" in client.get(f"/invite/{token}").get_data(as_text=True)
    assert client.post(f"/api/party/bookings/{booking['id']}/send-invitation", headers=manager).status_code == 409


def test_an_events_birthday_booking_sends_the_card(client, firms):
    manager = _manager(client, firms[0])
    day = (_day(3)).isoformat()
    r = client.post("/api/events", headers=manager, json={
        "category": "birthday_party", "title": "Riya", "childAge": 5, "startTime": "16:30", "date": day,
        "contactName": "Neha Kapoor", "contactPhone": "9811223344", "amount": 12000, "paymentMethod": "cash"})
    assert r.status_code == 201, r.get_json()
    event = r.get_json()
    assert event["childAge"] == 5 and event["startTime"] == "16:30" and event["inviteSentAt"]
    assert event["invitation"]["available"]
    rows = _cards("event", event["id"])
    assert len(rows) == 1 and rows[0].recipient == "9811223344" and "Riya" in rows[0].body
    token = db.session.get(Event, event["id"]).invite_token
    page = client.get(f"/invite/{token}").get_data(as_text=True)
    assert "Riya" in page and "is turning 5!" in page

    # A new date sends a new card; a change to the notes does not.
    client.patch(f"/api/events/{event['id']}", headers=manager, json={"date": (_day(4)).isoformat()})
    client.patch(f"/api/events/{event['id']}", headers=manager, json={"notes": "Bring candles"})
    assert len(_cards("event", event["id"])) == 2
    # Sent again on request.
    assert client.post(f"/api/events/{event['id']}/send-invitation", headers=manager).status_code == 200
    assert len(_cards("event", event["id"])) == 3


def test_events_birthday_details_are_checked_and_other_bookings_get_no_card(client, firms):
    manager = _manager(client, firms[0])
    base = {"category": "birthday_party", "title": "Zara", "date": _day(3).isoformat(), "contactPhone": "9811223344",
            "amount": 100, "paymentMethod": "cash"}
    for bad in ({"childAge": 0}, {"childAge": 40}, {"childAge": "five"}, {"startTime": "25:99"}, {"startTime": 5}):
        assert client.post("/api/events", headers=manager, json={**base, **bad}).status_code == 400, bad
    picnic = client.post("/api/events", headers=manager, json={**base, "category": "school_picnic"}).get_json()
    assert not _cards("event", picnic["id"])
    assert client.post(f"/api/events/{picnic['id']}/send-invitation", headers=manager).status_code == 400
    no_phone = client.post("/api/events", headers=manager, json={**base, "contactPhone": ""}).get_json()
    assert not _cards("event", no_phone["id"])


def test_with_whatsapp_set_up_the_card_is_queued_then_sent_as_an_image(client, app, firms, setup):  # noqa: F811
    app.config.update(WHATSAPP_TOKEN="t", WHATSAPP_PHONE_NUMBER_ID="p")
    manager = _manager(client, firms[0])
    booking = _paid(client, setup, manager)
    row = _cards("party_booking", booking["id"])[0]
    assert row.status == "queued" and row.provider == "whatsapp"

    with patch("app.services.notifications.upload_whatsapp_media", return_value="MEDIA1") as upload, \
            patch("app.services.notifications.send_whatsapp_template", return_value="wamid.1") as send:
        assert invitations.send_queued() == [row.id]
    assert upload.call_args.args[2] == "image/png"
    args, kwargs = send.call_args
    assert args[0] == "9876543210" and args[1] == "party_invitation" and args[2][1] == "Aarav"
    assert kwargs["header"] == {"type": "image", "image": {"id": "MEDIA1"}}
    assert db.session.get(NotificationLog, row.id).status == "sent"
    assert invitations.send_queued() == []  # nothing sent twice

    # WhatsApp refusing it is recorded, for staff to see and send again.
    client.post(f"/api/party/bookings/{booking['id']}/send-invitation", headers=manager)
    with patch("app.services.notifications.upload_whatsapp_media", return_value="MEDIA2"), \
            patch("app.services.notifications.send_whatsapp_template", return_value=None):
        invitations.send_queued()
    last = client.get(f"/api/party/bookings/{booking['id']}", headers=manager).get_json()["invitation"]["last"]
    assert last["status"] == "failed" and "party_invitation" in last["error"]


def test_moving_a_party_to_another_branch_sends_a_new_card(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    booking = _paid(client, setup, manager)
    make_user("boss@fm.in", "super_admin", None)
    boss = headers(login(client, "boss@fm.in"))
    options = client.get(f"/api/branches/party-bookings/{booking['id']}/options?firmId={firms[1].id}",
                         headers=boss).get_json()["options"]
    free = next(o for o in options if o["free"])
    r = client.post(f"/api/branches/party-bookings/{booking['id']}/move", headers=boss,
                    json={"firmId": firms[1].id, "slotId": free["slotId"], "roomId": free["roomId"]})
    assert r.status_code == 200, r.get_json()
    rows = _cards("party_booking", booking["id"])
    assert len(rows) == 2 and rows[-1].firm_id == firms[1].id
    token = db.session.get(PartyBooking, booking["id"]).invite_token
    assert firms[1].name in client.get(f"/invite/{token}").get_data(as_text=True)


# ── Three designs ────────────────────────────────────────────────────────

def test_there_are_three_designs_each_drawn_differently():
    assert [d["key"] for d in invitations.designs()] == ["balloons", "jungle", "space"]
    details = {"child": "Aarav", "age": 6, "date": _day(5), "start": "16:00", "end": None, "venue": "Funkey Monkey",
               "address": "", "host": "Rahul", "phone": "9876543210", "cancelled": False}
    cards = {key: invitations.render_card(details, key) for key in invitations.DESIGNS}
    assert len(set(cards.values())) == 3
    # An unknown design falls back to the default rather than failing.
    assert invitations.render_card(details, "nope") == cards["balloons"]


def test_design_previews_are_public_samples(client):
    for key in ("balloons", "jungle", "space"):
        r = client.get(f"/invite/designs/{key}.png")
        assert r.status_code == 200 and r.mimetype == "image/png"
        assert Image.open(io.BytesIO(r.data)).size[0] == 360
    assert client.get("/invite/designs/nope.png").status_code == 404


def test_staff_choose_the_design_when_sending(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    booking = _paid(client, setup, manager)
    assert client.get(f"/api/party/bookings/{booking['id']}", headers=manager).get_json()["invitation"]["design"] \
        == "balloons"
    bad = client.post(f"/api/party/bookings/{booking['id']}/send-invitation", json={"design": "nope"},
                      headers=manager)
    assert bad.status_code == 400 and len(_cards("party_booking", booking["id"])) == 1
    r = client.post(f"/api/party/bookings/{booking['id']}/send-invitation", json={"design": "jungle"},
                    headers=manager)
    assert r.status_code == 200 and r.get_json()["invitation"]["design"] == "jungle"
    assert "design=jungle" in r.get_json()["invitation"]["imageUrl"]
    stored = db.session.get(PartyBooking, booking["id"])
    assert stored.invite_design == "jungle" and len(_cards("party_booking", booking["id"])) == 2
    # The family's link now draws the jungle card.
    details = invitations.details_for_party(stored)
    assert client.get(f"/invite/{stored.invite_token}.png").data == invitations.render_card(details, "jungle")


def test_events_booking_keeps_its_design_and_a_new_one_sends_a_new_card(client, firms):
    manager = _manager(client, firms[0])
    base = {"category": "birthday_party", "title": "Zara", "date": _day(3).isoformat(), "contactPhone": "9811223344",
            "amount": 100, "paymentMethod": "cash"}
    assert client.post("/api/events", headers=manager, json={**base, "inviteDesign": "nope"}).status_code == 400
    event = client.post("/api/events", headers=manager, json={**base, "inviteDesign": "space"}).get_json()
    assert event["inviteDesign"] == "space" and event["invitation"]["design"] == "space"
    client.patch(f"/api/events/{event['id']}", headers=manager, json={"inviteDesign": "jungle"})
    rows = _cards("event", event["id"])
    assert len(rows) == 2 and db.session.get(Event, event["id"]).invite_design == "jungle"
    sent = client.post(f"/api/events/{event['id']}/send-invitation", headers=manager, json={"design": "balloons"})
    assert sent.get_json()["inviteDesign"] == "balloons"
