"""lead.received: fetch the form's answers from Meta and store the lead
(lead.created follows for a new one)."""
import logging

from ..events import LeadReceived
from ..meta import MetaError
from ..service import fetch_and_save

logger = logging.getLogger("leads.received")


def handle(event: LeadReceived):
    try:
        fetch_and_save(event.leadgen_id, event.form_id)
    except MetaError as exc:
        # Not lost: the timed safety check asks Meta again.
        logger.warning("Lead %s not fetched yet: %s", event.leadgen_id, exc)
