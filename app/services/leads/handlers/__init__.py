"""Wires each event to its handler (one file per event)."""
from ..bus import bus
from ..events import LeadAssigned, LeadCreated, LeadReceived, LeadStatusChanged, LeadUpdated
from . import lead_assigned, lead_created, lead_received, lead_status_changed, lead_updated


def register(target=bus):
    target.subscribe(LeadReceived, lead_received.handle)
    target.subscribe(LeadCreated, lead_created.handle)
    target.subscribe(LeadAssigned, lead_assigned.handle)
    target.subscribe(LeadStatusChanged, lead_status_changed.handle)
    target.subscribe(LeadUpdated, lead_updated.handle)
