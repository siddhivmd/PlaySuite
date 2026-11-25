"""Application factory for Funkey Monkey.

Usage:
    from app import create_app
    app = create_app()            # DevelopmentConfig by default

``wsgi.py`` selects the config via the ``APP_ENV`` environment variable for
production servers (gunicorn / waitress).
"""
from decimal import InvalidOperation

import click
from flask import Flask, render_template
from werkzeug.security import generate_password_hash

from .config import DevelopmentConfig
from .extensions import db
from . import models  # noqa: F401  (import so tables register on db.metadata)
from . import fm_models  # noqa: F401  (Funkey Monkey module tables)
from . import enquiry_models  # noqa: F401  (birthday party enquiries: new tables only)
from . import lead_models  # noqa: F401  (Leads tables)


def create_app(config_class=DevelopmentConfig):
    app = Flask(__name__)
    app.config.from_object(config_class)
    _refuse_insecure_secrets(app)

    db.init_app(app)
    # Live updates for the Leads page; the same origin only (no CORS).
    from .extensions import socketio
    from .services import leads  # noqa: F401  (registers the event handlers and socket events)
    socketio.init_app(app, async_mode="threading", cors_allowed_origins=None, logger=False, engineio_logger=False)

    _ensure_schema(app)
    _ensure_firms(app)
    _retire_roles(app)
    _register_blueprints(app)
    _register_error_handlers(app)
    _register_cli(app)

    app.after_request(_security_headers)
    from .security import add_renewed_token_header
    app.after_request(add_renewed_token_header)

    from .services.scheduler import start_with_first_request
    start_with_first_request(app)
    app.after_request(_conditional_api_reads)

    return app


def _refuse_insecure_secrets(app):
    """A production server must not start on placeholder signing keys: with
    the published default anyone could forge a Super Admin login. Only
    ProductionConfig enforces it; development, tests and scripts are exempt."""
    from .config import insecure_settings

    if not app.config.get("ENFORCE_SECRETS"):
        return
    weak = insecure_settings(app.config)
    if weak:
        names = {"SECRET_KEY": "FLASK_SECRET_KEY", "JWT_SECRET_KEY": "JWT_SECRET_KEY"}
        raise RuntimeError(
            "Refusing to start: set a long random value for "
            + ", ".join(names[w] for w in weak)
            + " in .env (e.g. python -c \"import secrets; print(secrets.token_hex(32))\")."
        )


# Roles that were dropped, and what their accounts become: Party Manager
# and Accountant -> Centre Manager; Gate Operator (there is no gate) ->
# Front Desk.
RETIRED_ROLES = {"party_manager": "manager", "accountant": "manager", "gate_operator": "staff"}


def _retire_roles(app):
    """Moves any account still on a retired role to its replacement.
    Idempotent: runs on every start."""
    from sqlalchemy import inspect, text

    with app.app_context():
        try:
            if "admin_users" not in set(inspect(db.engine).get_table_names()):
                return
            with db.engine.begin() as conn:
                for old, new in RETIRED_ROLES.items():
                    conn.execute(text("UPDATE admin_users SET role = :new WHERE role = :old"),
                                 {"new": new, "old": old})
        except Exception as exc:  # never block start-up over this
            app.logger.warning("Retired role clean-up skipped: %s", exc)


_retire_party_manager_role = _retire_roles  # older name


def _ensure_schema(app):
    """Lightweight, idempotent column adds for tables that already exist —
    this project has no migration framework, and ``db.create_all()`` never
    alters an existing table. Each entry is guarded by an inspector check so
    it runs at most once and is a no-op on fresh installs (table not created
    yet) and on already-migrated databases. Kept deliberately small; anything
    more involved than an additive nullable column should use real migrations.
    """
    from sqlalchemy import inspect, text

    # (table, column, DDL type) — additive, nullable columns only.
    pending = [
        # Pass pricing by day (services.pricing) and day rules.
        ("ticket_types", "weekend_price", "DECIMAL(10,2) NULL"),
        ("ticket_types", "holiday_price", "DECIMAL(10,2) NULL"),
        ("ticket_types", "unlimited", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("ticket_types", "sale_days", "VARCHAR(7) NOT NULL DEFAULT ''"),
        ("ticket_orders", "price_note", "VARCHAR(200) NULL"),
        ("fm_settings", "use_wristbands", "TINYINT(1) NOT NULL DEFAULT 1"),
        ("fm_settings", "play_starts_at_sale", "TINYINT(1) NOT NULL DEFAULT 1"),
        ("fm_settings", "upi_vpa", "VARCHAR(100) NOT NULL DEFAULT ''"),
        ("fm_settings", "upi_payee_name", "VARCHAR(100) NOT NULL DEFAULT ''"),
        ("fm_settings", "separate_bills", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("pos_orders", "table_number", "VARCHAR(10) NULL"),
        ("fm_settings", "party_deposit_mode", "VARCHAR(10) NOT NULL DEFAULT 'percent'"),
        ("fm_settings", "party_deposit_amount", "INT NOT NULL DEFAULT 5000"),
        ("party_packages", "category", "VARCHAR(12) NOT NULL DEFAULT 'private'"),
        # An emergency contact typed at the counter for the waiver link.
        ("waiver_requests", "emergency_name", "VARCHAR(120) NULL"),
        ("waiver_requests", "emergency_phone", "VARCHAR(30) NULL"),
        # The real first entry of a visit reopened by a gate re-entry.
        ("checkin_sessions", "first_entry_at", "DATETIME NULL"),
        ("pos_order_lines", "refunded_qty", "INT NOT NULL DEFAULT 0"),
        ("fm_settings", "waiver_before_sale", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "overtime_payment_method", "VARCHAR(20)"),
        ("checkin_sessions", "extended", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "extension_amount", "DECIMAL(10,2) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "extension_payment_method", "VARCHAR(20)"),
        # Cash + UPI (services.payments): the UPI part of a split payment.
        ("checkin_sessions", "upi_amount", "DECIMAL(10,2) NULL"),
        ("checkin_sessions", "extension_upi_amount", "DECIMAL(10,2) NULL"),
        ("invoices", "upi_amount", "DECIMAL(10,2) NULL"),
        ("package_purchases", "upi_amount", "DECIMAL(10,2) NULL"),
        ("system_config", "plan_30_price", "INT NOT NULL DEFAULT 250"),
        ("system_config", "plan_60_price", "INT NOT NULL DEFAULT 300"),
        ("system_config", "extension_price", "INT NOT NULL DEFAULT 50"),
        ("cancellations", "whatsapp_message_id", "VARCHAR(64)"),
        ("cancellations", "refund_number", "VARCHAR(30)"),
        # Multi-firm. Added nullable because these tables already hold rows and
        # MySQL can't add a NOT NULL column to them without a default; the
        # backfill in _ensure_firms below is what actually populates them.
        ("admin_users", "firm_id", "INT NULL"),
        ("checkin_sessions", "firm_id", "INT NULL"),
        ("invoices", "firm_id", "INT NULL"),
        ("cancellations", "firm_id", "INT NULL"),
        ("system_config", "firm_id", "INT NULL"),
        # The zone a super admin's login is currently working in. Nullable and
        # never backfilled: NULL means "not chosen yet", which is the correct
        # state for every session that predates this column.
        ("auth_tokens", "active_firm_id", "INT NULL"),
        # Socks sold with a booking. All three carry a constant DEFAULT, so
        # every row that predates them reads as "no socks were sold" and every
        # existing bill, receipt and revenue total is unchanged — which is the
        # only acceptable outcome for a column added to a live billing table.
        # The 30 default also means all three branches start priced the same
        # without anyone having to visit Settings.
        ("system_config", "socks_price", "INT NOT NULL DEFAULT 30"),
        ("checkin_sessions", "socks_quantity", "INT NOT NULL DEFAULT 0"),
        ("checkin_sessions", "socks_amount", "DECIMAL(10,2) NOT NULL DEFAULT 0"),
        # WhatsApp receipts. The flag defaults to 0 on every existing firm, so
        # deploying this messages nobody and costs nothing until an admin turns
        # it on; the session columns default to "no receipt was sent", which is
        # true of every visit already on record.
        ("system_config", "whatsapp_receipts", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "receipt_whatsapp_message_id", "VARCHAR(64)"),
        ("checkin_sessions", "receipt_sent", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "receipt_sent_at", "DATETIME NULL"),
        # Whether a return gift was handed over at check-out. Nullable with no
        # default on purpose: NULL means "nobody was asked", which is the truth
        # for every visit already on record and for every check-out made from an
        # app version that predates the question. Backfilling 0 would claim that
        # reception said "no" on thousands of visits where nobody said anything.
        ("checkin_sessions", "return_gift", "TINYINT(1) NULL"),
        # What was actually handed over, when return_gift is True. Nullable with
        # no backfill, same reasoning as return_gift itself.
        ("checkin_sessions", "return_gift_name", "VARCHAR(120) NULL"),
        # How much of socks_quantity was sold after check-in rather than at
        # it. A constant 0 default is correct for every existing row: every
        # pair on record so far was sold at check-in, since add-socks did not
        # exist yet.
        ("checkin_sessions", "socks_added_after_checkin", "INT NOT NULL DEFAULT 0"),
        # Live stock on the shelf, not a sales total — 0 is the only honest
        # default for a column with no prior concept to backfill from; an
        # admin fills in the real count from the Inventory page once it ships.
        ("system_config", "socks_stock", "INT NOT NULL DEFAULT 0"),
        # Whether socks were actually taken at check-out. Nullable with no
        # backfill, same reasoning as return_gift: NULL means "nobody was
        # asked", true of every visit already on record.
        ("checkin_sessions", "socks_taken", "TINYINT(1) NULL"),
        # The trial switch for this week's features (services.features). Off
        # for every zone; the one-off statement below turns it on for the pilot.
        ("system_config", "new_features", "TINYINT(1) NOT NULL DEFAULT 0"),
        # Packages spent at check-in (services.packages). Purchases sold before
        # this have no kid and are never spent; every existing visit reads as
        # "paid in money", which is what happened.
        ("package_purchases", "child_id", "INT NULL"),
        ("package_purchases", "child_name", "VARCHAR(255) NULL"),
        ("package_purchases", "minutes_used", "INT NOT NULL DEFAULT 0"),
        ("checkin_sessions", "package_purchase_id", "INT NULL"),
        ("checkin_sessions", "package_minutes", "INT NOT NULL DEFAULT 0"),
        ("checkin_sessions", "package_name", "VARCHAR(60) NULL"),
        ("checkin_sessions", "package_number", "VARCHAR(30) NULL"),
        # Offline mode (blueprints.sync). Every existing visit was made online
        # with nothing flagged, which is exactly what NULL / 0 say.
        ("checkin_sessions", "package_shortfall_minutes", "INT NOT NULL DEFAULT 0"),
        ("checkin_sessions", "client_id", "VARCHAR(64) NULL"),
        ("checkin_sessions", "offline", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "synced_at", "DATETIME NULL"),
        ("checkin_sessions", "device_id", "VARCHAR(64) NULL"),
        ("checkin_sessions", "sync_note", "VARCHAR(500) NULL"),
        # How many package minutes a cancellation gave back (the manager's
        # choice). NULL for every existing row is the truth: those gave back
        # all the minutes their visit had spent.
        ("cancellations", "package_minutes_returned", "INT NULL"),
        # Package receipts on WhatsApp. "Not sent" is the truth for every
        # purchase on record: none was ever sent.
        ("package_purchases", "receipt_whatsapp_message_id", "VARCHAR(64)"),
        ("package_purchases", "receipt_sent", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("package_purchases", "receipt_sent_at", "DATETIME NULL"),
        # Oct 2026 batch. All nullable or 0 by default, which is the truth for
        # every row already on record: no alternate number, no socks sizes, no
        # extra gift sold.
        ("customers", "alt_phone", "VARCHAR(30) NULL"),
        ("checkin_sessions", "socks_sizes", "VARCHAR(255) NULL"),
        ("checkin_sessions", "extra_gift_name", "VARCHAR(120) NULL"),
        ("checkin_sessions", "extra_gift_price", "DECIMAL(10,2) NOT NULL DEFAULT 0"),
        ("checkin_sessions", "extra_gift_payment_method", "VARCHAR(20) NULL"),
        ("checkin_sessions", "extra_gift_upi_amount", "DECIMAL(10,2) NULL"),
        ("checkin_sessions", "auto_checked_out", "TINYINT(1) NOT NULL DEFAULT 0"),
        # Off for every zone until the Admin turns them on in Settings.
        ("system_config", "auto_checkout", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("system_config", "auto_checkout_grace_minutes", "INT NOT NULL DEFAULT 60"),
        ("system_config", "birthday_messages", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("system_config", "birthday_template", "VARCHAR(60) NOT NULL DEFAULT 'birthday_wish'"),
        ("system_config", "birthday_contact", "VARCHAR(30) NOT NULL DEFAULT '9000012345'"),
        ("system_config", "birthday_website", "VARCHAR(200) NOT NULL DEFAULT 'Funkey Monkey Play Arena, Demo Branch'"),
        ("system_config", "birthday_days_ahead", "INT NOT NULL DEFAULT 15"),
        ("events", "payment_method", "VARCHAR(20) NOT NULL DEFAULT 'cash'"),
        ("events", "upi_amount", "DECIMAL(10,2) NULL"),
        ("events", "receipt_number", "VARCHAR(30) NULL"),
        ("events", "receipt_whatsapp_message_id", "VARCHAR(64) NULL"),
        ("events", "receipt_sent", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("events", "receipt_sent_at", "DATETIME NULL"),
        # Birthday invitation cards (services.invitations).
        ("events", "child_name", "VARCHAR(120) NULL"),
        ("events", "child_age", "INT NULL"),
        ("events", "start_time", "VARCHAR(5) NULL"),
        ("events", "invite_token", "VARCHAR(40) NULL"),
        ("events", "invite_sent_at", "DATETIME NULL"),
        ("party_bookings", "invite_token", "VARCHAR(40) NULL"),
        ("party_bookings", "invite_sent_at", "DATETIME NULL"),
        ("party_bookings", "invite_design", "VARCHAR(12) NULL"),
        # Network passes: sold at one centre, used at any (services.gate).
        ("fm_settings", "network_pass_fee", "INT NOT NULL DEFAULT 100"),
        ("fm_settings", "play_report_fee", "INT NOT NULL DEFAULT 99"),
        ("gate_tickets", "network", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("gate_tickets", "sold_firm_id", "INT NULL"),
        ("gate_tickets", "redeemed_at", "DATETIME NULL"),
        ("events", "invite_design", "VARCHAR(12) NULL"),
        # Party bookings: the priced lines as booked (GST rows) and where an
        # online hold came from (hold limits). NULL is the truth for every
        # booking on record: the lines were not kept and the address unknown.
        ("party_bookings", "price_lines_json", "TEXT NULL"),
        ("party_bookings", "client_ip", "VARCHAR(45) NULL"),
        # Café tabs: why a tab was left unpaid or written off, and the
        # branch's tab rules. Defaults keep every branch working as before.
        ("pos_orders", "unpaid_note", "VARCHAR(200) NULL"),
        ("fm_settings", "pos_tab_limit", "INT NOT NULL DEFAULT 0"),
        ("fm_settings", "pos_tab_block_old", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("fm_settings", "gate_hold_unpaid_tab", "TINYINT(1) NOT NULL DEFAULT 0"),
        # Waivers name each kid they cover (NULL = an older, name-only one).
        ("waiver_signatures", "child_ids_json", "TEXT NULL"),
        ("waiver_signatures", "request_id", "INT NULL"),
        # Birthday enquiries from every lead source (services.lead_ingest).
        # NULL everywhere reads as "WhatsApp, as before"; the source of the
        # enquiries already on file is set to whatsapp once, below.
        ("birthday_enquiries", "source", "VARCHAR(20) NULL"),
        ("birthday_enquiries", "external_id", "VARCHAR(191) NULL"),
        ("birthday_enquiries", "form_name", "VARCHAR(200) NULL"),
        ("birthday_enquiries", "campaign_name", "VARCHAR(200) NULL"),
        ("birthday_enquiries", "ad_name", "VARCHAR(200) NULL"),
        ("birthday_enquiries", "form_answers_json", "TEXT NULL"),
        ("birthday_enquiries", "agency_name", "VARCHAR(200) NULL"),
        ("birthday_enquiries", "needs_review", "TINYINT(1) NULL"),
        ("wa_contacts", "channel", "VARCHAR(12) NULL"),
        ("wa_contacts", "external_id", "VARCHAR(191) NULL"),
        ("wa_messages", "channel", "VARCHAR(12) NULL"),
        ("wa_messages", "stored_file", "VARCHAR(255) NULL"),
        # Private and shared (non-private) parties: the kind on each booking
        # (backfilled once from its package, see after_add below), the
        # branch's shared play area room, and how many shared parties a slot
        # may hold. "private" / not shared is the truth for every row on
        # record: until now every booking took a room of its own.
        ("party_bookings", "category", "VARCHAR(12) NOT NULL DEFAULT 'private'"),
        ("party_rooms", "shared", "TINYINT(1) NOT NULL DEFAULT 0"),
        ("fm_settings", "party_shared_per_slot", "INT NOT NULL DEFAULT 4"),
        # Meta AI Ads leads: where a lead came from (lead form or WhatsApp),
        # who replied and when, and the reply status + outcome that replace
        # the old five statuses. ``leads.outcome`` is added last: its
        # after_add converts the old statuses once (see below).
        ("leads", "source", "VARCHAR(12) NOT NULL DEFAULT 'meta_form'"),
        ("leads", "replied_by_user_id", "INT NULL"),
        ("leads", "replied_at", "DATETIME NULL"),
        ("leads", "last_message_at", "DATETIME NULL"),
        ("lead_status_history", "from_outcome", "VARCHAR(16) NULL"),
        ("lead_status_history", "to_outcome", "VARCHAR(16) NULL"),
        ("leads", "outcome", "VARCHAR(16) NULL"),
    ]
    # Indexes on tables that already exist.
    # create_all builds them on a fresh database (the model declares them);
    # an existing table only gets one here. Every value in these columns is
    # NULL until the new code writes one, and a unique index allows any
    # number of NULLs, so creating it can't fail on existing rows.
    pending_indexes = [
        # (table, index name, columns, unique)
        ("checkin_sessions", "uq_checkins_client_id", ("client_id",), True),
        # A kid's packages at a zone (services.packages.usable_package) --
        # without it a locked read of them would lock the zone's whole table.
        ("package_purchases", "ix_package_purchases_firm_child", ("firm_id", "child_id"), False),
        # Reception finds a family by its alternate number too.
        ("customers", "ix_customers_alt_phone", ("alt_phone",), False),
        # Lead sources: the same names the models declare, so a fresh
        # database (create_all) already has them and nothing is doubled.
        ("birthday_enquiries", "ix_birthday_enquiries_source", ("source",), False),
        ("birthday_enquiries", "ux_birthday_enquiries_external_id", ("external_id",), True),
        ("wa_contacts", "ux_wa_contacts_external_id", ("external_id",), True),
        # Meta AI Ads: the source filter.
        ("leads", "ix_leads_source", ("source",), False),
        # Birthday invitation cards are looked up by their link's token.
        ("party_bookings", "ix_party_bookings_invite_token", ("invite_token",), False),
        ("events", "ix_events_invite_token", ("invite_token",), False),
    ]
    # Run once, only by the startup that actually adds the column -- never
    # again afterwards, so switching a zone off (or on) later is not undone by
    # the next restart. The pilot zone is matched by its immutable code.
    after_add = {
        # Each booking takes its package's kind, once, when the column is
        # added. Not on every start: a package switched between private and
        # shared later must not rewrite the kind of parties already booked.
        ("party_bookings", "category"): (
            "UPDATE party_bookings SET category = "
            "(SELECT p.category FROM party_packages p WHERE p.id = party_bookings.package_id) "
            "WHERE package_id IS NOT NULL AND EXISTS (SELECT 1 FROM party_packages p "
            "WHERE p.id = party_bookings.package_id AND p.category IS NOT NULL "
            "AND p.category <> party_bookings.category)"
        ),
        ("system_config", "new_features"): (
            "UPDATE system_config SET new_features = 1 "
            "WHERE firm_id = (SELECT id FROM firms WHERE code = 'FKM')"
        ),
        # Every enquiry before lead sources came in on WhatsApp.
        ("birthday_enquiries", "source"): (
            "UPDATE birthday_enquiries SET source = 'whatsapp' WHERE source IS NULL"
        ),
        # Old lead statuses -> reply status + outcome, once:
        # NEW -> NOT_REPLIED; CONTACTED/QUOTED -> REPLIED;
        # BOOKED -> REPLIED + BOOKED; LOST -> REPLIED + NOT_INTERESTED.
        # A replied lead's "when" is its last change (the best record there is).
        ("leads", "outcome"): [
            "UPDATE leads SET outcome = 'BOOKED' WHERE status = 'BOOKED'",
            "UPDATE leads SET outcome = 'NOT_INTERESTED' WHERE status = 'LOST'",
            "UPDATE leads SET replied_at = updated_at "
            "WHERE status IN ('CONTACTED', 'QUOTED', 'BOOKED', 'LOST') AND replied_at IS NULL",
            "UPDATE leads SET status = 'REPLIED' WHERE status IN ('CONTACTED', 'QUOTED', 'BOOKED', 'LOST')",
            "UPDATE leads SET status = 'NOT_REPLIED' WHERE status = 'NEW'",
            "UPDATE lead_status_history SET to_outcome = 'BOOKED' WHERE to_status = 'BOOKED'",
            "UPDATE lead_status_history SET to_outcome = 'NOT_INTERESTED' WHERE to_status = 'LOST'",
            "UPDATE lead_status_history SET from_outcome = 'BOOKED' WHERE from_status = 'BOOKED'",
            "UPDATE lead_status_history SET from_outcome = 'NOT_INTERESTED' WHERE from_status = 'LOST'",
            "UPDATE lead_status_history SET to_status = CASE WHEN to_status = 'NEW' THEN 'NOT_REPLIED' "
            "ELSE 'REPLIED' END WHERE to_status IN ('NEW', 'CONTACTED', 'QUOTED', 'BOOKED', 'LOST')",
            "UPDATE lead_status_history SET from_status = CASE WHEN from_status = 'NEW' THEN 'NOT_REPLIED' "
            "ELSE 'REPLIED' END WHERE from_status IN ('NEW', 'CONTACTED', 'QUOTED', 'BOOKED', 'LOST')",
        ],
    }
    try:
        with app.app_context():
            # Additive-only: creates tables missing from the DB (e.g. the
            # "cancellations" table) without touching any existing table.
            db.create_all()
            inspector = inspect(db.engine)
            existing_tables = set(inspector.get_table_names())
            for table, column, ddl_type in pending:
                if table not in existing_tables:
                    continue
                columns = {c["name"] for c in inspector.get_columns(table)}
                if column in columns:
                    continue
                # Quoted only where the dialect needs it (a reserved word);
                # every name that was here before reads exactly as it did.
                quoted = db.engine.dialect.identifier_preparer.quote(column)
                with db.engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {quoted} {ddl_type}"))
                followup = after_add.get((table, column))
                if followup:
                    # One statement, or several run together in one transaction.
                    with db.engine.begin() as conn:
                        for statement in ([followup] if isinstance(followup, str) else followup):
                            conn.execute(text(statement))
            for table, index_name, index_columns, unique in pending_indexes:
                if table not in existing_tables:
                    continue
                # Each guarded on its own: two workers starting together can
                # both see the index missing, and the loser's CREATE failing
                # must not skip anything else here.
                try:
                    inspector = inspect(db.engine)
                    if not set(index_columns) <= {c["name"] for c in inspector.get_columns(table)}:
                        continue
                    if index_name in {i["name"] for i in inspector.get_indexes(table)}:
                        continue
                    kind = "UNIQUE INDEX" if unique else "INDEX"
                    with db.engine.begin() as conn:
                        conn.execute(text(
                            f"CREATE {kind} {index_name} ON {table} ({', '.join(index_columns)})"
                        ))
                except Exception as exc:  # noqa: BLE001
                    app.logger.warning("Index %s not created: %s", index_name, exc)
    except Exception as exc:  # never let a schema check block app startup
        app.logger.warning("Schema auto-migration skipped: %s", exc)


def _ensure_firms(app):
    """Seeds the three branches and attributes any pre-multi-firm rows to the
    first of them.

    This deliberately goes further than ``_ensure_schema`` — it writes data, not
    just schema — and it earns the exception because the alternative is worse.
    Deploying this code without the firms existing leaves every list empty and
    every check-in refused, and deploying is a submodule bump plus a restart
    with no migration step in between. Self-healing on startup removes that
    window entirely.

    Everything here is idempotent and cheap after the first run: the seed
    matches on ``code``, and each backfill is an ``UPDATE ... WHERE firm_id IS
    NULL`` that matches nothing once it has run.

    ``scripts/migrate_multi_firm.py`` remains the explicit path, and is still
    the only thing that adds the composite indexes and tightens the columns to
    NOT NULL.
    """
    from sqlalchemy import inspect, text

    from .models import Firm
    from .services.defaults import get_or_create_firms

    # Attributed to the first seeded firm — Funkey Monkey. Every session,
    # invoice and cancellation that predates multi-firm was rung up there.
    backfills = [
        "UPDATE checkin_sessions SET firm_id = :firm_id WHERE firm_id IS NULL",
        "UPDATE invoices SET firm_id = :firm_id WHERE firm_id IS NULL",
        "UPDATE cancellations SET firm_id = :firm_id WHERE firm_id IS NULL",
        "UPDATE system_config SET firm_id = :firm_id WHERE firm_id IS NULL",
        # Managers and staff created before this change belonged to the only
        # firm there was. Super admins are chain-wide and must stay NULL —
        # security.resolve_firm_id reads that as "every firm".
        "UPDATE admin_users SET firm_id = :firm_id "
        "WHERE firm_id IS NULL AND role <> 'super_admin'",
        "UPDATE admin_users SET firm_id = NULL WHERE role = 'super_admin'",
    ]

    try:
        with app.app_context():
            inspector = inspect(db.engine)
            if "firms" not in set(inspector.get_table_names()):
                return  # Fresh install mid-create_all; nothing to attribute yet.

            get_or_create_firms()

            first_firm = Firm.query.order_by(Firm.id).first()
            if not first_firm:
                return

            existing_tables = set(inspect(db.engine).get_table_names())
            with db.engine.begin() as conn:
                for statement in backfills:
                    table = statement.split()[1]
                    if table not in existing_tables:
                        continue
                    conn.execute(text(statement), {"firm_id": first_firm.id})

            # The backfill above ran on its own connection, but db.session already
            # has an open transaction from the seeding queries -- and under MySQL's
            # REPEATABLE READ its snapshot predates those UPDATEs. Without this
            # reset, _ensure_firm_configs still sees firm_id as NULL on the existing
            # pricing row, concludes the first firm has none, and creates a
            # *duplicate* from model defaults -- losing the live prices and blocking
            # the unique index on system_config.firm_id. SQLite does not reproduce
            # this, which is why the upgrade test did not catch it.
            #
            # commit() and not remove(): committing ends the transaction so the
            # next read gets a fresh snapshot, while keeping first_firm attached.
            # remove() detaches it, and the very next attribute access then raises
            # "not bound to a Session" -- which the except below swallows as
            # "Firm bootstrap skipped", silently skipping the whole thing.
            db.session.commit()

            _ensure_firm_configs(first_firm)

            # Funkey Monkey modules: each branch gets its default catalogue
            # (passes, waiver, party rooms/packages, café & retail products)
            # the first time it starts; later edits are never overwritten.
            from .services.fm_seed import ensure_catalog, ensure_merch_and_gifts, ensure_shared_area
            for firm in Firm.query.order_by(Firm.id).all():
                ensure_catalog(firm)
                ensure_merch_and_gifts(firm.id)
                ensure_shared_area(firm.id)
    except Exception as exc:  # never let this block app startup
        app.logger.warning("Firm bootstrap skipped: %s", exc)


def _ensure_firm_configs(source_firm):
    """Gives every firm a pricing row, seeded from ``source_firm``'s prices
    rather than the model defaults — a second branch opening should start from
    what the first one charges, not silently revert to 250/300/50."""
    from .models import Firm, SystemConfig

    # Lowest id wins, for the same reason as services.defaults -- see there.
    template = (
        SystemConfig.query.filter_by(firm_id=source_firm.id)
        .order_by(SystemConfig.id)
        .first()
    )
    for firm in Firm.query.order_by(Firm.id).all():
        if SystemConfig.query.filter_by(firm_id=firm.id).first():
            continue
        config = SystemConfig(firm_id=firm.id)
        if template:
            config.plan_30_price = template.plan_30_price
            config.plan_60_price = template.plan_60_price
            config.extension_price = template.extension_price
        db.session.add(config)
    db.session.commit()


def _register_blueprints(app):
    from .blueprints.auth import auth_bp
    from .blueprints.checkin_requests import checkin_requests_bp, kiosk_bp
    from .blueprints.checkins import checkins_bp
    from .blueprints.events import events_bp
    from .blueprints.held_entries import held_entries_bp
    from .blueprints.children import children_bp
    from .blueprints.customers import customers_bp
    from .blueprints.dashboard import dashboard_bp
    from .blueprints.firms import firms_bp
    from .blueprints.inventory import inventory_bp
    from .blueprints.invoices import invoices_bp
    from .blueprints.packages import packages_bp
    from .blueprints.pages import pages_bp
    from .blueprints.sync import sync_bp
    from .blueprints.system_config import system_config_bp
    from .blueprints.webhooks import webhooks_bp
    from .blueprints.fm_core import core_bp
    from .blueprints.fm_gate import gate_bp
    from .blueprints.fm_party import party_bp
    from .blueprints.fm_payments import payments_bp
    from .blueprints.fm_pos import pos_bp
    from .blueprints.enquiries import enquiries_bp
    from .blueprints.memberships import memberships_bp
    from .blueprints.leads import leads_bp
    from .blueprints.branch_moves import branch_moves_bp
    from .blueprints.invitations import invitations_bp
    from .blueprints.play_reports import play_reports_bp

    for blueprint in (
        pages_bp,
        auth_bp,
        firms_bp,
        customers_bp,
        children_bp,
        checkins_bp,
        invoices_bp,
        inventory_bp,
        packages_bp,
        system_config_bp,
        sync_bp,
        dashboard_bp,
        webhooks_bp,
        held_entries_bp,
        events_bp,
        kiosk_bp,
        checkin_requests_bp,
        core_bp,
        gate_bp,
        party_bp,
        payments_bp,
        pos_bp,
        enquiries_bp,
        memberships_bp,
        leads_bp,
        branch_moves_bp,
        invitations_bp,
        play_reports_bp,
    ):
        app.register_blueprint(blueprint)


NOT_A_JSON_OBJECT = "The details must be sent as a JSON object."
BAD_FORMAT = "Some of the details are not in the correct format. Please check them and try again."
SOMETHING_WENT_WRONG = "Something went wrong. Please try again."
# Errors that, escaping an API view, nearly always mean the request carried
# a value of the wrong type or shape (a number where text was expected, a
# list for an object, "abc" for an amount, a date out of range) rather than a
# fault on the server — so they are answered 400, not 500.
_BAD_INPUT_ERRORS = (TypeError, ValueError, AttributeError, KeyError, OverflowError, InvalidOperation)


def _register_error_handlers(app):
    from flask import jsonify, request
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(404)
    def not_found(_error):
        return render_template("404.html"), 404

    # A platform-level safety net for the JSON API. Almost every view reads its
    # body as `request.get_json(silent=True) or {}` and then calls .get/.strip on
    # it, so a body of [1, "a"], "hello" or 123 -- or a phone sent as a number --
    # used to end in a 500 and the HTML error page. The views stay as they are;
    # these two hooks turn that class of mistake into a plain 400 instead.
    @app.before_request
    def _json_body_must_be_an_object():
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        if not request.path.startswith(("/api/", "/webhooks/")) or not request.is_json:
            return None
        # cache=True keeps the raw bytes for views that verify a signature
        # over them (the payment and WhatsApp webhooks).
        if not request.get_data(cache=True):
            return None
        body = request.get_json(silent=True)
        if body is not None and not isinstance(body, dict):
            return jsonify({"error": NOT_A_JSON_OBJECT}), 400
        return None

    @app.errorhandler(Exception)
    def _unhandled_api_error(exc):
        # Real HTTP errors (404, 405, 413...) keep their own responses, and the
        # staff and public pages keep Flask's own handling and the branded
        # error pages -- only /api/ answers change.
        if isinstance(exc, HTTPException):
            return exc
        if not request.path.startswith("/api/"):
            raise exc
        db.session.rollback()
        if isinstance(exc, _BAD_INPUT_ERRORS):
            app.logger.warning("Bad input on %s %s", request.method, request.path, exc_info=exc)
            return jsonify({"error": BAD_FORMAT}), 400
        # Debug and test runs still see the traceback, exactly as before.
        propagate = app.config.get("PROPAGATE_EXCEPTIONS")
        if propagate is None:
            propagate = app.testing or app.debug
        if propagate:
            raise exc
        app.logger.error("Unhandled error on %s %s", request.method, request.path, exc_info=exc)
        return jsonify({"error": SOMETHING_WENT_WRONG}), 500


# Permissions the site never uses are switched off for every page. The camera
# stays available to the site itself: the Gate Scanner's "Use camera" reads QR
# codes through it.
_PERMISSIONS_POLICY = "camera=(self), microphone=(), geolocation=(), payment=(), usb=()"


def _security_headers(response):
    """``after_request``: the browser-side protections every response carries.

    Set by the app rather than in nginx so they travel with the code to any
    server. ``frame-ancestors``/``X-Frame-Options`` stop another site from
    framing the staff console (which keeps its login token in browser
    storage); there is deliberately no ``script-src`` -- the pages rely on
    inline scripts, and a script policy would break them. HSTS is only sent
    over HTTPS (behind nginx, ProxyFix makes ``request.is_secure`` true), so
    a plain-HTTP local run is never pinned to HTTPS."""
    from flask import request

    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    # No object-src here: Chrome applies a PDF response's own policy to its
    # built-in viewer, and the manual and receipts are PDFs opened in a tab.
    headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'; base-uri 'self'")
    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    headers.setdefault("Permissions-Policy", _PERMISSIONS_POLICY)
    if request.is_secure:
        headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


def _register_cli(app):
    @app.cli.command("seed-leads")
    def seed_leads():
        """Sample Meta AI Ads leads for the demo (MOCK_META_LEADS only)."""
        from .services.leads.demo import seed

        if not app.config.get("MOCK_META_LEADS", True):
            raise click.ClickException("MOCK_META_LEADS is off: sample leads are only made in mock mode.")
        for line in seed():
            click.echo(line)

    @app.cli.command("leads-demo")
    @click.option("--count", default=25, show_default=True, help="How many sample leads to make (up to 100).")
    @click.option("--reset", is_flag=True, help="Remove the sample/test leads already there first.")
    def leads_demo(count, reset):
        """Meta AI Ads sample leads (Meta form and WhatsApp, spread over the
        last 14 days and the centres) in whatever database the app points at.
        MOCK_META_LEADS only. Example: DEMO=1 flask --app wsgi leads-demo --reset"""
        from .services.leads.demo import generate_samples, remove_samples

        if not app.config.get("MOCK_META_LEADS", True):
            raise click.ClickException("MOCK_META_LEADS is off: sample leads are only made in mock mode.")
        if reset:
            click.echo(f"Removed {remove_samples()} sample lead(s).")
        click.echo(f"Added {generate_samples(count=count)} sample lead(s).")

    @app.cli.command("add-test-lead")
    @click.option("--name", required=True)
    @click.option("--phone", required=True, help="10-digit mobile.")
    @click.option("--email", default="")
    @click.option("--city", default="")
    def add_test_lead(name, phone, email, city):
        """One pretend lead-form submission, through the same code as a real one."""
        from .services.leads.service import add_test_lead as add

        if not app.config.get("MOCK_META_LEADS", True):
            raise click.ClickException("MOCK_META_LEADS is off: use Meta's Lead Ads Testing Tool instead.")
        lead = add(name=name, phone=phone, email=email, city=city, form="Test lead form")
        click.echo(f"Added test lead #{lead.id}: {lead.name}")

    @app.cli.command("import-meta-leads")
    @click.option("--days", default=90, show_default=True, help="How far back (Meta keeps 90 days).")
    def import_meta_leads(days):
        """Imports the Page's lead-form leads from the last DAYS days (run once
        after connecting; leads already stored are skipped)."""
        from .services.leads import meta
        from .services.leads.service import import_recent

        if not meta.configured():
            raise click.ClickException("Meta is not connected: set META_PAGE_ACCESS_TOKEN and MOCK_META_LEADS=false.")
        try:
            click.echo(f"Imported {import_recent(days)} new lead(s).")
        except meta.MetaError as exc:
            raise click.ClickException(str(exc))

    @app.cli.command("run-scheduled")
    def run_scheduled():
        """One round of the server's timed work by hand (services.scheduler):
        automatic check-outs, expired held entries and stale tablet requests,
        and birthday wishes once a day. The app already runs these every
        minute on its own; this is for checking them, or for a server where
        the in-app scheduler is switched off."""
        from .services.scheduler import run_once

        for label, result in run_once().items():
            click.echo(f"[{label}] {result}")

    @app.cli.command("init-db")
    def init_db():
        """Create tables and seed the branches, default super-admin and each
        zone's settings row."""
        from .models import Firm
        from .services.defaults import get_or_create_firms

        db.create_all()
        get_or_create_firms()
        for firm in Firm.query.order_by(Firm.id).all():
            click.echo(f"[seed] Branch: {firm.code} — {firm.name}")

        _seed_super_admin(app)

        first_firm = Firm.query.order_by(Firm.id).first()
        if first_firm:
            _ensure_firm_configs(first_firm)
        click.echo("Database initialized.")


def _seed_super_admin(app):
    from .models import AdminUser

    if AdminUser.query.count() == 0:
        password = app.config.get("ADMIN_PASSWORD") or ""
        if password in ("", "CHANGE_ME") and app.config.get("ENFORCE_SECRETS"):
            raise click.ClickException("Set ADMIN_PASSWORD in .env before creating the first admin.")
        admin = AdminUser(
            email=app.config["ADMIN_EMAIL"].strip().lower(),
            password_hash=generate_password_hash(app.config["ADMIN_PASSWORD"]),
            name="Admin",
            role="super_admin",
            active=True,
        )
        db.session.add(admin)
        db.session.commit()
        click.echo(f"[seed] Created super admin: {admin.email} (change the password after logging in)")

def _conditional_api_reads(response):
    """``after_request``: an unchanged API read answers 304 with no body.

    The live screens poll their lists every 15 seconds and most polls find
    nothing new, yet each one used to download the whole list again. Every
    successful JSON GET under /api/ now carries an ETag (a fingerprint of the
    body); a client that sends it back in If-None-Match gets 304 and keeps what
    it has. Browsers do this by themselves for fetch() — ``no-cache`` makes
    them ask every time, so nothing stale is ever shown — and ``private`` plus
    ``Vary`` keep the answer to one login and one zone.

    Skipped when the request renewed the session token: that header has to
    reach the client, and a browser folds a 304 into its cached copy."""
    from flask import g, request

    if (
        request.method != "GET"
        or not request.path.startswith("/api/")
        or response.status_code != 200
        or response.mimetype != "application/json"
        or response.direct_passthrough
        or g.get("renewed_token")
    ):
        return response
    if request.path.startswith("/api/payments/"):
        # A payment's state must never be replayed from a cache — browser
        # Back after paying redrew the Pay button from one (QA-32).
        response.headers["Cache-Control"] = "no-store"
        return response
    response.headers["Cache-Control"] = "private, no-cache"
    response.vary.update(("Authorization", "X-Firm-Id"))
    response.add_etag()
    return response.make_conditional(request)
