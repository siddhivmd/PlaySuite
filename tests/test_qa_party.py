"""Regression tests for the QA run's party booking / online payment /
booking-rule bugs (QA-02, 03, 17, 27, 28, 29, 31, 32, 39, 41, 42, 48).

Built on the fixtures and helpers of tests/test_fm_party.py."""
import json
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.fm_models import GatewayOrder, NotificationLog, PartyBooking, Payment
from app.services import party_booking as pb
from app.services import payment_gateway
from tests.conftest import headers, login, make_user
from tests.test_fm_party import _day, _hold_body, _pay, manager, setup  # noqa: F401 (fixtures)


def _booking(token):
    return PartyBooking.query.filter_by(public_token=token).first()


def _simulate(client, ref, outcome="success"):
    return client.post(f"/api/payments/simulate/{ref}", json={"outcome": outcome, "method": "upi"})


def _verify(client, ref, sim):
    return client.post("/api/payments/verify", json={"orderRef": ref, "paymentId": sim["paymentId"],
                                                     "signature": sim["signature"]})


def _lapse(booking):
    booking.hold_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()


def _payments(booking):
    return Payment.query.filter_by(source_type="party_booking", source_id=booking.id).all()


@pytest.fixture
def boss(client, setup):  # noqa: F811
    make_user("mgr@fm.in", "manager", setup["firm"].id)
    return headers(login(client, "mgr@fm.in"))


# ── QA-02: paying on a stale checkout after the hold lapsed ──────────────────

def test_stale_checkout_is_refused_once_the_hold_lapsed_and_the_slot_was_taken(client, setup):
    day = _day(1)
    a = client.post("/api/public/party/hold", json=_hold_body(setup, day)).get_json()
    _lapse(_booking(a["token"]))
    b = client.post("/api/public/party/hold", json=_hold_body(setup, day, phone="9123456780"))
    assert b.status_code == 201
    _pay(client, b.get_json()["checkout"])

    late = _simulate(client, a["checkout"]["orderRef"])
    assert late.status_code == 409
    error = late.get_json()["error"]
    assert "expired" in error and "no money was taken" in error
    booking = _booking(a["token"])
    assert _payments(booking) == [] and float(booking.amount_paid) == 0
    assert GatewayOrder.query.filter_by(order_ref=a["checkout"]["orderRef"]).first().status == "expired"
    page = client.get(f"/api/public/party/bookings/{a['token']}").get_json()
    assert page["status"] == "expired" and page["slotLost"] is False


def test_stale_checkout_with_the_slot_still_free_must_re_book_first(client, setup):
    day = _day(1)
    a = client.post("/api/public/party/hold", json=_hold_body(setup, day)).get_json()
    _lapse(_booking(a["token"]))
    assert _simulate(client, a["checkout"]["orderRef"]).status_code == 409
    # "Try to re-book this slot" on the booking page: a fresh hold and order.
    again = client.post(f"/api/public/party/bookings/{a['token']}/pay", json={"option": "deposit"})
    assert again.status_code == 200
    _, verify = _pay(client, again.get_json()["checkout"])
    assert verify.status_code == 200
    assert _booking(a["token"]).status == "partially_paid"


def test_money_that_lands_after_the_slot_was_taken_is_shown_truthfully(client, setup):
    """The bank took the money while the hold was good; the confirmation
    arrives after the slot went to someone else (a webhook race)."""
    day = _day(1)
    a = client.post("/api/public/party/hold", json=_hold_body(setup, day)).get_json()
    ref = a["checkout"]["orderRef"]
    sim = _simulate(client, ref).get_json()
    booking = _booking(a["token"])
    _lapse(booking)
    pb.release_lapsed_holds()
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day, phone="9123456780")).status_code == 201
    assert _verify(client, ref, sim).status_code == 200

    page = client.get(f"/api/public/party/bookings/{a['token']}").get_json()
    assert page["slotLost"] is True and page["slotHeld"] is False and page["holdSecondsLeft"] is None
    db.session.refresh(booking)
    assert booking.attention and "refund" in booking.attention
    assert len(_payments(booking)) == 1


# ── QA-03: two open orders could both be paid ───────────────────────────────

def test_a_new_payment_request_withdraws_the_older_one(client, setup):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    deposit_ref = hold["checkout"]["orderRef"]
    full = client.post(f"/api/public/party/bookings/{hold['token']}/pay", json={"option": "full"}).get_json()
    old = _simulate(client, deposit_ref)
    assert old.status_code == 410 and "newer payment request" in old.get_json()["error"]
    _pay(client, full["checkout"])
    booking = _booking(hold["token"])
    assert booking.status == "confirmed" and float(booking.amount_paid) == float(booking.total)
    assert len(_payments(booking)) == 1


def test_an_order_above_the_balance_is_refused_before_money_moves(client, setup, manager):  # noqa: F811
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    booking = _booking(hold["token"])
    # Paid in full at the desk while the parent's deposit link is still open.
    paid = client.post(f"/api/party/bookings/{booking.id}/payments",
                       json={"method": "cash", "amount": float(booking.total)}, headers=manager)
    assert paid.status_code == 200
    # Paying at the desk retires the open link, so the bank step refuses it.
    refused = _simulate(client, hold["checkout"]["orderRef"])
    assert refused.status_code == 410, refused.get_json()
    assert len(_payments(booking)) == 1


def test_a_capture_above_the_balance_that_already_happened_is_flagged_for_refund(client, setup):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    deposit_ref = hold["checkout"]["orderRef"]
    sim = _simulate(client, deposit_ref).get_json()  # the bank took the deposit; the tab closed
    full = client.post(f"/api/public/party/bookings/{hold['token']}/pay", json={"option": "full"}).get_json()
    _pay(client, full["checkout"])
    # The deposit's webhook arrives late: recorded, never dropped, and flagged.
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": sim["paymentId"], "order_id": deposit_ref}}}}).encode()
    hook = client.post("/api/payments/webhook", data=body,
                       headers={"X-Simulated-Signature": payment_gateway.sign_webhook(body)})
    assert hook.status_code == 200
    booking = _booking(hold["token"])
    assert len(_payments(booking)) == 2
    assert booking.balance_due < 0
    assert booking.attention.startswith("Refund due:") and pb.inr(-booking.balance_due).replace("₹", "") \
        .replace(",", "") in booking.attention.replace(",", "")


# ── QA-27: overpaid after a change; paying a cancelled booking ───────────────

def test_making_a_paid_party_smaller_flags_the_refund_due(client, setup, manager):  # noqa: F811
    s = setup
    body = _hold_body(s, _day(1), kids=14, serviceIds=[s["addons"]["Return gifts"].id])
    created = client.post("/api/party/bookings", json=body, headers=manager).get_json()
    client.post(f"/api/party/bookings/{created['id']}/payments",
                json={"method": "cash", "amount": created["total"]}, headers=manager)
    smaller = client.patch(f"/api/party/bookings/{created['id']}", json={"kids": 10, "serviceIds": []},
                           headers=manager).get_json()
    over = round(created["total"] - smaller["total"], 2)
    assert over > 0 and smaller["balanceDue"] == -over
    assert smaller["attention"].startswith("Refund due:") and f"{over:,.0f}" in smaller["attention"]
    listed = client.get("/api/party/bookings?status=attention", headers=manager).get_json()
    assert [b["id"] for b in listed] == [created["id"]]
    # Grown back to what was paid: the flag goes away again.
    back = client.patch(f"/api/party/bookings/{created['id']}",
                        json={"kids": 14, "serviceIds": [s["addons"]["Return gifts"].id]}, headers=manager)
    assert back.get_json()["attention"] is None


def test_cancelling_withdraws_the_open_payment_link(client, setup, boss):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    booking = _booking(hold["token"])
    assert client.post(f"/api/party/bookings/{booking.id}/cancel", json={"reason": "Customer request"},
                       headers=boss).status_code == 200
    late = _simulate(client, hold["checkout"]["orderRef"])
    assert late.status_code == 410 and "cancelled" in late.get_json()["error"]
    assert _payments(booking) == []


def test_the_bank_step_refuses_a_cancelled_booking_whatever_the_order_state(app, client, setup, boss):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    booking = _booking(hold["token"])
    client.post(f"/api/party/bookings/{booking.id}/cancel", json={"reason": "Customer request"}, headers=boss)
    order = GatewayOrder.query.filter_by(order_ref=hold["checkout"]["orderRef"]).first()
    order.status = "created"  # as if the link had been left open
    db.session.commit()
    refused = _simulate(client, order.order_ref)
    assert refused.status_code == 409 and "cancelled" in refused.get_json()["error"]
    assert _payments(booking) == []


# ── QA-17: cancelled / refunded bookings owe nothing ─────────────────────────

def test_cancelled_and_refunded_bookings_show_no_balance(client, setup, manager, boss):  # noqa: F811
    kept = client.post("/api/party/bookings", json=_hold_body(setup, _day(1), payment={"method": "cash", "amount": 3000}),
                       headers=manager).get_json()
    cancelled = client.post(f"/api/party/bookings/{kept['id']}/cancel",
                            json={"reason": "Customer request", "refundAmount": 0}, headers=boss).get_json()
    assert cancelled["status"] == "cancelled" and cancelled["balanceDue"] == 0
    refunded = client.post("/api/party/bookings", json=_hold_body(setup, _day(2), payment={"method": "cash", "amount": 3000}),
                           headers=manager).get_json()
    refunded = client.post(f"/api/party/bookings/{refunded['id']}/cancel",
                           json={"reason": "Illness", "refundAmount": 3000, "refundMethod": "cash"}, headers=boss).get_json()
    assert refunded["status"] == "refunded" and refunded["balanceDue"] == 0
    rows = client.get("/api/party/bookings", headers=boss).get_json()
    assert all(r["balanceDue"] == 0 for r in rows)
    page = client.get(f"/api/public/party/bookings/{refunded['publicToken']}").get_json()
    assert page["balanceDue"] == 0


# ── QA-28: hold limits ───────────────────────────────────────────────────────

def test_one_mobile_number_can_hold_only_two_slots(client, setup):
    day = _day(1)
    rooms = setup["rooms"]
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day, room=rooms[0])).status_code == 201
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day, room=rooms[1])).status_code == 201
    third = client.post("/api/public/party/hold", json=_hold_body(setup, day, room=rooms[2]))
    assert third.status_code == 429 and "mobile number" in third.get_json()["error"]
    # Retrying one of their own holds still works.
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day, room=rooms[0])).status_code == 201
    assert PartyBooking.query.filter_by(status="pending").count() == 2


def test_one_connection_can_start_only_a_handful_of_unpaid_holds_an_hour(client, setup):
    day = _day(1)
    cells = [(room, slot) for slot in setup["slots"][:3] for room in setup["rooms"]]
    made = []
    for n in range(pb.HOLDS_PER_IP_PER_HOUR):
        room, slot = cells[n]
        response = client.post("/api/public/party/hold",
                               json=_hold_body(setup, day, room=room, slot=slot, phone=f"98765432{n:02d}"))
        assert response.status_code == 201, response.get_json()
        made.append(response.get_json())
    room, slot = cells[pb.HOLDS_PER_IP_PER_HOUR]
    extra = _hold_body(setup, day, room=room, slot=slot, phone="9000000099")
    refused = client.post("/api/public/party/hold", json=extra)
    assert refused.status_code == 429 and "connection" in refused.get_json()["error"]
    # Another address is not affected …
    other = client.post("/api/public/party/hold", json=extra, environ_base={"REMOTE_ADDR": "10.1.2.3"})
    assert other.status_code == 201
    # … and a hold that was paid for no longer counts against this one.
    _pay(client, made[0]["checkout"])
    room, slot = cells[pb.HOLDS_PER_IP_PER_HOUR + 1]
    assert client.post("/api/public/party/hold", json=_hold_body(setup, day, room=room, slot=slot,
                                                                 phone="9000000098")).status_code == 201


# ── QA-29: impossible rules and sloppy settings input ────────────────────────

def test_settings_refuse_impossible_party_rules(client, setup, boss):
    patch = lambda body: client.patch("/api/fm/settings", json=body, headers=boss)  # noqa: E731
    window = patch({"partyMinDaysAhead": 60, "partyMaxDaysAhead": 30})
    assert window.status_code == 400 and "Minimum notice" in window.get_json()["error"]
    assert patch({"partyMinDaysAhead": 200}).status_code == 400  # above the saved 120-day window
    hours = patch({"partyOpenTime": "23:00", "partyCloseTime": "09:00"})
    assert hours.status_code == 400 and "close after they open" in hours.get_json()["error"]
    assert patch({"partyOpenTime": "22:00"}).status_code == 400  # equal to the saved close time
    # A refused request changes nothing, not even its valid parts.
    assert patch({"playCapacity": 77, "partyMinDaysAhead": 60, "partyMaxDaysAhead": 30}).status_code == 400
    assert client.get("/api/fm/settings", headers=boss).get_json()["playCapacity"] != 77
    assert patch({"partyMinDaysAhead": 3, "partyMaxDaysAhead": 90, "partyOpenTime": "09:30"}).status_code == 200


def test_settings_input_is_checked_strictly_with_screen_labels(client, setup, boss):
    send = lambda raw: client.patch("/api/fm/settings", data=raw, headers=dict(boss, **{  # noqa: E731
        "Content-Type": "application/json"}))
    for raw in ('{"playCapacity": NaN}', '{"playCapacity": Infinity}', '{"playCapacity": 5.5}'):
        response = send(raw)
        assert response.status_code == 400 and response.get_json()["error"] == \
            "Play arena capacity must be a whole number."
    too_big = send('{"playCapacity": 99999}')
    assert too_big.get_json()["error"] == "Play arena capacity must be between 1 and 5000 children."
    for raw in ('{"waiverRequired": "false"}', '{"waiverRequired": 0}', '{"posAllowTab": null}'):
        response = send(raw)
        assert response.status_code == 400 and "must be true or false" in response.get_json()["error"]
    assert client.get("/api/fm/settings", headers=boss).get_json()["waiverRequired"] is True
    assert send('{"waiverRequired": false}').get_json()["waiverRequired"] is False


# ── QA-31: GST rows from what was booked ─────────────────────────────────────

def test_gst_rows_come_from_the_booked_prices(client, setup, manager):  # noqa: F811
    s = setup
    body = _hold_body(s, _day(1), kids=12, themeId=s["addons"]["Superhero"].id,
                      serviceIds=[s["addons"]["Return gifts"].id])
    created = client.post("/api/party/bookings", json=body, headers=manager).get_json()
    client.patch(f"/api/party/setup/addons/{s['addons']['Superhero'].id}", json={"price": 5000}, headers=manager)
    detail = client.get(f"/api/party/bookings/{created['id']}", headers=manager).get_json()
    rows = detail["gst"]["rows"]
    assert round(sum(r["taxable"] + r["tax"] for r in rows), 2) == detail["total"]
    assert detail["gst"]["tax"] == detail["taxAmount"]
    page = client.get(f"/api/public/party/bookings/{created['publicToken']}").get_json()
    assert page["gst"] == detail["gst"]


def test_gst_rows_match_the_quote_to_the_paisa(client, setup, manager):  # noqa: F811
    # Basic + 2 extra kids + Jungle Safari: lumping the package and the extra
    # kids into one line used to give ₹2,882.60 against the ₹2,882.59 quoted.
    created = client.post("/api/party/bookings", json=_hold_body(setup, _day(1), kids=12), headers=manager).get_json()
    detail = client.get(f"/api/party/bookings/{created['id']}", headers=manager).get_json()
    assert detail["gst"]["tax"] == detail["taxAmount"]


def test_gst_rows_of_an_older_booking_still_match_its_stored_tax(client, setup, manager):  # noqa: F811
    s = setup
    created = client.post("/api/party/bookings", json=_hold_body(s, _day(1), kids=12), headers=manager).get_json()
    booking = db.session.get(PartyBooking, created["id"])
    booking.price_lines_json = None  # made before the lines were kept
    db.session.commit()
    client.patch(f"/api/party/setup/addons/{s['addons']['Jungle Safari'].id}", json={"price": 9999}, headers=manager)
    gst = client.get(f"/api/party/bookings/{created['id']}", headers=manager).get_json()["gst"]
    assert gst["tax"] == created["taxAmount"]
    assert round(sum(r["taxable"] + r["tax"] for r in gst["rows"]), 2) == created["total"]


# ── QA-32: no cached payment state; a clear "already paid" ───────────────────

def test_payment_reads_are_never_cached_and_already_paid_says_so(client, setup):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    ref = hold["checkout"]["orderRef"]
    read = client.get(f"/api/payments/orders/{ref}")
    assert read.headers["Cache-Control"] == "no-store" and "ETag" not in read.headers
    _pay(client, hold["checkout"])
    again = _simulate(client, ref)
    assert again.status_code == 409
    assert "already" in again.get_json()["error"] and "try again" not in again.get_json()["error"]


# ── QA-39: complete only on the day; refunds split by method ─────────────────

def test_a_future_party_cannot_be_marked_completed(client, setup, manager):  # noqa: F811
    created = client.post("/api/party/bookings", json=_hold_body(setup, _day(1), payment={"method": "cash", "amount": 2000}),
                          headers=manager).get_json()
    refused = client.post(f"/api/party/bookings/{created['id']}/complete", headers=manager)
    assert refused.status_code == 409 and "on or after" in refused.get_json()["error"]


def _mixed_booking(client, setup, manager):
    """Deposit online, then cash at the desk."""
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1))).get_json()
    _pay(client, hold["checkout"])
    booking = _booking(hold["token"])
    client.post(f"/api/party/bookings/{booking.id}/payments", json={"method": "cash", "amount": 2000}, headers=manager)
    db.session.refresh(booking)
    return booking, float(hold["checkout"]["amount"])


def test_a_full_refund_goes_back_the_way_it_was_paid(client, setup, manager, boss):  # noqa: F811
    booking, online = _mixed_booking(client, setup, manager)
    detail = client.get(f"/api/party/bookings/{booking.id}", headers=boss).get_json()
    assert detail["policy"]["paidByMethod"] == {"online": online, "cash": 2000}
    total = online + 2000
    done = client.post(f"/api/party/bookings/{booking.id}/cancel",
                       json={"reason": "Illness", "refundAmount": total}, headers=boss).get_json()
    assert done["status"] == "refunded"
    refunds = {p["method"]: p["amount"] for p in done["payments"] if p["kind"] == "refund"}
    assert refunds == {"online": online, "cash": 2000}
    assert pb.paid_by_method(db.session.get(PartyBooking, booking.id)) == {}


def test_a_refund_can_be_split_by_hand_but_not_sent_online_beyond_what_came_online(client, setup, manager, boss):  # noqa: F811
    booking, online = _mixed_booking(client, setup, manager)
    too_much_online = client.post(f"/api/party/bookings/{booking.id}/cancel",
                                  json={"reason": "Illness", "refundAmount": online + 2000, "refundMethod": "online"},
                                  headers=boss)
    assert too_much_online.status_code == 400 and "paid online" in too_much_online.get_json()["error"]
    split = client.post(f"/api/party/bookings/{booking.id}/cancel", json={"reason": "Illness", "refunds": [
        {"method": "online", "amount": online}, {"method": "upi", "amount": 1500}]}, headers=boss)
    assert split.status_code == 200
    refunds = {p["method"]: p["amount"] for p in split.get_json()["payments"] if p["kind"] == "refund"}
    assert refunds == {"online": online, "upi": 1500}


# ── QA-41: absurd months ─────────────────────────────────────────────────────

def test_calendar_refuses_an_impossible_month(client, setup, boss):
    for month in ("9999-12", "0001-01", "2026-13", "abc"):
        assert client.get(f"/api/public/party/calendar?month={month}").status_code == 400
        assert client.get(f"/api/party/calendar?month={month}", headers=boss).status_code == 400
    assert client.get("/api/public/party/calendar").status_code == 200


# ── QA-42: validation gaps ───────────────────────────────────────────────────

def test_slot_times_are_parsed_normalised_and_overlaps_refused(client, setup, manager):  # noqa: F811
    early = client.post("/api/party/setup/slots", json={"label": "Early", "startTime": "8:00", "endTime": "9:5"},
                        headers=manager)
    assert early.status_code == 201 and (early.get_json()["startTime"], early.get_json()["endTime"]) == \
        ("08:00", "09:05")
    nine_to_ten = client.post("/api/party/setup/slots", json={"label": "Nine", "startTime": "9:05", "endTime": "10:00"},
                              headers=manager)
    assert nine_to_ten.status_code == 201  # was refused: "10:00" <= "9:00" as text
    overlap = client.post("/api/party/setup/slots", json={"label": "Lunch", "startTime": "12:00", "endTime": "15:00"},
                          headers=manager)
    assert overlap.status_code == 400 and "overlaps" in overlap.get_json()["error"]
    # Not on a shared weekday: fine.
    night = setup["slots"][-1]
    assert night.weekdays == "456"
    weekday_late = client.post("/api/party/setup/slots", json={"label": "Late", "startTime": "20:30", "endTime": "22:00",
                                                               "weekdays": "0123"}, headers=manager)
    assert weekday_late.status_code == 201
    assert client.post("/api/party/setup/slots", json={"label": "X", "startTime": "10:00", "endTime": "10:30",
                                                       "active": "false"}, headers=manager).status_code == 400


def test_booking_inputs_are_not_silently_coerced(client, setup, manager):  # noqa: F811
    s, day = setup, _day(1)
    assert client.post("/api/public/party/quote", json={"date": day.isoformat(), "packageId": s["packages"]["Basic"].id,
                                                        "kids": 5.7}).status_code == 400
    assert client.post("/api/public/party/hold", json=_hold_body(s, day, childAge=5.5)).status_code == 400
    stringy = client.post("/api/public/party/hold", json=_hold_body(s, day, serviceIds="78"))
    assert stringy.status_code == 400 and "list" in stringy.get_json()["error"]
    assert PartyBooking.query.count() == 0
    far = client.post("/api/party/bookings", json=_hold_body(s, day.replace(year=2099)), headers=manager)
    assert far.status_code == 409 and "365 days" in far.get_json()["error"]


def test_modify_refuses_a_service_as_the_theme_and_a_bad_email(client, setup, manager):  # noqa: F811
    s = setup
    created = client.post("/api/party/bookings", json=_hold_body(s, _day(1)), headers=manager).get_json()
    url = f"/api/party/bookings/{created['id']}"
    assert client.patch(url, json={"themeId": s["addons"]["Return gifts"].id}, headers=manager).status_code == 400
    assert client.patch(url, json={"serviceIds": [s["addons"]["Superhero"].id]}, headers=manager).status_code == 400
    # (How strict the email check is, is validation.is_valid_email's business.)
    assert client.patch(url, json={"email": "not-an-email"}, headers=manager).status_code == 400
    assert client.patch(url, json={"email": "parent@example.com"}, headers=manager).get_json()["email"] == \
        "parent@example.com"


def test_closed_dates_in_the_past_or_twice_are_refused(client, setup, manager):  # noqa: F811
    yesterday = pb.now_ist().date() - timedelta(days=1)
    past = client.post("/api/party/setup/blackouts", json={"date": yesterday.isoformat(), "reason": "x"}, headers=manager)
    assert past.status_code == 400
    day = _day(4).isoformat()
    room = setup["rooms"][0].id
    assert client.post("/api/party/setup/blackouts", json={"date": day, "roomId": room}, headers=manager).status_code == 201
    assert client.post("/api/party/setup/blackouts", json={"date": day, "roomId": room}, headers=manager).status_code == 409
    # Closing the whole day on top of one room is still allowed; then nothing more is.
    assert client.post("/api/party/setup/blackouts", json={"date": day}, headers=manager).status_code == 201
    assert client.post("/api/party/setup/blackouts", json={"date": day}, headers=manager).status_code == 409
    other = setup["rooms"][1].id
    assert client.post("/api/party/setup/blackouts", json={"date": day, "roomId": other},
                       headers=manager).status_code == 409


# ── QA-48: a fully paid confirmation says so ─────────────────────────────────

def test_resent_confirmation_for_a_paid_party_says_paid_in_full(client, setup, manager):  # noqa: F811
    created = client.post("/api/party/bookings", json=_hold_body(setup, _day(1)), headers=manager).get_json()
    client.post(f"/api/party/bookings/{created['id']}/payments", json={"method": "card", "amount": created["total"]},
                headers=manager)
    assert client.post(f"/api/party/bookings/{created['id']}/resend", headers=manager).status_code == 200
    sent = NotificationLog.query.filter_by(event="party_confirmed").order_by(NotificationLog.id.desc()).first()
    assert "paid in full" in sent.body and "payable at the venue" not in sent.body
