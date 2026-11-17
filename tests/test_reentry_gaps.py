"""Gaps around re-entry and the Live Floor.

1. A kid not yet through the gate can't be checked out (void the ticket);
   a visit closed anyway is reopened when the kid is scanned in.
2. Reception can't check a kid in again while their gate ticket still has
   time today -- a manager may, and that closes the ticket; the gate refuses
   re-entry while the kid is on another visit.
3. Checking out again after a re-entry gives no second return gift.
4. A re-entered kid's real entry time is shown (enteredAt).
5. The Live Floor's check-out: leaving for good closes the ticket; coming
   back later keeps the time for a re-entry.
"""
from app.extensions import db
from app.fm_models import GateTicket
from app.models import CheckinSession, GiftOption, to_iso_utc
from tests.conftest import headers, login, make_user, stock_gifts
from tests.test_fm_gate import fkm, scan, sell, sign_waiver, staff  # noqa: F401 (fixtures)


def checkout(client, auth, checkin_id, **extra):
    return client.patch(f"/api/checkins/{checkin_id}",
                        json={"returnGift": False, "tab": {"orderIds": []}, **extra}, headers=auth)


def ticket_row(ticket):
    db.session.expire_all()
    return db.session.get(GateTicket, ticket["id"])


def visit(ticket):
    db.session.expire_all()
    return db.session.get(CheckinSession, ticket["checkinId"])


def manager_headers(client, fkm):
    """A manager: ticket kids are checked out on the Live Floor only by a
    manager (the rest leave through the gate, test_exit_at_gate.py)."""
    from app.models import AdminUser

    if AdminUser.query.filter_by(email="gaps.mgr@fm.in").first() is None:
        make_user("gaps.mgr@fm.in", "manager", fkm.id)
    return headers(login(client, "gaps.mgr@fm.in"))


def entered(client, staff, fkm, **kw):
    sign_waiver(client)
    ticket = sell(client, staff, fkm, **kw).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    return ticket


# ── 1. Not entered yet ──────────────────────────────────────────────────

def test_a_kid_not_through_the_gate_cannot_be_checked_out(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    res = checkout(client, manager_headers(client, fkm), ticket["checkinId"])
    assert res.status_code == 409
    assert "has not entered" in res.get_json()["error"] and "void the ticket" in res.get_json()["error"]
    assert visit(ticket).status == "checked_in"


def test_a_visit_closed_before_entry_is_reopened_at_the_gate(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    # As an older phone app could still do it.
    CheckinSession.query.filter_by(id=ticket["checkinId"]).update({"status": "checked_out"})
    db.session.commit()
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    assert visit(ticket).status == "checked_in"
    playing = client.get("/api/checkins?status=checked_in", headers=staff).get_json()
    assert ticket["checkinId"] in {row["id"] for row in playing}


# ── 2. One visit per kid ────────────────────────────────────────────────

def test_reception_refuses_a_second_visit_while_the_ticket_has_time(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    assert checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="return").status_code == 200
    row = ticket_row(ticket)
    body = {"customerId": row.customer_id, "childIds": [row.child_id], "plannedDuration": 30, "paymentMethod": "cash"}
    refused = client.post("/api/checkins", json=body, headers=staff)
    assert refused.status_code == 409
    data = refused.get_json()
    assert "Scan it at the gate" in data["error"] and data["canOverride"] is False
    assert data["ticketTimeLeft"][0]["ticketNumber"] == ticket["ticketNumber"]
    # Staff can't override; nothing was created.
    assert client.post("/api/checkins", json={**body, "overrideTicket": True}, headers=staff).status_code == 403
    assert CheckinSession.query.filter_by(child_id=row.child_id).count() == 1


def test_a_manager_override_closes_the_old_ticket(client, staff, fkm):
    mgr = manager_headers(client, fkm)
    ticket = entered(client, staff, fkm)
    checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="return")
    row = ticket_row(ticket)
    body = {"customerId": row.customer_id, "childIds": [row.child_id], "plannedDuration": 30,
            "paymentMethod": "cash", "overrideTicket": True}
    assert client.post("/api/checkins", json={**body, "overrideTicket": False}, headers=mgr).get_json()["canOverride"]
    res = client.post("/api/checkins", json=body, headers=mgr)
    assert res.status_code == 201, res.get_json()
    assert ticket_row(ticket).status == "void"
    assert scan(client, staff, ticket["qrPayload"])["result"] == "void"


def test_the_gate_refuses_re_entry_while_the_kid_is_on_another_visit(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="return")
    row = ticket_row(ticket)
    # Another open visit for the kid (as a reception check-in would make).
    db.session.add(CheckinSession(firm_id=fkm.id, customer_id=row.customer_id, child_id=row.child_id,
                                  child_name=row.child_name, parent_name="Rahul", phone=row.phone,
                                  bill_number="RCPT-OTHER-1", planned_duration=30, base_amount=250,
                                  paid_amount=250, status="checked_in"))
    db.session.commit()
    res = scan(client, staff, ticket["qrPayload"])
    assert res["result"] == "already_used" and "another visit" in res["message"]
    assert ticket_row(ticket).inside is False


# ── 3. No second return gift ────────────────────────────────────────────

def test_checking_out_again_after_a_re_entry_gives_no_second_gift(client, staff, fkm):
    stock_gifts("Ball", stock=10)
    ticket = entered(client, staff, fkm)
    gift = {"returnGift": True, "returnGiftName": "Ball", "leaving": "return"}
    assert checkout(client, manager_headers(client, fkm), ticket["checkinId"], **gift).status_code == 200
    assert scan(client, staff, ticket["qrPayload"])["result"] == "reentry"
    res = checkout(client, manager_headers(client, fkm), ticket["checkinId"], **gift)
    assert res.status_code == 200, res.get_json()
    db.session.expire_all()
    assert GiftOption.query.filter_by(firm_id=fkm.id, name="Ball").one().stock_quantity == 9
    assert res.get_json()["returnGiftName"] == "Ball"  # the first answer is kept


# ── 4. Real entry time ──────────────────────────────────────────────────

def test_a_re_entered_kid_shows_the_real_entry_time(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    first_entry = ticket_row(ticket).entered_at
    checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="return")
    scan(client, staff, ticket["qrPayload"])
    row = next(r for r in client.get("/api/checkins?status=checked_in", headers=staff).get_json()
               if r["id"] == ticket["checkinId"])
    assert row["enteredAt"] == to_iso_utc(first_entry)
    # checkInTime stays the countdown base the Android app counts down from:
    # the end of the ticket's play time minus the plan length.
    t = ticket_row(ticket)
    v = visit(ticket)
    assert v.check_in_time == t.play_ends_at - __import__("datetime").timedelta(minutes=v.planned_duration)


# ── 5. Leaving for good ─────────────────────────────────────────────────

def test_the_live_floor_lists_who_came_in_through_the_gate(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    row = next(r for r in client.get("/api/checkins?status=checked_in", headers=staff).get_json()
               if r["id"] == ticket["checkinId"])
    assert row["gateInside"] is True


def test_leaving_for_good_closes_the_ticket(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    assert checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="final").status_code == 200
    assert ticket_row(ticket).status == "closed"
    res = scan(client, staff, ticket["qrPayload"])
    assert res["result"] == "already_used" and "checked out for the day" in res["message"]
    # And reception may check them in afresh: no ticket time is held.
    row = ticket_row(ticket)
    res = client.post("/api/checkins", json={"customerId": row.customer_id, "childIds": [row.child_id],
                                             "plannedDuration": 30, "paymentMethod": "cash"}, headers=staff)
    assert res.status_code == 201, res.get_json()


def test_coming_back_later_keeps_the_time(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    assert checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="return").status_code == 200
    assert ticket_row(ticket).status == "exited"
    assert scan(client, staff, ticket["qrPayload"])["result"] == "reentry"


def test_an_older_client_without_the_choice_keeps_the_ticket_open(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    assert checkout(client, manager_headers(client, fkm), ticket["checkinId"]).status_code == 200
    assert scan(client, staff, ticket["qrPayload"])["result"] == "reentry"


def test_leaving_must_be_final_or_return(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    assert checkout(client, manager_headers(client, fkm), ticket["checkinId"], leaving="maybe").status_code == 400
