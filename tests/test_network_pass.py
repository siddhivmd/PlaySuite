"""Network passes: bought at one Funkey Monkey centre, used at any of them.
The selling centre keeps the money; the pass moves to the centre where it is
first used, and plays there like any ticket; it cannot then be used again
somewhere else."""
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.fm_models import FmSettings, GateTicket, NotificationLog, Payment, TicketType
from app.models import CheckinSession
from app.services import ledger
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager, scan, sell, sign_waiver, staff  # noqa: F401

NETWORK = "2 Hour Play Pass"


def _desk(client, firm, email):
    make_user(email, "staff", firm.id)
    return headers(login(client, email))


def _no_waiver(firm):
    from app.services.fm_common import get_settings
    get_settings(firm.id)
    FmSettings.query.filter_by(firm_id=firm.id).update({FmSettings.waiver_required: False})
    db.session.commit()


@pytest.fixture
def other(client, firms):
    _no_waiver(firms[1])
    return firms[1], _desk(client, firms[1], "desk2@fm.in")


def test_any_pass_sold_as_a_network_pass_costs_the_branch_fee_more(client, fkm, staff, manager):  # noqa: F811
    assert client.patch("/api/fm/settings", json={"networkPassFee": 150}, headers=manager).status_code == 200
    plain = sell(client, staff, fkm, kids=("Aarav", "Anaya")).get_json()
    upgraded = sell(client, staff, fkm, phone="9811100022", kids=("Kabir", "Myra"), network=True).get_json()
    assert upgraded["total"] == plain["total"] + 300
    assert "Network pass" in upgraded["priceNote"]
    assert all(t["network"] for t in upgraded["tickets"]) and not any(t["network"] for t in plain["tickets"])
    # The counter's quote says the same.
    pass_id = TicketType.query.filter_by(firm_id=fkm.id, name=NETWORK).first().id
    q = client.post("/api/tickets/quote", json={"ticketTypeId": pass_id, "kidsCount": 2, "network": True},
                    headers=staff).get_json()
    assert q["networkAmount"] == 300 and q["total"] == upgraded["total"]
    # The pass itself is not a network pass: the next plain sale is ordinary.
    assert "network" not in client.get("/api/ticket-types", headers=staff).get_json()[0]


def test_a_network_pass_sold_here_waits_for_its_first_use(client, fkm, staff):  # noqa: F811
    r = sell(client, staff, fkm, network=True)
    assert r.status_code == 201, r.get_json()
    ticket = GateTicket.query.one()
    assert ticket.network and ticket.sold_firm_id == fkm.id and ticket.checkin_id is None
    assert ticket.valid_until - datetime.utcnow() > timedelta(days=29)
    # Nobody is "playing" at the selling centre.
    assert CheckinSession.query.count() == 0
    note = NotificationLog.query.filter_by(event="network_pass_confirmation").one()
    assert "any Funkey Monkey centre" in note.body


@pytest.mark.play_at_sale
def test_play_does_not_start_at_the_sale_for_a_network_pass(client, fkm, staff):  # noqa: F811
    sell(client, staff, fkm, network=True)
    ticket = GateTicket.query.one()
    assert ticket.status == "not_entered" and ticket.entered_at is None


def test_used_at_another_centre_it_moves_there_and_the_money_stays_home(client, fkm, staff, other):  # noqa: F811
    branch, desk2 = other
    sell(client, staff, fkm, network=True)
    ticket = GateTicket.query.one()
    result = scan(client, desk2, ticket.ticket_number)
    assert result["result"] == "valid", result
    db.session.refresh(ticket)
    assert ticket.firm_id == branch.id and ticket.redeemed_at and ticket.inside
    visit = db.session.get(CheckinSession, ticket.checkin_id)
    assert visit.firm_id == branch.id and float(visit.base_amount) == 0 and visit.status == "checked_in"
    assert "network pass" in visit.notes
    # The payment is the selling centre's; the centre where it was used took nothing for it.
    assert {p.firm_id for p in Payment.query.all()} == {fkm.id}
    start, end = ledger.ist_bounds(datetime.utcnow().date() - timedelta(days=1), datetime.utcnow().date() + timedelta(days=1))
    assert ledger.totals(ledger.entries(branch.id, start, end))["net"] == 0
    assert ledger.totals(ledger.entries(fkm.id, start, end))["net"] > 0
    assert result["insideNow"] == 1

    # Out and back in again at the same centre, like any ticket.
    assert scan(client, desk2, ticket.ticket_number, "out")["result"] == "exit"
    assert scan(client, desk2, ticket.ticket_number, "in")["result"] == "reentry"


def test_once_used_somewhere_it_cannot_be_used_elsewhere(client, firms, fkm, staff, other):  # noqa: F811
    branch, desk2 = other
    sell(client, staff, fkm, network=True)
    ticket = GateTicket.query.one()
    assert scan(client, desk2, ticket.ticket_number)["result"] == "valid"
    _no_waiver(firms[2])
    desk3 = _desk(client, firms[2], "desk3@fm.in")
    refused = scan(client, desk3, ticket.ticket_number)
    assert refused["result"] == "already_used" and branch.name in refused["message"]
    db.session.refresh(ticket)
    assert ticket.firm_id == branch.id
    # Nor back at the centre that sold it.
    assert scan(client, staff, ticket.ticket_number)["result"] == "already_used"


def test_the_parents_mobile_finds_a_network_pass_bought_days_ago(client, fkm, staff, other):  # noqa: F811
    branch, desk2 = other
    sell(client, staff, fkm, network=True, phone="9811122233")
    ticket = GateTicket.query.one()
    ticket.created_at -= timedelta(days=5)
    db.session.commit()
    result = scan(client, desk2, "9811122233")
    assert result["result"] == "valid", result
    assert db.session.get(GateTicket, ticket.id).firm_id == branch.id


def test_an_ordinary_pass_still_only_works_where_it_was_sold(client, fkm, staff, other):  # noqa: F811
    _, desk2 = other
    sell(client, staff, fkm)
    ticket = GateTicket.query.one()
    assert not ticket.network
    assert scan(client, desk2, ticket.ticket_number)["result"] == "invalid"


def test_the_other_centres_waiver_is_checked_before_the_pass_moves(client, firms, fkm, staff):  # noqa: F811
    sell(client, staff, fkm, network=True)
    ticket = GateTicket.query.one()
    desk2 = _desk(client, firms[1], "desk2@fm.in")
    from app.services import waivers
    if waivers.active_version(firms[1].id) is None:
        pytest.skip("The second centre has no waiver to require.")
    result = scan(client, desk2, ticket.ticket_number)
    assert result["result"] == "no_waiver"
    db.session.refresh(ticket)
    assert ticket.firm_id == fkm.id and ticket.redeemed_at is None and ticket.checkin_id is None


def test_a_network_pass_is_valid_for_30_days(client, fkm, staff):  # noqa: F811
    sell(client, staff, fkm, network=True)
    left = GateTicket.query.one().valid_until - datetime.utcnow()
    assert timedelta(days=29, hours=23) < left <= timedelta(days=30)


def test_an_expired_network_pass_is_refused_and_a_refund_goes_to_the_seller(client, fkm, staff, manager, other):  # noqa: F811
    _, desk2 = other
    sell(client, staff, fkm, network=True)
    ticket = GateTicket.query.one()
    ticket.valid_until = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    assert scan(client, desk2, ticket.ticket_number)["result"] == "expired"

    sell(client, staff, fkm, network=True, phone="9822233344")
    fresh = GateTicket.query.filter_by(phone="9822233344").one()
    scan(client, desk2, fresh.ticket_number)
    scan(client, desk2, fresh.ticket_number, "out")
    from app.services import gate
    from flask import g
    g.firm_id = fresh.firm_id
    gate.void_ticket(fresh, "Family moved", refund_amount=100.0)
    db.session.commit()
    refund = Payment.query.filter_by(kind="refund").one()
    assert refund.firm_id == fkm.id


def test_the_check_in_search_says_when_a_customer_has_no_network_pass(client, fkm, staff):  # noqa: F811
    sell(client, staff, fkm)  # an ordinary pass
    ticket = GateTicket.query.one()
    data = client.get(f"/api/network-passes?q={ticket.ticket_number}", headers=staff).get_json()
    assert data["passes"] == [] and "did not buy a network pass" in data["message"]
    assert ticket.ticket_type_name in data["message"] and fkm.name in data["message"]
    by_phone = client.get(f"/api/network-passes?q={ticket.phone}", headers=staff).get_json()
    assert by_phone["passes"] == [] and "Rahul Sharma" in by_phone["message"]
    assert "did not buy a network pass" in by_phone["message"]
    nobody = client.get("/api/network-passes?q=9000000001", headers=staff).get_json()
    assert "No customer was found" in nobody["message"]
    unknown = client.get("/api/network-passes?q=TKT-NOPE-1", headers=staff).get_json()
    assert "No ticket was found" in unknown["message"]
    # A family that did buy one gets the passes and no message.
    sell(client, staff, fkm, phone="9811100022", kids=("Kabir",), network=True)
    found = client.get("/api/network-passes?q=9811100022", headers=staff).get_json()
    assert len(found["passes"]) == 1 and found["message"] is None
