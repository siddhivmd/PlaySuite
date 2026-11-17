"""Gate re-entry and the original screens: a kid scanned out and back in is on
the Live Floor again with the play time they had left (the clock pauses while
they are outside), moves between Live Floor and Checked Out Today with every
exit and re-entry, and the visit is billed once however often they go in and out."""
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.fm_models import FmSettings, GateScan, GateTicket
from app.models import CheckinSession, Invoice
from tests.test_fm_gate import manager, scan, sell, sign_waiver, staff  # noqa: F401 (fixtures)


@pytest.fixture
def fkm(firms):
    return firms[0]


def _ticket(client, staff, fkm, pass_name="2 Hour Play Pass"):  # noqa: F811
    sign_waiver(client)
    return sell(client, staff, fkm, pass_name=pass_name).get_json()["tickets"][0]


def _shift(ticket_id, minutes, *fields):
    """Moves ticket timestamps into the past, as if that much time had gone by."""
    row = db.session.get(GateTicket, ticket_id)
    for field in fields:
        setattr(row, field, getattr(row, field) - timedelta(minutes=minutes))
    if "entered_at" in fields and row.checkin_id:
        checkin = db.session.get(CheckinSession, row.checkin_id)
        if checkin.status == "checked_in":
            checkin.check_in_time -= timedelta(minutes=minutes)
    db.session.commit()


def _playing_ids(client, auth):
    return {c["id"] for c in client.get("/api/checkins?status=checked_in", headers=auth).get_json()}


def _checked_out_today_ids(client, auth):
    return {c["id"] for c in client.get("/api/checkins?status=checked_out&date=today", headers=auth).get_json()}


def test_reentered_kid_is_back_on_live_floor_with_the_time_left(client, staff, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)  # 2 hours
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    assert scan(client, staff, code, "in")["result"] == "valid"
    assert checkin_id in _playing_ids(client, staff)

    # 20 minutes of play, then out.
    _shift(ticket["id"], 20, "entered_at", "last_entered_at", "play_ends_at")
    out = scan(client, staff, code, "out")
    assert out["result"] == "exit"
    assert out["ticket"]["secondsLeft"] == pytest.approx(100 * 60, abs=5)
    assert checkin_id not in _playing_ids(client, staff)
    assert checkin_id in _checked_out_today_ids(client, staff)

    # 30 minutes outside: the pass is paused, the play sessions list shows it frozen.
    _shift(ticket["id"], 30, "entered_at", "last_entered_at", "play_ends_at", "exited_at")
    row = next(r for r in client.get("/api/gate/entries", headers=staff).get_json() if r["id"] == ticket["id"])
    assert row["secondsLeft"] == pytest.approx(100 * 60, abs=5)

    back = scan(client, staff, code, "in")
    assert back["result"] == "reentry"
    assert "1 hour 40 minutes of play time left" in back["message"]
    assert back["ticket"]["secondsLeft"] == pytest.approx(100 * 60, abs=5)

    # On the Live Floor again (and off Checked Out Today), counting down the 100 minutes left.
    assert checkin_id in _playing_ids(client, staff)
    assert checkin_id not in _checked_out_today_ids(client, staff)
    row = db.session.get(GateTicket, ticket["id"])
    checkin = db.session.get(CheckinSession, checkin_id)
    assert checkin.status == "checked_in" and checkin.check_out_time is None
    floor_end = checkin.check_in_time + timedelta(minutes=checkin.planned_duration)
    assert floor_end == row.play_ends_at
    assert (row.play_ends_at - datetime.utcnow()).total_seconds() == pytest.approx(100 * 60, abs=5)

    # Out again: back on Checked Out Today, with only the minutes actually played.
    _shift(ticket["id"], 10, "last_entered_at", "play_ends_at")
    checkin.check_in_time -= timedelta(minutes=10)
    db.session.commit()
    assert scan(client, staff, code, "out")["result"] == "exit"
    checkin = db.session.get(CheckinSession, checkin_id)
    assert checkin.status == "checked_out"
    assert checkin.actual_duration == 30  # 20 + 10, not the 30 minutes spent outside
    assert checkin.check_in_time == db.session.get(GateTicket, ticket["id"]).entered_at  # real first entry shown
    assert checkin_id in _checked_out_today_ids(client, staff)
    assert Invoice.query.filter_by(checkin_id=checkin_id).count() == 1


def test_every_exit_and_reentry_moves_the_kid_and_bills_once(client, staff, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    scan(client, staff, code, "in")
    for n in (1, 2):
        _shift(ticket["id"], 3, "entered_at", "last_entered_at", "play_ends_at")
        assert scan(client, staff, code, "out")["result"] == "exit"
        assert checkin_id in _checked_out_today_ids(client, staff)
        assert checkin_id not in _playing_ids(client, staff)
        result = scan(client, staff, code, "in")
        assert result["result"] == "reentry" and f"re-entry {n} of 2" in result["message"]
        assert checkin_id in _playing_ids(client, staff)
        assert checkin_id not in _checked_out_today_ids(client, staff)
        assert Invoice.query.filter_by(checkin_id=checkin_id).count() == 1
    assert scan(client, staff, code, "out")["result"] == "exit"
    assert Invoice.query.filter_by(checkin_id=checkin_id).count() == 1
    # One visit row for the ticket, whatever happened at the gate.
    assert CheckinSession.query.filter_by(child_id=db.session.get(GateTicket, ticket["id"]).child_id).count() == 1


def test_reopened_visit_checked_out_on_the_live_floor_keeps_its_one_invoice(client, staff, manager, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    scan(client, staff, code, "in")
    _shift(ticket["id"], 3, "entered_at", "last_entered_at", "play_ends_at")
    scan(client, staff, code, "out")
    invoice = Invoice.query.filter_by(checkin_id=checkin_id).one()
    amount = float(invoice.amount)
    scan(client, staff, code, "in")

    response = client.patch(f"/api/checkins/{checkin_id}", json={"returnGift": False}, headers=manager)
    assert response.status_code == 200, response.get_json()
    assert Invoice.query.filter_by(checkin_id=checkin_id).count() == 1
    assert float(Invoice.query.filter_by(checkin_id=checkin_id).one().amount) == amount


def test_no_reentry_once_the_play_time_is_used_up(client, staff, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm, pass_name="1 Hour Play Pass")
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    scan(client, staff, code, "in")
    _shift(ticket["id"], 61, "entered_at", "last_entered_at", "play_ends_at")  # played it all (overstay)
    assert scan(client, staff, code, "out")["result"] == "exit"
    refused = scan(client, staff, code, "in")
    assert refused["result"] == "expired" and "play time is over" in refused["message"]
    row = db.session.get(GateTicket, ticket["id"])
    assert row.status == "exited" and not row.inside  # history not rewritten
    assert db.session.get(CheckinSession, checkin_id).status == "checked_out"
    assert checkin_id not in _playing_ids(client, staff)


def test_reentry_is_only_on_the_day_of_the_visit(client, staff, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)
    code = ticket["qrPayload"]
    scan(client, staff, code, "in")
    scan(client, staff, code, "out")
    # Everything happened yesterday; plenty of play time is still "left".
    _shift(ticket["id"], 24 * 60, "entered_at", "last_entered_at", "play_ends_at", "exited_at")
    refused = scan(client, staff, code, "in")
    assert refused["result"] == "expired" and "day of the visit" in refused["message"]


def test_reentry_does_not_add_revenue_or_inside_twice(client, staff, manager, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)
    code = ticket["qrPayload"]
    scan(client, staff, code, "in")
    before = client.get("/api/fm/overview", headers=manager).get_json()
    _shift(ticket["id"], 3, "entered_at", "last_entered_at", "play_ends_at")
    scan(client, staff, code, "out")
    scan(client, staff, code, "in")
    after = client.get("/api/fm/overview", headers=manager).get_json()
    assert after["revenue"] == before["revenue"]
    assert after["inside"] == before["inside"] == 1
    assert after["walkInVisits"] == before["walkInVisits"]


def test_cafe_sees_a_reentered_kid_as_playing(client, staff, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    customer_id = db.session.get(GateTicket, ticket["id"]).customer_id

    def playing():
        context = client.get(f"/api/pos/context/{customer_id}", headers=staff).get_json()
        return [s["checkinId"] for s in context["activeSessions"]]

    scan(client, staff, code, "in")
    scan(client, staff, code, "out")
    assert playing() == []
    scan(client, staff, code, "in")
    assert playing() == [checkin_id]  # a café tab can be put on the session again


def test_live_floor_checkout_scans_the_ticket_out_and_reentry_resumes_the_time_left(client, staff, manager, fkm):  # noqa: F811
    ticket = _ticket(client, staff, fkm)  # 2 hours
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    scan(client, staff, code, "in")
    inside_before = client.get("/api/gate/stats", headers=staff).get_json()["insideNow"]
    _shift(ticket["id"], 20, "entered_at", "last_entered_at", "play_ends_at")  # 20 min played

    # Checked out on the Live Floor, not at the gate.
    response = client.patch(f"/api/checkins/{checkin_id}", json={"returnGift": False}, headers=manager)
    assert response.status_code == 200, response.get_json()

    # Play Sessions and the Gate agree: out, with 100 minutes kept for a re-entry.
    row = next(r for r in client.get("/api/gate/entries", headers=staff).get_json() if r["id"] == ticket["id"])
    assert row["status"] == "exited" and row["inside"] is False
    assert row["secondsLeft"] == pytest.approx(100 * 60, abs=5)
    assert client.get("/api/gate/stats", headers=staff).get_json()["insideNow"] == inside_before - 1
    logged = GateScan.query.filter_by(ticket_id=ticket["id"], result="exit").one()
    assert logged.manual and logged.message == "The child was checked out on the Live Floor."
    assert scan(client, staff, code, "out")["result"] == "not_inside"

    # 30 minutes outside, then back in through the gate: the 100 minutes carry on.
    _shift(ticket["id"], 30, "entered_at", "last_entered_at", "play_ends_at", "exited_at")
    back = scan(client, staff, code, "in")
    assert back["result"] == "reentry" and "1 hour 40 minutes of play time left" in back["message"]
    assert checkin_id in _playing_ids(client, staff)
    checkin = db.session.get(CheckinSession, checkin_id)
    assert checkin.check_in_time + timedelta(minutes=checkin.planned_duration) == \
        db.session.get(GateTicket, ticket["id"]).play_ends_at

    # And out on the Live Floor again: the real first entry and the minutes played are kept.
    response = client.patch(f"/api/checkins/{checkin_id}", json={"returnGift": False}, headers=manager)
    assert response.status_code == 200, response.get_json()
    checkin = db.session.get(CheckinSession, checkin_id)
    row = db.session.get(GateTicket, ticket["id"])
    assert not row.inside and row.status == "exited"
    assert checkin.check_in_time == row.entered_at and checkin.actual_duration == 20
    assert Invoice.query.filter_by(checkin_id=checkin_id).count() == 1


def test_automatic_checkout_scans_the_ticket_out(client, staff, fkm):  # noqa: F811
    from app.models import SystemConfig
    from app.services import auto_checkout

    ticket = _ticket(client, staff, fkm, pass_name="1 Hour Play Pass")
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    scan(client, staff, code, "in")
    SystemConfig.query.filter_by(firm_id=fkm.id).update({"auto_checkout": True})
    db.session.commit()
    checkin = db.session.get(CheckinSession, checkin_id)
    done = auto_checkout.run(now=checkin.check_in_time + timedelta(hours=3))
    assert checkin_id in [c.id for c in done]
    row = db.session.get(GateTicket, ticket["id"])
    assert not row.inside and row.status == "exited"
    assert GateScan.query.filter_by(ticket_id=row.id, result="exit").one().message == "The child was checked out automatically."
    # The hour was used up, so there is nothing to come back for.
    assert scan(client, staff, code, "in")["result"] == "expired"


def test_reentry_limit_still_applies(client, staff, fkm):  # noqa: F811
    settings = FmSettings.query.filter_by(firm_id=fkm.id).first()
    settings.max_reentries = 1
    db.session.commit()
    ticket = _ticket(client, staff, fkm)
    code, checkin_id = ticket["qrPayload"], ticket["checkinId"]
    scan(client, staff, code, "in")
    scan(client, staff, code, "out")
    assert scan(client, staff, code, "in")["result"] == "reentry"
    scan(client, staff, code, "out")
    limited = scan(client, staff, code, "in")
    assert limited["result"] == "already_used"
    assert checkin_id not in _playing_ids(client, staff)
