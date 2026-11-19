"""Phase 4 of the proposal: memberships (free entry while valid)."""
from datetime import timedelta

import pytest

from app.extensions import db
from app.fm_models import GateTicket, Membership, MembershipPlan, NotificationLog, Payment, TicketOrder, TicketType
from app.services import fm_common, memberships
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager, pass_id, staff  # noqa: F401 (fixtures)

PHONE = "9876543210"


@pytest.fixture
def admin(client, fkm):
    make_user("boss@fm.in", "super_admin", None)
    return headers(login(client, "boss@fm.in"))


def plan(client, admin, **extra):
    body = {"name": "Monthly Pass", "kind": "period", "days": 30, "price": 2999, "gstRate": 18, **extra}
    res = client.post("/api/membership-plans", json=body, headers=admin)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def buy(client, staff, plan_id, child="Aarav", **extra):
    res = client.post("/api/memberships", json={"phone": PHONE, "parentName": "Rahul Sharma", "childName": child,
                                                "planId": plan_id, "paymentMethod": "upi", **extra}, headers=staff)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def sell_tickets(client, staff, fkm, kids):
    fam = client.get(f"/api/tickets/family?phone={PHONE}", headers=staff).get_json()
    ids = {k["name"]: k["id"] for k in fam["kids"]}
    body = {"phone": PHONE, "parentName": "Rahul Sharma", "ticketTypeId": pass_id(fkm), "paymentMethod": "cash",
            "kids": [{"childId": ids[k]} if k in ids else {"name": k} for k in kids]}
    return client.post("/api/tickets/orders", json=body, headers=staff)


def test_plans_are_set_by_the_admin(client, admin, manager):
    assert client.post("/api/membership-plans", json={"name": "X", "kind": "period", "days": 30, "price": 1},
                       headers=manager).status_code == 403
    made = plan(client, admin)
    assert made["kind"] == "period" and made["visits"] is None
    pack = plan(client, admin, name="10 Visits", kind="visits", visits=10, days=90)
    assert pack["visits"] == 10
    assert client.post("/api/membership-plans", json={"name": "Bad", "kind": "visits", "days": 30, "price": 1},
                       headers=admin).status_code == 400   # visits missing
    assert client.post("/api/membership-plans", json={"name": "Monthly Pass", "kind": "period", "days": 30,
                                                      "price": 1}, headers=admin).status_code == 409


def test_selling_a_membership(client, admin, staff, fkm):
    p = plan(client, admin)
    m = buy(client, staff, p["id"])
    assert m["childName"] == "Aarav" and m["status"] == "active"
    today = fm_common.ist_today()
    assert m["startsOn"] == today.isoformat() and m["endsOn"] == (today + timedelta(days=29)).isoformat()
    pay = Payment.query.filter_by(source_type="membership").one()
    assert float(pay.amount) == 2999 and pay.method == "upi"
    assert NotificationLog.query.filter_by(event="membership_confirmation").count() >= 1
    # A second plan for the same child starts when the first one ends.
    m2 = buy(client, staff, p["id"])
    assert m2["startsOn"] == (today + timedelta(days=30)).isoformat()


def test_a_member_plays_free_once_a_day(client, admin, staff, fkm):
    p = plan(client, admin)
    buy(client, staff, p["id"], child="Aarav")
    res = sell_tickets(client, staff, fkm, ["Aarav", "Diya"])
    assert res.status_code == 201, res.get_json()
    order = TicketOrder.query.one()
    price = float(TicketType.query.get(pass_id(fkm)).price)
    assert float(order.total) == price                      # only Diya pays
    assert "Members free: Aarav (Monthly Pass)" in order.price_note
    by_child = {t.child_name: float(t.price) for t in GateTicket.query.all()}
    assert by_child == {"Aarav": 0.0, "Diya": price}
    member = Membership.query.one()
    assert member.visits_used == 1
    # Already used today: the next pass is charged.
    db.session.query(GateTicket).update({"status": "closed"})
    from app.models import CheckinSession
    CheckinSession.query.update({"status": "checked_out"})
    db.session.commit()
    again = sell_tickets(client, staff, fkm, ["Aarav"])
    assert again.status_code == 201, again.get_json()
    assert float(TicketOrder.query.order_by(TicketOrder.id.desc()).first().total) == price


def test_a_visit_pack_runs_out(client, admin, staff, fkm):
    p = plan(client, admin, name="2 Visits", kind="visits", visits=2, days=60)
    buy(client, staff, p["id"])
    member = Membership.query.one()
    member.visits_used = 2
    db.session.commit()
    assert memberships.active_for_child(member.child_id, fm_common.ist_today()) is None


def test_a_plan_covers_only_its_passes(client, admin, staff, fkm):
    p = plan(client, admin, ticketTypeNames=["Some Other Pass"])
    buy(client, staff, p["id"])
    sell_tickets(client, staff, fkm, ["Aarav"])
    assert float(TicketOrder.query.one().total) > 0


def test_the_family_lookup_shows_memberships(client, admin, staff, fkm):
    p = plan(client, admin)
    buy(client, staff, p["id"])
    fam = client.get(f"/api/tickets/family?phone={PHONE}", headers=staff).get_json()
    assert [m["planName"] for m in fam["memberships"]] == ["Monthly Pass"] and fam["memberships"][0]["usableToday"]


def test_reminder_before_expiry_is_sent_once(client, admin, staff, fkm):
    p = plan(client, admin, days=2)
    buy(client, staff, p["id"])
    assert memberships.run_reminders() != []
    assert memberships.run_reminders() == []
    assert NotificationLog.query.filter_by(event="membership_expiring").count() >= 1


def test_cancel_needs_a_manager_and_a_reason(client, admin, staff, manager, fkm):
    p = plan(client, admin)
    m = buy(client, staff, p["id"])
    assert client.post(f"/api/memberships/{m['id']}/cancel", json={"reason": "x"}, headers=staff).status_code == 403
    assert client.post(f"/api/memberships/{m['id']}/cancel", json={}, headers=manager).status_code == 400
    done = client.post(f"/api/memberships/{m['id']}/cancel", json={"reason": "Moved away"}, headers=manager)
    assert done.status_code == 200 and done.get_json()["status"] == "cancelled"


def test_search_finds_members_from_any_centre(client, admin, staff, fkm):
    p = plan(client, admin)
    buy(client, staff, p["id"])
    assert len(client.get("/api/memberships?q=43210", headers=staff).get_json()) == 1
    assert len(client.get("/api/memberships?status=active", headers=staff).get_json()) == 1


def test_membership_revenue_counts_as_play(client, admin, staff, fkm):
    from app.services import ledger
    p = plan(client, admin)
    buy(client, staff, p["id"])
    rows = [r for r in ledger.entries(fkm.id) if r.get("module") == "play" and "Membership" in r.get("description", "")]
    assert rows and rows[0]["amount"] == 2999
