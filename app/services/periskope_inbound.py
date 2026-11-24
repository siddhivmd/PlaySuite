"""One Periskope ``message.created`` event, once its signature is checked:
what POST /webhooks/periskope does with it, and what the lead simulator's
WhatsApp and agency items hand to it.

A customer's message goes to the inbox exactly as before
(services.enquiries.ingest). The one addition: a message *from* one of the
AGENCY_NUMBERS is an agency passing leads on, and services.agency turns it
into one enquiry per person instead.
"""
from dataclasses import dataclass, field

from . import agency
from . import enquiries as enq
from . import periskope


@dataclass
class InboundResult:
    """What became of the event: the customer-inbox result (created,
    attached, duplicate, matched_reply, stored, ignored), or "agency"."""
    result: str
    reason: str | None = None
    enquiry_ids: list = field(default_factory=list)


def handle(payload):
    message, reason = periskope.parse_event(payload)
    if message is None:
        return InboundResult("ignored", reason)
    if not message.from_me and agency.is_agency(message.phone):
        results = agency.handle(message)
        ids = [r.enquiry_id for r in results if r.enquiry_id is not None]
        return InboundResult("agency", enquiry_ids=list(dict.fromkeys(ids)))
    result = enq.ingest(message)
    return InboundResult(result.result, result.reason, [result.enquiry_id] if result.enquiry_id else [])
