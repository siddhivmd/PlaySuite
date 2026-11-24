"""The "Simulate a lead" menu on Birthday Enquiries: one click, one
realistic lead from a chosen source, until the real Meta, Google Ads and
agency accounts are connected.

Every item builds a fresh webhook body in that platform's exact format and
hands it to the same processor the real webhook calls once the signature
(or key) is checked:

    WhatsApp, agency text, agency Excel -> services.periskope_inbound.handle
    Facebook / Instagram lead form,
    Messenger, Instagram DM            -> services.meta_leads.process
    Google Ads lead form               -> POST /webhooks/google-leads, sent by
                                          the browser itself (sample_google_payload)

What the real flow would fetch from the platform (form answers and names,
profile names, the Excel file) is put in services.lead_sim_data first, where
meta_graph and agency look for it while the simulator is allowed. Nothing
downstream knows a lead was simulated, except by its id: every simulated id
starts with "sim-" (Google's sample leads with "sample-"), which is how
``clear`` finds them -- and only them.

Content is Funkey Monkey's: birthday parties (date, children, the child's
age, a theme), weekend play passes and play-session prices, Indian names and
+91 mobiles, and the branches from this installation's own Firms.
"""
import io
import json
import os
import random
import uuid
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func, or_

from ..enquiry_models import (
    SOURCE_LABELS, BirthdayEnquiry, EnquiryActivity, EnquiryNotification, WaContact, WaMessage,
)
from ..extensions import db
from ..models import Firm
from . import agency
from . import enquiries as enq
from . import fm_common as fm
from . import google_leads
from . import lead_sim_data
from . import meta_leads
from . import periskope
from . import periskope_inbound

PREFIX = "sim-"

# Menu items: kind -> (source, label). The order is the menu's.
KINDS = {
    "whatsapp": ("whatsapp", "WhatsApp message"),
    "facebook_form": ("facebook_form", "Facebook lead form"),
    "instagram_form": ("instagram_form", "Instagram lead form"),
    "messenger": ("messenger", "Messenger chat"),
    "instagram_dm": ("instagram_dm", "Instagram DM"),
    "google_form": ("google_form", "Google Ads lead form"),
    "agency_text": ("agency", "Agency message"),
    "agency_excel": ("agency", "Agency Excel file"),
}
# Sent by the browser to /webhooks/google-leads, as Google would.
BROWSER_KINDS = ("google_form",)

# The ids clear() removes: simulated messages and leads, and Google's sample leads.
SIMULATED_ID_PATTERNS = (PREFIX + "%", "leadgen:" + PREFIX + "%", "google:" + google_leads.SAMPLE_PREFIX + "%")

FIRST_NAMES = ("Aarav", "Vivaan", "Aditya", "Ishaan", "Reyansh", "Priya", "Ananya", "Diya", "Saanvi", "Aadhya",
               "Kavya", "Rohan", "Sneha", "Neha", "Pooja", "Rahul", "Vikram", "Meera", "Arjun", "Riya", "Tanvi",
               "Nikhil", "Shruti", "Sahil", "Gauri", "Omkar")
LAST_NAMES = ("Patil", "Deshmukh", "Kulkarni", "Joshi", "Shinde", "Pawar", "Jadhav", "More", "Sharma", "Mehta",
              "Chavan", "Bhosale", "Iyer", "Nair", "Reddy", "Gupta", "Agarwal", "Kapoor", "Wagh", "Gaikwad")
MOBILE_STARTS = ("98", "97", "96", "93", "90", "88", "82", "79", "70")
THEMES = ("Jungle Safari", "Superheroes", "Princess", "Unicorn", "Space Adventure", "Under the Sea",
          "Cars & Racing", "Cocomelon", "Minecraft", "Frozen")
PLAY_TIMES = ("1 hour", "2 hours", "3 hours")
DAYS = ("Saturday", "Sunday")
AGENCIES = {"919900000001": "PartyWala Agency", "919900000002": "Happy Events Co."}

FORMS = (
    {"id": "sim-form-birthday", "name": "Birthday Party Enquiry", "campaign": "Birthday Parties – Leads",
     "ads": ("Reel – Jungle Safari Party", "Carousel – Party Rooms", "Video – Happy Birthday Moments"),
     "kind": "birthday"},
    {"id": "sim-form-birthday-weekend", "name": "Birthday Party – Weekend Special",
     "campaign": "Weekend Birthday Packages – Leads", "ads": ("Image – Weekend Party Offer", "Reel – Party Games"),
     "kind": "birthday"},
    {"id": "sim-form-play-pass", "name": "Weekend Play Pass", "campaign": "Weekend Play Pass – Leads",
     "ads": ("Image – Weekend Fun", "Reel – Trampoline Zone", "Carousel – Soft Play"), "kind": "play_pass"},
)
AUDIENCES = ("Parents 25-45 – 10 km", "Parents of kids 3-12", "Lookalike – Party customers")

CHATS = (
    "Hi! We would like to book a birthday party for my {age}-year-old at {branch} on {date}. Around {kids} kids. "
    "What packages do you have?",
    "Hello, do you have a {theme} theme for birthday parties? It is for {kids} children, age {age}.",
    "What is the price for a {play} play session for {few} kids this weekend at {branch}?",
    "Hi, is the weekend play pass available on {day}? We are {few} kids. What does it cost?",
    "Can we book the party room on {date} for about {kids} kids? We need food and return gifts too.",
    "Hi, my child turns {age} next month. Please share your birthday party packages and prices.",
    "Do you have a slot on {date} for a {theme} birthday party? About {kids} kids.",
)


# ── Content ───────────────────────────────────────────────────────────────

def _branches():
    names = [name for (name,) in db.session.query(Firm.name).filter(Firm.active.is_(True)).order_by(Firm.id)]
    return names or ["Funkey Monkey"]


def _mobile():
    return "91" + random.choice(MOBILE_STARTS) + f"{random.randint(0, 99_999_999):08d}"


def _person():
    first, last = random.choice(FIRST_NAMES), random.choice(LAST_NAMES)
    party_day = fm.ist_today() + timedelta(days=random.randint(7, 60))
    return {
        "first": first, "last": last, "name": f"{first} {last}", "phone": _mobile(),
        "email": f"{first}.{last}{random.randint(1, 99)}@gmail.com".lower(),
        "branch": random.choice(_branches()), "date": party_day, "kids": random.randint(10, 35),
        "few": random.randint(1, 4), "age": random.randint(3, 12), "theme": random.choice(THEMES),
        "play": random.choice(PLAY_TIMES), "day": random.choice(DAYS),
    }


def _date_text(day):
    return f"{day.day} {day.strftime('%b %Y')}"


def _chat_text(p):
    return random.choice(CHATS).format(age=p["age"], branch=p["branch"], date=_date_text(p["date"]), kids=p["kids"],
                                       theme=p["theme"], play=p["play"], few=p["few"], day=p["day"])


def _sim_id():
    return PREFIX + uuid.uuid4().hex


def _iso_now():
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ── Periskope (WhatsApp: customers and agencies) ──────────────────────────

def _periskope_payload(phone, message_id, body="", message_type="chat", media=None):
    """A Periskope message.created body for this server's workspace and
    business number (so PERISKOPE_ORG_ID / PERISKOPE_PHONE filters pass)."""
    cfg = current_app.config
    org_id = str(cfg.get("PERISKOPE_ORG_ID") or "").strip() or "sim-org"
    org_phone = periskope.digits(cfg.get("PERISKOPE_PHONE")) or "919800011111"
    now = _iso_now()
    data = {
        "message_id": message_id, "org_id": org_id, "org_phone": org_phone, "chat_id": f"{phone}@c.us",
        "sender_phone": phone, "from_me": False, "message_type": message_type, "body": body, "timestamp": now,
        "is_deleted": False, "ack": 1,
    }
    if media:
        data["media"] = media
    return {"event_type": "message.created", "org_id": org_id, "timestamp": now, "data": data}


def _agency_sender():
    """(number, name): a configured agency number, else one of the
    simulator's own, which counts as an agency for this request only."""
    configured = {phone: name for phone, name in agency.agency_numbers().items()}
    if configured:
        phone = random.choice(list(configured))
        return phone, configured[phone] or random.choice(list(AGENCIES.values()))
    lead_sim_data.put_agencies(AGENCIES)
    phone = random.choice(list(AGENCIES))
    return phone, AGENCIES[phone]


def _agency_text(agency_name):
    a, b = _person(), _person()
    local_a, local_b = a["phone"][2:], b["phone"][2:]
    return (
        f"New party leads from {agency_name}:\n"
        f"1) Name: {a['name']}, Phone: {local_a[:5]} {local_a[5:]}, Branch: {a['branch']}, Kids: {a['kids']}, "
        f"Date: {a['date'].strftime('%d/%m/%Y')}\n"
        f"2) Name: {b['name']}\n"
        f"Mobile: +91 {local_b}\n"
        f"Kids: {b['kids']}\n"
        f"Theme: {b['theme']}\n"
        "Please call them today about their birthday party bookings."
    )


def _agency_sheet(rows):
    """A real .xlsx: a header row and one lead per row, the mobile numbers
    written the different ways agencies type them."""
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Leads"
    sheet.append(["Customer Name", "Mobile", "Branch", "Party Date", "No. of Kids", "Child's Age", "Theme"])
    for n in range(rows):
        p = _person()
        local = p["phone"][2:]
        mobile = (f"+91 {local[:5]} {local[5:]}", int(local), local)[n % 3]
        sheet.append([p["name"], mobile, p["branch"], p["date"], p["kids"], p["age"], p["theme"]])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# ── Meta ──────────────────────────────────────────────────────────────────

def _lead_form_payload(platform):
    form = random.choice(FORMS)
    p = _person()
    leadgen_id = _sim_id()
    ad_id = str(random.randint(120_000_000_000_000, 129_999_999_999_999))
    if platform == "ig":
        name = [{"name": "first_name", "values": [p["first"]]}, {"name": "last_name", "values": [p["last"]]}]
    else:
        name = [{"name": "full_name", "values": [p["name"]]}]
    fields = name + [
        {"name": "phone_number", "values": ["+" + p["phone"]]},
        {"name": "email", "values": [p["email"]]},
        {"name": "which_branch_would_you_like?", "values": [p["branch"]]},
    ]
    if form["kind"] == "birthday":
        fields += [
            {"name": "preferred_party_date", "values": [p["date"].strftime(random.choice(("%Y-%m-%d", "%d/%m/%Y")))]},
            {"name": "number_of_kids", "values": [str(p["kids"])]},
            {"name": "child's_age", "values": [str(p["age"])]},
            {"name": "party_theme", "values": [p["theme"]]},
        ]
    else:
        fields += [
            {"name": "number_of_kids", "values": [str(p["few"])]},
            {"name": "preferred_day", "values": [p["day"]]},
            {"name": "play_time", "values": [p["play"]]},
        ]
    lead_sim_data.put_graph(form["id"], {"id": form["id"], "name": form["name"]})
    lead_sim_data.put_graph(leadgen_id, {
        "id": leadgen_id, "created_time": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S+0000"),
        "ad_id": ad_id, "ad_name": random.choice(form["ads"]), "adset_name": random.choice(AUDIENCES),
        "campaign_name": form["campaign"], "form_id": form["id"], "platform": platform, "is_organic": False,
        "field_data": fields,
    })
    now = int(datetime.utcnow().timestamp())
    return {"object": "page", "entry": [{
        "id": "PAGE_ID_SIM", "time": now,
        "changes": [{"field": "leadgen", "value": {
            "leadgen_id": leadgen_id, "page_id": "PAGE_ID_SIM", "form_id": form["id"], "ad_id": ad_id,
            "adgroup_id": str(random.randint(120_000_000_000_000, 129_999_999_999_999)), "created_time": now,
        }}],
    }]}


def _messaging_payload(obj, account_id, profile):
    p = _person()
    sender = PREFIX + str(random.randint(10**15, 10**16 - 1))
    lead_sim_data.put_graph(sender, profile(p, sender))
    ms = int(datetime.utcnow().timestamp() * 1000)
    return {"object": obj, "entry": [{
        "id": account_id, "time": ms,
        "messaging": [{
            "sender": {"id": sender}, "recipient": {"id": account_id}, "timestamp": ms,
            "message": {"mid": _sim_id(), "text": _chat_text(p)},
        }],
    }]}


# ── Google Ads ────────────────────────────────────────────────────────────

GOOGLE_CAMPAIGN_ID = 21987654321
GOOGLE_FORM_ID = 40123456789


def sample_google_payload():
    """A Google Ads lead form webhook body in Google's exact shape, with this
    server's GOOGLE_LEAD_KEY (blank where none is set)."""
    p = _person()
    return {
        "lead_id": google_leads.SAMPLE_PREFIX + uuid.uuid4().hex,
        "user_column_data": [
            {"column_name": "Full Name", "string_value": p["name"], "column_id": "FULL_NAME"},
            {"column_name": "User Phone", "string_value": "+" + p["phone"], "column_id": "PHONE_NUMBER"},
            {"column_name": "User Email", "string_value": p["email"], "column_id": "EMAIL"},
            {"column_name": "Preferred branch", "string_value": p["branch"], "column_id": "PREFERRED_BRANCH"},
            {"column_name": "Party date", "string_value": p["date"].isoformat(), "column_id": "PARTY_DATE"},
            {"column_name": "Number of kids", "string_value": str(p["kids"]), "column_id": "NUMBER_OF_KIDS"},
            {"column_name": "Child's age", "string_value": str(p["age"]), "column_id": "CHILD_AGE"},
        ],
        "api_version": "1.0",
        "form_id": GOOGLE_FORM_ID,
        "campaign_id": GOOGLE_CAMPAIGN_ID,
        "google_key": str(current_app.config.get("GOOGLE_LEAD_KEY") or ""),
        "is_test": False,
        "gcl_id": uuid.uuid4().hex + uuid.uuid4().hex,
        "adgroup_id": GOOGLE_CAMPAIGN_ID + 1000 + random.randint(1, 9),
        "creative_id": 700_000_000_000 + random.randint(1000, 9999),
        "lead_submit_time": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ── Run ───────────────────────────────────────────────────────────────────

def run(kind):
    """Simulates one delivery of ``kind`` through the real pipeline.
    Returns (enquiry ids it filed into, in order)."""
    if kind == "whatsapp":
        p = _person()
        return periskope_inbound.handle(_periskope_payload(p["phone"], _sim_id(), _chat_text(p))).enquiry_ids
    if kind in ("facebook_form", "instagram_form"):
        results = meta_leads.process(_lead_form_payload("ig" if kind == "instagram_form" else "fb"))
    elif kind == "messenger":
        results = meta_leads.process(_messaging_payload(
            "page", "PAGE_ID_SIM", lambda p, sid: {"id": sid, "first_name": p["first"], "last_name": p["last"]}))
    elif kind == "instagram_dm":
        results = meta_leads.process(_messaging_payload(
            "instagram", "IG_ACCOUNT_SIM",
            lambda p, sid: {"id": sid, "name": p["name"], "username": f"{p['first']}.{p['last']}".lower()}))
    elif kind == "google_form":
        results = [google_leads.process(sample_google_payload())]
    elif kind == "agency_text":
        phone, name = _agency_sender()
        return periskope_inbound.handle(_periskope_payload(phone, _sim_id(), _agency_text(name))).enquiry_ids
    elif kind == "agency_excel":
        phone, _name = _agency_sender()
        media_id = PREFIX + "media-" + uuid.uuid4().hex[:12]
        filename = f"party-leads-{fm.ist_today().strftime('%d-%b')}.xlsx"
        url = f"https://media.simulated.invalid/{media_id}/{filename}"
        content = _agency_sheet(random.randint(2, 4))
        lead_sim_data.put_media(url, content)
        media = {"path": url, "mimetype": agency.XLSX_MIME, "filename": filename, "size": len(content)}
        payload = _periskope_payload(phone, _sim_id(), "Party leads for this week", "document", media)
        return periskope_inbound.handle(payload).enquiry_ids
    else:
        raise KeyError(kind)
    ids = [r.enquiry_id for r in results if r.enquiry_id is not None]
    return list(dict.fromkeys(ids))


def describe(enquiry):
    """How the success message names the lead: the person's name, else
    their number, else the source."""
    if enquiry is None:
        return None
    name = enq.display_name(enquiry)
    if name:
        return name
    contact = enquiry.contact
    if contact is not None and contact.has_phone:
        return enq.display_phone(contact.phone)
    return enquiry.agency_name or SOURCE_LABELS.get(enquiry.source or "whatsapp", "Lead")


# ── Clear ─────────────────────────────────────────────────────────────────

def _simulated(column):
    return or_(*[column.like(pattern) for pattern in SIMULATED_ID_PATTERNS])


def clear():
    """Deletes simulated data only: enquiries opened by a simulated lead or
    message (and older ones whose every message was simulated), simulated
    messages wherever they were filed, their activity and notifications, the
    contacts left with nothing, and their stored files. A real enquiry that
    had a simulated lead added keeps everything else; a real message is
    never deleted. Returns (enquiries removed, messages removed)."""
    sim_messages = WaMessage.query.filter(_simulated(WaMessage.periskope_message_id)).all()
    enquiry_ids = {e_id for (e_id,) in db.session.query(BirthdayEnquiry.id).filter(
        _simulated(BirthdayEnquiry.external_id))}
    # Older enquiries (before external_id) opened by the typed test message.
    touched = {m.enquiry_id for m in sim_messages if m.enquiry_id is not None} - enquiry_ids
    if touched:
        real_counts = dict(db.session.query(WaMessage.enquiry_id, func.count(WaMessage.id)).filter(
            WaMessage.enquiry_id.in_(touched), ~_simulated(WaMessage.periskope_message_id),
            WaMessage.periskope_message_id.isnot(None)).group_by(WaMessage.enquiry_id))
        for e_id in touched:
            enquiry = db.session.get(BirthdayEnquiry, e_id)
            if enquiry is not None and enquiry.external_id is None and not real_counts.get(e_id):
                enquiry_ids.add(e_id)

    contact_ids = {m.contact_id for m in sim_messages}
    files = {m.stored_file for m in sim_messages if m.stored_file}
    message_ids = {m.id for m in sim_messages}
    survivors = {m.enquiry_id for m in sim_messages if m.enquiry_id is not None} - enquiry_ids
    if enquiry_ids:
        ids = list(enquiry_ids)
        contact_ids |= {c for (c,) in db.session.query(BirthdayEnquiry.contact_id).filter(BirthdayEnquiry.id.in_(ids))}
        # A real message filed on a simulated enquiry is kept, unfiled.
        WaMessage.query.filter(WaMessage.enquiry_id.in_(ids), ~WaMessage.id.in_(message_ids or [0])).update(
            {WaMessage.enquiry_id: None}, synchronize_session=False)
    if message_ids:
        WaMessage.query.filter(WaMessage.id.in_(list(message_ids))).delete(synchronize_session=False)
    removed = 0
    if enquiry_ids:
        ids = list(enquiry_ids)
        EnquiryActivity.query.filter(EnquiryActivity.enquiry_id.in_(ids)).delete(synchronize_session=False)
        EnquiryNotification.query.filter(EnquiryNotification.enquiry_id.in_(ids)).delete(synchronize_session=False)
        removed = BirthdayEnquiry.query.filter(BirthdayEnquiry.id.in_(ids)).delete(synchronize_session=False)
    # Real enquiries that only lost a simulated lead: their latest times again.
    for e_id in survivors:
        enquiry = db.session.get(BirthdayEnquiry, e_id)
        if enquiry is None:
            continue
        times = db.session.query(func.max(WaMessage.sent_at)).filter(WaMessage.enquiry_id == e_id).scalar()
        inbound = db.session.query(func.max(WaMessage.sent_at)).filter(
            WaMessage.enquiry_id == e_id, WaMessage.direction == "in").scalar()
        enquiry.last_message_at = times
        enquiry.last_inbound_at = inbound
    # Contacts nothing refers to any more.
    for contact_id in contact_ids:
        in_use = (db.session.query(BirthdayEnquiry.id).filter(BirthdayEnquiry.contact_id == contact_id).first()
                  or db.session.query(WaMessage.id).filter(WaMessage.contact_id == contact_id).first())
        if not in_use:
            WaContact.query.filter(WaContact.id == contact_id).delete(synchronize_session=False)
    db.session.commit()
    for relative in files:
        still_used = db.session.query(WaMessage.id).filter(WaMessage.stored_file == relative).first()
        if not still_used:
            _remove_file(relative)
    return removed, len(message_ids)


def _remove_file(relative):
    path = agency.stored_path(relative)
    if not path:
        return
    try:
        if os.path.isfile(path):
            os.remove(path)
        folder = os.path.dirname(path)
        if os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
    except OSError:
        pass


def browser_payload():
    """What the Google item hands the browser: the webhook's address and a
    sample body as JSON text (the browser would round int64 ids)."""
    payload = sample_google_payload()
    return payload["lead_id"], json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
