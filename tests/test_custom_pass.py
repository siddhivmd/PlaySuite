"""A custom pass made at the Ticket Counter: anyone selling tickets sets the
play time and price (with a reason); it is saved to the pass list."""
from app.fm_models import AuditLog, TicketType
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager, sell, staff  # noqa: F401

URL = "/api/ticket-types/custom"


def test_front_desk_makes_and_sells_a_custom_pass(client, fkm, staff):  # noqa: F811
    r = client.post(URL, json={"minutes": 90, "price": 450, "reason": "School group rate"}, headers=staff)
    assert r.status_code == 201, r.get_json()
    row = r.get_json()
    assert row["name"] == "Custom 90 min ₹450" and row["minutes"] == 90 and row["price"] == 450
    saved = TicketType.query.get(row["id"])
    assert saved.firm_id == fkm.id and saved.active and "School group rate" in saved.description
    assert AuditLog.query.filter_by(action="ticket_type.custom").count() == 1
    # It is in the counter's list and can be sold straight away.
    assert any(p["id"] == row["id"] for p in client.get("/api/ticket-types", headers=staff).get_json())
    sold = sell(client, staff, fkm, pass_name="Custom 90 min ₹450")
    assert sold.status_code == 201, sold.get_json()


def test_same_custom_pass_is_reused(client, staff):  # noqa: F811
    body = {"minutes": 60, "price": 300, "reason": "Regular"}
    first = client.post(URL, json=body, headers=staff)
    again = client.post(URL, json=body, headers=staff)
    assert first.status_code == 201 and again.status_code == 200
    assert first.get_json()["id"] == again.get_json()["id"]


def test_named_custom_pass_and_clash(client, manager):  # noqa: F811
    r = client.post(URL, json={"minutes": 120, "price": 600, "name": "Sports day", "reason": "Event"}, headers=manager)
    assert r.status_code == 201 and r.get_json()["name"] == "Sports day"
    clash = client.post(URL, json={"minutes": 30, "price": 100, "name": "sports day", "reason": "x"}, headers=manager)
    assert clash.status_code == 409


def test_custom_pass_checks_its_input(client, staff):  # noqa: F811
    bad = [
        {"minutes": 90, "price": 450},                                   # no reason
        {"minutes": 5, "price": 450, "reason": "r"},                     # too short
        {"minutes": 90, "price": -1, "reason": "r"},                     # negative price
        {"minutes": 90, "price": "450", "reason": "r"},                  # not a number
        {"minutes": 90, "price": 450, "reason": "<b>x</b>"},             # markup
        {"minutes": 90, "price": 450, "reason": "r", "name": "<script>"},
    ]
    for body in bad:
        assert client.post(URL, json=body, headers=staff).status_code == 400, body
    assert TicketType.query.filter(TicketType.name.like("Custom%")).count() == 0


def test_only_counter_roles(client, fkm):  # noqa: F811
    make_user("gate@fm.in", "gate_operator", fkm.id)
    gate = headers(login(client, "gate@fm.in"))
    assert client.post(URL, json={"minutes": 60, "price": 1, "reason": "r"}, headers=gate).status_code == 403
