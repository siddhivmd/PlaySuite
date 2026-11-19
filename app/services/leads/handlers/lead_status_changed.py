"""lead.status_changed: write the status history and move the card."""
from ....extensions import db
from ....lead_models import Lead, LeadStatusHistory
from ..events import LeadStatusChanged
from ..realtime import push_lead


def handle(event: LeadStatusChanged):
    lead = db.session.get(Lead, event.lead_id)
    if lead is None:
        return
    row = LeadStatusHistory(lead_id=lead.id, from_status=event.from_status, to_status=event.to_status,
                            changed_by_user_id=event.by_user_id, note=event.note or "")
    db.session.add(row)
    db.session.commit()
    push_lead("lead:status_changed", lead, {"history": row.to_dict()})
