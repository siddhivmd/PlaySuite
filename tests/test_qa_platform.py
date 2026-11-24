"""QA round (13 Nov 2026), platform group: secrets, sign-in, accounts,
permissions, the API's error answers, security headers, webhooks, the data
reset and the console reports' date checks."""
import hashlib
import hmac
import json
from datetime import timedelta

import pytest

from app import create_app
from app.config import ProductionConfig
from app.extensions import db
from app.fm_models import GateTicket, PartyAddon, PartyPackage, PartyRoom, PartySlot, TicketType
from app.models import AuthToken
from app.services import party_booking as pb
from tests.conftest import headers, login, make_user


@pytest.fixture
def fkm(firms):
    return firms[0]


@pytest.fixture
def admin(client, fkm):
    make_user("admin@fm.in", "super_admin", None)
    return headers(login(client, "admin@fm.in"), fkm.id)


@pytest.fixture
def manager(client, fkm):
    make_user("mgr@fm.in", "manager", fkm.id)
    return headers(login(client, "mgr@fm.in"))


# ── QA-13: no production start on placeholder secrets ─────────────────────

def _production_config(tmp_path, secret, jwt_secret):
    class Config(ProductionConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'prod.db'}"
        SQLALCHEMY_ENGINE_OPTIONS = {}
        SCHEDULER_ENABLED = False
        SECRET_KEY = secret
        JWT_SECRET_KEY = jwt_secret

    return Config


@pytest.mark.parametrize("secret, jwt_secret, named", [
    ("CHANGE_ME", "CHANGE_ME", "FLASK_SECRET_KEY, JWT_SECRET_KEY"),
    ("x" * 40, "CHANGE_ME", "JWT_SECRET_KEY"),
    ("", "y" * 40, "FLASK_SECRET_KEY"),
    ("short-secret", "y" * 40, "FLASK_SECRET_KEY"),
])
def test_production_refuses_to_start_without_real_secrets(tmp_path, secret, jwt_secret, named):
    with pytest.raises(RuntimeError) as refused:
        create_app(_production_config(tmp_path, secret, jwt_secret))
    assert named in str(refused.value)
    assert "Refusing to start" in str(refused.value)


def test_production_starts_with_real_secrets(tmp_path):
    app = create_app(_production_config(tmp_path, "s" * 64, "j" * 64))
    assert app.config["ENFORCE_SECRETS"] is True


def test_development_and_tests_still_start_without_a_env(app):
    # The suite itself runs on a short test key: only production is strict.
    assert app.config["JWT_SECRET_KEY"] == "test-secret"


# ── QA-18: the Accountant has no Party Bookings access ─────────────────────

def _party_body(firm, phone="9876543210"):
    day = pb.now_ist().date() + timedelta(days=6)
    while day.weekday() != 1:
        day += timedelta(days=1)
    room = PartyRoom.query.filter_by(firm_id=firm.id, shared=False).order_by(PartyRoom.sort_order).first()
    slot = sorted(PartySlot.query.filter_by(firm_id=firm.id).all(), key=lambda s: s.start_time)[0]
    return {
        "date": day.isoformat(), "roomId": room.id, "slotId": slot.id,
        "packageId": PartyPackage.query.filter_by(firm_id=firm.id, name="Basic").first().id,
        "kids": 10, "adults": 5, "themeId": PartyAddon.query.filter_by(firm_id=firm.id, name="Jungle Safari").first().id,
        "serviceIds": [], "parentName": "Rahul Sharma", "phone": phone, "email": "rahul@example.com",
        "childName": "Aarav", "childAge": 6, "acceptTerms": True,
    }


def test_the_accountant_cannot_read_party_bookings(client, fkm, manager):
    make_user("acct@fm.in", "accountant", fkm.id)
    acct = headers(login(client, "acct@fm.in"))
    booked = client.post("/api/party/bookings", json=dict(_party_body(fkm), payment={"method": "upi", "amount": 5000}),
                         headers=manager)
    assert booked.status_code == 201, booked.get_json()
    booking_id = booked.get_json()["id"]

    for path in ("/api/party/bookings", f"/api/party/bookings/{booking_id}", "/api/party/board",
                 "/api/party/calendar", "/api/party/catalog"):
        assert client.get(path, headers=acct).status_code == 403, path

    page = client.get("/admin/parties").get_data(as_text=True)
    assert "window.__PAGE_ROLES = ['super_admin', 'manager', 'staff', 'party_manager']" in page


def test_the_accountant_still_sees_party_money(client, fkm, manager):
    make_user("acct@fm.in", "accountant", fkm.id)
    acct = headers(login(client, "acct@fm.in"))
    client.post("/api/party/bookings", json=dict(_party_body(fkm), payment={"method": "upi", "amount": 5000}),
                headers=manager)

    ledger = client.get("/api/fm/transactions", headers=acct)
    assert ledger.status_code == 200
    assert ledger.get_json()["totals"]["byModule"].get("party") == 5000

    overview = client.get("/api/fm/overview", headers=acct)
    assert overview.status_code == 200
    data = overview.get_json()
    assert data["revenue"]["byModule"].get("party") == 5000
    assert data["upcomingParties"] == 1 and len(data["upcoming"]) == 1
    row = data["upcoming"][0]
    assert row["balanceDue"] > 0 and row["customerId"]
    for private in ("publicToken", "phone", "email", "notes", "childAge"):
        assert private not in row, private

    reports = client.get("/api/fm/reports", headers=acct)
    assert reports.status_code == 200 and reports.get_json()["totals"]["byModule"].get("party") == 5000

    # A party role still gets the whole booking on the Overview.
    full = client.get("/api/fm/overview", headers=manager).get_json()["upcoming"][0]
    assert full["publicToken"]


def test_team_page_matrix_follows_the_test_plan():
    from pathlib import Path

    page = (Path(__file__).resolve().parent.parent / "app" / "templates" / "admin" / "team.html").read_text("utf-8")
    for column in ("Team, messages & audit", "Passes & waivers", "'Settings'"):
        assert column in page, column
    assert "cafe_staff: [0, 0, 0, 0, 0, 1, 'stock only'," in page
    # The Accountant, Gate Operator and Party Manager roles were retired.
    for gone in ("accountant:", "gate_operator:", "party_manager:"):
        assert gone not in page, gone


# ── QA-20: every staff role can change its own password ────────────────────

@pytest.mark.parametrize("role", ["gate_operator", "party_manager", "cafe_staff", "retail_staff", "accountant"])
def test_every_staff_role_can_change_its_own_password(client, fkm, role):
    make_user(f"{role}@fm.in", role, fkm.id)
    auth = headers(login(client, f"{role}@fm.in"))
    changed = client.post("/api/auth/change-password", json={"currentPassword": "pw12345", "newPassword": "Better#2026"},
                          headers=auth)
    assert changed.status_code == 200, changed.get_json()
    login(client, f"{role}@fm.in", "Better#2026")


def test_a_kiosk_tablet_still_cannot_change_a_password(client, fkm):
    make_user("tablet@fm.in", "kiosk", fkm.id)
    auth = headers(login(client, "tablet@fm.in"))
    refused = client.post("/api/auth/change-password", json={"currentPassword": "pw12345", "newPassword": "Better#2026"},
                          headers=auth)
    assert refused.status_code == 403


# ── QA-21: a reset or a disable signs the person out everywhere ────────────

def test_an_admin_password_reset_signs_the_user_out(client, fkm, admin):
    staff = make_user("desk@fm.in", "staff", fkm.id)
    old = headers(login(client, "desk@fm.in"))
    assert client.get("/api/auth/me", headers=old).status_code == 200

    reset = client.patch(f"/api/auth/users/{staff.id}", json={"password": "NewPass#1"}, headers=admin)
    assert reset.status_code == 200, reset.get_json()
    assert client.get("/api/auth/me", headers=old).status_code == 401
    assert client.get("/api/auth/me", headers=headers(login(client, "desk@fm.in", "NewPass#1"))).status_code == 200


def test_a_rename_alone_does_not_sign_anyone_out(client, fkm, admin):
    staff = make_user("desk@fm.in", "staff", fkm.id)
    old = headers(login(client, "desk@fm.in"))
    assert client.patch(f"/api/auth/users/{staff.id}", json={"name": "Desk One", "password": None},
                        headers=admin).status_code == 200
    assert client.get("/api/auth/me", headers=old).status_code == 200


def test_re_enabling_a_user_does_not_revive_old_sessions(client, fkm, admin):
    staff = make_user("desk@fm.in", "staff", fkm.id)
    old = headers(login(client, "desk@fm.in"))
    assert client.patch(f"/api/auth/users/{staff.id}", json={"active": False}, headers=admin).status_code == 200
    assert client.patch(f"/api/auth/users/{staff.id}", json={"active": True}, headers=admin).status_code == 200

    assert client.get("/api/auth/me", headers=old).status_code == 401
    assert AuthToken.query.filter_by(admin_id=staff.id, revoked=False).count() == 0
    assert client.get("/api/auth/me", headers=headers(login(client, "desk@fm.in"))).status_code == 200


# ── QA-22: sign-in throttling; email and password rules on the server ──────

def test_repeated_wrong_passwords_are_throttled(client, fkm):
    make_user("desk@fm.in", "staff", fkm.id)
    for _ in range(10):
        wrong = client.post("/api/auth/login", json={"email": "desk@fm.in", "password": "nope"})
        assert wrong.status_code == 401
    locked = client.post("/api/auth/login", json={"email": "desk@fm.in", "password": "nope"})
    assert locked.status_code == 429
    assert "wait" in locked.get_json()["error"].lower() and int(locked.headers["Retry-After"]) > 0
    # Even the right password waits until the window has passed...
    assert client.post("/api/auth/login", json={"email": "desk@fm.in", "password": "pw12345"}).status_code == 429
    # ...while a colleague signing in from the same desk is not affected.
    make_user("other@fm.in", "staff", fkm.id)
    login(client, "other@fm.in")


def test_a_successful_sign_in_clears_the_failures(client, fkm):
    make_user("desk@fm.in", "staff", fkm.id)
    for _ in range(9):
        client.post("/api/auth/login", json={"email": "desk@fm.in", "password": "nope"})
    login(client, "desk@fm.in")
    for _ in range(9):
        assert client.post("/api/auth/login", json={"email": "desk@fm.in", "password": "nope"}).status_code == 401
    login(client, "desk@fm.in")


def test_the_throttle_window_expires(app):
    # Failures are counted in the database (services.ratelimit) over a window.
    from datetime import datetime

    from app.models import RateEvent
    from app.services import ratelimit

    key, window = "desk@fm.in|10.0.0.1", timedelta(minutes=15)
    for _ in range(3):
        ratelimit.record("login_email_ip", key)
    db.session.commit()
    assert ratelimit.too_many("login_email_ip", key, 3, window)
    # Older than the window: aged out.
    RateEvent.query.filter_by(action="login_email_ip", key=key).update(
        {"created_at": datetime.utcnow() - timedelta(minutes=16)})
    db.session.commit()
    assert not ratelimit.too_many("login_email_ip", key, 3, window)
    # And a correct password clears them outright.
    for _ in range(3):
        ratelimit.record("login_email_ip", key)
    ratelimit.clear("login_email_ip", key)
    db.session.commit()
    assert not ratelimit.too_many("login_email_ip", key, 3, window)


@pytest.mark.parametrize("email", ["a@b", "a b@c.com", "a@b..com", "@fm.in", "desk@fm", "desk@@fm.in"])
def test_staff_email_must_look_like_an_email(client, admin, fkm, email):
    made = client.post("/api/auth/users", json={"name": "Desk", "email": email, "password": "pw12345",
                                                "role": "staff", "firmId": fkm.id}, headers=admin)
    assert made.status_code == 400
    assert "valid email" in made.get_json()["error"]


@pytest.mark.parametrize("password", ["1", "12345", " padded1 ", 123456])
def test_staff_password_minimum_on_create_and_reset(client, admin, fkm, password):
    made = client.post("/api/auth/users", json={"name": "Desk", "email": "desk@fm.in", "password": password,
                                                "role": "staff", "firmId": fkm.id}, headers=admin)
    assert made.status_code == 400

    staff = make_user("desk2@fm.in", "staff", fkm.id)
    reset = client.patch(f"/api/auth/users/{staff.id}", json={"password": password}, headers=admin)
    assert reset.status_code == 400
    login(client, "desk2@fm.in")  # the old password still works


# ── QA-11: a malformed branch id is a 400 ───────────────────────────────────

@pytest.mark.parametrize("firm_id", ["abc", [1], {"id": 1}, True, 1.5])
def test_a_manager_sending_a_malformed_branch_gets_400(client, manager, firm_id):
    made = client.post("/api/auth/users", json={"name": "Gate", "email": "g@fm.in", "password": "pw12345",
                                                "role": "gate_operator", "firmId": firm_id}, headers=manager)
    assert made.status_code == 400, made.get_json()


def test_a_manager_sending_their_own_branch_as_text_still_works(client, manager, fkm):
    made = client.post("/api/auth/users", json={"name": "Desk", "email": "g@fm.in", "password": "pw12345",
                                                "role": "staff", "firmId": str(fkm.id)}, headers=manager)
    assert made.status_code == 201, made.get_json()


# ── QA-25: malformed bodies get a 400, not a 500 ─────────────────────────────

@pytest.mark.parametrize("body", ['[1, "a"]', '"hello"', "123", "true"])
@pytest.mark.parametrize("path", ["/api/public/waivers", "/api/public/party/hold", "/api/payments/verify",
                                  "/api/auth/login", "/webhooks/whatsapp"])
def test_a_body_that_is_not_an_object_is_refused(client, path, body):
    response = client.post(path, data=body, content_type="application/json")
    assert response.status_code == 400
    assert response.get_json() == {"error": "The details must be sent as a JSON object."}


def test_wrong_typed_fields_are_a_400(client, admin, fkm):
    from app.services.fm_common import default_firm

    firm = default_firm() or fkm
    pass_id = TicketType.query.filter_by(firm_id=firm.id).first().id
    for path, body, auth in (
        ("/api/public/waivers", {"parentName": "Rahul Sharma", "phone": 9876543210, "children": ["Aarav"],
                                 "acceptedTerms": True, "acceptedSafety": True, "signature": "x"}, {}),
        ("/api/tickets/orders", {"phone": 9876543210, "parentName": "Rahul Sharma", "ticketTypeId": pass_id,
                                 "kids": [{"name": "Aarav"}], "paymentMethod": "cash"}, admin),
        ("/api/public/party/hold", dict(_party_body(fkm), phone=9876543210, paymentOption="deposit"), {}),
    ):
        response = client.post(path, json=body, headers=auth)
        assert response.status_code == 400, (path, response.status_code)
        assert response.is_json and response.get_json().get("error"), path


def test_an_api_type_error_is_answered_as_json(app, client):
    def boom():
        return {"n": None.strip()}

    app.add_url_rule("/api/test-qa-boom", "qa_boom", boom)
    response = client.get("/api/test-qa-boom")
    assert response.status_code == 400
    assert response.get_json() == {"error": "Some of the details are not in the correct format. Please check them and try again."}


def test_any_other_api_failure_is_a_json_500_but_pages_keep_their_own(app, client):
    def api_crash():
        raise RuntimeError("database fell over")

    app.add_url_rule("/api/test-qa-crash", "qa_crash", api_crash)
    app.add_url_rule("/test-qa-page-crash", "qa_page_crash", api_crash)
    app.config["PROPAGATE_EXCEPTIONS"] = False

    response = client.get("/api/test-qa-crash")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Something went wrong. Please try again."}

    page = client.get("/test-qa-page-crash")
    assert page.status_code == 500 and not page.is_json
    # Unknown pages are still the branded 404.
    assert "Funkey Monkey" in client.get("/no-such-page").get_data(as_text=True)


# ── QA-30: security headers ───────────────────────────────────────────────────

def test_every_response_carries_the_security_headers(client, admin):
    for response in (client.get("/"), client.get("/login"), client.get("/api/auth/me", headers=admin)):
        h = response.headers
        assert h["X-Content-Type-Options"] == "nosniff"
        assert h["X-Frame-Options"] == "SAMEORIGIN"
        assert "frame-ancestors 'self'" in h["Content-Security-Policy"]
        assert "script-src" not in h["Content-Security-Policy"]
        assert h["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert "camera=(self)" in h["Permissions-Policy"] and "microphone=()" in h["Permissions-Policy"]
        assert "Strict-Transport-Security" not in h  # plain http


def test_hsts_is_sent_over_https_only(client):
    assert "max-age=" in client.get("/", base_url="https://localhost").headers["Strict-Transport-Security"]


def test_robots_and_favicon_are_served(client):
    robots = client.get("/robots.txt")
    assert robots.status_code == 200 and robots.mimetype == "text/plain"
    for path in ("/admin", "/api", "/login"):
        assert f"Disallow: {path}" in robots.get_data(as_text=True)
    icon = client.get("/favicon.ico")
    assert icon.status_code == 200 and icon.mimetype == "image/svg+xml"


# ── QA-45: signed WhatsApp webhook; the data reset leaves no dangling tickets ─

def _status_payload(message_id="wamid.X1", state="failed"):
    return json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": message_id, "status": state}]}}]}]})


def test_whatsapp_webhook_requires_meta_signature_when_configured(app, client):
    app.config["WHATSAPP_APP_SECRET"] = "meta-app-secret"
    body = _status_payload()
    unsigned = client.post("/webhooks/whatsapp", data=body, content_type="application/json")
    assert unsigned.status_code == 401
    forged = client.post("/webhooks/whatsapp", data=body, content_type="application/json",
                         headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert forged.status_code == 401
    good = "sha256=" + hmac.new(b"meta-app-secret", body.encode(), hashlib.sha256).hexdigest()
    signed = client.post("/webhooks/whatsapp", data=body, content_type="application/json",
                         headers={"X-Hub-Signature-256": good})
    assert signed.status_code == 200


def test_whatsapp_webhook_unchanged_when_no_secret_is_set(app, client):
    app.config["WHATSAPP_APP_SECRET"] = ""
    response = client.post("/webhooks/whatsapp", data=_status_payload(), content_type="application/json")
    assert response.status_code == 200


def test_reset_data_detaches_and_voids_the_branchs_gate_tickets(client, admin, fkm):
    pass_id = TicketType.query.filter_by(firm_id=fkm.id, name="2 Hour Play Pass").first().id
    sold = client.post("/api/tickets/orders", json={"phone": "9876543210", "parentName": "Rahul Sharma",
                                                     "ticketTypeId": pass_id, "kids": [{"name": "Aarav"}],
                                                     "paymentMethod": "cash"}, headers=admin)
    assert sold.status_code == 201, sold.get_json()
    ticket_id = sold.get_json()["tickets"][0]["id"]
    assert db.session.get(GateTicket, ticket_id).checkin_id is not None

    assert client.post("/api/system-config/reset-data", json={}, headers=admin).status_code == 200
    db.session.expire_all()
    ticket = db.session.get(GateTicket, ticket_id)
    assert ticket.checkin_id is None
    assert ticket.status == "void" and ticket.inside is False


# ── QA-41: bad dates on the console's reports are a 400 ──────────────────────

@pytest.mark.parametrize("path", [
    "/api/dashboard/monthly-report?year=-1",
    "/api/dashboard/monthly-report?year=10000&month=12",
    "/api/dashboard/monthly-report?year=9999&month=12",
    "/api/dashboard/manager-summary?date=0001-01-01",
    "/api/dashboard/manager-summary?date=9999-12-31",
    "/api/dashboard/cancellations-today?date=0001-01-01",
    "/api/checkins?date=0001-01-01",
    "/api/checkins?date=9999-12-31",
    "/api/inventory/stock-entries?date=0001-01-01",
])
def test_out_of_range_dates_are_refused_plainly(client, admin, path):
    response = client.get(path, headers=admin)
    assert response.status_code == 400, response.get_data(as_text=True)[:200]
    assert response.get_json()["error"]


@pytest.mark.parametrize("query", ["date=0001-01-01", "date=9999-12-31", "date=2026-02-30", "date=abc"])
@pytest.mark.parametrize("path", ["/api/fm/overview", "/api/fm/cash-reconciliation"])
def test_money_screens_refuse_impossible_dates(client, admin, path, query):
    response = client.get(f"{path}?{query}", headers=admin)
    assert response.status_code == 400
    assert "2000 and 2099" in response.get_json()["error"]


@pytest.mark.parametrize("query", ["from=0001-01-01&to=0001-01-07", "from=2026-11-01&to=9999-12-31",
                                   "from=2026-02-30&to=2026-03-02", "from=abc&to=2026-11-12"])
@pytest.mark.parametrize("path", ["/api/fm/reports", "/api/fm/transactions"])
def test_money_ranges_refuse_impossible_dates(client, admin, path, query):
    response = client.get(f"{path}?{query}", headers=admin)
    assert response.status_code == 400
    assert response.get_json()["error"]


def test_ordinary_report_dates_still_work(client, admin):
    assert client.get("/api/dashboard/monthly-report?year=2026&month=11", headers=admin).status_code == 200
    assert client.get("/api/dashboard/manager-summary?date=2026-11-12", headers=admin).status_code == 200
    assert client.get("/api/inventory/stock-entries?date=2026-11-12", headers=admin).status_code == 200
    assert client.get("/api/fm/overview?date=2026-11-12", headers=admin).status_code == 200
    assert client.get("/api/fm/reports?from=2026-11-01&to=2026-11-12", headers=admin).status_code == 200
