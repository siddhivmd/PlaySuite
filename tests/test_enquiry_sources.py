"""Birthday enquiries from every lead source, and the "Simulate a lead" menu.

Every simulated lead goes through the same processor a real webhook calls
(services.periskope_inbound / meta_leads / google_leads), so these tests
cover the real pipeline as well as the simulator. Real-looking payloads are
posted to the webhooks themselves where the platform's own format matters
(signatures, keys, CORS, redelivery)."""
import hashlib
import hmac
import json
import os
import re
import sqlite3

import pytest

from app import create_app
from app.enquiry_models import BirthdayEnquiry, EnquiryActivity, WaContact, WaMessage
from app.extensions import db
from app.services import enquiries as enq
from app.services import lead_simulator
from app.services import periskope
from tests.conftest import headers, login, make_config, make_user

MOBILE = re.compile(r"^91[6-9]\d{9}$")


@pytest.fixture
def lead_app(app, tmp_path):
    app.config.update(ENQUIRY_MEDIA_DIR=str(tmp_path / "media"), AGENCY_NUMBERS="", GOOGLE_LEAD_KEY="",
                      META_APP_SECRET="", META_VERIFY_TOKEN="", META_PAGE_ACCESS_TOKEN="",
                      PERISKOPE_SIGNING_KEY="", PERISKOPE_API_KEY="", PERISKOPE_PHONE="", PERISKOPE_ORG_ID="",
                      ENQUIRY_SIMULATOR_ALLOWED=False)
    return app


@pytest.fixture
def admin_token(lead_app, client):
    make_user("boss@funkey.test", "super_admin", None, name="Boss")
    return login(client, "boss@funkey.test")


@pytest.fixture
def manager_token(lead_app, client, firms):
    make_user("manager@funkey.test", "manager", firms[0].id, name="Manager")
    return login(client, "manager@funkey.test")


def simulate(client, token, kind):
    response = client.post(f"/api/enquiries/simulate/{kind}", headers=headers(token))
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    if data["mode"] == "server":
        assert data["enquiryId"], data
    return data


def enquiry_of(data):
    db.session.expire_all()
    return db.session.get(BirthdayEnquiry, data["enquiryId"])


def messages_of(enquiry):
    return WaMessage.query.filter(WaMessage.enquiry_id == enquiry.id).order_by(WaMessage.id).all()


def simulate_google(client, token):
    """The Google item the way the page does it: the browser posts the sample
    body to the real webhook, then asks which enquiry it became."""
    data = simulate(client, token, "google_form")
    assert data["mode"] == "browser" and data["webhookUrl"] == "/webhooks/google-leads"
    response = client.post(data["webhookUrl"], data=data["body"], content_type="application/json")
    assert response.status_code == 200 and response.get_data(as_text=True) == "{}"
    found = client.get(f"/api/enquiries/simulate/lookup?leadId={data['leadId']}", headers=headers(token))
    assert found.status_code == 200, found.get_json()
    return {"enquiryId": found.get_json()["enquiryId"], "leadId": data["leadId"], "body": data["body"]}


def google_payload(**overrides):
    payload = {
        "lead_id": "TeSter-123-ABCDEFGHIJKLMNOPQRSTUVWXYZ-abcdefghijklmnopqrstuvwxyz-0123456789",
        "user_column_data": [
            {"column_name": "Full Name", "string_value": "Priya Sharma", "column_id": "FULL_NAME"},
            {"column_name": "User Phone", "string_value": "+91 98765 43210", "column_id": "PHONE_NUMBER"},
            {"column_name": "User Email", "string_value": "priya.sharma@gmail.com", "column_id": "EMAIL"},
            {"column_name": "Number of kids", "string_value": "18", "column_id": "NUMBER_OF_KIDS"},
        ],
        "api_version": "1.0", "form_id": 40000000000, "campaign_id": 20000000000, "adgroup_id": 20000000001,
        "creative_id": 700000001234, "google_key": "", "is_test": False, "gcl_id": "abc",
        "lead_submit_time": "2026-11-20T10:00:00Z",
    }
    payload.update(overrides)
    return payload


def post_json(client, url, payload, **kwargs):
    return client.post(url, data=json.dumps(payload), content_type="application/json", **kwargs)


def periskope_text(phone, message_id, body, signing_key):
    payload = {"event_type": "message.created", "data": {
        "message_id": message_id, "chat_id": f"{phone}@c.us", "from_me": False, "message_type": "chat",
        "body": body, "timestamp": "2026-11-20T09:00:00+00:00"}}
    raw = json.dumps(payload).encode()
    signature = hmac.new(signing_key.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {periskope.SIGNATURE_HEADER: signature}


# ── One test per source ───────────────────────────────────────────────────

def test_whatsapp_click_goes_through_the_periskope_pipeline(client, admin_token):
    data = simulate(client, admin_token, "whatsapp")
    enquiry = enquiry_of(data)
    assert data["label"] == "WhatsApp message" and data["source"] == "whatsapp"
    assert enquiry.source == "whatsapp" and enquiry.status == "new"
    assert enquiry.external_id.startswith("sim-")
    assert MOBILE.match(enquiry.contact.phone) and enquiry.contact.channel is None
    [message] = messages_of(enquiry)
    assert message.direction == "in" and message.body and message.channel is None
    assert message.periskope_message_id == enquiry.external_id
    assert enquiry.preview and enquiry.last_inbound_at is not None


def test_facebook_lead_form_reads_the_answers_from_the_graph_lookup(client, admin_token):
    data = simulate(client, admin_token, "facebook_form")
    enquiry = enquiry_of(data)
    assert enquiry.source == "facebook_form"
    assert enquiry.external_id.startswith("leadgen:sim-")
    assert enquiry.form_name in {f["name"] for f in lead_simulator.FORMS}
    assert enquiry.campaign_name.endswith("– Leads") and enquiry.ad_name
    assert re.match(r"^[A-Z][a-z]+ [A-Z][a-z]+$", enquiry.contact.name)
    assert MOBILE.match(enquiry.contact.phone)
    questions = [a["question"] for a in enquiry.form_answers]
    assert "Which branch would you like?" in questions and "Email" in questions
    assert enquiry.kids_count is not None
    if enquiry.form_name != "Weekend Play Pass":
        assert enquiry.party_date is not None
    [message] = messages_of(enquiry)
    assert message.direction == "in" and message.channel == "lead_form"
    assert message.body.startswith(f"Submitted Facebook lead form “{enquiry.form_name}”:")
    assert enquiry.needs_review is None
    activity = EnquiryActivity.query.filter_by(enquiry_id=enquiry.id, action="created").one()
    assert activity.details == {"source": "facebook_form"}


def test_instagram_lead_form_joins_first_and_last_name(client, admin_token):
    enquiry = enquiry_of(simulate(client, admin_token, "instagram_form"))
    assert enquiry.source == "instagram_form"
    assert re.match(r"^[A-Z][a-z]+ [A-Z][a-z]+$", enquiry.contact.name)
    assert messages_of(enquiry)[0].body.startswith("Submitted Instagram lead form")


@pytest.mark.parametrize("kind,channel", [("messenger", "messenger"), ("instagram_dm", "instagram")])
def test_chats_without_a_phone_number(client, admin_token, kind, channel):
    data = simulate(client, admin_token, kind)
    enquiry = enquiry_of(data)
    assert enquiry.source == kind
    contact = enquiry.contact
    assert contact.channel == channel and contact.external_id.startswith(f"{channel}:sim-")
    assert not contact.has_phone and not contact.phone.isdigit()
    assert contact.name, "the sender's name comes from the profile lookup"
    [message] = messages_of(enquiry)
    assert message.direction == "in" and message.channel == channel and message.body
    detail = client.get(f"/api/enquiries/{enquiry.id}", headers=headers(admin_token)).get_json()
    assert detail["phone"] == "" and detail["contact"]["telLink"] is None
    assert detail["contact"]["whatsappLink"] is None and detail["source"] == kind


def test_google_lead_form_is_posted_to_the_real_webhook(client, admin_token):
    sent = simulate_google(client, admin_token)
    enquiry = db.session.get(BirthdayEnquiry, sent["enquiryId"])
    assert enquiry.source == "google_form"
    assert enquiry.external_id == f"google:{sent['leadId']}"
    assert enquiry.form_name == f"Google form {lead_simulator.GOOGLE_FORM_ID}"
    assert enquiry.campaign_name == f"Google campaign {lead_simulator.GOOGLE_CAMPAIGN_ID}"
    assert enquiry.party_date is not None and enquiry.kids_count is not None
    assert MOBILE.match(enquiry.contact.phone)
    assert "google_key" not in json.dumps(enquiry.form_answers)
    assert messages_of(enquiry)[0].body.startswith("Submitted Google Ads lead form")


def test_agency_text_becomes_one_enquiry_per_person(client, admin_token):
    data = simulate(client, admin_token, "agency_text")
    assert len(data["enquiryIds"]) == 2
    enquiries = [db.session.get(BirthdayEnquiry, i) for i in data["enquiryIds"]]
    for enquiry in enquiries:
        assert enquiry.source == "agency" and enquiry.status == "new" and not enquiry.needs_review
        assert enquiry.agency_name in lead_simulator.AGENCIES.values()
        assert MOBILE.match(enquiry.contact.phone) and enquiry.contact.name
        assert enquiry.kids_count is not None
        [message] = messages_of(enquiry)
        assert message.channel == "agency" and "New party leads from" in message.body
    assert enquiries[0].party_date is not None
    assert enquiries[0].external_id.endswith("#1") and enquiries[1].external_id.endswith("#2")


def test_agency_excel_is_read_row_by_row_and_kept(client, admin_token, lead_app):
    lead_app.config["AGENCY_NUMBERS"] = "919811100000=Happy Events Co."
    data = simulate(client, admin_token, "agency_excel")
    assert 2 <= len(data["enquiryIds"]) <= 4
    stored = set()
    for enquiry_id in data["enquiryIds"]:
        enquiry = db.session.get(BirthdayEnquiry, enquiry_id)
        assert enquiry.source == "agency" and enquiry.agency_name == "Happy Events Co."
        assert MOBILE.match(enquiry.contact.phone) and not enquiry.needs_review
        assert enquiry.party_date is not None and enquiry.kids_count is not None
        [message] = messages_of(enquiry)
        assert message.message_type == "document" and message.media_name.endswith(".xlsx")
        assert message.body.startswith("Row ") and message.stored_file
        stored.add(message.stored_file)
    [relative] = stored
    path = os.path.join(lead_app.config["ENQUIRY_MEDIA_DIR"], relative)
    with open(path, "rb") as handle:
        assert handle.read(2) == b"PK"   # a real .xlsx (a zip file)
    first = db.session.get(BirthdayEnquiry, data["enquiryIds"][0])
    message = messages_of(first)[0]
    download = client.get(f"/api/enquiries/{first.id}/messages/{message.id}/file", headers=headers(admin_token))
    assert download.status_code == 200 and download.data[:2] == b"PK"


# ── Uniqueness, merging and redelivery ────────────────────────────────────

def test_every_click_is_a_new_lead(client, admin_token):
    a = simulate(client, admin_token, "facebook_form")
    b = simulate(client, admin_token, "facebook_form")
    c = simulate(client, admin_token, "messenger")
    assert len({a["enquiryId"], b["enquiryId"], c["enquiryId"]}) == 3
    assert BirthdayEnquiry.query.count() == 3


def test_a_known_phone_adds_the_lead_to_the_open_enquiry(client, admin_token):
    typed = client.post("/api/enquiries/simulate", headers=headers(admin_token),
                        json={"phone": "9876543210", "text": "Hi, party for 15 kids please"})
    enquiry_id = typed.get_json()["enquiryId"]
    assert post_json(client, "/webhooks/google-leads", google_payload()).status_code == 200
    assert BirthdayEnquiry.query.count() == 1
    enquiry = db.session.get(BirthdayEnquiry, enquiry_id)
    assert enquiry.source == "whatsapp"   # still the WhatsApp enquiry it was
    assert enquiry.kids_count == 18       # a blank filled from the form
    bodies = [m.body for m in messages_of(enquiry)]
    assert bodies[1].startswith("Submitted Google Ads lead form “Google form 40000000000”:")
    assert "Number of kids: 18" in bodies[1]
    assert EnquiryActivity.query.filter_by(enquiry_id=enquiry_id, action="lead_added").count() == 1


def test_the_same_lead_delivered_twice_is_stored_once(client, lead_app):
    for _ in range(2):
        assert post_json(client, "/webhooks/google-leads", google_payload()).status_code == 200
    assert BirthdayEnquiry.query.count() == 1 and WaMessage.query.count() == 1
    # Meta: the same leadgen id twice (no Graph token here, so it is filed for review).
    body = {"object": "page", "entry": [{"id": "1", "changes": [{"field": "leadgen", "value": {
        "leadgen_id": "444444444444444", "form_id": "1", "created_time": 1763631000}}]}]}
    for _ in range(2):
        assert post_json(client, "/webhooks/meta", body).status_code == 200
    enquiry = BirthdayEnquiry.query.filter_by(source="facebook_form").one()
    assert enquiry.needs_review is True and enquiry.external_id == "leadgen:444444444444444"
    assert WaMessage.query.count() == 2


def test_large_google_ids_stay_exact_and_names_are_joined(client, lead_app):
    raw = ('{"lead_id":"big-1","campaign_id":12345678901234567890,"form_id":9007199254740993,'
           '"google_key":"","user_column_data":[{"column_id":"FIRST_NAME","string_value":"Rohan"},'
           '{"column_id":"LAST_NAME","string_value":"Patil"},{"column_id":"PHONE_NUMBER","string_value":"9822012345"}]}')
    assert client.post("/webhooks/google-leads", data=raw, content_type="application/json").status_code == 200
    enquiry = BirthdayEnquiry.query.one()
    assert enquiry.contact.name == "Rohan Patil" and enquiry.contact.phone == "919822012345"
    assert enquiry.campaign_name == "Google campaign 12345678901234567890"
    assert enquiry.form_name == "Google form 9007199254740993"


# ── Clear simulated ───────────────────────────────────────────────────────

def test_clear_removes_simulated_data_only(client, admin_token, lead_app):
    lead_app.config["PERISKOPE_SIGNING_KEY"] = "sign-key"
    raw, sig = periskope_text("919812345678", "true_919812345678@c.us_3EB0REAL", "Real party enquiry", "sign-key")
    assert client.post("/webhooks/periskope", data=raw, headers=sig, content_type="application/json").status_code == 200
    real = BirthdayEnquiry.query.one()
    assert post_json(client, "/webhooks/google-leads", google_payload(lead_id="REAL-GOOGLE-1")).status_code == 200
    real_google = BirthdayEnquiry.query.filter_by(source="google_form").one()
    # A simulated lead whose phone is the real customer's: added to the real enquiry.
    merged = post_json(client, "/webhooks/google-leads", google_payload(
        lead_id="sample-merged", user_column_data=[
            {"column_id": "FULL_NAME", "string_value": "Same Person"},
            {"column_id": "PHONE_NUMBER", "string_value": "9812345678"}]))
    assert merged.status_code == 200
    for kind in ("whatsapp", "messenger", "agency_text", "agency_excel", "facebook_form"):
        simulate(client, admin_token, kind)
    simulate_google(client, admin_token)
    media = lead_app.config["ENQUIRY_MEDIA_DIR"]
    assert any(files for _root, _dirs, files in os.walk(media))
    assert BirthdayEnquiry.query.count() >= 9

    response = client.post("/api/enquiries/simulate/clear", headers=headers(admin_token))
    assert response.status_code == 200
    assert response.get_json()["removedEnquiries"] >= 7
    db.session.expire_all()
    assert {e.id for e in BirthdayEnquiry.query.all()} == {real.id, real_google.id}
    assert [m.periskope_message_id for m in messages_of(real)] == ["true_919812345678@c.us_3EB0REAL"]
    assert WaMessage.query.count() == 2
    assert WaContact.query.count() == 2
    assert not any(files for _root, _dirs, files in os.walk(media))
    assert db.session.get(BirthdayEnquiry, real.id).last_message_at is not None


# ── Webhooks ──────────────────────────────────────────────────────────────

def test_google_webhook_key_answers_and_cors(client, lead_app):
    lead_app.config["GOOGLE_LEAD_KEY"] = "test-google-key"
    wrong = post_json(client, "/webhooks/google-leads", google_payload(google_key="wrong"))
    assert wrong.status_code == 401 and wrong.get_json() == {"message": "Invalid google_key."}
    missing = google_payload()
    missing.pop("google_key")
    assert post_json(client, "/webhooks/google-leads", missing).status_code == 401
    assert BirthdayEnquiry.query.count() == 0
    good = post_json(client, "/webhooks/google-leads", google_payload(google_key="test-google-key"),
                     headers={"Origin": "https://ads.google.com"})
    assert good.status_code == 200 and good.get_data(as_text=True) == "{}"
    assert good.headers["Access-Control-Allow-Origin"] == "*"
    assert BirthdayEnquiry.query.count() == 1
    preflight = {"Origin": "https://ads.google.com", "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "content-type"}
    options = client.options("/webhooks/google-leads", headers=preflight)
    assert options.headers["Access-Control-Allow-Origin"] == "*" and "POST" in options.headers[
        "Access-Control-Allow-Methods"]
    # Only that route.
    assert "Access-Control-Allow-Origin" not in client.options("/webhooks/meta", headers=preflight).headers
    assert "Access-Control-Allow-Origin" not in client.options("/api/enquiries", headers=preflight).headers
    assert "Access-Control-Allow-Origin" not in client.options("/webhooks/periskope", headers=preflight).headers
    assert post_json(client, "/webhooks/google-leads", [1, 2]).status_code == 400
    no_id = google_payload(google_key="test-google-key")
    no_id.pop("lead_id")
    assert post_json(client, "/webhooks/google-leads", no_id).get_json() == {"message": "lead_id is required."}


def test_google_webhook_without_a_key_needs_the_simulator(client, lead_app):
    lead_app.config["TESTING"] = False
    assert post_json(client, "/webhooks/google-leads", google_payload()).status_code == 401
    lead_app.config["ENQUIRY_SIMULATOR_ALLOWED"] = True
    assert post_json(client, "/webhooks/google-leads", google_payload()).status_code == 200


def test_meta_webhook_signature_and_handshake(client, lead_app):
    lead_app.config.update(META_APP_SECRET="app-secret", META_VERIFY_TOKEN="verify-me")
    body = json.dumps({"object": "page", "entry": [{"id": "PAGE", "time": 1, "messaging": [{
        "sender": {"id": "2468"}, "recipient": {"id": "PAGE"}, "timestamp": 1763631000000,
        "message": {"mid": "m_real_1", "text": "Party for 20 kids?"}}]}]}).encode()
    bad = client.post("/webhooks/meta", data=body, content_type="application/json",
                      headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert bad.status_code == 401
    assert client.post("/webhooks/meta", data=body, content_type="application/json").status_code == 401
    assert BirthdayEnquiry.query.count() == 0
    signature = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    good = client.post("/webhooks/meta", data=body, content_type="application/json",
                       headers={"X-Hub-Signature-256": signature})
    assert good.status_code == 200 and good.get_data(as_text=True) == "EVENT_RECEIVED"
    enquiry = BirthdayEnquiry.query.one()
    assert enquiry.source == "messenger" and enquiry.contact.external_id == "messenger:2468"
    verify = client.get("/webhooks/meta?hub.mode=subscribe&hub.verify_token=verify-me&hub.challenge=12345")
    assert verify.status_code == 200 and verify.get_data(as_text=True) == "12345"
    assert client.get("/webhooks/meta?hub.mode=subscribe&hub.verify_token=nope&hub.challenge=1").status_code == 403


def test_meta_webhook_without_a_secret_needs_the_simulator(client, lead_app):
    lead_app.config["TESTING"] = False
    body = {"object": "page", "entry": []}
    assert post_json(client, "/webhooks/meta", body).status_code == 503
    lead_app.config["ENQUIRY_SIMULATOR_ALLOWED"] = True
    assert post_json(client, "/webhooks/meta", body).status_code == 200


def test_real_agency_numbers_route_periskope_messages(client, lead_app):
    lead_app.config.update(PERISKOPE_SIGNING_KEY="k", AGENCY_NUMBERS="+91 99000 11111=PartyWala Agency")
    text = "Leads:\nName: Kavya Iyer, Phone: 98123 45604\nName: Rahul More, Phone: 9812345605"
    raw, sig = periskope_text("919900011111", "true_agency_1", text, "k")
    response = client.post("/webhooks/periskope", data=raw, headers=sig, content_type="application/json")
    assert response.get_json() == {"ok": True, "result": "agency", "enquiries": 2}
    names = sorted(e.contact.name for e in BirthdayEnquiry.query.all())
    assert names == ["Kavya Iyer", "Rahul More"]
    assert {e.agency_name for e in BirthdayEnquiry.query.all()} == {"PartyWala Agency"}
    again = client.post("/webhooks/periskope", data=raw, headers=sig, content_type="application/json")
    assert again.status_code == 200 and BirthdayEnquiry.query.count() == 2
    # Nothing usable: one enquiry for a person to look at.
    raw, sig = periskope_text("919900011111", "true_agency_2", "Will send the list tomorrow.", "k")
    client.post("/webhooks/periskope", data=raw, headers=sig, content_type="application/json")
    review = BirthdayEnquiry.query.filter_by(external_id="true_agency_2").one()
    assert review.needs_review is True and review.contact.channel == "lead"


# ── Who may simulate ──────────────────────────────────────────────────────

def test_managers_cannot_simulate_or_clear(client, admin_token, manager_token):
    for kind in ("whatsapp", "facebook_form", "google_form", "agency_excel"):
        assert client.post(f"/api/enquiries/simulate/{kind}", headers=headers(manager_token)).status_code == 403
    assert client.post("/api/enquiries/simulate/clear", headers=headers(manager_token)).status_code == 403
    assert client.get("/api/enquiries/simulate/lookup?leadId=sample-x",
                      headers=headers(manager_token)).status_code == 403
    assert BirthdayEnquiry.query.count() == 0
    assert client.post("/api/enquiries/simulate/unknown", headers=headers(admin_token)).status_code == 404


def test_managers_see_only_their_branch_as_before(client, admin_token, manager_token, firms):
    data = simulate(client, admin_token, "facebook_form")
    mine = client.get("/api/enquiries?tab=all", headers=headers(manager_token)).get_json()
    assert mine["total"] == 0
    assert client.get(f"/api/enquiries/{data['enquiryId']}", headers=headers(manager_token)).status_code == 404
    enquiry = enquiry_of(data)
    enquiry.firm_id = firms[0].id
    db.session.commit()
    mine = client.get("/api/enquiries?tab=all", headers=headers(manager_token)).get_json()
    assert [row["id"] for row in mine["items"]] == [enquiry.id]
    assert mine["items"][0]["source"] == "facebook_form"


def test_everything_is_hidden_when_the_simulator_is_not_allowed(client, admin_token, lead_app):
    page = client.get("/admin/enquiries").get_data(as_text=True)
    assert "Simulate a lead" in page and "Agency Excel file" in page
    lead_app.config["TESTING"] = False
    assert not enq.simulator_allowed()
    page = client.get("/admin/enquiries").get_data(as_text=True)
    assert "Simulate a lead" not in page
    for kind in ("whatsapp", "google_form", "unknown"):
        assert client.post(f"/api/enquiries/simulate/{kind}", headers=headers(admin_token)).status_code == 404
    assert client.post("/api/enquiries/simulate/clear", headers=headers(admin_token)).status_code == 404
    assert client.get("/api/enquiries/simulate/lookup?leadId=sample-x", headers=headers(admin_token)).status_code == 404
    assert BirthdayEnquiry.query.count() == 0


def test_the_module_switch_hides_every_new_route(client, admin_token, lead_app):
    lead_app.config["ENQUIRIES_ENABLED"] = False
    assert post_json(client, "/webhooks/google-leads", google_payload()).status_code == 404
    assert post_json(client, "/webhooks/meta", {"object": "page"}).status_code == 404
    assert client.get("/webhooks/meta?hub.mode=subscribe").status_code == 404
    assert client.post("/api/enquiries/simulate/whatsapp", headers=headers(admin_token)).status_code == 404
    assert client.post("/api/enquiries/simulate/clear", headers=headers(admin_token)).status_code == 404


# ── List: source badge data and filter ────────────────────────────────────

def test_source_filter_and_row_fields(client, admin_token):
    simulate(client, admin_token, "messenger")
    simulate(client, admin_token, "whatsapp")
    rows = client.get("/api/enquiries?tab=all&source=messenger", headers=headers(admin_token)).get_json()["items"]
    assert [r["source"] for r in rows] == ["messenger"]
    assert rows[0]["sourceLabel"] == "Messenger chat" and rows[0]["phone"] == ""
    rows = client.get("/api/enquiries?tab=all&source=whatsapp", headers=headers(admin_token)).get_json()["items"]
    assert [r["source"] for r in rows] == ["whatsapp"]
    bad = client.get("/api/enquiries?tab=all&source=fax", headers=headers(admin_token))
    assert bad.status_code == 400 and bad.get_json()["field"] == "source"
    # The per-source counts above the table.
    sources = client.get("/api/enquiries/summary", headers=headers(admin_token)).get_json()["sources"]
    assert sources["messenger"] == 1 and sources["whatsapp"] == 1 and sum(sources.values()) == 2
    # A digit search never matches a contact that has no number.
    rows = client.get("/api/enquiries?tab=all&q=1", headers=headers(admin_token)).get_json()["items"]
    assert all(r["source"] != "messenger" for r in rows)


# ── An existing database ──────────────────────────────────────────────────

OLD_TABLES = """
CREATE TABLE wa_contacts (id INTEGER NOT NULL, phone VARCHAR(20) NOT NULL, chat_id VARCHAR(64) NOT NULL,
  name VARCHAR(200) NOT NULL, customer_id INTEGER, created_at DATETIME NOT NULL, updated_at DATETIME,
  PRIMARY KEY (id), UNIQUE (phone));
CREATE TABLE birthday_enquiries (id INTEGER NOT NULL, contact_id INTEGER NOT NULL, customer_id INTEGER,
  firm_id INTEGER, assigned_to_id INTEGER, assigned_by_id INTEGER, assigned_at DATETIME,
  status VARCHAR(12) NOT NULL, outcome_reason VARCHAR(40), outcome_note VARCHAR(500), reply_status VARCHAR(10),
  reply_sent_at DATETIME, reply_sent_by_id INTEGER, reply_note VARCHAR(300), reminder_count INTEGER NOT NULL,
  last_reminder_at DATETIME, party_date DATE, kids_count INTEGER, notes TEXT NOT NULL, booking_id INTEGER,
  preview VARCHAR(200) NOT NULL, first_message_at DATETIME, last_message_at DATETIME, last_inbound_at DATETIME,
  assignee_seen_at DATETIME, open_lock INTEGER, closed_at DATETIME, created_at DATETIME NOT NULL,
  updated_at DATETIME, PRIMARY KEY (id), UNIQUE (open_lock));
CREATE TABLE wa_messages (id INTEGER NOT NULL, contact_id INTEGER NOT NULL, enquiry_id INTEGER,
  direction VARCHAR(3) NOT NULL, body TEXT NOT NULL, message_type VARCHAR(20) NOT NULL, media_url VARCHAR(1000),
  media_mime VARCHAR(100), media_name VARCHAR(255), periskope_message_id VARCHAR(191),
  periskope_unique_id VARCHAR(100), sender_label VARCHAR(255), sent_by_id INTEGER, status VARCHAR(12) NOT NULL,
  sent_at DATETIME NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id), UNIQUE (periskope_message_id));
INSERT INTO wa_contacts VALUES (1, '919876543210', '919876543210@c.us', '', NULL, '2026-11-01', NULL);
INSERT INTO birthday_enquiries (id, contact_id, status, reminder_count, notes, preview, open_lock, created_at)
  VALUES (1, 1, 'new', 0, '', 'Hello', 1, '2026-11-01');
"""


def test_an_existing_database_gets_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(OLD_TABLES)
    application = create_app(make_config(path))
    with application.app_context():
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        assert {"source", "external_id", "form_name", "campaign_name", "ad_name", "form_answers_json",
                "agency_name", "needs_review"} <= {c["name"] for c in inspector.get_columns("birthday_enquiries")}
        assert {"channel", "external_id"} <= {c["name"] for c in inspector.get_columns("wa_contacts")}
        assert {"channel", "stored_file"} <= {c["name"] for c in inspector.get_columns("wa_messages")}
        indexes = {i["name"] for i in inspector.get_indexes("birthday_enquiries")}
        assert "ux_birthday_enquiries_external_id" in indexes
        old = db.session.get(BirthdayEnquiry, 1)
        assert old.source == "whatsapp" and old.contact.has_phone
        # And it takes a lead from a new source.
        client = application.test_client()
        assert post_json(client, "/webhooks/google-leads", google_payload()).status_code == 200
        assert BirthdayEnquiry.query.count() == 1   # same phone: added to the open enquiry
        db.session.remove()
