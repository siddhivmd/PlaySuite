"""lead.assigned: the lead appears on the branch's board, and the manager it
was given to gets a pop-up (in the app only)."""
from ....extensions import db
from ....lead_models import Lead
from ..events import LeadAssigned
from ..realtime import push, push_lead


def handle(event: LeadAssigned):
    lead = db.session.get(Lead, event.lead_id)
    if lead is None:
        return
    push_lead("lead:assigned", lead)
    if event.manager_id:
        push("lead:for_you", {"lead": lead.to_dict()}, [f"user:{event.manager_id}"])
