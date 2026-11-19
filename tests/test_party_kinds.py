"""Private and shared (non-private) parties.

A private party has a room to itself (a slot lock, as always). A shared party
is held in the branch's shared play area, takes no slot lock, and at most
FmSettings.party_shared_per_slot of them share one date and slot."""
import pytest

from app.extensions import db
from app.fm_models import PartyBooking, PartyRequest, PartyRoom
from app.services import fm_common as fm
from app.services import party_booking as pb
from app.services.fm_seed import SHARED_AREA_NAME, ensure_shared_area
from tests.test_fm_party import _day, _hold_body, manager, setup  # noqa: F401 (fixtures)


@pytest.fixture
def shared_pkg(setup):
    pkg = setup["packages"]["Premium"]
    pkg.category = "non_private"
    db.session.commit()
    return pkg


def _counter(client, manager, s, day, **extra):
    body = _hold_body(s, day, **extra)
    body.pop("acceptTerms", None)
    return client.post("/api/party/bookings", json=body, headers=manager)


def _shared_body(s, pkg, **extra):
    extra.setdefault("roomId", None)
    return dict(packageId=pkg.id, kids=10, **extra)


def test_every_branch_has_one_shared_area_and_the_helper_is_idempotent(app, firms):
    for firm in firms:
        rows = PartyRoom.query.filter_by(firm_id=firm.id, shared=True).all()
        assert len(rows) == 1 and rows[0].active and rows[0].name == SHARED_AREA_NAME
    firm = firms[0]
    first = ensure_shared_area(firm.id)
    assert ensure_shared_area(firm.id).id == first.id
    # Switched off by mistake, or a second one made: put right on the next start.
    first.active = False
    db.session.add(PartyRoom(firm_id=firm.id, name="Extra", shared=True, active=True))
    db.session.commit()
    again = ensure_shared_area(firm.id)
    active = PartyRoom.query.filter_by(firm_id=firm.id, shared=True, active=True).all()
    assert again.id == first.id and [r.id for r in active] == [first.id]


def test_a_private_booking_is_unchanged_and_exclusive(client, setup, manager):
    s = setup
    day = _day(1)
    res = _counter(client, manager, s, day)
    assert res.status_code == 201, res.get_json()
    data = res.get_json()
    assert data["category"] == "private"
    booking = db.session.get(PartyBooking, data["id"])
    assert booking.category == "private" and booking.slot_lock == pb.lock_key(s["rooms"][0].id, day, s["slots"][0].id)
    again = _counter(client, manager, s, day, phone="9876500000")
    assert again.status_code == 409
    # The catalogue and availability list the party rooms only.
    rooms = client.get("/api/public/party/config").get_json()["rooms"]
    assert all(not r["shared"] for r in rooms) and len(rooms) == len(s["rooms"])


def test_a_shared_booking_uses_the_shared_area_without_a_slot_lock(client, setup, manager, shared_pkg):
    s = setup
    day = _day(2)
    res = _counter(client, manager, s, day, **_shared_body(s, shared_pkg))
    assert res.status_code == 201, res.get_json()
    data = res.get_json()
    booking = db.session.get(PartyBooking, data["id"])
    area = pb.shared_room(s["firm"].id)
    assert data["category"] == "non_private" and booking.room_id == area.id and booking.slot_lock is None
    assert booking.room_name == SHARED_AREA_NAME
    # A second shared party in the same slot is fine (no exclusivity) ...
    assert _counter(client, manager, s, day, phone="9876500001", **_shared_body(s, shared_pkg)).status_code == 201
    # ... and the private rooms are untouched.
    board = client.get(f"/api/party/board?date={day.isoformat()}", headers=manager).get_json()
    first = next(sl for sl in board["slots"] if sl["id"] == s["slots"][0].id)
    assert all(c["status"] == "available" for c in first["rooms"])
    shared_slot = next(sl for sl in board["shared"]["slots"] if sl["id"] == s["slots"][0].id)
    assert shared_slot["booked"] == 2 and shared_slot["limit"] == 4 and shared_slot["left"] == 2
    assert len(shared_slot["bookings"]) == 2
    # The customer is told where the party is.
    public = client.get(f"/api/public/party/bookings/{booking.public_token}").get_json()
    assert public["kindLabel"] == "Shared" and "shared play area" in public["kindNote"] and public["slotHeld"]


def test_the_per_slot_limit_is_refused_politely(client, setup, manager, shared_pkg):
    s = setup
    assert client.patch("/api/fm/settings", json={"partySharedPerSlot": 2}, headers=manager).status_code == 200
    assert client.patch("/api/fm/settings", json={"partySharedPerSlot": 0}, headers=manager).status_code == 400
    assert client.patch("/api/fm/settings", json={"partySharedPerSlot": 51}, headers=manager).status_code == 400
    assert client.get("/api/party/catalog", headers=manager).get_json()["rules"]["sharedPerSlot"] == 2
    day = _day(3)
    for phone in ("9876500011", "9876500012"):
        assert _counter(client, manager, s, day, phone=phone, **_shared_body(s, shared_pkg)).status_code == 201
    full = _counter(client, manager, s, day, phone="9876500013", **_shared_body(s, shared_pkg))
    assert full.status_code == 409 and "Please choose another time" in full.get_json()["error"]
    # Another slot still takes it; a cancelled one frees its place.
    assert _counter(client, manager, s, day, phone="9876500014", slot=s["slots"][1],
                    **_shared_body(s, shared_pkg)).status_code == 201
    first = PartyBooking.query.filter_by(phone="9876500011").one()
    assert client.post(f"/api/party/bookings/{first.id}/cancel", json={"reason": "Customer request"},
                       headers=manager).status_code == 200
    assert _counter(client, manager, s, day, phone="9876500015", **_shared_body(s, shared_pkg)).status_code == 201


def test_kinds_never_mix_rooms(client, setup, manager, shared_pkg):
    s = setup
    day = _day(4)
    area = pb.shared_room(s["firm"].id)
    # A private package can't take the shared area ...
    res = _counter(client, manager, s, day, roomId=area.id)
    assert res.status_code == 400 and "room of its own" in res.get_json()["error"]
    # ... and a shared package can't take a party room.
    res = _counter(client, manager, s, day, packageId=shared_pkg.id, kids=10, roomId=s["rooms"][0].id)
    assert res.status_code == 400 and "shared play area" in res.get_json()["error"]
    # Rescheduling keeps each in its place.
    made = _counter(client, manager, s, day, **_shared_body(s, shared_pkg)).get_json()
    moved = client.post(f"/api/party/bookings/{made['id']}/reschedule",
                        json={"date": day.isoformat(), "roomId": s["rooms"][0].id, "slotId": s["slots"][1].id},
                        headers=manager)
    assert moved.status_code == 400
    moved = client.post(f"/api/party/bookings/{made['id']}/reschedule",
                        json={"date": day.isoformat(), "slotId": s["slots"][1].id}, headers=manager)
    assert moved.status_code == 200, moved.get_json()
    assert moved.get_json()["roomId"] == area.id and moved.get_json()["slotId"] == s["slots"][1].id


def test_modify_to_a_shared_package_moves_the_party_to_the_shared_area(client, setup, manager, shared_pkg):
    s = setup
    day = _day(0)
    made = _counter(client, manager, s, day).get_json()
    res = client.patch(f"/api/party/bookings/{made['id']}", json={"packageId": shared_pkg.id}, headers=manager)
    assert res.status_code == 200, res.get_json()
    booking = db.session.get(PartyBooking, made["id"])
    assert booking.category == "non_private" and booking.slot_lock is None and booking.room_id == pb.shared_room(s["firm"].id).id
    # Back to private needs a free room.
    basic = s["packages"]["Basic"]
    assert client.patch(f"/api/party/bookings/{made['id']}", json={"packageId": basic.id},
                        headers=manager).status_code == 400
    res = client.patch(f"/api/party/bookings/{made['id']}", json={"packageId": basic.id, "roomId": s["rooms"][1].id},
                       headers=manager)
    assert res.status_code == 200, res.get_json()
    booking = db.session.get(PartyBooking, made["id"])
    assert booking.category == "private" and booking.slot_lock == pb.lock_key(s["rooms"][1].id, day, s["slots"][0].id)


def test_confirming_a_shared_request(client, setup, manager, shared_pkg):
    s = setup
    day = _day(1, min_ahead=10)
    body = {"category": "non_private", "packageId": shared_pkg.id, "date": day.isoformat(),
            "slotId": s["slots"][0].id, "kids": 12, "adults": 6, "serviceIds": [], "parentName": "Rahul Sharma",
            "phone": "9876543210", "childName": "Aarav", "acceptTerms": True}
    assert client.post("/api/public/party/requests", json=body).status_code == 201
    rid = PartyRequest.query.one().id
    # A party room is refused for a shared party.
    bad = client.post(f"/api/party/requests/{rid}/confirm", json={"roomId": s["rooms"][0].id,
                                                                  "slotId": s["slots"][0].id}, headers=manager)
    assert bad.status_code == 400 and PartyRequest.query.one().status == "new"
    res = client.post(f"/api/party/requests/{rid}/confirm", json={"slotId": s["slots"][0].id}, headers=manager)
    assert res.status_code == 200, res.get_json()
    booking = PartyBooking.query.one()
    assert booking.category == "non_private" and booking.slot_lock is None
    assert booking.room_id == pb.shared_room(s["firm"].id).id and booking.status == "pending"


def test_the_list_filters_by_kind(client, setup, manager, shared_pkg):
    s = setup
    day = _day(2)
    _counter(client, manager, s, day)
    _counter(client, manager, s, day, phone="9876500021", **_shared_body(s, shared_pkg))
    every = client.get("/api/party/bookings", headers=manager).get_json()
    private = client.get("/api/party/bookings?category=private", headers=manager).get_json()
    shared = client.get("/api/party/bookings?category=shared", headers=manager).get_json()
    assert len(every) == 2
    assert [b["category"] for b in private] == ["private"] and [b["category"] for b in shared] == ["non_private"]
    assert client.get("/api/party/bookings?category=vip", headers=manager).status_code == 400


def test_reports_count_each_kind(client, setup, manager, shared_pkg):
    s = setup
    day = _day(3)
    one = _counter(client, manager, s, day, payment={"method": "cash", "amount": 1000}).get_json()
    two = _counter(client, manager, s, day, phone="9876500031", payment={"method": "cash", "amount": 1000},
                   **_shared_body(s, shared_pkg)).get_json()
    from app.services import fm_analytics
    data = fm_analytics.reports(s["firm"].id, day, day)
    kinds = {r["category"]: r for r in data["parties"]["byCategory"]}
    assert kinds["private"]["count"] == 1 and kinds["private"]["value"] == one["total"]
    assert kinds["non_private"]["count"] == 1 and kinds["non_private"]["value"] == two["total"]
    from app.services.combined import _add
    merged = _add(data, data)
    kinds = {r["category"]: r for r in merged["parties"]["byCategory"]}
    assert len(merged["parties"]["byCategory"]) == 2 and kinds["private"]["count"] == 2


def test_a_shared_hold_can_be_paid_online(client, setup, shared_pkg):
    s = setup
    day = _day(1)
    res = client.post("/api/public/party/hold", json=_hold_body(s, day, packageId=shared_pkg.id, kids=10, roomId=None))
    assert res.status_code == 201, res.get_json()
    from tests.test_fm_party import _pay
    _, verify = _pay(client, res.get_json()["checkout"])
    assert verify.status_code == 200, verify.get_json()
    booking = PartyBooking.query.one()
    assert booking.category == "non_private" and booking.status == "partially_paid" and booking.attention is None
    assert fm.money(booking.amount_paid) > 0
