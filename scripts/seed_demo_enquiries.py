"""Sample birthday enquiries from every lead source, for the client demo.

    python scripts/seed_demo_enquiries.py           # adds them to demo/funkeymonkey_demo.db
    python scripts/seed_demo_enquiries.py --more    # adds another batch even if some are there

``scripts/seed_funkeymonkey_demo.py`` calls ``seed_enquiries`` itself, so a
freshly built demo already has them; run this file on its own to add them to
a demo database that was built before lead sources existed.

How they are made: through the real HTTP API, exactly as the Super Admin's
"Simulate a lead" menu makes them -- WhatsApp messages, Facebook and
Instagram lead forms, Messenger chats, Instagram DMs, Google Ads lead forms
(posted to the real Google webhook), an agency's WhatsApp list and an
agency's Excel sheet. They are then spread over the last three days, a few
are assigned to the Branch Manager and one is closed, so every tab has
something in it. Every one of them is a simulated lead (its id starts with
"sim-" or "sample-"): Birthday Enquiries -> Simulate a lead -> Clear
simulated removes them all, and nothing else.

Like the main demo seed, it forces DEMO=1 and never touches MySQL or
funkeymonkey.db.
"""
import os
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

# (menu item, how many clicks)
PLAN = (
    ("whatsapp", 3), ("facebook_form", 3), ("instagram_form", 2), ("messenger", 2), ("instagram_dm", 2),
    ("google_form", 2), ("agency_text", 1), ("agency_excel", 1),
)


def _call(client, method, url, token, **kwargs):
    response = client.open(url, method=method, headers={"Authorization": f"Bearer {token}"}, **kwargs)
    if response.status_code not in (200, 201):
        raise RuntimeError(f"{method} {url} -> {response.status_code}: {response.get_json()}")
    return response.get_json()


def _simulate(client, token, kind):
    """The enquiry ids one click of ``kind`` filed into."""
    data = _call(client, "POST", f"/api/enquiries/simulate/{kind}", token)
    if data.get("mode") != "browser":
        return list(data.get("enquiryIds") or [])
    # The Google item: the browser posts Google's own body to the webhook.
    response = client.post(data["webhookUrl"], data=data["body"], content_type="application/json")
    if response.status_code != 200:
        raise RuntimeError(f"Google lead webhook -> {response.status_code}: {response.get_data(as_text=True)}")
    found = _call(client, "GET", f"/api/enquiries/simulate/lookup?leadId={data['leadId']}", token)
    return [found["enquiryId"]]


def _backdate(enquiry_id, moment):
    """Puts an enquiry (its messages and history too) at ``moment`` (UTC)."""
    from app.enquiry_models import BirthdayEnquiry, EnquiryActivity, WaMessage
    from app.extensions import db

    enquiry = db.session.get(BirthdayEnquiry, enquiry_id)
    if enquiry is None:
        return
    for message in WaMessage.query.filter(WaMessage.enquiry_id == enquiry_id):
        message.sent_at = message.created_at = moment
    for activity in EnquiryActivity.query.filter(EnquiryActivity.enquiry_id == enquiry_id):
        activity.created_at = moment
    enquiry.created_at = enquiry.first_message_at = enquiry.last_message_at = moment
    enquiry.last_inbound_at = moment
    enquiry.updated_at = moment
    db.session.commit()


def seed_enquiries(client, admin_token, firm_id, manager_id=None, rng=None):
    """Adds the sample enquiries (app context pushed, DEMO_MODE on). Returns
    how many enquiries were filed."""
    rng = rng or random.Random(24112026)
    ids = []
    for kind, clicks in PLAN:
        for _ in range(clicks):
            ids.extend(i for i in _simulate(client, admin_token, kind) if i not in ids)
    rng.shuffle(ids)
    # Oldest first: from about three days ago to a few minutes ago.
    now = datetime.utcnow()
    offsets = sorted((rng.randint(5, 72 * 60) for _ in ids), reverse=True)
    for enquiry_id, minutes in zip(ids, offsets):
        _backdate(enquiry_id, now - timedelta(minutes=minutes))
    # Some already with the Branch Manager, one closed: every tab has rows.
    if manager_id is not None:
        for enquiry_id in ids[:4]:
            _call(client, "POST", f"/api/enquiries/{enquiry_id}/assign", admin_token,
                  json={"firmId": firm_id, "userId": manager_id})
    if len(ids) > 5:
        _call(client, "POST", f"/api/enquiries/{ids[5]}/status", admin_token,
              json={"status": "closed", "reason": "duplicate", "note": "Same family enquired twice."})
    return len(ids)


def main():
    os.environ["DEMO"] = "1"
    os.environ["SCHEDULER_ENABLED"] = "false"
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))

    from app import create_app
    from app.config import DEMO_DB_PATH, DevelopmentConfig
    from app.enquiry_models import BirthdayEnquiry
    from app.models import AdminUser, Firm

    if not DEMO_DB_PATH.exists():
        print(f"No demo database at {DEMO_DB_PATH}. Please run scripts/seed_funkeymonkey_demo.py first.")
        return 1

    class Config(DevelopmentConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{DEMO_DB_PATH}"
        SQLALCHEMY_ENGINE_OPTIONS = {}
        WHATSAPP_SEND_IN_BACKGROUND = False
        SCHEDULER_ENABLED = False
        DEBUG = False

    app = create_app(Config)
    with app.app_context():
        existing = BirthdayEnquiry.query.count()
        if existing and "--more" not in sys.argv:
            print(f"The demo already has {existing} enquiries. Run with --more to add another batch.")
            return 0
        client = app.test_client()
        password = os.environ.get("DEMO_PASSWORD", "Demo@2026")
        login = client.post("/api/auth/login", json={"email": "admin@funkeymonkey.demo", "password": password})
        if login.status_code != 200:
            print("Could not sign in as admin@funkeymonkey.demo. Is this the demo database?")
            return 1
        token = login.get_json()["token"]
        firm = Firm.query.filter_by(code="FKM").first() or Firm.query.order_by(Firm.id).first()
        manager = AdminUser.query.filter_by(role="manager", firm_id=firm.id, active=True).first()
        try:
            count = seed_enquiries(client, token, firm.id, manager.id if manager else None)
        finally:
            # Only this script's own sign-in ends; anyone signed in elsewhere stays signed in.
            client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
        print(f"Added {count} sample enquiries from every lead source to {DEMO_DB_PATH.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
