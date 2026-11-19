"""Sample Meta AI Ads leads, for trying the page before Meta is connected
(MOCK_META_LEADS only).

* ``seed()`` -- ``flask seed-leads``: five fixed leads; run again, nothing is
  added twice.
* ``generate_samples()`` -- the page's "Generate sample leads" and
  ``flask leads-demo``: about 25 realistic leads (Meta form ~70% / WhatsApp
  ~30%) over the last 14 days, spread across the centres (some not sent to a
  centre), some replied with an outcome. Each is ``is_test`` ("Sample").
* ``remove_samples()`` -- deletes every ``is_test`` lead and its history, and
  nothing else.

Leads are made through the same code real ones go through (save_lead for a
form, whatsapp.save_message for a message), then moved along with the same
actions the page uses.
"""
import random
import uuid
from datetime import datetime, timedelta

from ...extensions import db
from ...lead_models import Lead, LeadStatusHistory
from ...models import AdminUser, Firm
from . import service, whatsapp
from .bus import bus
from .events import LeadCreated

SAMPLES = [
    # (name, phone, email, city, answers, campaign, ad, platform, (status, outcome), centre index)
    ("Rahul Sharma", "+919800000101", "rahul.sharma@gmail.com", "Andheri",
     {"party_date": "12 December", "number_of_kids": "15"}, "Birthday Parties - Nov", "Party Packages Reel",
     "instagram", ("NOT_REPLIED", None), None),
    ("Priya Nair", "9800000102", "priya.nair@yahoo.com", "Powai",
     {"party_date": "Next month", "number_of_kids": "10-12"}, "Birthday Parties - Nov", "Party Packages Reel",
     "facebook", ("REPLIED", None), 0),
    ("Ananya Iyer", "9820011223", "ananya.iyer@gmail.com", "Bandra",
     {"party_date": "Sunday 21st", "number_of_kids": "20", "theme": "Unicorn"}, "Weekend Offer",
     "Unicorn Theme Carousel", "instagram", ("NOT_REPLIED", None), 0),
    ("Vikram Singh", "9800000104", "vikram.s@outlook.com", "Thane",
     {"party_date": "Christmas Eve", "number_of_kids": "25"}, "Weekend Offer", "Christmas Party Offer",
     "facebook", ("REPLIED", "BOOKED"), 1),
    ("Sneha Kulkarni", "9800000105", "sneha.k@gmail.com", "Pune",
     {"party_date": "January", "number_of_kids": "40"}, "Birthday Parties - Nov", "Party Packages Reel",
     "facebook", ("REPLIED", "NOT_INTERESTED"), None),
]


def seed():
    lines = []
    boss = AdminUser.query.filter_by(role="super_admin", active=True).order_by(AdminUser.id).first()
    firms = Firm.query.filter_by(active=True).order_by(Firm.id).all()
    for name, phone, email, city, answers, campaign, ad, platform, state, branch in SAMPLES:
        if Lead.query.filter_by(email=email).first() is not None:
            lines.append(f"skipped {name}: already there")
            continue
        lead = service.add_test_lead(name=name, phone=phone, email=email, city=city, answers=answers,
                                     campaign=campaign, ad=ad, form="Birthday Party Enquiry", platform=platform)
        if branch is not None and branch < len(firms) and boss is not None:
            manager = next((m for b in service.managers_by_branch() if b["id"] == firms[branch].id
                            for m in b["managers"]), None)
            service.assign(lead, boss, firms[branch].id, manager["id"] if manager else None)
        status, outcome = state
        if status != "NOT_REPLIED":
            service.set_reply(lead, boss, status=status, outcome=outcome, note="Sample reply")
        lines.append(f"{name}: {lead.status}" + (f" ({lead.outcome})" if lead.outcome else "")
                     + (f" at {lead.firm.name}" if lead.firm else ""))
    return lines


# ── Generated sample set ────────────────────────────────────────────────

FIRST = ["Aarav", "Priya", "Rohan", "Sneha", "Vikram", "Ananya", "Kavya", "Arjun", "Meera", "Ishaan", "Pooja",
         "Rahul", "Neha", "Siddharth", "Divya", "Karan", "Riya", "Aditya", "Shruti", "Nikhil", "Tanvi", "Manish",
         "Aisha", "Farhan", "Lakshmi", "Gaurav", "Swati", "Harsh"]
LAST = ["Sharma", "Patel", "Iyer", "Kulkarni", "Deshmukh", "Nair", "Joshi", "Mehta", "Reddy", "Singh", "Gupta",
        "Shaikh", "Pillai", "Bhat", "Kapoor", "Chavan", "Rao", "Menon"]
CITIES = ["Pune", "Mumbai", "Thane", "Navi Mumbai", "Andheri", "Powai", "Kharadi", "Wakad", "Baner", "Borivali"]
CAMPAIGNS = [("Birthday Party Offer – Nov", "Party Packages Reel", "Birthday Party Enquiry"),
             ("Weekend Play Pass", "Weekend Fun Carousel", "Play Pass Enquiry"),
             ("School Holiday Special", "Holiday Camp Video", "Holiday Special Enquiry"),
             ("Christmas Parties 2026", "Christmas Party Offer", "Birthday Party Enquiry")]
DATES = ["This Saturday", "Next Sunday", "12 December", "Christmas week", "Any weekend in December", "Not sure yet"]
WA_TEXTS = ["Hi, I saw your ad, what is the price for a birthday party for 15 kids?",
            "Hello, is the play area open on Sunday? What are the timings?",
            "Hi, do you have a party package for 20 kids, age 5?",
            "I want to know the weekend play pass price for 2 kids",
            "Hi! Do you have any offer for the school holidays?\nCity: Pune",
            "Hello, can we book a private party room for my daughter's 6th birthday? Email me at {email}",
            "What is the cost per child for 2 hours?"]
WA_FOLLOW_UPS = ["Also, is food included?", "We are around 18 kids and 10 adults.", "Is parking available?"]
REPLY_NOTES = ["Called, sent the party menu on WhatsApp.", "Shared the price list, she will confirm by Friday.",
               "Replied on WhatsApp with the weekend timings.", "Spoke to the father, sent the package details."]
EPOCH = datetime(1970, 1, 1)


def _fake_phone(rng):
    """98000xxxxx: clearly made up, still a valid-looking 10-digit mobile."""
    return f"98000{rng.randint(10000, 99999)}"


def _restamp(lead, at):
    """Moves the latest history entry (and the reply time) to ``at``, so a
    sample's history reads naturally instead of all happening just now."""
    row = LeadStatusHistory.query.filter_by(lead_id=lead.id).order_by(LeadStatusHistory.id.desc()).first()
    if row is not None:
        row.changed_at = at
    if lead.status == "REPLIED" and lead.replied_at:
        lead.replied_at = at
    db.session.commit()


def _whatsapp_sample(rng, name, phone, email, received, campaign, ad, platform):
    text = rng.choice(WA_TEXTS).replace("{email}", email or "my.mail@example.com")
    stamp = int((received - EPOCH).total_seconds())
    message = {"from": f"91{phone}", "id": f"wamid.SAMPLE{uuid.uuid4().hex[:20]}", "timestamp": str(stamp),
               "type": "text", "text": {"body": text}}
    if rng.random() < 0.7:   # most came from a click-to-WhatsApp ad
        message["referral"] = {"source_type": "ad", "source_id": f"1202{rng.randint(10000000, 99999999)}",
                               "headline": ad, "body": campaign, "source_url": f"https://www.{platform}.com/ads/sample"}
    lead, _ = whatsapp.save_message(message, name)
    if lead is None:
        return None
    if rng.random() < 0.4:   # they wrote again
        whatsapp.save_message({"from": f"91{phone}", "id": f"wamid.SAMPLE{uuid.uuid4().hex[:20]}", "type": "text",
                               "timestamp": str(stamp + rng.randint(60, 3600)),
                               "text": {"body": rng.choice(WA_FOLLOW_UPS)}}, name)
    lead.is_test = True
    if "referral" in message:
        lead.campaign_name = campaign
    db.session.commit()
    return lead


def _form_sample(rng, name, phone, email, city, received, campaign, ad, form, platform):
    field_data = [{"name": "full_name", "values": [name]}, {"name": "phone_number", "values": [f"+91{phone}"]},
                  {"name": "city", "values": [city]},
                  {"name": "childs_age", "values": [f"{rng.randint(2, 11)} years"]},
                  {"name": "preferred_date", "values": [rng.choice(DATES)]},
                  {"name": "number_of_kids", "values": [str(rng.choice([8, 10, 12, 15, 20, 25, 30]))]}]
    if email:
        field_data.append({"name": "email", "values": [email]})
    raw = {"id": f"SAMPLE-{uuid.uuid4().hex[:16]}", "field_data": field_data, "campaign_name": campaign,
           "ad_name": ad, "adset_name": f"{city} parents 25-45", "platform": platform,
           "form_id": "SAMPLE-FORM", "form_name": form}
    lead, created = service.save_lead(raw, is_test=True, form_name=form, note="Sample lead form", submitted_at=received)
    if not created:
        return None
    bus.emit(LeadCreated(lead_id=lead.id))
    return lead


def generate_samples(admin=None, count=25, rng=None):
    """About ``count`` sample leads. Returns how many were made."""
    rng = rng or random.Random()
    admin = admin or AdminUser.query.filter_by(role="super_admin", active=True).order_by(AdminUser.id).first()
    firms = Firm.query.filter_by(active=True).order_by(Firm.id).all()
    now = datetime.utcnow()
    made = 0
    for _ in range(max(1, min(int(count), 100))):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        name, phone = f"{first} {last}", _fake_phone(rng)
        email = f"{first.lower()}.{last.lower()}{rng.randint(1, 99)}@example.com" if rng.random() < 0.6 else ""
        city = rng.choice(CITIES)
        received = now - timedelta(days=rng.uniform(0.02, 14))
        campaign, ad, form = rng.choice(CAMPAIGNS)
        platform = rng.choice(["facebook", "instagram"])
        if rng.random() < 0.3:
            lead = _whatsapp_sample(rng, name, phone, email, received, campaign, ad, platform)
        else:
            lead = _form_sample(rng, name, phone, email, city, received, campaign, ad, form, platform)
        if lead is None:
            continue
        _restamp(lead, received)
        made += 1
        if admin is None:
            continue
        if firms and rng.random() < 0.65:   # about a third stay with the Admin, not sent yet
            service.assign(lead, admin, rng.choice(firms).id)
            _restamp(lead, received)
        roll = rng.random()
        if roll < 0.45:
            continue   # nobody has replied yet
        replier = lead.manager or admin
        step = min(received + timedelta(minutes=rng.randint(10, 600)), now)
        service.set_reply(lead, replier, status="REPLIED", note=rng.choice(REPLY_NOTES))
        _restamp(lead, step)
        if roll > 0.62:
            outcome = "BOOKED" if roll > 0.8 else "NOT_INTERESTED"
            note = "Booked the party." if outcome == "BOOKED" else "Not interested: the date does not suit them."
            service.set_reply(lead, replier, outcome=outcome, note=note)
            _restamp(lead, min(step + timedelta(hours=rng.randint(2, 48)), now))
    return made


def remove_samples():
    """Deletes every sample / test lead (is_test) and its history. Returns how many."""
    ids = [row[0] for row in db.session.query(Lead.id).filter(Lead.is_test.is_(True)).all()]
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        LeadStatusHistory.query.filter(LeadStatusHistory.lead_id.in_(chunk)).delete(synchronize_session=False)
        Lead.query.filter(Lead.id.in_(chunk)).delete(synchronize_session=False)
    db.session.commit()
    return len(ids)
