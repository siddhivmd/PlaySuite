"""The events of the Leads flow, one typed class each.

Each has a ``name`` (the event's wire name, "lead.received") and only plain
values, so an event can later go on a queue (Redis/RQ, BullMQ-style) without
change. Handlers load what they need by id.
"""
from dataclasses import dataclass
from typing import ClassVar, Optional


@dataclass(frozen=True)
class Event:
    name: ClassVar[str] = "event"


@dataclass(frozen=True)
class LeadReceived(Event):
    """Meta's webhook says a form was filled in; the lead still has to be fetched."""
    name: ClassVar[str] = "lead.received"
    leadgen_id: str
    page_id: str = ""
    form_id: str = ""
    ad_id: str = ""


@dataclass(frozen=True)
class LeadCreated(Event):
    name: ClassVar[str] = "lead.created"
    lead_id: int


@dataclass(frozen=True)
class LeadAssigned(Event):
    name: ClassVar[str] = "lead.assigned"
    lead_id: int
    firm_id: int
    manager_id: Optional[int]
    by_user_id: Optional[int]


@dataclass(frozen=True)
class LeadStatusChanged(Event):
    name: ClassVar[str] = "lead.status_changed"
    lead_id: int
    from_status: Optional[str]
    to_status: str
    by_user_id: Optional[int]
    note: str = ""
    from_outcome: Optional[str] = None
    to_outcome: Optional[str] = None


@dataclass(frozen=True)
class LeadUpdated(Event):
    """Details edited, or the lead opened for the first time."""
    name: ClassVar[str] = "lead.updated"
    lead_id: int
