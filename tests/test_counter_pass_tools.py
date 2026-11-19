"""Editing and removing passes from the Ticket Counter (anyone at the counter),
and the retired Party Manager role."""
from app import _retire_party_manager_role
from app.extensions import db
from app.fm_models import AuditLog, TicketType
from app.models import AdminUser
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager, pass_id, sell, staff  # noqa: F401


def test_front_desk_edits_a_pass_prices(client, fkm, staff):  # noqa: F811
    pid = pass_id(fkm)
    r = client.patch(f"/api/ticket-types/{pid}", json={
        "name": "2 Hour Fun", "minutes": 120, "price": 700, "weekendPrice": 850, "holidayPrice": 900}, headers=staff)
    assert r.status_code == 200, r.get_json()
    row = r.get_json()
    assert (row["name"], row["price"], row["weekendPrice"], row["holidayPrice"]) == ("2 Hour Fun", 700, 850, 900)
    # Blank weekend/holiday price = same as the weekday price.
    r = client.patch(f"/api/ticket-types/{pid}", json={"weekendPrice": None, "holidayPrice": None}, headers=staff)
    assert r.get_json()["weekendPrice"] is None and r.get_json()["holidayPrice"] is None
    assert AuditLog.query.filter_by(action="ticket_type.update").count() == 2


def test_pass_edit_checks_input(client, fkm, staff):  # noqa: F811
    pid = pass_id(fkm)
    for body in ({"price": -5}, {"minutes": 5}, {"weekendPrice": "abc"}, {"name": "<b>x</b>"}, {"name": ""}):
        assert client.patch(f"/api/ticket-types/{pid}", json=body, headers=staff).status_code == 400, body


def test_the_cross_removes_a_pass_but_keeps_history(client, fkm, staff, manager):  # noqa: F811
    assert sell(client, staff, fkm).status_code == 201
    pid = pass_id(fkm)
    r = client.delete(f"/api/ticket-types/{pid}", headers=staff)
    assert r.status_code == 200, r.get_json()
    assert db.session.get(TicketType, pid).active is False
    names = [t["name"] for t in client.get("/api/ticket-types", headers=staff).get_json()]
    assert "2 Hour Play Pass" not in names
    # Still listed for a manager in Ticketing Setup, to switch back on.
    every = client.get("/api/ticket-types?all=1", headers=manager).get_json()
    assert any(t["id"] == pid and not t["active"] for t in every)
    assert AuditLog.query.filter_by(action="ticket_type.remove").count() == 1
    assert client.delete("/api/ticket-types/999999", headers=staff).status_code == 404


def test_gate_operator_cannot_edit_or_remove(client, fkm):  # noqa: F811
    make_user("gate@fm.in", "gate_operator", fkm.id)
    gate = headers(login(client, "gate@fm.in"))
    pid = pass_id(fkm)
    assert client.patch(f"/api/ticket-types/{pid}", json={"price": 1}, headers=gate).status_code == 403
    assert client.delete(f"/api/ticket-types/{pid}", headers=gate).status_code == 403


def test_party_manager_role_is_retired(app, client, fkm, manager):  # noqa: F811
    make_user("old.pm@fm.in", "party_manager", fkm.id)
    _retire_party_manager_role(app)
    db.session.expire_all()
    assert AdminUser.query.filter_by(email="old.pm@fm.in").one().role == "manager"
    refused = client.post("/api/auth/users", json={"name": "P", "email": "new.pm@fm.in", "password": "pw12345",
                                                   "role": "party_manager"}, headers=manager)
    assert refused.status_code == 400
