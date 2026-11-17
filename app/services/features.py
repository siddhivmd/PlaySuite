"""Per-zone switch for features still being trialled.

Inventory, Packages, Add Socks, Change Gift, the gift-name and socks-taken
questions at check-out, staff delete, Manager staff management and the Daily
Summary's date navigation and Socks & Gifts tile went live on 2026-10-08
while the portal was already in daily use at all three zones. They are on for
one zone (Funkey Monkey, see app._ensure_schema) until tested there, and
off everywhere else, where the portal and the app behave as they did before.

Rolling them out to another zone is ``system_config.new_features = 1`` for that
zone (or ``POST /api/system-config {"newFeatures": true}`` from that zone).
"""
from functools import wraps

from flask import g, jsonify

from ..models import SystemConfig

NOT_ENABLED = "This feature is not enabled for this branch yet."


def new_features_enabled(firm_id):
    if firm_id is None:
        return False
    # Lowest id wins, the same row services.defaults.get_or_create_system_config
    # reads. Read-only on purpose: a zone with no settings row is simply off.
    config = (
        SystemConfig.query.filter_by(firm_id=firm_id)
        .order_by(SystemConfig.id)
        .first()
    )
    return bool(config and config.new_features)


def new_features_required(fn):
    """Refuses with 403 unless the request's zone has the new features on.

    Goes *under* ``role_required``, which is what sets ``g.firm_id``."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not new_features_enabled(getattr(g, "firm_id", None)):
            return jsonify({"error": NOT_ENABLED}), 403
        return fn(*args, **kwargs)

    return wrapper
