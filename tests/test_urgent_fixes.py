"""Regression tests for the money and security fixes of Nov 2026:

* POS items can't be refunded (and restocked) twice
* production refuses placeholder secrets; the payment simulator is off there
* an abandoned online party checkout can't be paid after the counter took the money
* a visit cancelled on the Live Floor can't be refunded again by a gate void
* extras sold on a ticketed visit reach the ledger
* reception check-out reports an unpaid café tab
* login is throttled; a password reset signs the account out; every role can
  change its own password
* public waiver signing and party holds are throttled
"""
import pytest

from app import create_app
from app.config import ProductionConfig
from app.extensions import db
from app.fm_models import GatewayOrder, PosOrder
from app.models import AuthToken, CheckinSession
from app.services import ledger
from tests.conftest import headers, login, make_config, make_family, make_user
from tests.test_fm_gate import sell as sell_ticket, sign_waiver
from tests.test_fm_party import _day, _hold_body, _pay, setup  # noqa: F401 (fixture)
from tests.test_fm_pos import product, revenue, sell


@pytest.fixture
def firm(firms):
    return firms[0]


@pytest.fixture
def staff(client, firm):
    make_user("fix.staff@fm.in", "staff", firm.id)
    return headers(login(client, "fix.staff@fm.in"))


@pytest.fixture
def manager(client, firm):
    make_user("fix.manager@fm.in", "manager", firm.id)
    return headers(login(client, "fix.manager@fm.in"))


# ── POS: one refund per item ─────────────────────────────────────────────

def _refund(client, auth, order_id, body):
    return client.post(f"/api/pos/orders/{order_id}/refund",
                       json={"method": "cash", "reason": "test", "restock": True, **body}, headers=auth)


def test_pos_item_cannot_be_refunded_or_restocked_twice(client, staff, manager, firm):
    shake, toy = product(firm, "CF-BV-002"), product(firm, "RT-TY-001")
    shake_before, toy_before = shake.stock_qty, toy.stock_qty
    order = sell(client, staff, [{"productId": shake.id, "quantity": 1},
                                 {"productId": toy.id, "quantity": 1}]).get_json()
    line = next(l for l in order["lines"] if l["productId"] == shake.id)

    first = _refund(client, manager, order["id"], {"lines": [{"lineId": line["id"], "quantity": 1}]})
    assert first.status_code == 200, first.get_json()
    assert next(l for l in first.get_json()["lines"] if l["id"] == line["id"])["refundedQty"] == 1
    again = _refund(client, manager, order["id"], {"lines": [{"lineId": line["id"], "quantity": 1}]})
    assert again.status_code == 409

    # A full refund afterwards restocks only what hadn't been refunded (the toy).
    assert _refund(client, manager, order["id"], {"full": True}).status_code == 200
    db.session.expire_all()
    assert product(firm, "CF-BV-002").stock_qty == shake_before
    assert product(firm, "RT-TY-001").stock_qty == toy_before
    assert revenue(firm) == 0.0


def test_the_same_line_twice_in_one_refund_is_refused(client, staff, manager, firm):
    shake = product(firm, "CF-BV-002")
    order = sell(client, staff, [{"productId": shake.id, "quantity": 1}]).get_json()
    lid = order["lines"][0]["id"]
    dup = _refund(client, manager, order["id"], {"lines": [{"lineId": lid, "quantity": 1},
                                                          {"lineId": lid, "quantity": 1}]})
    assert dup.status_code == 400


# ── Production safety ────────────────────────────────────────────────────

def test_production_refuses_placeholder_secrets(tmp_path):
    class Prod(ProductionConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'p.db'}"
        SQLALCHEMY_ENGINE_OPTIONS = {}
        SECRET_KEY = "CHANGE_ME"
        JWT_SECRET_KEY = "CHANGE_ME"
        SCHEDULER_ENABLED = False

    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY, JWT_SECRET_KEY"):
        create_app(Prod)

    class ProdOk(Prod):
        SECRET_KEY = "x" * 40
        JWT_SECRET_KEY = "y" * 40

    assert create_app(ProdOk) is not None


def _prod_app(tmp_path, **overrides):
    base = make_config(tmp_path / "prod.db")
    attrs = {"TESTING": False, "DEBUG": False, "DEMO_MODE": False, "PAYMENT_SIMULATOR_ALLOWED": False,
             "SECRET_KEY": "s" * 40, **overrides}
    return create_app(type("ProdLike", (base,), attrs))


def test_payment_simulator_is_off_in_production_unless_demo(tmp_path):
    from app.services import payment_gateway

    app = _prod_app(tmp_path)
    with app.test_request_context():
        assert payment_gateway.simulator_enabled() is False
        with pytest.raises(payment_gateway.FmError) as exc:
            payment_gateway.simulate_checkout("order_SIMx", "success")
        assert exc.value.status == 503
    demo = _prod_app(tmp_path, DEMO_MODE=True)
    with demo.test_request_context():
        assert payment_gateway.simulator_enabled() is True
    other = _prod_app(tmp_path, DEMO_MODE=True, PAYMENT_GATEWAY="razorpay")
    with other.test_request_context():
        assert payment_gateway.simulator_enabled() is False  # not implemented: refused, not simulated


# ── Party payments ───────────────────────────────────────────────────────

def test_abandoned_online_checkout_cannot_be_paid_after_counter_payment(client, setup):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(1), paymentOption="full"))
    assert hold.status_code == 201, hold.get_json()
    data = hold.get_json()
    make_user("fix.pm@fm.in", "party_manager", setup["firm"].id)
    pm = headers(login(client, "fix.pm@fm.in"))
    booking_id = db.session.query(GatewayOrder.source_id).filter_by(
        order_ref=data["checkout"]["orderRef"]).scalar()
    due = data["checkout"]["amount"]
    paid = client.post(f"/api/party/bookings/{booking_id}/payments", json={"method": "cash", "amount": due},
                       headers=pm)
    assert paid.status_code == 200, paid.get_json()

    sim, verify = _pay(client, data["checkout"])
    assert sim.get("ok") is not True  # the old link was retired
    assert GatewayOrder.query.filter_by(order_ref=data["checkout"]["orderRef"]).one().status == "expired"


def test_a_newer_checkout_retires_the_older_one(client, setup):
    hold = client.post("/api/public/party/hold", json=_hold_body(setup, _day(2))).get_json()
    token, old_ref = hold["token"], hold["checkout"]["orderRef"]
    newer = client.post(f"/api/public/party/bookings/{token}/pay", json={"option": "deposit"}).get_json()
    assert newer["checkout"]["orderRef"] != old_ref
    sim, _ = _pay(client, {"orderRef": old_ref})
    assert sim.get("ok") is not True
    _, verify = _pay(client, newer["checkout"])
    assert verify.status_code == 200, verify.get_json()


# ── Gate: cancel then void ───────────────────────────────────────────────

def test_cancelled_visit_cannot_be_refunded_again_by_a_ticket_void(client, staff, manager, firm):
    sign_waiver(client)
    order = sell_ticket(client, staff, firm).get_json()
    ticket = order["tickets"][0]
    cancelled = client.post(f"/api/checkins/{ticket['checkinId']}/cancel",
                            json={"reason": "Child unwell", "refundAmount": 799}, headers=manager)
    assert cancelled.status_code == 200, cancelled.get_json()
    # The cancellation voids the gate ticket itself (it is the refund), so a
    # void afterwards is refused outright: no second refund can be taken.
    from app.fm_models import GateTicket
    db.session.expire_all()
    assert db.session.get(GateTicket, ticket["id"]).status == "void"
    again = client.post(f"/api/tickets/{ticket['id']}/void",
                        json={"reason": "Left", "refundAmount": 799, "refundMethod": "cash"}, headers=manager)
    assert again.status_code == 409
    assert "already been voided" in again.get_json()["error"]


# ── Ledger ───────────────────────────────────────────────────────────────

def test_extras_on_a_ticketed_visit_reach_the_ledger(client, staff, firm):
    sign_waiver(client)
    order = sell_ticket(client, staff, firm).get_json()
    checkin = db.session.get(CheckinSession, order["tickets"][0]["checkinId"])
    before = sum(r["amount"] for r in ledger.entries(firm.id))
    checkin.socks_quantity = 1
    checkin.socks_amount = 30
    checkin.paid_amount = float(checkin.paid_amount) + 30
    db.session.commit()
    rows = ledger.entries(firm.id)
    extras = [r for r in rows if r["description"].startswith("Play extras")]
    assert len(extras) == 1 and extras[0]["amount"] == 30.0
    assert round(sum(r["amount"] for r in rows) - before, 2) == 30.0


# ── Reception check-out and the café tab ─────────────────────────────────

def test_reception_checkout_reports_an_unpaid_cafe_tab(client, staff, firm):
    customer, child = make_family("9876500099")
    checkin = client.post("/api/checkins", json={"customerId": customer.id, "childIds": [child.id],
                                                 "plannedDuration": 30}, headers=staff)
    assert checkin.status_code == 201, checkin.get_json()
    juice = product(firm, "CF-BV-001")
    tab = client.post("/api/pos/orders", json={"items": [{"productId": juice.id, "quantity": 1}],
                                               "mode": "tab", "customerId": customer.id}, headers=staff)
    assert tab.status_code == 201, tab.get_json()
    # A check-out that doesn't answer for the tab (an older client) still
    # goes through, and says the tab is unpaid (the café-tab check-out on
    # main replaced the old "openTab" field with "tab").
    out = client.patch(f"/api/checkins/{checkin.get_json()[0]['id']}", json={}, headers=staff)
    assert out.status_code == 200, out.get_json()
    assert out.get_json()["tab"]["action"] == "unpaid"
    assert out.get_json()["tab"]["count"] == 1
    assert out.get_json()["tab"]["total"] == float(PosOrder.query.one().total)


# ── Login and passwords ──────────────────────────────────────────────────

def test_login_is_throttled_after_repeated_wrong_passwords(client, firm):
    make_user("guess@fm.in", "staff", firm.id)
    for _ in range(10):
        assert client.post("/api/auth/login", json={"email": "guess@fm.in", "password": "nope"}).status_code == 401
    blocked = client.post("/api/auth/login", json={"email": "guess@fm.in", "password": "pw12345"})
    assert blocked.status_code == 429
    # Another account from the same place is still allowed (per email+IP).
    make_user("other@fm.in", "staff", firm.id)
    assert client.post("/api/auth/login", json={"email": "other@fm.in", "password": "pw12345"}).status_code == 200


def test_a_correct_password_clears_earlier_mistakes(client, firm):
    make_user("typo@fm.in", "staff", firm.id)
    for _ in range(9):
        client.post("/api/auth/login", json={"email": "typo@fm.in", "password": "nope"})
    login(client, "typo@fm.in")
    for _ in range(9):
        client.post("/api/auth/login", json={"email": "typo@fm.in", "password": "nope"})
    login(client, "typo@fm.in")


def test_password_reset_signs_the_account_out(client, firm, manager):
    user = make_user("reset.me@fm.in", "staff", firm.id)
    token = login(client, "reset.me@fm.in")
    assert client.get("/api/auth/me", headers=headers(token)).status_code == 200
    reset = client.patch(f"/api/auth/users/{user.id}", json={"password": "brand-new-pw"}, headers=manager)
    assert reset.status_code == 200, reset.get_json()
    assert client.get("/api/auth/me", headers=headers(token)).status_code == 401
    assert AuthToken.query.filter_by(admin_id=user.id, revoked=False).count() == 0


@pytest.mark.parametrize("role", ["gate_operator", "party_manager", "cafe_staff", "retail_staff", "accountant"])
def test_every_role_can_change_its_own_password(client, firm, role):
    make_user(f"{role}@fm.in", role, firm.id)
    token = login(client, f"{role}@fm.in")
    response = client.post("/api/auth/change-password", json={"currentPassword": "pw12345",
                                                               "newPassword": "a-new-pw"}, headers=headers(token))
    assert response.status_code == 200, response.get_json()


# ── Public endpoints ─────────────────────────────────────────────────────

def test_public_waivers_are_throttled_per_phone(client):
    for _ in range(5):
        assert sign_waiver(client, phone="9876511111").status_code == 201
    assert sign_waiver(client, phone="9876511111").status_code == 429
    assert sign_waiver(client, phone="9876522222").status_code == 201


def test_public_party_holds_are_throttled(client, setup, monkeypatch):
    # The booking service's own, lower limit on unpaid holds per connection
    # (tests/test_qa_party.py covers it) is lifted here, so this test checks
    # the endpoint's limit on booking attempts.
    from app.services import party_booking as pb
    monkeypatch.setattr(pb, "HOLDS_PER_IP_PER_HOUR", 100)
    statuses = []
    for i in range(11):
        body = _hold_body(setup, _day(i % 7, min_ahead=7 + i), phone=f"98765{i:05d}")
        statuses.append(client.post("/api/public/party/hold", json=body).status_code)
    assert statuses[-1] == 429
    assert 429 not in statuses[:10]
