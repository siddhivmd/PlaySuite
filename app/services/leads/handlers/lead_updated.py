"""lead.updated: details edited or the lead opened -- every open page catches up."""
from ....extensions import db
from ....lead_models import Lead
from ..events import LeadUpdated
from ..realtime import push_lead


def handle(event: LeadUpdated):
    lead = db.session.get(Lead, event.lead_id)
    if lead is not None:
        push_lead("lead:updated", lead)
