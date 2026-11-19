"""Play time starts when the ticket is sold (no gate page): the sale needs
every child on a signed waiver, enters them at once, the Live Floor checks
them out (anyone at the desk), and a visit nobody checks out ends with its
play time. Accountant and Gate Operator roles are retired."""
from datetime import datetime, timedelta

import pytest

from app import _retire_roles
from app.extensions import db
from app.fm_models import GateTicket
from app.models import AdminUser, CheckinSession
from app.services import auto_checkout
from tests.conftest import make_user
from tests.test_fm_gate import fkm, manager, sell, sign_waiver, staff  # noqa: F401

pytestmark = pytest.mark.play_at_sale


def test_selling_starts_play_at_once(client, fkm, staff):  # noqa: F811
    sign_waiver(client)
    r = sell(client, staff, fkm)
    assert r.status_code == 201, r.get_json()
    ticket = r.get_json()["tickets"][0]
    assert ticket["inside"] and ticket["enteredAt"] and ticket["playEndsAt"]
    row = db.session.get(GateTicket, ticket["id"])
    assert row.inside and row.status != "not_entered"
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_in"


def test_no_sale_without_a_waiver_for_every_child(client, fkm, staff):  # noqa: F811
    r = sell(client, staff, fkm)
    assert r.status_code == 409 and "waiver" in r.get_json()["error"].lower()
    assert GateTicket.query.count() == 0
    sign_waiver(client)                      # names Aarav only
    two = sell(client, staff, fkm, kids=("Aarav", "Zoya"))
    assert two.status_code == 409 and "Zoya" in two.get_json()["error"] and "Aarav" not in two.get_json()["error"]


def test_front_desk_checks_out_on_the_live_floor(client, fkm, staff):  # noqa: F811
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    out = client.patch(f"/api/checkins/{ticket['checkinId']}", json={}, headers=staff)
    assert out.status_code == 200, out.get_json()
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_out"
    assert not db.session.get(GateTicket, ticket["id"]).inside


def test_a_visit_nobody_checks_out_ends_with_its_play_time(client, fkm, staff):  # noqa: F811
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    checkin = db.session.get(CheckinSession, ticket["checkinId"])
    ends = auto_checkout.play_ends_at(checkin)
    assert auto_checkout.run(now=ends - timedelta(minutes=1)) == []
    done = auto_checkout.run(now=ends + timedelta(minutes=1))
    assert [c.id for c in done] == [checkin.id]
    db.session.expire_all()
    closed = db.session.get(CheckinSession, checkin.id)
    assert closed.status == "checked_out" and closed.auto_checked_out
    assert not closed.return_gift                     # no free gift any more


def test_gate_page_is_gone(client):
    assert client.get("/admin/gate").headers["Location"].endswith("/admin/playing")
    menu = client.get("/admin/ticket-counter").get_data(as_text=True)
    assert 'href="/admin/gate"' not in menu


def test_settings_page_has_no_pricing_or_auto_checkout(client):
    page = client.get("/admin/settings").get_data(as_text=True)
    assert "Automatic Check-out" not in page and "Save Pricing" not in page


def test_retired_roles(app, client, fkm, manager):  # noqa: F811
    make_user("acc@fm.in", "accountant", fkm.id)
    make_user("gateop@fm.in", "gate_operator", fkm.id)
    _retire_roles(app)
    db.session.expire_all()
    assert AdminUser.query.filter_by(email="acc@fm.in").one().role == "manager"
    assert AdminUser.query.filter_by(email="gateop@fm.in").one().role == "staff"
    for role in ("accountant", "gate_operator"):
        r = client.post("/api/auth/users", json={"name": "X", "email": f"new.{role}@fm.in", "password": "pw12345",
                                                 "role": role}, headers=manager)
        assert r.status_code == 400, role
