"""Birthday party booking engine: availability, pricing, holds, simulated
online payment, double-booking, reschedule/cancel/refund and roles."""
import json
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.fm_models import BlackoutDate, PartyAddon, PartyBooking, PartyPackage, PartyRoom, PartySlot, Payment
from app.services import fm_common as fm
from app.services import party_booking as pb
from app.services import payment_gateway
from tests.conftest import headers, login, make_user


def _day(weekday_wanted, min_ahead=5):
    """The first date at least ``min_ahead`` days out falling on ``weekday_wanted``."""
    day = pb.now_ist().date() + timedelta(days=min_ahead)
    while day.weekday() != weekday_wanted:
        day += timedelta(days=1)
    return day


@pytest.fixture
def setup(app, firms):
    firm = firms[0]
    # The private party rooms (not the shared play area, where shared parties go).
    rooms = PartyRoom.query.filter_by(firm_id=firm.id, shared=False).order_by(PartyRoom.sort_order).all()
    slots = sorted(PartySlot.query.filter_by(firm_id=firm.id).all(), key=lambda s: s.start_time)
    packages = {p.name: p for p in PartyPackage.query.filter_by(firm_id=firm.id).all()}
    addons = {a.name: a for a in PartyAddon.query.filter_by(firm_id=firm.id).all()}
    return {"firm": firm, "rooms": rooms, "slots": slots, "packages": packages, "addons": addons}


def _hold_body(s, day, room=None, slot=None, **extra):
    body = {
        "date": day.isoformat(), "roomId": (room or s["rooms"][0]).id, "slotId": (slot or s["slots"][0]).id,
        "packageId": s["packages"]["Basic"].id, "kids": 10, "adults": 5,
        "themeId": s["addons"]["Jungle Safari"].id, "serviceIds": [],
        "parentName": "Rahul Sharma", "phone": "9876543210", "email": "rahul@example.com",
        "childName": "Aarav", "childAge": 6, "acceptTerms": True, "paymentOption": "deposit",
    }
    body.update(extra)
    return body


def _pay(client, checkout, outcome="success"):
    ref = checkout["orderRef"]
    sim = client.post(f"/api/payments/simulate/{ref}", json={"outcome": outcome, "method": "upi"}).get_json()
    if not sim.get("ok"):
        return sim, None
    verify = client.post("/api/payments/verify", json={
        "orderRef": ref, "paymentId": sim["paymentId"], "signature": sim["signature"]})
    return sim, verify


# ── pricing ────────────────────────────────────────────────────────────────

def test_weekday_and_weekend_pricing_extra_kids_and_per_kid_services(client, setup):
    s = setup
    basic = s["packages"]["Basic"]
    gifts = s["addons"]["Return gifts"]
    body = {"date": _day(1).isoformat(), "packageId": basic.id, "kids": 12, "adults": 4,
            "themeId": s["addons"]["Superhero"].id, "serviceIds": [gifts.id, s["addons"]["Photography (2 hours)"].id]}
    weekday = client.post("/api/public/party/quote", json=body).get_json()
    # 14999 + 2 extra kids x 699 + 3500 theme + 12 x 250 gifts + 6000 photo
    assert weekday["total"] == 14999 + 2 * 699 + 3500 + 12 * 250 + 6000
    assert weekday["weekend"] is False
    assert weekday["depositDue"] == -(-weekday["total"] * 30 // 100)
    assert weekday["taxAmount"] > 0 and weekday["gst"]["rows"]

    body["date"] = _day(5).isoformat()
    weekend = client.post("/api/public/party/quote", json=body).get_json()
    assert weekend["weekend"] is True
    assert weekend["total"] - weekday["total"] == 16999 - 14999


def test_quote_refuses_more_kids_than_the_package_allows(client, setup):
    body = {"date": _day(1).isoformat(), "packageId": setup["packages"]["Basic"].id, "kids": 16}
    response = client.post("/api/public/party/quote", json=body)
    assert response.status_code == 400
    assert "at most 15" in response.get_json()["error"]


# ── availability ───────────────────────────────────────────────────────────

def test_availability_and_calendar(client, setup):
    day = _day(2)
    data = client.get(f"/api/public/party/availability?date={day.isoformat()}").get_json()
    assert data["available"] == len(data["slots"]) * len(setup["rooms"])
    # The night slot runs Fri-Sun only: not listed on a Wednesday.
    assert all(slot["label"] != "Night" for slot in data["slots"])
    assert "booking" not in json.dumps(data)

    tomorrow = pb.now_ist().date() + timedelta(days=0)
    too_soon = client.get(f"/api/public/party/availability?date={tomorrow.isoformat()}").get_json()
    assert too_soon["available"] == 0

    cal = client.get(f"/api/public/party/calendar?month={day.strftime('%Y-%m')}").get_json()
    entry = next(d for d in cal["days"] if d["date"] == day.isoformat())
    assert entry["state"] in ("available", "few") and entry["free"] > 0


def test_blackout_date_is_closed(client, setup):
    day = _day(3)
    db.session.add(BlackoutDate(firm_id=setup["firm"].id, date=day, reason="Maintenance"))
    db.session.commit()
    data = client.get(f"/api/public/party/availability?date={day.isoformat()}").get_json()
    assert data["blackout"] and data["available"] == 0
    response = client.post("/api/public/party/hold", json=_hold_body(setup, day))
    assert response.status_code == 409


# ── holds, payment, double booking ─────────────────────────────────────────

def test_hold_then_deposit_payment_confirms_and_records_one_payment(client, setup):
    day = _day(1)
    response = client.post("/api/public/party/hold", json=_hold_body(setup, day))
    assert response.status_code == 201, response.get_json()
    data = response.get_json()
    assert data["booking"]["status"] == "pending"
    checkout = data["checkout"]
    assert checkout["amount"] == data["booking"]["depositDue"]

    sim, verify = _pay(client, checkout)
    assert verify.status_code == 200
    assert verify.get_json()["returnUrl"] == f"/party/booking/{data['token']}"

    booking = PartyBooking.query.filter_by(public_token=data["token"]).first()
    assert booking.status == "partially_paid"
    assert float(booking.amount_paid) == checkout["amount"]
    payments = Payment.query.filter_by(source_type="party_booking", source_id=booking.id).all()
    assert len(payments) == 1 and payments[0].method == "online" and payments[0].gateway == "simulated"

    # The same callback again (or a webhook) must not pay twice.
    again = client.post("/api/payments/verify", json={
        "orderRef": checkout["orderRef"], "paymentId": sim["paymentId"], "signature": sim["signature"]})
    assert again.status_code == 200
    assert Payment.query.filter_by(source_type="party_booking", source_id=booking.id).count() == 1

    # Balance online -> confirmed.
    balance = client.post(f"/api/public/party/bookings/{data['token']}/pay", json={}).get_json()["checkout"]
    assert balance["amount"] == pytest.approx(float(booking.total) - checkout["amount"])
    _pay(client, balance)
    db.session.refresh(booking)
    assert booking.status == "confirmed" and booking.balance_due == 0

    public = client.get(f"/api/public/party/bookings/{data['token']}").get_json()
    assert public["status"] == "confirmed" and "customerId" not in public
    ics = client.get(f"/api/public/party/bookings/{data['token']}/calendar.ics")
    assert ics.status_code == 200 and b"BEGIN:VEVENT" in ics.data


def test_full_payment_option_confirms_at_once(client, setup):
    data = client.post("/api/public/party/hold", json=_hold_body(setup, _day(2), paymentOption="full")).get_json()
    assert data["checkout"]["amount"] == data["booking"]["total"]
    _pay(client, data["checkout"])
    assert PartyBooking.query.filter_by(public_token=data["token"]).first().status == "confirmed"


def test_bad_signature_and_failed_payment(client, setup):
    data = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    ref = data["checkout"]["orderRef"]
    forged = client.post("/api/payments/verify", json={"orderRef": ref, "paymentId": "pay_X", "signature": "00"})
    assert forged.status_code == 400
    failed, _ = _pay(client, data["checkout"], outcome="failure")
    assert failed["ok"] is False
    booking = PartyBooking.query.filter_by(public_token=data["token"]).first()
    assert booking.status == "pending" and float(booking.amount_paid) == 0
    assert Payment.query.filter_by(source_type="party_booking").count() == 0


def test_webhook_captures_once(client, setup, app):
    data = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_HOOK1", "order_id": data["checkout"]["orderRef"]}}}}).encode()
    bad = client.post("/api/payments/webhook", data=body, headers={"X-Simulated-Signature": "nope"})
    assert bad.status_code == 401
    sig = payment_gateway.sign_webhook(body)
    for _ in range(2):
        ok = client.post("/api/payments/webhook", data=body, headers={"X-Simulated-Signature": sig,
                                                                     "Content-Type": "application/json"})
        assert ok.status_code == 200
    booking = PartyBooking.query.filter_by(public_token=data["token"]).first()
    assert booking.status == "partially_paid"
    assert Payment.query.filter_by(source_type="party_booking", source_id=booking.id).count() == 1


def test_second_hold_on_the_same_slot_is_refused(client, setup):
    day = _day(1)
    first = client.post("/api/public/party/hold", json=_hold_body(setup, day))
    assert first.status_code == 201
    second = client.post("/api/public/party/hold", json=_hold_body(setup, day, phone="9123456780"))
    assert second.status_code == 409
    # Another room in the same slot is fine.
    other = client.post("/api/public/party/hold", json=_hold_body(setup, day, room=setup["rooms"][1],
                                                                  phone="9123456780"))
    assert other.status_code == 201
    avail = client.get(f"/api/public/party/availability?date={day.isoformat()}").get_json()
    cell = avail["slots"][0]["rooms"][0]
    assert cell["status"] == "held"


def test_the_slot_lock_is_a_database_guarantee(app, setup):
    s = setup
    day = _day(1)
    key = pb.lock_key(s["rooms"][0].id, day, s["slots"][0].id)
    for n in range(2):
        db.session.add(PartyBooking(firm_id=s["firm"].id, booking_number=f"PTY-T-{n}", public_token=f"t{n}",
                                    slot_lock=key, room_id=s["rooms"][0].id, party_date=day,
                                    slot_id=s["slots"][0].id, start_time="11:00", end_time="13:30"))
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()


def test_expired_hold_frees_the_slot(client, setup):
    day = _day(1)
    data = client.post("/api/public/party/hold", json=_hold_body(setup, day)).get_json()
    booking = PartyBooking.query.filter_by(public_token=data["token"]).first()
    booking.hold_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    again = client.post("/api/public/party/hold", json=_hold_body(setup, day, phone="9123456780"))
    assert again.status_code == 201
    db.session.refresh(booking)
    assert booking.status == "expired" and booking.slot_lock is None


def test_same_parent_retrying_reuses_their_own_hold(client, setup):
    day = _day(1)
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day)).status_code == 201
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day)).status_code == 201
    assert PartyBooking.query.filter_by(status="pending").count() == 1


def test_payment_after_the_slot_was_lost_is_flagged_not_lost(client, setup):
    """The bank step now refuses a lapsed hold outright (tests/test_qa_party.py).
    Money the gateway took while the hold was still good, but reported only
    after the slot went to someone else (a webhook race), is still recorded
    and flagged for a refund."""
    day = _day(1)
    data = client.post("/api/public/party/hold", json=_hold_body(setup, day)).get_json()
    ref = data["checkout"]["orderRef"]
    sim = client.post(f"/api/payments/simulate/{ref}", json={"outcome": "success", "method": "upi"}).get_json()
    booking = PartyBooking.query.filter_by(public_token=data["token"]).first()
    booking.hold_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    pb.release_lapsed_holds()
    client.post("/api/public/party/hold", json=_hold_body(setup, day, phone="9123456780"))
    late = client.post("/api/payments/verify", json={"orderRef": ref, "paymentId": sim["paymentId"],
                                                     "signature": sim["signature"]})
    assert late.status_code == 200
    db.session.refresh(booking)
    assert booking.attention and "refund" in booking.attention
    assert float(booking.amount_paid) > 0
    assert Payment.query.filter_by(source_type="party_booking", source_id=booking.id).count() == 1


# ── staff desk ─────────────────────────────────────────────────────────────

@pytest.fixture
def manager(client, setup):
    make_user("pm@fm.in", "party_manager", setup["firm"].id)
    return headers(login(client, "pm@fm.in"))


def test_counter_booking_payment_reschedule_cancel_refund(client, setup, manager):
    s = setup
    day = _day(1)
    body = _hold_body(s, day, payment={"method": "cash", "amount": 5000})
    created = client.post("/api/party/bookings", json=body, headers=manager)
    assert created.status_code == 201, created.get_json()
    booking = created.get_json()
    assert booking["status"] == "partially_paid" and booking["amountPaid"] == 5000
    assert booking["source"] == "counter"

    too_much = client.post(f"/api/party/bookings/{booking['id']}/payments",
                           json={"method": "upi", "amount": booking["total"]}, headers=manager)
    assert too_much.status_code == 400

    new_day = _day(5)
    moved = client.post(f"/api/party/bookings/{booking['id']}/reschedule", json={
        "date": new_day.isoformat(), "roomId": s["rooms"][1].id, "slotId": s["slots"][1].id}, headers=manager)
    assert moved.status_code == 200, moved.get_json()
    moved = moved.get_json()
    assert moved["partyDate"] == new_day.isoformat() and moved["roomName"] == s["rooms"][1].name
    assert moved["total"] > booking["total"]  # weekend price now

    old_slot = client.get(f"/api/public/party/availability?date={day.isoformat()}").get_json()
    assert old_slot["slots"][0]["rooms"][0]["status"] == "available"

    modified = client.patch(f"/api/party/bookings/{booking['id']}", json={
        "kids": 14, "serviceIds": [s["addons"]["Return gifts"].id]}, headers=manager).get_json()
    assert modified["kidsCount"] == 14 and modified["addons"][0]["quantity"] == 14

    over = client.post(f"/api/party/bookings/{booking['id']}/cancel",
                       json={"reason": "Family travel", "refundAmount": 99999}, headers=manager)
    assert over.status_code == 400
    cancelled = client.post(f"/api/party/bookings/{booking['id']}/cancel",
                            json={"reason": "Family travel", "refundAmount": 5000, "refundMethod": "cash"},
                            headers=manager).get_json()
    assert cancelled["status"] == "refunded" and cancelled["amountRefunded"] == 5000
    kinds = sorted(p["kind"] for p in cancelled["payments"])
    assert kinds == ["payment", "refund"]
    assert fm.net_paid("party_booking", booking["id"]) == 0
    free = client.get(f"/api/public/party/availability?date={new_day.isoformat()}").get_json()
    assert all(c["status"] == "available" for sl in free["slots"] if sl["id"] == s["slots"][1].id
               for c in sl["rooms"])


def test_complete_and_board(client, setup, manager):
    day = _day(1)
    booking = client.post("/api/party/bookings", json=_hold_body(setup, day, payment={"method": "card", "amount": 1000}),
                          headers=manager).get_json()
    board = client.get(f"/api/party/board?date={day.isoformat()}", headers=manager).get_json()
    chip = board["slots"][0]["rooms"][0]["booking"]
    assert chip["bookingNumber"] == booking["bookingNumber"]
    assert board["summary"]["bookings"] == 1
    # Not before the party's day (QA-39) …
    assert client.post(f"/api/party/bookings/{booking['id']}/complete", headers=manager).status_code == 409
    # … but on it.
    row = db.session.get(PartyBooking, booking["id"])
    row.party_date = pb.now_ist().date()
    db.session.commit()
    done = client.post(f"/api/party/bookings/{booking['id']}/complete", headers=manager).get_json()
    assert done["status"] == "completed"
    listed = client.get("/api/party/bookings?q=Rahul", headers=manager).get_json()
    assert [b["id"] for b in listed] == [booking["id"]]


def test_setup_crud_and_price_change_is_audited(client, setup, manager):
    from app.fm_models import AuditLog
    pkg = setup["packages"]["Basic"]
    response = client.patch(f"/api/party/setup/packages/{pkg.id}", json={"price": 15999}, headers=manager)
    assert response.status_code == 200 and response.get_json()["price"] == 15999
    assert AuditLog.query.filter_by(action="party_setup.packages.price_change").count() == 1
    created = client.post("/api/party/setup/addons", json={"kind": "theme", "name": "Dino World", "price": 3200,
                                                           "emoji": "🦖"}, headers=manager)
    assert created.status_code == 201
    bad_slot = client.post("/api/party/setup/slots", json={"label": "X", "startTime": "15:00", "endTime": "14:00"},
                           headers=manager)
    assert bad_slot.status_code == 400
    blackout = client.post("/api/party/setup/blackouts", json={"date": _day(4).isoformat(), "reason": "Diwali"},
                           headers=manager)
    assert blackout.status_code == 201
    assert client.delete(f"/api/party/setup/blackouts/{blackout.get_json()['id']}", headers=manager).status_code == 200


def test_roles(client, setup):
    firm_id = setup["firm"].id
    make_user("cafe@fm.in", "cafe_staff", firm_id)
    make_user("acct@fm.in", "accountant", firm_id)
    make_user("desk@fm.in", "staff", firm_id)
    cafe = headers(login(client, "cafe@fm.in"))
    acct = headers(login(client, "acct@fm.in"))
    desk = headers(login(client, "desk@fm.in"))
    assert client.get("/api/party/bookings", headers=cafe).status_code == 403
    assert client.get("/api/party/bookings", headers=acct).status_code == 403  # §8: no Party Bookings
    assert client.post("/api/party/bookings", json={}, headers=acct).status_code == 403
    assert client.post("/api/party/setup/rooms", json={"name": "X", "maxKids": 5, "maxGuests": 9},
                       headers=desk).status_code == 403
    booking = client.post("/api/party/bookings", json=_hold_body(setup, _day(1)), headers=desk)
    assert booking.status_code == 201
    assert client.post(f"/api/party/bookings/{booking.get_json()['id']}/cancel", json={"reason": "x"},
                       headers=desk).status_code == 403


def test_terms_must_be_accepted_and_details_validated(client, setup):
    day = _day(1)
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day, acceptTerms=False)).status_code == 400
    bad_phone = client.post("/api/public/party/hold", json=_hold_body(setup, day, phone="12345"))
    assert bad_phone.status_code == 400
    assert PartyBooking.query.count() == 0
