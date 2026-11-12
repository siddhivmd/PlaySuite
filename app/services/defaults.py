"""The branches themselves, and their per-firm settings rows.

``SEED_FIRMS`` is the source of truth for both the ``init-db`` CLI command and
the multi-firm migration, so a fresh install and an upgraded one end up with
identical firm ids.
"""
from ..extensions import db
from ..models import Firm, SystemConfig

# Order is significant: the first entry becomes firm id 1, which is the firm
# every pre-multi-firm record is attributed to. Codes are immutable once bills
# have been issued under them (they are printed in every bill and invoice
# number) — see models.Firm.code.
# Funkey Monkey runs as a single branch. The multi-branch engine underneath
# is kept (every table is still firm-scoped), so a second branch is a config
# change, not a rewrite. ``SEED_FIRMS`` in the app config overrides this list;
# the test suite uses that to keep exercising branch isolation.
SEED_FIRMS = (
    {"code": "FKM", "name": "Funkey Monkey", "address": "Funkey Monkey Play Arena, Demo Branch",
     "phone": "9000012345"},
)

TEST_SEED_FIRMS = SEED_FIRMS + (
    {"code": "FM2", "name": "Second Test Branch"},
    {"code": "FM3", "name": "Third Test Branch"},
)


def seed_firms():
    from flask import current_app, has_app_context

    if has_app_context():
        return current_app.config.get("SEED_FIRMS") or SEED_FIRMS
    return SEED_FIRMS


def get_or_create_firms():
    """Ensures the seeded branches exist. Idempotent: matches on ``code``, so
    a firm whose name or address has since been edited through the API is left
    exactly as it is."""
    created = []
    for seed in seed_firms():
        firm = Firm.query.filter_by(code=seed["code"]).first()
        if not firm:
            firm = Firm(code=seed["code"], name=seed["name"], active=True,
                        address=seed.get("address", ""), phone=seed.get("phone", ""))
            db.session.add(firm)
            created.append(firm)
    if created:
        db.session.commit()
    return created


def get_or_create_system_config(firm_id):
    """The pricing row for one branch.

    This used to be a hardcoded single row (``SystemConfig.query.get(1)``)
    because there was one firm. It is now keyed by firm, so each zone prices
    independently — and a zone that has never had its prices touched gets the
    model's defaults rather than inheriting another zone's.
    """
    if firm_id is None:
        raise ValueError("get_or_create_system_config requires a firm_id")

    # order_by(id) rather than a bare first(): a database that predates the
    # unique index on firm_id can still hold more than one row for a firm, and
    # an unordered first() would let the effective price list vary between
    # queries. The lowest id is the row the single-row era actually read
    # (SystemConfig.query.get(1)), so it is the one carrying the live prices.
    config = (
        SystemConfig.query.filter_by(firm_id=firm_id)
        .order_by(SystemConfig.id)
        .first()
    )
    if not config:
        config = SystemConfig(firm_id=firm_id)
        db.session.add(config)
        db.session.commit()
    return config
