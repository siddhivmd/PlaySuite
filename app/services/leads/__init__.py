"""Leads from Meta lead-form ads (see docs/META_LEADS.md).

    events.py   -- the typed events
    bus.py      -- the event bus
    handlers/   -- one handler per event
    service.py  -- what routes, the webhook and the safety check call
    meta.py     -- Meta's Graph API (not called in MOCK_META_LEADS mode)
    realtime.py -- Socket.IO rooms and pushes
"""
from .bus import bus
from .handlers import register

register(bus)
