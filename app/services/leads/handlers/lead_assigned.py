"""lead.assigned: the lead appears on the centre's page, and the Centre
Manager(s) get an in-app pop-up (never WhatsApp). The sidebar's "Meta AI Ads"
badge (GET /api/leads/count) keeps showing it until someone replies."""
from ....extensions import db
from ....lead_models import Lead
from ....models import AdminUser
from ..events import LeadAssigned
from ..realtime import push, push_lead


def handle(event: LeadAssigned):
    lead = db.session.get(Lead, event.lead_id)
    if lead is None:
        return
    push_lead("lead:assigned", lead)
    # The chosen manager, and any other active manager of the centre.
    ids = {m.id for m in AdminUser.query.filter_by(firm_id=event.firm_id, role="manager", active=True).all()}
    if event.manager_id:
        ids.add(event.manager_id)
    ids.discard(event.by_user_id)
    if ids:
        push("lead:for_you", {"lead": lead.to_dict()}, [f"user:{i}" for i in sorted(ids)])
