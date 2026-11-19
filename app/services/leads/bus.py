"""A small typed event bus.

    bus.subscribe(LeadReceived, handle)   # handlers/__init__.py does this
    bus.emit(LeadReceived(...))

Handlers run in order, synchronously, in the caller's app context. One that
fails is logged and the rest still run. Moving to a queue later means changing
emit() to enqueue, and a worker that calls dispatch() -- nothing else.
"""
import logging
from collections import defaultdict

from ...extensions import db

logger = logging.getLogger("leads.bus")


class EventBus:
    def __init__(self):
        self._handlers = defaultdict(list)

    def subscribe(self, event_type, handler):
        if handler not in self._handlers[event_type]:
            self._handlers[event_type].append(handler)

    def handlers_for(self, event_type):
        return list(self._handlers.get(event_type, ()))

    def emit(self, event):
        self.dispatch(event)

    def dispatch(self, event):
        logger.info("event %s %s", event.name, event)
        for handler in self.handlers_for(type(event)):
            try:
                handler(event)
            except Exception:  # noqa: BLE001 -- one handler must not stop the others
                db.session.rollback()
                logger.exception("Handler %s failed for %s", getattr(handler, "__name__", handler), event.name)


bus = EventBus()
