"""Phase 5 of the proposal: party requests, categories and a fixed deposit.

Customers ask (no availability shown); the party team confirms in the room
and slot it chooses -- which books the party and sends the deposit link --
or declines with a reason."""
from app.extensions import db
from app.fm_models import NotificationLog, PartyBooking, PartyPackage, PartyRequest
from tests.test_fm_party import _day, manager, setup  # noqa: F401 (fixtures)


def request_body(s, day, **extra):
    body = {"category": "private", "packageId": s["packages"]["Basic"].id, "date": day.isoformat(),
            "slotId": s["slots"][0].id, "kids": 12, "adults": 6, "themeId": s["addons"]["Jungle Safari"].id,
            "serviceIds": [], "parentName": "Rahul Sharma", "phone": "9876543210", "email": "rahul@example.com",
            "childName": "Aarav", "childAge": 6, "notes": "Unicorn cake please", "acceptTerms": True}
    body.update(extra)
    return body


def ask(client, s, day, **extra):
    res = client.post("/api/public/party/requests", json=request_body(s, day, **extra))
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def test_a_request_books_nothing_until_confirmed(client, setup, manager):
    s = setup
    day = _day(1, min_ahead=10)
    made = ask(client, s, day)
    assert made["status"] == "new" and made["estimate"] > 0 and "phone" not in made   # no contact details back
    assert PartyBooking.query.count() == 0
    assert NotificationLog.query.filter_by(event="party_request_received").count() >= 1
    status = client.get(f"/api/public/party/requests/{made['token']}").get_json()
    assert status["status"] == "new" and "bookingUrl" not in status
    listed = client.get("/api/party/requests", headers=manager).get_json()
    assert [r["requestNumber"] for r in listed] == [made["requestNumber"]] and listed[0]["phone"] == "9876543210"


def test_confirming_books_the_chosen_slot_and_sends_the_deposit_link(client, setup, manager):
    s = setup
    day = _day(2, min_ahead=10)
    made = ask(client, s, day)
    rid = PartyRequest.query.one().id
    other_room = s["rooms"][1]   # staff can book a different room (or slot) than asked
    res = client.post(f"/api/party/requests/{rid}/confirm",
                      json={"roomId": other_room.id, "slotId": s["slots"][0].id}, headers=manager)
    assert res.status_code == 200, res.get_json()
    booking = PartyBooking.query.one()
    assert booking.room_id == other_room.id and booking.kids_count == 12 and booking.status == "pending"
    assert booking.notes == "Unicorn cake please"
    sent = NotificationLog.query.filter_by(event="party_request_confirmed").first()
    assert sent is not None and f"/party/booking/{booking.public_token}" in sent.body
    status = client.get(f"/api/public/party/requests/{made['token']}").get_json()
    assert status["status"] == "confirmed" and status["bookingUrl"] == f"/party/booking/{booking.public_token}"
    again = client.post(f"/api/party/requests/{rid}/confirm", json={"roomId": s["rooms"][0].id,
                                                                     "slotId": s["slots"][0].id}, headers=manager)
    assert again.status_code == 409


def test_declining_needs_a_reason_and_tells_the_customer(client, setup, manager):
    s = setup
    ask(client, s, _day(3, min_ahead=10))
    rid = PartyRequest.query.one().id
    assert client.post(f"/api/party/requests/{rid}/decline", json={}, headers=manager).status_code == 400
    res = client.post(f"/api/party/requests/{rid}/decline", json={"reason": "Fully booked that day"}, headers=manager)
    assert res.status_code == 200 and res.get_json()["status"] == "declined"
    assert NotificationLog.query.filter_by(event="party_request_declined").count() >= 1


def test_requests_are_checked(client, setup):
    s = setup
    day = _day(1, min_ahead=10)
    assert client.post("/api/public/party/requests", json=request_body(s, day, acceptTerms=False)).status_code == 400
    assert client.post("/api/public/party/requests", json=request_body(s, day, phone="123")).status_code == 400
    assert client.post("/api/public/party/requests", json=request_body(s, day, category="vip")).status_code == 400
    assert client.post("/api/public/party/requests",
                       json=request_body(s, day.replace(year=day.year + 5))).status_code == 400   # too far ahead


def test_package_category_must_match(client, setup):
    s = setup
    basic = s["packages"]["Basic"]
    basic.category = "non_private"
    db.session.commit()
    day = _day(1, min_ahead=10)
    assert client.post("/api/public/party/requests", json=request_body(s, day)).status_code == 400
    assert ask(client, s, day, category="non_private")["category"] == "non_private"


def test_a_fixed_deposit(client, setup, manager):
    s = setup
    res = client.patch("/api/fm/settings", json={"partyDepositMode": "fixed", "partyDepositAmount": 5000},
                       headers=manager)
    assert res.status_code == 200, res.get_json()
    quote = client.post("/api/party/quote", json={"date": _day(1, min_ahead=10).isoformat(),
                                                  "packageId": s["packages"]["Basic"].id, "kids": 10, "adults": 5},
                        headers=manager).get_json()
    assert quote["depositDue"] == min(5000, quote["total"])
    assert client.patch("/api/fm/settings", json={"partyDepositMode": "half"}, headers=manager).status_code == 400


def test_package_category_in_setup(client, setup, manager):
    pid = setup["packages"]["Basic"].id
    res = client.patch(f"/api/party/setup/packages/{pid}", json={"category": "non_private"}, headers=manager)
    assert res.status_code == 200, res.get_json()
    assert db.session.get(PartyPackage, pid).category == "non_private"
    assert client.patch(f"/api/party/setup/packages/{pid}", json={"category": "vip"}, headers=manager).status_code == 400
