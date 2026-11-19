"""Phase 1 of the proposal: sessions and pricing.

Weekday / weekend / bank-holiday prices, happy hours, passes sold on set days
(Wednesday unlimited), unlimited play, a manager's price override with a
reason, and bigger discounts approved by a manager at the counter."""
from datetime import date, datetime

import pytest

from app.extensions import db
from app.fm_models import GateTicket, HappyHour, Holiday, TicketOrder, TicketType
from app.services import pricing
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager, pass_id, sell, staff  # noqa: F401 (fixtures)

MONDAY_3PM = datetime(2026, 11, 16, 15, 0)
WEDNESDAY = datetime(2026, 11, 18, 11, 0)
SATURDAY = datetime(2026, 11, 21, 11, 0)


@pytest.fixture
def at(monkeypatch):
    """Sets "now" (IST) for the counter."""
    def set_now(moment):
        monkeypatch.setattr(pricing, "now_ist", lambda: moment)
    return set_now


def a_pass(fkm, **fields):
    row = TicketType(firm_id=fkm.id, name=fields.pop("name", "Standard 90"), minutes=90, price=500, **fields)
    db.session.add(row)
    db.session.commit()
    return row


def quote(client, auth, type_id, **extra):
    return client.post("/api/tickets/quote", json={"ticketTypeId": type_id, "kidsCount": 1, **extra}, headers=auth)


# ── Day prices ──────────────────────────────────────────────────────────

def test_weekday_weekend_and_holiday_prices(app, fkm):
    p = a_pass(fkm, weekend_price=600, holiday_price=700)
    assert pricing.price_for(p, fkm.id, MONDAY_3PM)["unitPrice"] == 500
    sat = pricing.price_for(p, fkm.id, SATURDAY)
    assert sat["unitPrice"] == 600 and sat["dayType"] == "weekend" and sat["label"] == "Weekend price"
    db.session.add(Holiday(day=date(2026, 11, 16), name="Guru Nanak Jayanti"))
    db.session.commit()
    hol = pricing.price_for(p, fkm.id, MONDAY_3PM)
    assert hol["unitPrice"] == 700 and hol["label"] == "Bank holiday price (Guru Nanak Jayanti)"


def test_a_pass_without_weekend_or_holiday_prices_uses_its_weekday_price(app, fkm):
    p = a_pass(fkm)
    assert pricing.price_for(p, fkm.id, SATURDAY)["unitPrice"] == 500
    q = a_pass(fkm, name="Weekend only", weekend_price=650)
    db.session.add(Holiday(day=date(2026, 11, 16), name="Holiday"))
    db.session.commit()
    assert pricing.price_for(q, fkm.id, MONDAY_3PM)["unitPrice"] == 650  # holiday falls back to weekend


# ── Happy hours ─────────────────────────────────────────────────────────

def test_happy_hours(app, fkm):
    p = a_pass(fkm)
    other = a_pass(fkm, name="Short 30")
    db.session.add_all([
        HappyHour(firm_id=fkm.id, name="Afternoon", days="01234", start_time="14:00", end_time="17:00", percent=20),
        HappyHour(firm_id=fkm.id, name="Short special", days="0", start_time="14:00", end_time="16:00", percent=40,
                  ticket_type_ids_json=f"[{other.id}]"),
    ])
    db.session.commit()
    price = pricing.price_for(p, fkm.id, MONDAY_3PM)
    assert price["unitPrice"] == 400 and price["label"] == "Weekday price · Afternoon (20% off)"
    assert pricing.price_for(other, fkm.id, MONDAY_3PM)["unitPrice"] == 300   # the bigger one wins
    assert pricing.price_for(p, fkm.id, datetime(2026, 11, 16, 17, 0))["happyHour"] is None   # ends at 17:00
    assert pricing.price_for(p, fkm.id, SATURDAY.replace(hour=15))["happyHour"] is None       # not that day
    db.session.add(Holiday(day=date(2026, 11, 16)))
    db.session.commit()
    assert pricing.price_for(p, fkm.id, MONDAY_3PM)["happyHour"] is None   # not on bank holidays


def test_the_counter_charges_the_price_of_the_moment(client, staff, fkm, at):
    p = a_pass(fkm, weekend_price=600)
    at(SATURDAY)
    q = quote(client, staff, p.id).get_json()
    assert q["unitPrice"] == 600 and q["total"] == 600 and q["priceLabel"] == "Weekend price"
    res = client.post("/api/tickets/orders", json={"phone": "9876543210", "parentName": "Rahul Sharma",
                                                   "ticketTypeId": p.id, "kids": [{"name": "Aarav"}],
                                                   "paymentMethod": "cash"}, headers=staff)
    assert res.status_code == 201, res.get_json()
    order = TicketOrder.query.one()
    assert float(order.total) == 600 and order.price_note == "Weekend price"
    today = next(t for t in client.get("/api/ticket-types", headers=staff).get_json() if t["id"] == p.id)["today"]
    assert today["onSale"] and today["unitPrice"] == 600


# ── Days on sale, unlimited play ────────────────────────────────────────

def test_wednesday_unlimited_is_only_sold_on_wednesdays_and_plays_until_expiry(client, staff, fkm, at):
    p = a_pass(fkm, name="Wednesday Unlimited", sale_days="2", unlimited=True)
    body = {"phone": "9876543210", "parentName": "Rahul Sharma", "ticketTypeId": p.id, "kids": [{"name": "Aarav"}],
            "paymentMethod": "cash"}
    at(MONDAY_3PM)
    refused = client.post("/api/tickets/orders", json=body, headers=staff)
    assert refused.status_code == 409 and "Wednesday" in refused.get_json()["error"]
    assert next(t for t in client.get("/api/ticket-types", headers=staff).get_json()
                if t["id"] == p.id)["today"]["onSale"] is False
    at(WEDNESDAY)
    assert client.post("/api/tickets/orders", json=body, headers=staff).status_code == 201
    validity = fkm.settings.ticket_validity_hours if hasattr(fkm, "settings") else 12
    assert GateTicket.query.one().minutes == min(1440, validity * 60)


def test_pass_setup_validates_the_new_fields(client, manager, fkm):
    body = {"name": "Standard", "minutes": 90, "price": 500, "weekendPrice": 600, "holidayPrice": None,
            "saleDays": [5, 6], "unlimited": False}
    made = client.post("/api/ticket-types", json=body, headers=manager)
    assert made.status_code == 201, made.get_json()
    assert made.get_json()["weekendPrice"] == 600 and made.get_json()["saleDays"] == [5, 6]
    assert client.post("/api/ticket-types", json={**body, "name": "B", "saleDays": [7]}, headers=manager).status_code == 400
    assert client.post("/api/ticket-types", json={**body, "name": "C", "weekendPrice": -1},
                       headers=manager).status_code == 400


# ── Price override and discount approval ────────────────────────────────

def test_only_a_manager_overrides_the_price_with_a_reason(client, staff, manager, fkm, at):
    p = a_pass(fkm)
    at(MONDAY_3PM)
    override = {"priceOverride": {"unitPrice": 350, "reason": "Birthday child"}}
    assert quote(client, staff, p.id, **override).status_code == 403
    assert quote(client, manager, p.id, priceOverride={"unitPrice": 350}).status_code == 400   # no reason
    q = quote(client, manager, p.id, **override).get_json()
    assert q["total"] == 350 and q["overridden"] and "Birthday child" in q["priceNote"]
    # Reception with the manager's approval at the counter.
    approved = quote(client, staff, p.id, **override, approval={"email": "mgr@fm.in", "password": "pw12345"})
    assert approved.status_code == 200 and approved.get_json()["total"] == 350


def test_a_bigger_discount_needs_a_managers_approval(client, staff, manager, fkm, at):
    p = a_pass(fkm)
    at(MONDAY_3PM)
    big = {"discount": {"type": "percent", "value": 50, "reason": "Regular family"}}
    refused = quote(client, staff, p.id, **big)
    assert refused.status_code == 403 and "approve" in refused.get_json()["error"]
    wrong = quote(client, staff, p.id, **big, approval={"email": "mgr@fm.in", "password": "nope"})
    assert wrong.status_code == 403
    ok = quote(client, staff, p.id, **big, approval={"email": "mgr@fm.in", "password": "pw12345"})
    assert ok.status_code == 200 and ok.get_json()["total"] == 250
    assert "approved by" in ok.get_json()["discountReason"]


def test_another_branchs_manager_cannot_approve(client, staff, fkm, firms, at):
    p = a_pass(fkm)
    at(MONDAY_3PM)
    make_user("far@fm.in", "manager", firms[1].id)
    res = quote(client, staff, p.id, discount={"type": "percent", "value": 50, "reason": "x"},
                approval={"email": "far@fm.in", "password": "pw12345"})
    assert res.status_code == 403


# ── Setup screens ───────────────────────────────────────────────────────

def test_holidays_are_managed_by_the_admin(client, manager, fkm):
    make_user("boss@fm.in", "super_admin", None)
    admin = headers(login(client, "boss@fm.in"))
    assert client.post("/api/holidays", json={"date": "2026-12-25", "name": "Christmas"}, headers=manager).status_code == 403
    made = client.post("/api/holidays", json={"date": "2026-12-25", "name": "Christmas"}, headers=admin)
    assert made.status_code == 201
    assert client.post("/api/holidays", json={"date": "2026-12-25"}, headers=admin).status_code == 409
    assert client.post("/api/holidays", json={"date": "25/12/2026"}, headers=admin).status_code == 400
    assert [h["name"] for h in client.get("/api/holidays", headers=manager).get_json()] == ["Christmas"]
    assert client.delete(f"/api/holidays/{made.get_json()['id']}", headers=admin).status_code == 200


def test_happy_hours_are_managed_by_managers(client, staff, manager, fkm):
    body = {"name": "Afternoon", "days": [0, 1, 2, 3, 4], "startTime": "14:00", "endTime": "17:00", "percent": 20}
    assert client.post("/api/happy-hours", json=body, headers=staff).status_code == 403
    made = client.post("/api/happy-hours", json=body, headers=manager)
    assert made.status_code == 201, made.get_json()
    for bad in ({"endTime": "13:00"}, {"percent": 95}, {"days": []}, {"startTime": "2pm"}):
        assert client.post("/api/happy-hours", json={**body, **bad}, headers=manager).status_code == 400
    hid = made.get_json()["id"]
    assert client.patch(f"/api/happy-hours/{hid}", json={"percent": 25}, headers=manager).get_json()["percent"] == 25
    assert client.delete(f"/api/happy-hours/{hid}", headers=manager).status_code == 200
