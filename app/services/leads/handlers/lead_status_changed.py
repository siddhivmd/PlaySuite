"""lead.status_changed: write the history (reply status, outcome, note) and
update every open page."""
from ....extensions import db
from ....lead_models import Lead, LeadStatusHistory
from ..events import LeadStatusChanged
from ..realtime import push_lead


def handle(event: LeadStatusChanged):
    lead = db.session.get(Lead, event.lead_id)
    if lead is None:
        return
    row = LeadStatusHistory(lead_id=lead.id, from_status=event.from_status, to_status=event.to_status,
                            from_outcome=event.from_outcome, to_outcome=event.to_outcome,
                            changed_by_user_id=event.by_user_id, note=event.note or "")
    db.session.add(row)
    db.session.commit()
    push_lead("lead:status_changed", lead, {"history": row.to_dict()})
