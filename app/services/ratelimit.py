"""Simple shared rate limits for endpoints anyone can call.

Counts rows in ``rate_events`` (models.RateEvent) for an (action, key) pair
inside a time window. Stored in the database so every gunicorn worker sees the
same counts. Used for wrong passwords at login, public waiver signing and
public party holds.
"""
from datetime import datetime, timedelta

from flask import request

from ..extensions import db
from ..models import RateEvent

# Nothing is kept longer than this; older rows are deleted as new ones arrive.
KEEP = timedelta(days=1)


def client_ip():
    """The caller's address. Behind nginx, wsgi.py's ProxyFix has already put
    the real client into remote_addr; a raw X-Forwarded-For header is never
    trusted, because the caller can write anything into it."""
    return (request.remote_addr or "")[:64]


def count(action, key, window):
    since = datetime.utcnow() - window
    return RateEvent.query.filter(RateEvent.action == action, RateEvent.key == key,
                                  RateEvent.created_at >= since).count()


def too_many(action, key, limit, window):
    return count(action, key, window) >= limit


def record(action, key):
    """Counts one attempt. Does not commit."""
    db.session.add(RateEvent(action=action, key=(key or "")[:300]))
    RateEvent.query.filter(RateEvent.created_at < datetime.utcnow() - KEEP).delete(synchronize_session=False)


def clear(action, key):
    """Forgets the attempts for one key (e.g. after a correct password). Does not commit."""
    RateEvent.query.filter(RateEvent.action == action, RateEvent.key == key).delete(synchronize_session=False)
