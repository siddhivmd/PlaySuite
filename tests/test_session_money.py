"""The money a session takes, and the money it gives back.

Every figure here belongs to one branch: the price list, the extension fee
and the refund ceiling are all read from the zone the session was opened in,
never from whichever zone the person looking at it happens to have selected.

The refund ceiling is the reason this file exists. A refund is capped at what
the session was actually paid — and once a session can be extended, "what it
was paid" is the base fee *plus* the extension fee. Capping against the base
alone made a full refund on an extended session impossible; capping against
nothing at all let a zone pay out more than it took in.
"""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import CheckinSession, Child
from conftest import headers, login, make_family, make_user

PLAN_30 = 250
PLAN_60 = 300
EXTENSION = 50


def admin_in(client, firm):
    """A signed-in admin working in ``firm``, with the header the app sends."""
    make_user("admin@fkm.in", "super_admin", None)
    return headers(login(client, "admin@fkm.in"), firm.id)


def set_prices(client, auth, **prices):
    response = client.post("/api/system-config", json=prices, headers=auth)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def check_in(client, auth, phone="9000000001", duration=30, method="cash", **extra):
    customer, child = make_family(phone)
    payload = {
        "customerId": customer.id,
        "childIds": [child.id],
        "plannedDuration": duration,
        "paymentMethod": method,
    }
    payload.update(extra)
    response = client.post("/api/checkins", json=payload, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def cancel(client, auth, checkin_id, reason="Emergency", amount=0):
    return client.post(
        f"/api/checkins/{checkin_id}/cancel",
        json={"reason": reason, "refundAmount": amount},
        headers=auth,
    )


def extend(client, auth, checkin_id, method="cash"):
    return client.patch(
        f"/api/checkins/{checkin_id}/extend", json={"paymentMethod": method}, headers=auth
    )


# ------------------------------------------------------------------ pricing ---

def test_a_session_is_priced_by_its_own_zones_list(client, firms):
    """Each zone prices independently, so the same 30-minute plan can cost
    different money at two branches — and a check-in must take the price of the
    branch it happens at."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")
    auth_a, auth_b = headers(token, firm_a.id), headers(token, firm_b.id)

    set_prices(client, auth_a, plan30Price=200)
    set_prices(client, auth_b, plan30Price=400)

    assert check_in(client, auth_a, "9000000001")["baseAmount"] == 200
    assert check_in(client, auth_b, "9000000002")["baseAmount"] == 400
    # The zone nobody touched keeps the defaults rather than inheriting either.
    assert check_in(client, headers(token, firms[2].id), "9000000003")["baseAmount"] == PLAN_30


def test_the_sixty_minute_plan_has_its_own_price(client, firms):
    auth = admin_in(client, firms[0])
    assert check_in(client, auth, duration=30)["baseAmount"] == PLAN_30
    assert check_in(client, auth, "9000000002", duration=60)["baseAmount"] == PLAN_60


def test_every_kid_on_a_bill_is_priced_separately_with_their_own_number(client, firms):
    """Two kids registered together used to share one bill_number, so a bill
    number no longer identified a single transaction — the same number ended
    up on two different Platform History rows, and on both a refund slip and
    a sibling's receipt if one was cancelled. Each child now gets their own,
    even within one registration."""
    auth = admin_in(client, firms[0])
    customer, first = make_family("9000000001", kid_name="Aarav")
    second = Child(parent_id=customer.id, name="Isha", gender="Female")
    db.session.add(second)
    db.session.commit()

    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [first.id, second.id], "plannedDuration": 30},
        headers=auth,
    )
    assert created.status_code == 201
    sessions = created.get_json()
    assert len(sessions) == 2
    assert len({s["billNumber"] for s in sessions}) == 2, "each kid gets their own distinct bill number"
    assert [s["baseAmount"] for s in sessions] == [PLAN_30, PLAN_30], "each kid pays the plan price"


def test_a_client_cannot_talk_the_price_down(client, firms):
    """Reception does not type the amount, and a client that sends one anyway
    must not be able to file a bill for less than the price list says."""
    auth = admin_in(client, firms[0])
    session = check_in(client, auth, paidAmount=1, baseAmount=1)
    assert session["baseAmount"] == PLAN_30
    assert session["paidAmount"] == PLAN_30


def test_an_unpriceable_plan_is_refused(client, firms):
    auth = admin_in(client, firms[0])
    customer, child = make_family("9000000001")
    response = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 45},
        headers=auth,
    )
    assert response.status_code == 400
    assert "30 or 60" in response.get_json()["error"]


# ---------------------------------------------------------------- extension ---

def test_an_extension_adds_this_zones_fee_once(client, firms):
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")
    auth_a, auth_b = headers(token, firm_a.id), headers(token, firm_b.id)
    set_prices(client, auth_b, extensionPrice=120)

    at_a = check_in(client, auth_a, "9000000001")
    extended = extend(client, auth_a, at_a["id"], method="upi")
    assert extended.status_code == 200, extended.get_json()
    body = extended.get_json()
    assert body["plannedDuration"] == 60
    assert body["extended"] is True
    assert body["extensionAmount"] == EXTENSION
    assert body["paidAmount"] == PLAN_30 + EXTENSION, "the fee lands on paidAmount, once"
    assert body["baseAmount"] == PLAN_30, "the base fee is untouched by an extension"

    # Zone B charges its own fee for the same extension.
    at_b = check_in(client, auth_b, "9000000002")
    assert extend(client, auth_b, at_b["id"]).get_json()["paidAmount"] == PLAN_30 + 120


def test_a_session_can_only_be_extended_once(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    assert extend(client, auth, session["id"]).status_code == 200

    again = extend(client, auth, session["id"])
    assert again.status_code == 400
    assert "not eligible" in again.get_json()["error"]
    # The refused attempt must not have charged anything.
    assert client.get("/api/checkins", headers=auth).get_json()[0]["paidAmount"] == PLAN_30 + EXTENSION


def test_a_sixty_minute_plan_cannot_be_extended(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth, duration=60)
    assert extend(client, auth, session["id"]).status_code == 400


def _backdate_check_in(session_id, minutes):
    row = db.session.get(CheckinSession, session_id)
    row.check_in_time = row.check_in_time - timedelta(minutes=minutes)
    db.session.commit()


def test_a_session_still_within_thirty_minutes_of_overtime_can_be_extended(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    _backdate_check_in(session["id"], minutes=59)  # 29 min into overtime

    assert extend(client, auth, session["id"]).status_code == 200


@pytest.mark.new_features_off
def test_a_session_more_than_thirty_minutes_overtime_cannot_be_extended(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    _backdate_check_in(session["id"], minutes=61)  # 31 min into overtime

    response = extend(client, auth, session["id"])
    assert response.status_code == 400
    assert "overtime" in response.get_json()["error"].lower()
    # The refused attempt must not have charged anything.
    assert client.get("/api/checkins", headers=auth).get_json()[0]["paidAmount"] == PLAN_30


def test_with_the_new_features_a_session_far_overtime_can_still_be_extended(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    _backdate_check_in(session["id"], minutes=73)  # 43 min into overtime

    response = extend(client, auth, session["id"])
    assert response.status_code == 200
    # The 30 minutes run from the planned end, so the overtime already played
    # comes out of them: still 13 minutes over, now on a 60-minute plan.
    row = db.session.get(CheckinSession, session["id"])
    assert row.planned_duration == 60 and row.extended
    assert client.get("/api/checkins", headers=auth).get_json()[0]["paidAmount"] == PLAN_30 + EXTENSION


def test_an_extension_needs_a_payment_method(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    response = client.patch(f"/api/checkins/{session['id']}/extend", json={}, headers=auth)
    assert response.status_code == 400
    assert "payment method" in response.get_json()["error"].lower()


# ----------------------------------------------------------------- checkout ---

def test_checkout_bills_the_base_plus_the_extension_exactly_once(client, firms):
    """The extension fee is already on ``paidAmount``; the checkout total adds
    it to the base once. Counting it in both places is what used to make an
    extended session's takings read high."""
    firm = firms[0]
    auth = admin_in(client, firm)
    session = check_in(client, auth)
    extend(client, auth, session["id"])

    out = client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    assert out.status_code == 200
    body = out.get_json()
    assert body["status"] == "checked_out"
    assert body["totalAmount"] == PLAN_30 + EXTENSION
    # actualDuration reflects the real check-in-to-check-out gap, not a fixed
    # floor — a test session closes in well under a minute, so this is 1 (the
    # floor exists only to avoid ever printing "0 mins").
    assert body["actualDuration"] == 1

    invoices = client.get("/api/invoices", headers=auth).get_json()
    assert len(invoices) == 1
    assert invoices[0]["amount"] == PLAN_30 + EXTENSION
    # The ledger row is identified by its invoice number, which carries the zone's code.
    assert invoices[0]["id"].startswith(f"INV-{firm.code}-")


def test_a_session_cannot_be_checked_out_twice(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    assert client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth).status_code == 200

    again = client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    assert again.status_code == 409
    assert len(client.get("/api/invoices", headers=auth).get_json()) == 1, "no second invoice"


# ------------------------------------------------------------------ refunds ---

def test_a_refund_can_return_the_whole_amount_including_the_extension(client, firms):
    """The cap is ``paidAmount``, which includes the extension fee. Capping at
    the base fee instead made a full refund on an extended session impossible —
    the parent was owed 300 and the most that could be recorded was 250."""
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    extend(client, auth, session["id"])

    full = cancel(client, auth, session["id"], "Kid injured", PLAN_30 + EXTENSION)
    assert full.status_code == 200, full.get_json()
    assert full.get_json()["refundAmount"] == PLAN_30 + EXTENSION


def test_a_refund_cannot_exceed_what_the_session_was_paid(client, firms):
    auth = admin_in(client, firms[0])
    at_the_limit = check_in(client, auth, "9000000001")
    over_it = check_in(client, auth, "9000000002")

    assert cancel(client, auth, at_the_limit["id"], amount=PLAN_30).status_code == 200

    too_much = cancel(client, auth, over_it["id"], amount=PLAN_30 + 1)
    assert too_much.status_code == 400
    assert "cannot exceed" in too_much.get_json()["error"]
    # Refused outright, so the session is still live rather than half-cancelled.
    still_playing = client.get("/api/checkins?status=checked_in", headers=auth).get_json()
    assert over_it["id"] in [s["id"] for s in still_playing]


def test_an_extension_does_not_raise_the_cap_for_a_plain_session(client, firms):
    """Only the session's own extension counts — another session's fee must not
    widen this one's ceiling."""
    auth = admin_in(client, firms[0])
    extended = check_in(client, auth, "9000000001")
    plain = check_in(client, auth, "9000000002")
    extend(client, auth, extended["id"])

    assert cancel(client, auth, plain["id"], amount=PLAN_30 + EXTENSION).status_code == 400


def test_a_zero_refund_is_a_cancellation_without_money_back(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    response = cancel(client, auth, session["id"], "Parent request", 0)
    assert response.status_code == 200
    assert response.get_json()["refundAmount"] == 0


def test_a_negative_or_missing_refund_is_refused(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    for payload, expected in (
        ({"reason": "Emergency", "refundAmount": -1}, "cannot be negative"),
        ({"reason": "Emergency"}, "enter the refund amount"),
        ({"reason": "Emergency", "refundAmount": "some"}, "enter the refund amount"),
    ):
        response = client.post(f"/api/checkins/{session['id']}/cancel", json=payload, headers=auth)
        assert response.status_code == 400, payload
        assert expected in response.get_json()["error"], payload


def test_the_reason_is_free_text_but_bounded(client, firms):
    """Reception writes what actually happened rather than picking one of five
    labels — the refund slip prints it, so it is stored verbatim, and a reason
    too long for the column is refused rather than truncated into nonsense."""
    auth = admin_in(client, firms[0])
    blank = check_in(client, auth, "9000000001")
    long_one = check_in(client, auth, "9000000002")
    written = check_in(client, auth, "9000000003")

    empty = cancel(client, auth, blank["id"], reason="   ")
    assert empty.status_code == 400
    assert "enter a reason" in empty.get_json()["error"]

    overlong = cancel(client, auth, long_one["id"], reason="x" * 51)
    assert overlong.status_code == 400
    assert "50 characters or fewer" in overlong.get_json()["error"]

    free_text = "Slide closed for repair, gave a rain check"
    kept = cancel(client, auth, written["id"], reason=free_text, amount=PLAN_30)
    assert kept.status_code == 200
    assert kept.get_json()["reason"] == free_text


def test_a_cancellation_records_who_processed_it(client, firms):
    """The Daily Summary names the manager on every cancelled bill."""
    firm = firms[0]
    make_user("mgr@fkm.in", "manager", firm.id, name="Priya")
    auth = headers(login(client, "mgr@fkm.in"))
    session = check_in(client, auth)

    body = cancel(client, auth, session["id"], "Kid crying", PLAN_30).get_json()
    assert body["managerName"] == "Priya"
    assert body["billNumber"] == session["billNumber"]
    assert body["childName"] == session["childName"]


def test_a_cancelled_siblings_refund_number_never_matches_any_bill(client, firms):
    """Two kids registered together each get their own bill_number (see
    test_every_kid_on_a_bill_is_priced_separately_with_their_own_number), so a
    cancelled sibling's refund can no longer collide with the other's receipt
    number by construction. The refund still gets its own distinct
    refundNumber on top of that, rather than just reusing its own bill_number."""
    auth = admin_in(client, firms[0])
    customer, first = make_family("9000000001", kid_name="Aarav")
    second = Child(parent_id=customer.id, name="Isha", gender="Female")
    db.session.add(second)
    db.session.commit()

    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [first.id, second.id], "plannedDuration": 30},
        headers=auth,
    ).get_json()
    aarav, isha = created
    assert aarav["billNumber"] != isha["billNumber"], "each sibling already has their own bill number"

    cancelled = cancel(client, auth, aarav["id"], "Kid crying", PLAN_30).get_json()
    assert cancelled["billNumber"] == aarav["billNumber"], "still traceable to the original booking"
    assert cancelled["refundNumber"], "a cancellation gets its own reference number"
    assert cancelled["refundNumber"] != cancelled["billNumber"], \
        "the refund transaction is not the same as the original bill it's traceable to"
    assert cancelled["refundNumber"] != isha["billNumber"], "and never collides with a sibling's bill either"

    checked_out = client.patch(f"/api/checkins/{isha['id']}", json={}, headers=auth)
    assert checked_out.status_code == 200
    receipt = client.get(f"/api/checkins/receipt/{isha['billNumber']}.pdf", headers=auth)
    assert receipt.status_code == 200, "the surviving sibling still gets their own normal receipt"


def test_a_checked_out_session_cannot_be_cancelled(client, firms):
    """A stale Currently Playing view or a double tap must not turn a completed,
    invoiced checkout back into a refund."""
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)

    response = cancel(client, auth, session["id"], amount=PLAN_30)
    assert response.status_code == 409
    assert "already been checked out" in response.get_json()["error"]


def test_a_cancelled_session_cannot_be_cancelled_twice_or_checked_out(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    cancel(client, auth, session["id"], amount=PLAN_30)

    again = cancel(client, auth, session["id"])
    assert again.status_code == 409
    assert "already been cancelled" in again.get_json()["error"]

    assert client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth).status_code == 409
    assert client.get("/api/invoices", headers=auth).get_json() == [], "a cancelled session is never invoiced"


def test_a_cancelled_session_cannot_be_extended(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    cancel(client, auth, session["id"])
    assert extend(client, auth, session["id"]).status_code == 409


def test_reception_cannot_cancel_a_bill(client, firms):
    """Refunds are a manager decision."""
    make_user("staff@fkm.in", "staff", firms[0].id)
    auth = headers(login(client, "staff@fkm.in"))
    session = check_in(client, auth)

    assert cancel(client, auth, session["id"], amount=PLAN_30).status_code == 403


def test_reverting_a_cancellation_restores_session_and_removes_cancellation(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    cancel(client, auth, session["id"], "Kid crying", PLAN_30)

    # Session is now cancelled
    checkins = client.get("/api/checkins?status=cancelled", headers=auth).get_json()
    assert any(c["id"] == session["id"] for c in checkins)
    assert len(client.get("/api/dashboard/cancellations-today", headers=auth).get_json()) == 1

    # Revert cancellation
    response = client.post(f"/api/checkins/{session['id']}/revert", json={}, headers=auth)
    assert response.status_code == 200
    assert response.get_json()["success"] is True

    # Checkin is restored to checked_in status
    playing = client.get("/api/checkins?status=checked_in", headers=auth).get_json()
    assert any(c["id"] == session["id"] for c in playing)

    # Cancellation list is now empty
    assert len(client.get("/api/dashboard/cancellations-today", headers=auth).get_json()) == 0


def test_reception_cannot_revert_a_cancellation(client, firms):
    admin_auth = admin_in(client, firms[0])
    session = check_in(client, admin_auth)
    cancel(client, admin_auth, session["id"], "Kid crying", PLAN_30)

    make_user("staff2@fkm.in", "staff", firms[0].id)
    staff_auth = headers(login(client, "staff2@fkm.in"))

    res = client.post(f"/api/checkins/{session['id']}/revert", json={}, headers=staff_auth)
    assert res.status_code == 403


def test_cannot_revert_a_session_that_is_not_cancelled(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)

    res = client.post(f"/api/checkins/{session['id']}/revert", json={}, headers=auth)
    assert res.status_code == 400
    assert "not cancelled" in res.get_json()["error"]



# ---------------------------------------------------------------- documents ---

def test_a_cancelled_session_gets_a_refund_slip_not_a_receipt(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    cancel(client, auth, session["id"], "Kid injured", PLAN_30)

    receipt = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert receipt.status_code == 409
    assert "refund slip is issued" in receipt.get_json()["error"]
    # The bill-number route says the same, rather than sending staff to a
    # Check-Out list a cancelled kid can never appear in.
    by_bill = client.get(f"/api/checkins/receipt/{session['billNumber']}.pdf", headers=auth)
    assert by_bill.status_code == 409
    assert "refund slip is issued" in by_bill.get_json()["error"]

    slip = client.get(f"/api/checkins/{session['id']}/refund-slip.pdf", headers=auth)
    assert slip.status_code == 200
    assert slip.data.startswith(b"%PDF")


def test_a_live_or_completed_session_has_no_refund_slip(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    assert client.get(f"/api/checkins/{session['id']}/refund-slip.pdf", headers=auth).status_code == 409

    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    assert client.get(f"/api/checkins/{session['id']}/refund-slip.pdf", headers=auth).status_code == 409
    receipt = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert receipt.status_code == 200 and receipt.data.startswith(b"%PDF")


def test_a_receipt_exists_only_after_check_out(client, firms):
    auth = admin_in(client, firms[0])
    session = check_in(client, auth)
    pending = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert pending.status_code == 409
    assert "after check-out" in pending.get_json()["error"]


def test_checkin_lists_are_newest_first(client, firms):
    """Currently Playing, Today's Check-ins and History (mine) all read
    newest-check-in-first — the app never re-sorts these client-side, so the
    API order is the one that actually reaches the screen."""
    auth = admin_in(client, firms[0])
    a = check_in(client, auth, "9000000001")
    b = check_in(client, auth, "9000000002")
    c = check_in(client, auth, "9000000003")
    newest_first = [c["id"], b["id"], a["id"]]

    playing = client.get("/api/checkins?status=checked_in", headers=auth).get_json()
    assert [row["id"] for row in playing] == newest_first

    today = client.get("/api/checkins", headers=auth).get_json()
    assert [row["id"] for row in today] == newest_first

    mine = client.get("/api/checkins?mine=true", headers=auth).get_json()
    assert [row["id"] for row in mine] == newest_first


def test_clearing_a_zones_day_leaves_its_price_list_and_its_people(client, firms):
    """Reset Data wipes the day's books for the active zone only — not the
    families, who are shared with the other branches, and not the prices."""
    auth = admin_in(client, firms[0])
    set_prices(client, auth, plan30Price=275)
    session = check_in(client, auth)
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    other = check_in(client, auth, "9000000002")
    cancel(client, auth, other["id"])

    wiped = client.post("/api/system-config/reset-data", json={}, headers=auth)
    assert wiped.status_code == 200, wiped.get_json()

    assert client.get("/api/checkins", headers=auth).get_json() == []
    assert client.get("/api/invoices", headers=auth).get_json() == []
    assert client.get("/api/dashboard/cancellations-today", headers=auth).get_json() == []
    assert client.get("/api/system-config", headers=auth).get_json()["plan30Price"] == 275
    # The families themselves survive: they belong to the chain, not the zone.
    assert client.get("/api/customers?phone=9000000001", headers=auth).get_json() is not None
    assert client.get("/api/auth/users", headers=auth).status_code == 200
