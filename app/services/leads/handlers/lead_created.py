"""lead.created: a new card, and a pop-up, on the Admins' Leads page."""
from ....extensions import db
from ....lead_models import Lead
from ..events import LeadCreated
from ..realtime import push_lead


def handle(event: LeadCreated):
    lead = db.session.get(Lead, event.lead_id)
    if lead is not None:
        push_lead("lead:created", lead)
