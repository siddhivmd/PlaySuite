"""A ticket sold at the counter is not "playing" until the gate lets the kid in.

The sale opens the kid's play session straight away (so the bill exists), but
a kid refused at the gate (no waiver) or who never walked in must not show on
the Live Floor, be auto checked out, block a new ticket once theirs expired,
or count as active. Optionally a branch can refuse the sale until the waiver
is signed.
"""
from datetime import datetime, timedelta

from app.extensions import db
from app.fm_models import FmSettings, GateTicket
from app.models import CheckinSession, SystemConfig
from app.services import auto_checkout, gate
from tests.test_fm_gate import fkm, manager, scan, sell, sign_waiver, staff  # noqa: F401 (fixtures)


def _playing_ids(client, auth):
    return {row["id"] for row in client.get("/api/checkins?status=checked_in", headers=auth).get_json()}


def test_sold_but_refused_at_the_gate_is_not_on_the_live_floor(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "no_waiver"
    assert ticket["checkinId"] not in _playing_ids(client, staff)

    sign_waiver(client)
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    assert ticket["checkinId"] in _playing_ids(client, staff)


def test_auto_checkout_skips_a_kid_who_never_entered(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    row = db.session.get(GateTicket, ticket["id"])
    row.valid_until = datetime.utcnow() + timedelta(days=1)  # still usable
    SystemConfig.query.update({SystemConfig.auto_checkout: True})
    db.session.commit()
    done = auto_checkout.run(now=datetime.utcnow() + timedelta(hours=6))
    assert ticket["checkinId"] not in {c.id for c in done}
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_in"


def test_an_expired_unused_ticket_closes_its_session(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    row = db.session.get(GateTicket, ticket["id"])
    row.valid_until = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    expired = gate.expire_unused_tickets()
    assert [t.id for t in expired] == [ticket["id"]]
    session = db.session.get(CheckinSession, ticket["checkinId"])
    assert session.status == "checked_out" and session.actual_duration == 0
    assert "expired unused" in session.notes


def test_a_new_ticket_can_be_sold_once_the_unused_one_expired(client, staff, fkm):
    first = sell(client, staff, fkm).get_json()["tickets"][0]
    again = sell(client, staff, fkm)
    assert again.status_code == 409
    assert "unused ticket" in again.get_json()["error"] and first["ticketNumber"] in again.get_json()["error"]

    row = db.session.get(GateTicket, first["id"])
    row.valid_until = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    second = sell(client, staff, fkm)
    assert second.status_code == 201, second.get_json()
    db.session.expire_all()
    assert db.session.get(CheckinSession, first["checkinId"]).status == "checked_out"


def test_a_kid_who_is_really_inside_still_blocks_a_second_ticket(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    again = sell(client, staff, fkm)
    assert again.status_code == 409
    assert "already inside" in again.get_json()["error"]


def test_reception_check_in_names_the_unused_ticket(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    row = db.session.get(GateTicket, ticket["id"])
    response = client.post("/api/checkins", json={"customerId": row.customer_id, "childIds": [row.child_id],
                                                  "plannedDuration": 30}, headers=staff)
    assert response.status_code == 409
    error = response.get_json()["error"]
    assert "unused gate ticket" in error and ticket["ticketNumber"] in error


def test_daily_summary_does_not_count_a_kid_waiting_at_the_gate(client, staff, fkm):
    from app.services.analytics import todays_summary

    sell(client, staff, fkm)
    assert todays_summary(firm_id=fkm.id)["activeKids"] == 0


# ── Setting: waiver before sale ──────────────────────────────────────────

def test_waiver_before_sale_setting(client, staff, manager, fkm):
    assert client.get("/api/fm/settings", headers=manager).get_json()["waiverBeforeSale"] is False
    saved = client.patch("/api/fm/settings", json={"waiverBeforeSale": True}, headers=manager)
    assert saved.status_code == 200, saved.get_json()
    assert FmSettings.query.filter_by(firm_id=fkm.id).one().waiver_before_sale is True

    refused = sell(client, staff, fkm)
    assert refused.status_code == 409
    assert "waiver signed before the ticket is sold" in refused.get_json()["error"]

    sign_waiver(client)
    assert sell(client, staff, fkm).status_code == 201


def test_waiver_before_sale_is_off_by_default(client, staff, fkm):
    assert sell(client, staff, fkm).status_code == 201
