"""Sample leads for the demo: ``flask seed-leads`` (MOCK_META_LEADS only).

Made through the same path as "Add test lead", then moved along with the same
actions the page uses. Run it again and nothing is added twice.
"""
from ...lead_models import Lead
from ...models import AdminUser, Firm
from . import service

SAMPLES = [
    # (name, phone, email, city, answers, campaign, ad, platform, status, branch index)
    ("Rahul Sharma", "+919800000101", "rahul.sharma@gmail.com", "Andheri",
     {"party_date": "12 December", "number_of_kids": "15"}, "Birthday Parties - Nov", "Party Packages Reel",
     "instagram", "NEW", None),
    ("Priya Nair", "9800000102", "priya.nair@yahoo.com", "Powai",
     {"party_date": "Next month", "number_of_kids": "10-12"}, "Birthday Parties - Nov", "Party Packages Reel",
     "facebook", "CONTACTED", 0),
    ("Ananya Iyer", "9820011223", "ananya.iyer@gmail.com", "Bandra",
     {"party_date": "Sunday 21st", "number_of_kids": "20", "theme": "Unicorn"}, "Weekend Offer",
     "Unicorn Theme Carousel", "instagram", "QUOTED", 0),
    ("Vikram Singh", "9800000104", "vikram.s@outlook.com", "Thane",
     {"party_date": "Christmas Eve", "number_of_kids": "25"}, "Weekend Offer", "Christmas Party Offer",
     "facebook", "BOOKED", 1),
    ("Sneha Kulkarni", "9800000105", "sneha.k@gmail.com", "Pune",
     {"party_date": "January", "number_of_kids": "40"}, "Birthday Parties - Nov", "Party Packages Reel",
     "facebook", "LOST", None),
]


def seed():
    lines = []
    boss = AdminUser.query.filter_by(role="super_admin", active=True).order_by(AdminUser.id).first()
    firms = Firm.query.filter_by(active=True).order_by(Firm.id).all()
    for name, phone, email, city, answers, campaign, ad, platform, status, branch in SAMPLES:
        if Lead.query.filter_by(email=email).first() is not None:
            lines.append(f"skipped {name}: already there")
            continue
        lead = service.add_test_lead(name=name, phone=phone, email=email, city=city, answers=answers,
                                     campaign=campaign, ad=ad, form="Birthday Party Enquiry", platform=platform)
        if branch is not None and branch < len(firms) and boss is not None:
            manager = next((m for b in service.managers_by_branch() if b["id"] == firms[branch].id
                            for m in b["managers"]), None)
            service.assign(lead, boss, firms[branch].id, manager["id"] if manager else None)
        if status != "NEW":
            service.change_status(lead, boss, status)
        lines.append(f"{name}: {lead.status}" + (f" at {lead.firm.name}" if lead.firm else ""))
    return lines
