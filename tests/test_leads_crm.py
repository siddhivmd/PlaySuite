"""Meta AI Ads: reply status + outcome, who sees what, sending a lead to a
centre, WhatsApp leads from the WhatsApp webhook, CSV import/export and the
one-time conversion of the old statuses."""
import hashlib
import hmac
import io
import json
import time

import pytest
from sqlalchemy import text

from app import _ensure_schema
from app.blueprints import webhooks
from app.extensions import db, socketio
from app.lead_models import Lead, LeadStatusHistory
from app.services.leads import csv_import, service, whatsapp
from tests.conftest import headers, login, make_user


@pytest.fixture
def admin(client, firms):
    make_user("boss@fm.in", "super_admin", None, name="Boss")
    return headers(login(client, "boss@fm.in"))


@pytest.fixture
def manager(client, firms):
    make_user("mgr1@fm.in", "manager", firms[0].id, name="Meera Manager")
    return headers(login(client, "mgr1@fm.in"))


@pytest.fixture
def other_manager(client, firms):
    make_user("mgr2@fm.in", "manager", firms[1].id, name="Other Manager")
    return headers(login(client, "mgr2@fm.in"))


def add_test(client, admin, **extra):
    body = {"name": "Rahul Sharma", "phone": "9876500001", "email": "rahul@gmail.com", "city": "Andheri",
            "campaign": "Birthday Parties", "ad": "Party Reel", **extra}
    res = client.post("/api/leads/test", json=body, headers=admin)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def status(client, auth, lead_id, **body):
    return client.post(f"/api/leads/{lead_id}/status", json=body, headers=auth)


# ── Reply status and outcome ────────────────────────────────────────────

def test_a_new_lead_is_not_replied(client, admin):
    lead = add_test(client, admin)
    assert lead["status"] == "NOT_REPLIED" and lead["outcome"] is None and lead["source"] == "meta_form"
    assert lead["repliedByName"] is None and lead["repliedAt"] is None


def test_mark_replied_records_who_when_and_history(client, admin):
    lead = add_test(client, admin)
    res = status(client, admin, lead["id"], status="REPLIED", note="Called, sent the party menu")
    body = res.get_json()
    assert res.status_code == 200 and body["status"] == "REPLIED"
    assert body["repliedByName"] == "Boss" and body["repliedAt"]
    history = client.get(f"/api/leads/{lead['id']}", headers=admin).get_json()["history"]
    assert [(h["fromStatus"], h["toStatus"]) for h in history] == [(None, "NOT_REPLIED"), ("NOT_REPLIED", "REPLIED")]
    assert history[-1]["note"] == "Called, sent the party menu" and history[-1]["changedByName"] == "Boss"
    # And back again: who/when cleared, the history keeps both.
    back = status(client, admin, lead["id"], status="NOT_REPLIED").get_json()
    assert back["status"] == "NOT_REPLIED" and back["repliedByName"] is None and back["repliedAt"] is None
    assert LeadStatusHistory.query.filter_by(lead_id=lead["id"]).count() == 3


def test_outcome(client, admin):
    lead = add_test(client, admin)
    # An outcome on a lead nobody replied to marks it replied too.
    booked = status(client, admin, lead["id"], outcome="BOOKED").get_json()
    assert (booked["status"], booked["outcome"]) == ("REPLIED", "BOOKED")
    changed = status(client, admin, lead["id"], status="REPLIED", outcome="NOT_INTERESTED").get_json()
    assert changed["outcome"] == "NOT_INTERESTED"
    cleared = status(client, admin, lead["id"], status="REPLIED", outcome=None).get_json()
    assert cleared["outcome"] is None and cleared["status"] == "REPLIED"
    assert status(client, admin, lead["id"], outcome="WON").status_code == 400
    assert status(client, admin, lead["id"], status="NOT_REPLIED", outcome="BOOKED").status_code == 400
    status(client, admin, lead["id"], outcome="BOOKED")
    back = status(client, admin, lead["id"], status="NOT_REPLIED").get_json()
    assert back["outcome"] is None, "not replied clears the outcome"
    history = client.get(f"/api/leads/{lead['id']}", headers=admin).get_json()["history"]
    assert [h["toOutcome"] for h in history] == [None, "BOOKED", "NOT_INTERESTED", None, "BOOKED", None]


# ── Who sees what ───────────────────────────────────────────────────────

def test_a_manager_sees_only_their_centre(client, admin, manager, other_manager, firms):
    lead = add_test(client, admin)
    lid = lead["id"]
    assert client.get("/api/leads", headers=manager).get_json()["total"] == 0
    assert client.get(f"/api/leads/{lid}", headers=manager).status_code == 404
    assert status(client, manager, lid, status="REPLIED").status_code == 404
    assert client.patch(f"/api/leads/{lid}", json={"notes": "x"}, headers=manager).status_code == 404
    client.post(f"/api/leads/{lid}/assign", json={"centreId": firms[0].id}, headers=admin)
    assert client.get("/api/leads", headers=manager).get_json()["total"] == 1
    assert client.get(f"/api/leads/{lid}", headers=other_manager).status_code == 404
    assert client.get("/api/leads", headers=other_manager).get_json()["total"] == 0
    # The centre's manager can reply.
    replied = status(client, manager, lid, status="REPLIED", outcome="BOOKED").get_json()
    assert replied["repliedByName"] == "Meera Manager"
    # The export follows the same rule.
    assert "Rahul Sharma" not in client.get("/api/leads/export.csv", headers=other_manager).get_data(as_text=True)


def test_a_manager_cannot_assign_or_import(client, admin, manager, firms):
    lead = add_test(client, admin)
    client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[0].id}, headers=admin)
    assert client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[1].id},
                       headers=manager).status_code == 403
    data = {"file": (io.BytesIO(b"full_name,phone_number\nA,9876500009\n"), "leads.csv")}
    assert client.post("/api/leads/import", data=data, headers=manager,
                       content_type="multipart/form-data").status_code == 403


def test_staff_cannot_see_the_page(client, firms):
    make_user("desk@fm.in", "staff", firms[0].id)
    assert client.get("/api/leads/count", headers=headers(login(client, "desk@fm.in"))).status_code == 403


def socket(app, client, auth_headers):
    token = auth_headers["Authorization"].split(" ", 1)[1]
    return socketio.test_client(app, namespace="/leads", flask_test_client=client, auth={"token": token})


def test_admin_assigns_and_the_manager_is_notified(app, client, admin, manager, other_manager, firms):
    lead = add_test(client, admin)
    mine, theirs = socket(app, client, manager), socket(app, client, other_manager)
    assert client.get("/api/leads/count", headers=manager).get_json() == {"notReplied": 0}
    sent = client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[0].id}, headers=admin).get_json()
    # No manager chosen: the centre's manager is picked.
    assert sent["centreId"] == firms[0].id and sent["assignedManagerName"] == "Meera Manager"
    got = mine.get_received("/leads")
    assert any(m["name"] == "lead:for_you" and m["args"][0]["lead"]["id"] == lead["id"] for m in got)
    assert theirs.get_received("/leads") == []
    assert client.get("/api/leads", headers=manager).get_json()["items"][0]["id"] == lead["id"]
    # The sidebar badge counts it until someone replies.
    assert client.get("/api/leads/count", headers=manager).get_json() == {"notReplied": 1}
    status(client, manager, lead["id"], status="REPLIED")
    assert client.get("/api/leads/count", headers=manager).get_json() == {"notReplied": 0}


def test_assign_refuses_a_manager_of_another_centre(client, admin, manager, other_manager, firms):
    lead = add_test(client, admin)
    other_id = next(m["id"] for b in client.get("/api/leads/meta", headers=admin).get_json()["branches"]
                    if b["id"] == firms[1].id for m in b["managers"])
    res = client.post(f"/api/leads/{lead['id']}/assign", json={"centreId": firms[0].id, "managerId": other_id},
                      headers=admin)
    assert res.status_code == 400


# ── WhatsApp leads ──────────────────────────────────────────────────────

SECRET = "wa-secret"


def wa_message(msg_id="wamid.A1", phone="919811122233", body="Hi, I want to book a birthday party",
               name="Asha Rao", referral=None, ts=None):
    ts = ts or str(int(time.time()) - 3600)
    message = {"from": phone, "id": msg_id, "timestamp": ts, "type": "text", "text": {"body": body}}
    if referral:
        message["referral"] = referral
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "1"},
        "contacts": [{"profile": {"name": name}, "wa_id": phone}], "messages": [message]}}]}]}


def wa_post(client, payload, secret=SECRET):
    body = json.dumps(payload).encode()
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhooks/whatsapp", data=body, content_type="application/json",
                       headers={"X-Hub-Signature-256": f"sha256={sig}"})


@pytest.fixture
def wa_live(app):
    """Connected to Meta for real: signed webhooks only."""
    app.config.update(WHATSAPP_APP_SECRET=SECRET, MOCK_META_LEADS=False)


def test_a_whatsapp_message_creates_a_lead(client, firms, wa_live):
    body = "Hi, I want to book a birthday party\nCity: Thane\nmy email is Asha.R@Gmail.com"
    assert wa_post(client, wa_message(body=body)).status_code == 200
    lead = Lead.query.one()
    assert lead.source == "whatsapp" and lead.leadgen_id == "wa:wamid.A1"
    assert (lead.name, lead.phone, lead.email, lead.city) == ("Asha Rao", "9811122233", "asha.r@gmail.com", "Thane")
    assert lead.status == "NOT_REPLIED" and lead.platform == "whatsapp"
    assert lead.answers[0]["answer"] == body and lead.answers[0]["key"] == "whatsapp_message"
    assert [h.to_status for h in LeadStatusHistory.query.all()] == ["NOT_REPLIED"]


def test_an_invalid_signature_is_refused(client, firms, wa_live):
    assert wa_post(client, wa_message(), secret="wrong").status_code == 401
    unsigned = client.post("/webhooks/whatsapp", json=wa_message())
    assert unsigned.status_code == 401 and Lead.query.count() == 0


def test_no_leads_from_an_unsigned_webhook_on_a_live_server(client, app, firms):
    app.config.update(WHATSAPP_APP_SECRET="", MOCK_META_LEADS=False)
    assert client.post("/webhooks/whatsapp", json=wa_message()).status_code == 200
    assert Lead.query.count() == 0


def test_a_second_message_from_the_same_phone_is_added(client, firms, wa_live):
    wa_post(client, wa_message())
    wa_post(client, wa_message(msg_id="wamid.A2", body="For 15 kids on Sunday", ts=str(int(time.time()))))
    wa_post(client, wa_message(msg_id="wamid.A2", body="For 15 kids on Sunday"))   # Meta's retry
    db.session.expire_all()
    lead = Lead.query.one()
    assert [a["answer"] for a in lead.answers] == ["Hi, I want to book a birthday party", "For 15 kids on Sunday"]
    assert lead.last_message_at > lead.submitted_at
    # Another number is another lead.
    wa_post(client, wa_message(msg_id="wamid.B1", phone="919800000555", name="Someone Else"))
    assert Lead.query.count() == 2


def test_a_message_after_30_days_is_a_new_lead(client, firms, wa_live):
    wa_post(client, wa_message())
    db.session.expire_all()
    lead = Lead.query.one()
    lead.submitted_at = lead.last_message_at = lead.submitted_at.replace(year=2020)
    db.session.commit()
    wa_post(client, wa_message(msg_id="wamid.A10", body="Hello again"))
    assert Lead.query.count() == 2


def test_click_to_whatsapp_ad_info_is_saved(client, firms, wa_live):
    referral = {"source_url": "https://www.instagram.com/p/xyz", "source_id": "120211", "source_type": "ad",
                "headline": "Christmas Party Offer", "body": "Book now"}
    wa_post(client, wa_message(referral=referral))
    lead = Lead.query.one()
    assert (lead.ad_id, lead.ad_name, lead.platform) == ("120211", "Christmas Party Offer", "instagram")
    assert {"key": "ad_source_url", "question": "Ad link", "answer": "https://www.instagram.com/p/xyz"} in lead.answers


def test_junk_whatsapp_payloads_never_fail(client, firms, wa_live):
    # A body that isn't a JSON object is refused by the app-wide guard (400), never a 500.
    assert wa_post(client, [1, 2]).status_code == 400
    for junk in ({"entry": "x"}, {"entry": [{"changes": [{"value": {"messages": ["x", {"from": 5}]}}]}]},
                 {"entry": [{"changes": [{"value": {"messages": [{"from": "91", "id": "w1", "type": "image",
                                                                  "timestamp": "abc"}], "contacts": "x"}}]}]}):
        assert wa_post(client, junk).status_code == 200
    assert client.post("/webhooks/whatsapp", data=b"not json", content_type="application/json",
                       headers={"X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), b"not json",
                                                                            hashlib.sha256).hexdigest()}).status_code == 200


def test_delivery_statuses_still_work(client, firms, wa_live, monkeypatch):
    seen = []
    monkeypatch.setattr(webhooks, "_apply_status", lambda s: seen.append((s["id"], s["status"])))
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.R1", "status": "delivered"}]}}]}]}
    assert wa_post(client, payload).status_code == 200
    assert seen == [("wamid.R1", "delivered")] and Lead.query.count() == 0


def test_a_whatsapp_lead_is_pushed_live(app, client, admin, wa_live):
    boss = socket(app, client, admin)
    wa_post(client, wa_message())
    assert "lead:created" in [m["name"] for m in boss.get_received("/leads")]


def test_extract_details_is_conservative():
    assert whatsapp.extract_details("call me on 98111") == {"email": "", "city": ""}
    assert whatsapp.extract_details("I live in Pune") == {"email": "", "city": ""}
    assert whatsapp.extract_details("Location - Andheri West")["city"] == "Andheri West"


# ── CSV import / export ─────────────────────────────────────────────────

META_CSV = ("id\tcreated_time\tad_name\tcampaign_name\tform_name\tplatform\tfull_name\tphone_number\temail\tcity"
            "\tnumber_of_kids\n"
            "l:111\t2026-11-10T10:00:00+05:30\tParty Reel\tNov Parties\tParty Form\tig\tAsha Rao\tp:+919811122233"
            "\tasha@gmail.com\tThane\t15\n"
            "l:222\t2026-11-11T11:00:00+05:30\tParty Reel\tNov Parties\tParty Form\tfb\tRavi K\tp:+919811122244"
            "\t\tPune\t10\n")


def upload(client, auth, content, name="leads.csv"):
    data = {"file": (io.BytesIO(content), name)}
    return client.post("/api/leads/import", data=data, headers=auth, content_type="multipart/form-data")


def test_csv_import_from_meta_adds_and_skips(client, admin):
    res = upload(client, admin, META_CSV.encode("utf-16"))
    assert res.status_code == 200 and res.get_json()["added"] == 2
    lead = Lead.query.filter_by(leadgen_id="111").one()
    assert (lead.name, lead.phone, lead.city, lead.platform, lead.campaign_name) == (
        "Asha Rao", "9811122233", "Thane", "instagram", "Nov Parties")
    assert lead.status == "NOT_REPLIED" and lead.submitted_at.hour == 4 and lead.submitted_at.minute == 30
    assert {"key": "number_of_kids", "question": "Number of kids", "answer": "15"} in lead.answers
    again = upload(client, admin, META_CSV.encode("utf-16")).get_json()
    assert (again["added"], again["skipped"]) == (0, 2)


def test_csv_without_ids_dedupes_by_phone_and_day(client, admin):
    content = ("name,phone,created_time\nAsha,9811122233,2026-11-10\nAsha again,+91 98111 22233,2026-11-10\n"
               "Asha later,9811122233,2026-11-12\n,,\nNo phone,,2026-11-12\n").encode()
    res = upload(client, admin, content).get_json()
    assert (res["added"], res["skipped"]) == (3, 1)


def test_csv_import_refuses_bad_files(client, admin):
    assert upload(client, admin, b"hello,world\n1,2\n").status_code == 400
    assert upload(client, admin, b"\x00\x01binary" * 10).status_code == 400
    assert upload(client, admin, b"x" * (2 * 1024 * 1024 + 10)).status_code == 413
    assert upload(client, admin, b"full_name,phone\nA,9811122233\n", name="leads.exe").status_code == 400


def test_export_escapes_formulas(client, admin):
    lead = add_test(client, admin, name="=HYPERLINK(1)", city="@SUM(A1)")
    client.patch(f"/api/leads/{lead['id']}", json={"notes": "-2+3"}, headers=admin)
    body = client.get("/api/leads/export.csv", headers=admin).get_data(as_text=True)
    assert "'=HYPERLINK(1)" in body and "'@SUM(A1)" in body and "'-2+3" in body
    assert csv_import.safe_cell("+91") == "'+91" and csv_import.safe_cell("Asha") == "Asha"


# ── Filters and tiles ───────────────────────────────────────────────────

def test_filters_by_source_status_and_outcome(client, admin, app):
    a = add_test(client, admin)
    add_test(client, admin, name="Priya Nair", phone="9876500002")
    whatsapp.save_message(wa_message()["entry"][0]["changes"][0]["value"]["messages"][0], "Asha Rao")
    status(client, admin, a["id"], status="REPLIED", outcome="BOOKED")
    get = lambda q: client.get(f"/api/leads?{q}", headers=admin).get_json()  # noqa: E731
    assert [l["name"] for l in get("source=whatsapp")["items"]] == ["Asha Rao"]
    assert get("source=meta_form")["total"] == 2
    assert [l["name"] for l in get("status=REPLIED")["items"]] == ["Rahul Sharma"]
    assert get("status=NOT_REPLIED")["total"] == 2
    assert get("outcome=BOOKED")["total"] == 1 and get("outcome=none")["total"] == 2
    assert client.get("/api/leads?status=NEW", headers=admin).status_code == 400
    assert client.get("/api/leads?source=tiktok", headers=admin).status_code == 400
    tiles = get("status=REPLIED")["summary"]   # the tiles ignore the status filter
    assert (tiles["notReplied"], tiles["replied"], tiles["booked"], tiles["thisWeek"]) == (2, 1, 1, 3)
    assert tiles["bySource"] == {"meta_form": 2, "whatsapp": 1}


# ── The old statuses, converted once ────────────────────────────────────

def test_old_statuses_are_converted_when_the_column_is_added(app, client, admin):
    ids = {old: add_test(client, admin, name=old, phone=f"98765000{n:02d}")["id"]
           for n, old in enumerate(("NEW", "CONTACTED", "QUOTED", "BOOKED", "LOST"))}
    with app.app_context():
        with db.engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads DROP COLUMN outcome"))
            for old, lead_id in ids.items():
                conn.execute(text("UPDATE leads SET status = :s, replied_at = NULL WHERE id = :i"),
                             {"s": old, "i": lead_id})
                conn.execute(text("UPDATE lead_status_history SET to_status = :s WHERE lead_id = :i"),
                             {"s": old, "i": lead_id})
    db.session.remove()
    _ensure_schema(app)
    db.session.expire_all()
    got = {old: (db.session.get(Lead, i).status, db.session.get(Lead, i).outcome) for old, i in ids.items()}
    assert got == {"NEW": ("NOT_REPLIED", None), "CONTACTED": ("REPLIED", None), "QUOTED": ("REPLIED", None),
                   "BOOKED": ("REPLIED", "BOOKED"), "LOST": ("REPLIED", "NOT_INTERESTED")}
    assert db.session.get(Lead, ids["CONTACTED"]).replied_at is not None
    lost = LeadStatusHistory.query.filter_by(lead_id=ids["LOST"]).one()
    assert (lost.to_status, lost.to_outcome) == ("REPLIED", "NOT_INTERESTED")
    # Only once: a later start leaves the leads alone.
    db.session.get(Lead, ids["NEW"]).status = "REPLIED"
    db.session.commit()
    _ensure_schema(app)
    db.session.expire_all()
    assert db.session.get(Lead, ids["NEW"]).status == "REPLIED"


def test_the_page_is_named_meta_ai_ads(client):
    html = client.get("/admin/leads").get_data(as_text=True)
    assert "<title>Meta AI Ads | Funkey Monkey</title>" in html
    link = next(line for line in html.splitlines() if 'href="/admin/leads"' in line)
    assert 'data-roles="super_admin manager"' in link and "Meta AI Ads" in link


# ── Mock mode: sample leads and a pretend WhatsApp message ──────────────

def test_generate_samples_is_admin_and_mock_only(client, app, admin, manager):
    assert client.post("/api/leads/samples", headers=manager).status_code == 403
    assert client.post("/api/leads/simulate-whatsapp", json={}, headers=manager).status_code == 403
    app.config["MOCK_META_LEADS"] = False
    assert client.post("/api/leads/samples", headers=admin).status_code == 403
    assert client.post("/api/leads/simulate-whatsapp", json={"name": "A", "phone": "9800012345", "message": "Hi"},
                       headers=admin).status_code == 403
    assert Lead.query.count() == 0


def test_generate_samples_makes_a_realistic_set(client, admin, manager, firms):
    res = client.post("/api/leads/samples", headers=admin)
    assert res.status_code == 201 and res.get_json()["added"] >= 20
    leads = Lead.query.all()
    assert all(l.is_test for l in leads) and all(len(l.phone) == 10 and l.phone.startswith("98000") for l in leads)
    sources = {l.source for l in leads}
    assert sources <= {"meta_form", "whatsapp"} and "meta_form" in sources
    assert any(l.status == "REPLIED" for l in leads) and any(l.status == "NOT_REPLIED" for l in leads)
    assert all(l.outcome is None for l in leads if l.status == "NOT_REPLIED")
    assert all(l.replied_at is not None and l.replied_by_user_id for l in leads if l.status == "REPLIED")
    assert all(LeadStatusHistory.query.filter_by(lead_id=l.id).count() >= 1 for l in leads)
    from datetime import datetime, timedelta
    assert all(l.submitted_at > datetime.utcnow() - timedelta(days=15) for l in leads)


def test_generate_samples_mix_over_many_leads(app, client, admin, firms):
    import random
    from app.services.leads.demo import generate_samples
    assert generate_samples(count=100, rng=random.Random(7)) >= 95
    leads = Lead.query.all()
    wa = sum(1 for l in leads if l.source == "whatsapp")
    assert 15 <= wa <= 45, wa                       # about 30%
    assert {l.platform for l in leads if l.source == "meta_form"} == {"facebook", "instagram"}
    assert any(l.firm_id is None for l in leads) and len({l.firm_id for l in leads if l.firm_id}) >= 2
    assert {l.outcome for l in leads} == {None, "BOOKED", "NOT_INTERESTED"}


def test_remove_samples_deletes_only_test_leads(client, admin, firms):
    client.post("/api/leads/samples", headers=admin)
    real, _ = service.save_lead({"id": "REAL-1", "created_time": "2026-11-18T10:15:30+0000",
                                 "field_data": [{"name": "full_name", "values": ["Real Person"]},
                                                {"name": "phone_number", "values": ["9811100000"]}]})
    res = client.delete("/api/leads/samples", json={}, headers=admin)
    assert res.status_code == 200 and res.get_json()["removed"] >= 20
    db.session.expire_all()
    assert [l.leadgen_id for l in Lead.query.all()] == ["REAL-1"]
    assert {h.lead_id for h in LeadStatusHistory.query.all()} == {real.id}


def test_simulated_whatsapp_message_creates_then_appends(client, admin):
    body = {"name": "Kavya Menon", "phone": "9800012345", "message": "Hi, price for 15 kids?"}
    first = client.post("/api/leads/simulate-whatsapp", json=body, headers=admin)
    assert first.status_code == 200 and first.get_json()["created"] is True
    lead = first.get_json()["lead"]
    assert lead["source"] == "whatsapp" and lead["isTest"] and lead["status"] == "NOT_REPLIED"
    second = client.post("/api/leads/simulate-whatsapp", json={**body, "message": "Also, is food included?"},
                         headers=admin).get_json()
    assert second["created"] is False and second["lead"]["id"] == lead["id"]
    assert [a["answer"] for a in second["lead"]["answers"]] == ["Hi, price for 15 kids?", "Also, is food included?"]
    assert Lead.query.count() == 1
    assert client.post("/api/leads/simulate-whatsapp", json={**body, "phone": "123"}, headers=admin).status_code == 400
    assert client.post("/api/leads/simulate-whatsapp", json={**body, "message": ""}, headers=admin).status_code == 400


def test_leads_demo_command(app, firms):
    make_user("boss@fm.in", "super_admin", None)
    result = app.test_cli_runner().invoke(args=["leads-demo", "--count", "10"])
    assert result.exit_code == 0 and "Added 10" in result.output
    again = app.test_cli_runner().invoke(args=["leads-demo", "--count", "5", "--reset"])
    assert "Removed 10" in again.output and "Added 5" in again.output
    app.config["MOCK_META_LEADS"] = False
    assert app.test_cli_runner().invoke(args=["leads-demo"]).exit_code != 0
