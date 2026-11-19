"""Meta AI Ads leads from Meta lead forms: webhook -> event bus -> leads, the page's
actions, who sees what, and live updates."""
import hashlib
import hmac
import json

import pytest

from app.extensions import db, socketio
from app.lead_models import Lead, LeadStatusHistory
from app.services.leads import bus, meta, service
from app.services.leads.events import LeadCreated
from tests.conftest import headers, login, make_family, make_user

RAW = {"id": "1234567890", "created_time": "2026-11-18T10:15:30+0000", "form_id": "F1", "platform": "ig",
       "ad_name": "Christmas Party Offer", "campaign_name": "Christmas Parties",
       "field_data": [{"name": "full_name", "values": ["Meera Joshi"]},
                      {"name": "phone_number", "values": ["+919820123456"]},
                      {"name": "email", "values": ["Meera.J@Gmail.com"]},
                      {"name": "city", "values": ["Borivali"]},
                      {"name": "number_of_kids?", "values": ["12"]}]}


def webhook(leadgen_id="1234567890"):
    return {"object": "page", "entry": [{"id": "P1", "time": 1, "changes": [{
        "field": "leadgen", "value": {"leadgen_id": leadgen_id, "page_id": "P1", "form_id": "F1", "ad_id": "A1"}}]}]}


@pytest.fixture
def admin(client, firms):
    make_user("boss@fm.in", "super_admin", None)
    return headers(login(client, "boss@fm.in"))


@pytest.fixture
def manager(client, firms):
    make_user("mgr1@fm.in", "manager", firms[0].id, name="Meera Manager")
    return headers(login(client, "mgr1@fm.in"))


@pytest.fixture
def other_manager(client, firms):
    make_user("mgr2@fm.in", "manager", firms[1].id)
    return headers(login(client, "mgr2@fm.in"))


@pytest.fixture
def from_meta(app, monkeypatch):
    """Meta connected, with its API answered by RAW."""
    app.config.update(MOCK_META_LEADS=False, META_PAGE_ACCESS_TOKEN="tok", META_APP_SECRET="app-secret")
    monkeypatch.setattr(meta, "fetch_lead", lambda leadgen_id: {**RAW, "id": leadgen_id})
    monkeypatch.setattr(meta, "form_name", lambda form_id: "Birthday Party Enquiry")


def signed_post(client, payload, secret="app-secret"):
    body = json.dumps(payload).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/meta-leads", data=body, content_type="application/json",
                       headers={"X-Hub-Signature-256": f"sha256={sig}"})


def only_lead():
    db.session.expire_all()
    return Lead.query.one()


# ── Webhook ─────────────────────────────────────────────────────────────

def test_verification_handshake(client, app):
    app.config["META_LEADS_VERIFY_TOKEN"] = "verify-me"
    ok = client.get("/webhooks/meta-leads?hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=77")
    assert ok.status_code == 200 and ok.get_data(as_text=True) == "77"
    assert client.get("/webhooks/meta-leads?hub.mode=subscribe&hub.verify_token=no&hub.challenge=77").status_code == 403


def test_a_signed_webhook_fetches_and_stores_the_lead(client, firms, from_meta):
    assert signed_post(client, webhook(), secret="wrong").status_code == 401 and Lead.query.count() == 0
    assert signed_post(client, webhook()).status_code == 200
    lead = only_lead()
    assert (lead.name, lead.phone, lead.email, lead.city) == ("Meera Joshi", "9820123456", "meera.j@gmail.com", "Borivali")
    assert lead.platform == "instagram" and lead.ad_name == "Christmas Party Offer"
    assert lead.form_name == "Birthday Party Enquiry" and lead.status == "NOT_REPLIED" and not lead.is_test
    assert lead.source == "meta_form" and lead.outcome is None
    assert {"question": "Number of kids", "answer": "12", "key": "number_of_kids?"} in lead.answers
    assert [h.to_status for h in LeadStatusHistory.query.all()] == ["NOT_REPLIED"]


def test_a_lead_is_stored_once(client, firms, from_meta):
    signed_post(client, webhook())
    signed_post(client, webhook())
    assert Lead.query.count() == 1


def test_an_unsigned_webhook_is_refused_when_connected_without_a_secret(client, app, firms):
    app.config.update(MOCK_META_LEADS=False, META_APP_SECRET="")
    assert client.post("/webhooks/meta-leads", json=webhook()).status_code == 503


def test_parse_webhook_skips_what_it_cannot_read():
    assert service.parse_webhook({"entry": "junk"}) == []
    assert service.parse_webhook(None) == []
    other = {"entry": [{"changes": [{"field": "feed", "value": {"leadgen_id": "9"}}]}]}
    assert service.parse_webhook(other) == []


def test_details_from_first_and_last_name():
    answers = service.answers_from([{"name": "first_name", "values": ["Asha"]}, {"name": "last_name", "values": ["Rao"]},
                                    {"name": "phone_number", "values": ["09811122233"]}])
    assert service.details_from(answers) == {"name": "Asha Rao", "phone": "9811122233", "email": "", "city": ""}


def test_a_known_family_is_linked_by_mobile(client, firms, from_meta):
    family, _ = make_family("9820123456")
    signed_post(client, webhook())
    assert only_lead().customer_id == family.id


# ── The safety check ────────────────────────────────────────────────────

def test_the_safety_check_picks_up_missed_leads(app, firms, from_meta, monkeypatch):
    monkeypatch.setattr(meta, "page_forms", lambda: [{"id": "F1", "name": "Birthday Party Enquiry"}])
    monkeypatch.setattr(meta, "form_leads", lambda form_id, since: [dict(RAW, id="L1"), dict(RAW, id="L2")])
    service._last_sync["at"] = None
    assert service.run_scheduled() == 2
    assert service.run_scheduled() == "waiting"   # not again within the interval
    assert Lead.query.count() == 2


def test_the_safety_check_is_off_in_mock_mode(app, firms):
    assert service.run_scheduled() == "off"


# ── Actions ─────────────────────────────────────────────────────────────

def add_test(client, admin, **extra):
    body = {"name": "Rahul Sharma", "phone": "9876500001", "email": "rahul@gmail.com", "city": "Andheri",
            "partyDate": "12 Dec", "kids": "15", "campaign": "Birthday Parties", "ad": "Party Reel", **extra}
    res = client.post("/api/leads/test", json=body, headers=admin)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def test_add_test_lead_only_in_mock_mode_for_admins(client, admin, manager, app):
    assert client.post("/api/leads/test", json={"name": "X", "phone": "9876500001"}, headers=manager).status_code == 403
    lead = add_test(client, admin)
    assert lead["isTest"] and lead["isNew"] and lead["phone"] == "9876500001"
    app.config["MOCK_META_LEADS"] = False
    assert client.post("/api/leads/test", json={"name": "X", "phone": "9876500001"}, headers=admin).status_code == 404


def test_status_assign_details_and_seen(client, admin, manager, firms):
    lead = add_test(client, admin)
    url = f"/api/leads/{lead['id']}"
    assert client.post(f"{url}/status", json={"status": "REPLIED"}, headers=admin).get_json()["status"] == "REPLIED"
    assert client.post(f"{url}/status", json={"status": "QUOTED"}, headers=admin).status_code == 400   # an old status
    mgr = next(m["id"] for b in client.get("/api/leads/meta", headers=admin).get_json()["branches"]
               if b["id"] == firms[0].id for m in b["managers"])
    sent = client.post(f"{url}/assign", json={"centreId": firms[0].id, "managerId": mgr}, headers=admin).get_json()
    assert sent["centreId"] == firms[0].id and sent["assignedManagerName"] == "Meera Manager"
    saved = client.patch(url, json={"phone": "+91 98111 22233", "email": "R@X.com", "notes": "Called"}, headers=admin)
    assert saved.status_code == 200 and saved.get_json()["phone"] == "9811122233"
    assert client.patch(url, json={"phone": "123"}, headers=admin).status_code == 400
    assert client.patch(url, json={"email": "bad"}, headers=admin).status_code == 400
    assert client.patch(url, json={"notes": "<b>"}, headers=admin).status_code == 400
    assert client.post(f"{url}/seen", headers=admin).get_json()["isNew"] is False
    history = client.get(url, headers=admin).get_json()["history"]
    assert [h["toStatus"] for h in history] == ["NOT_REPLIED", "REPLIED"]


def test_a_manager_sees_only_their_branch(client, admin, manager, other_manager, firms):
    lead = add_test(client, admin)
    assert client.get("/api/leads", headers=manager).get_json()["total"] == 0
    assert client.get(f"/api/leads/{lead['id']}", headers=manager).status_code == 404
    client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[0].id}, headers=admin)
    assert client.get("/api/leads", headers=manager).get_json()["total"] == 1
    assert client.get("/api/leads", headers=other_manager).get_json()["total"] == 0
    assert client.post(f"/api/leads/{lead['id']}/status", json={"status": "REPLIED"}, headers=manager).status_code == 200
    assert client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[1].id}, headers=manager).status_code == 403


def test_staff_cannot_use_the_page(client, firms):
    make_user("desk@fm.in", "staff", firms[0].id)
    assert client.get("/api/leads", headers=headers(login(client, "desk@fm.in"))).status_code == 403


def test_filters_and_search(client, admin, firms):
    add_test(client, admin)
    add_test(client, admin, name="Priya Nair", phone="9876500002", email="priya@gmail.com", city="Powai",
             campaign="Weekend Offer", platform="instagram")
    get = lambda q: client.get(f"/api/leads?{q}", headers=admin).get_json()  # noqa: E731
    assert get("")["total"] == 2
    assert [l["name"] for l in get("q=powai")["items"]] == ["Priya Nair"]
    assert [l["name"] for l in get("q=500001")["items"]] == ["Rahul Sharma"]
    assert get("campaign=Weekend Offer")["total"] == 1 and get("platform=instagram")["total"] == 1
    assert client.get("/api/leads?platform=tiktok", headers=admin).status_code == 400
    assert sorted(client.get("/api/leads/meta", headers=admin).get_json()["campaigns"]) == ["Birthday Parties", "Weekend Offer"]


def test_every_event_has_a_handler():
    from app.services.leads import events
    for cls in (events.LeadReceived, events.LeadCreated, events.LeadAssigned, events.LeadStatusChanged,
                events.LeadUpdated):
        assert bus.handlers_for(cls), cls.name


def test_seed_leads(app, firms):
    make_user("boss@fm.in", "super_admin", None)
    make_user("mgr1@fm.in", "manager", firms[0].id)
    assert app.test_cli_runner().invoke(args=["seed-leads"]).exit_code == 0
    db.session.expire_all()
    assert sorted((l.status, l.outcome or "") for l in Lead.query.all()) == [
        ("NOT_REPLIED", ""), ("NOT_REPLIED", ""), ("REPLIED", ""), ("REPLIED", "BOOKED"), ("REPLIED", "NOT_INTERESTED")]
    assert app.test_cli_runner().invoke(args=["seed-leads"]).output.count("skipped") == 5


def test_the_page_loads(client):
    assert client.get("/admin/leads").status_code == 200
    assert client.get("/static/vendor/socketio/socket.io.min.js").status_code == 200


# ── Live updates ────────────────────────────────────────────────────────

def socket(app, client, auth_headers):
    token = auth_headers["Authorization"].split(" ", 1)[1] if auth_headers else None
    return socketio.test_client(app, namespace="/leads", flask_test_client=client,
                                auth={"token": token} if token else None)


def test_live_updates_reach_admins_and_only_the_right_branch(app, client, admin, manager, other_manager, firms):
    assert not socket(app, client, None).is_connected("/leads")
    boss, mine, theirs = (socket(app, client, h) for h in (admin, manager, other_manager))
    names = lambda s: [m["name"] for m in s.get_received("/leads")]  # noqa: E731
    lead = add_test(client, admin)
    assert "lead:created" in names(boss) and names(mine) == []
    client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[0].id}, headers=admin)
    assert "lead:assigned" in names(mine) and names(theirs) == []
