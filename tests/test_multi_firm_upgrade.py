"""The upgrade path for the live database.

Builds a database in the *pre-multi-firm* shape — today's production schema
minus ``firm_id`` and minus the ``firms`` table — puts real rows in it, then
boots the app over the top and checks that nothing is orphaned.

This is the one part of the change that touches existing money records, so it
gets tested against a database that actually looks like production rather than
against a freshly created one.
"""
import sqlite3

import pytest
from sqlalchemy import inspect

from app import create_app
from app.extensions import db
from app.models import AdminUser, Cancellation, CheckinSession, Firm, Invoice, SystemConfig
from conftest import make_config

# Production's schema as it stands before this change: every column the models
# declare today, except firm_id, and with no firms table.
OLD_SCHEMA = """
CREATE TABLE admin_users (
    id INTEGER PRIMARY KEY,
    email VARCHAR(255) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    name VARCHAR(120) NOT NULL DEFAULT '',
    role VARCHAR(20) NOT NULL DEFAULT 'staff',
    active BOOLEAN NOT NULL DEFAULT 1,
    created_at DATETIME
);
CREATE TABLE auth_tokens (
    id INTEGER PRIMARY KEY,
    admin_id INTEGER NOT NULL,
    issued_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    revoked BOOLEAN NOT NULL DEFAULT 0
);
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name VARCHAR(200) NOT NULL DEFAULT '',
    phone VARCHAR(30) UNIQUE NOT NULL,
    email VARCHAR(255) NOT NULL DEFAULT '',
    address VARCHAR(500) NOT NULL DEFAULT '',
    created_at DATETIME
);
CREATE TABLE children (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER NOT NULL,
    name VARCHAR(200) NOT NULL DEFAULT '',
    dob DATE,
    age INTEGER,
    gender VARCHAR(20) NOT NULL DEFAULT 'Male'
);
CREATE TABLE checkin_sessions (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL,
    child_id INTEGER NOT NULL,
    child_name VARCHAR(255) NOT NULL,
    parent_name VARCHAR(255) NOT NULL,
    phone VARCHAR(30) NOT NULL,
    bill_number VARCHAR(30) NOT NULL DEFAULT '',
    created_by_id INTEGER,
    created_by_name VARCHAR(120),
    check_in_time DATETIME NOT NULL,
    planned_duration INTEGER NOT NULL,
    base_amount DECIMAL(10,2) NOT NULL DEFAULT 0,
    paid_amount DECIMAL(10,2) NOT NULL DEFAULT 0,
    payment_method VARCHAR(20) NOT NULL DEFAULT 'cash',
    notes VARCHAR(500),
    status VARCHAR(20) NOT NULL DEFAULT 'checked_in',
    check_out_time DATETIME,
    actual_duration INTEGER,
    total_amount DECIMAL(10,2),
    extended TINYINT(1) NOT NULL DEFAULT 0,
    extension_amount DECIMAL(10,2) NOT NULL DEFAULT 0,
    extension_payment_method VARCHAR(20)
);
CREATE TABLE invoices (
    id INTEGER PRIMARY KEY,
    invoice_number VARCHAR(30) NOT NULL,
    checkin_id INTEGER,
    customer_name VARCHAR(255) NOT NULL,
    child_name VARCHAR(255) NOT NULL,
    date VARCHAR(30) NOT NULL,
    amount DECIMAL(10,2) NOT NULL DEFAULT 0,
    payment_method VARCHAR(20),
    created_by_name VARCHAR(120),
    created_at DATETIME
);
CREATE TABLE cancellations (
    id INTEGER PRIMARY KEY,
    checkin_id INTEGER NOT NULL,
    bill_number VARCHAR(30) NOT NULL DEFAULT '',
    customer_name VARCHAR(255) NOT NULL,
    phone VARCHAR(30) NOT NULL,
    child_name VARCHAR(255) NOT NULL,
    cancelled_at DATETIME NOT NULL,
    manager_id INTEGER,
    manager_name VARCHAR(120),
    refund_amount DECIMAL(10,2) NOT NULL DEFAULT 0,
    reason VARCHAR(50) NOT NULL DEFAULT 'Other',
    notified BOOLEAN NOT NULL DEFAULT 0,
    whatsapp_message_id VARCHAR(64)
);
CREATE TABLE system_config (
    id INTEGER PRIMARY KEY,
    plan_30_price INTEGER NOT NULL DEFAULT 250,
    plan_60_price INTEGER NOT NULL DEFAULT 300,
    extension_price INTEGER NOT NULL DEFAULT 50
);
"""

OLD_ROWS = """
INSERT INTO admin_users (id, email, password_hash, name, role, active, created_at) VALUES
    (1, 'admin@funkeymonkey.in', 'x', 'Admin', 'super_admin', 1, '2026-01-01 10:00:00'),
    (2, 'mgr@funkeymonkey.in',   'x', 'Manager One', 'manager', 1, '2026-01-02 10:00:00'),
    (3, 'staff@funkeymonkey.in', 'x', 'Reception', 'staff', 1, '2026-01-03 10:00:00');

INSERT INTO customers (id, name, phone, email, address, created_at) VALUES
    (1, 'Rahul', '9812345678', '', '', '2026-02-01 09:00:00');
INSERT INTO children (id, parent_id, name, dob, gender) VALUES
    (1, 1, 'Aarav', '2019-05-04', 'Male');

INSERT INTO checkin_sessions
    (id, customer_id, child_id, child_name, parent_name, phone, bill_number,
     created_by_id, created_by_name, check_in_time, planned_duration,
     base_amount, paid_amount, payment_method, status, check_out_time,
     actual_duration, total_amount, extended, extension_amount)
VALUES
    (1, 1, 1, 'Aarav', 'Rahul', '9812345678', 'RCPT-1770000000000',
     3, 'Reception', '2026-02-01 09:05:00', 30,
     250, 250, 'cash', 'checked_out', '2026-02-01 09:40:00', 35, 250, 0, 0),
    (2, 1, 1, 'Aarav', 'Rahul', '9812345678', 'RCPT-1770000001000',
     3, 'Reception', '2026-02-02 09:05:00', 60,
     300, 300, 'upi', 'cancelled', NULL, NULL, NULL, 0, 0);

INSERT INTO invoices
    (id, invoice_number, checkin_id, customer_name, child_name, date, amount,
     payment_method, created_by_name, created_at)
VALUES (1, 'INV-1770000000', 1, 'Rahul', 'Aarav', '2026-02-01', 250,
        'cash', 'Reception', '2026-02-01 09:40:00');

INSERT INTO cancellations
    (id, checkin_id, bill_number, customer_name, phone, child_name,
     cancelled_at, manager_id, manager_name, refund_amount, reason, notified)
VALUES (1, 2, 'RCPT-1770000001000', 'Rahul', '9812345678', 'Aarav',
        '2026-02-02 09:20:00', 2, 'Manager One', 300, 'Kid crying', 1);

INSERT INTO system_config (id, plan_30_price, plan_60_price, extension_price)
    VALUES (1, 275, 350, 60);
"""


@pytest.fixture
def upgraded_app(tmp_path):
    """A pre-multi-firm database, booted with the new code over the top."""
    db_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(db_path)
    connection.executescript(OLD_SCHEMA)
    connection.executescript(OLD_ROWS)
    connection.commit()
    connection.close()

    application = create_app(make_config(db_path))
    with application.app_context():
        yield application


def test_firms_table_is_created_and_seeded(upgraded_app):
    assert "firms" in set(inspect(db.engine).get_table_names())
    assert [(f.id, f.code, f.name) for f in Firm.query.order_by(Firm.id)] == [
        (1, "FKM", "Funkey Monkey"),
        (2, "FM2", "Second Test Branch"),
        (3, "FM3", "Third Test Branch"),
    ]


def test_every_existing_money_record_is_attributed_to_the_first_zone(upgraded_app):
    """Nothing may be left unattributed: an orphaned session is invisible in
    every list and absent from every report."""
    first = Firm.query.order_by(Firm.id).first()

    assert CheckinSession.query.count() == 2
    assert CheckinSession.query.filter_by(firm_id=first.id).count() == 2
    assert CheckinSession.query.filter(CheckinSession.firm_id.is_(None)).count() == 0

    assert Invoice.query.filter_by(firm_id=first.id).count() == 1
    assert Cancellation.query.filter_by(firm_id=first.id).count() == 1

    # The cancelled session and its cancellation stay on the same zone, or the
    # refund would be reported against a branch that never issued it.
    cancellation = Cancellation.query.first()
    session = db.session.get(CheckinSession, cancellation.checkin_id)
    assert cancellation.firm_id == session.firm_id


def test_existing_staff_keep_their_zone_and_admins_stay_chain_wide(upgraded_app):
    first = Firm.query.order_by(Firm.id).first()

    admin = AdminUser.query.filter_by(email="admin@funkeymonkey.in").one()
    manager = AdminUser.query.filter_by(email="mgr@funkeymonkey.in").one()
    staff = AdminUser.query.filter_by(email="staff@funkeymonkey.in").one()

    # NULL is what security.resolve_firm_id reads as "every firm".
    assert admin.firm_id is None
    assert manager.firm_id == first.id
    assert staff.firm_id == first.id


def test_existing_prices_move_to_the_first_zone_and_seed_the_others(upgraded_app):
    """The live pricing row was 275/350/60, not the model defaults. It has to
    stay with the branch that set it, and the new branches should open on those
    same prices rather than silently reverting to 250/300/50."""
    firms = Firm.query.order_by(Firm.id).all()
    configs = {c.firm_id: c for c in SystemConfig.query.all()}

    assert set(configs) == {f.id for f in firms}
    for firm in firms:
        config = configs[firm.id]
        assert (config.plan_30_price, config.plan_60_price, config.extension_price) == (
            275, 350, 60
        ), f"{firm.code} opened on the wrong prices"


def test_booting_twice_changes_nothing(tmp_path):
    """The bootstrap runs on every startup, so it has to be a no-op the second
    time — no duplicate firms, no re-attributed rows."""
    db_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(db_path)
    connection.executescript(OLD_SCHEMA)
    connection.executescript(OLD_ROWS)
    connection.commit()
    connection.close()

    create_app(make_config(db_path))
    application = create_app(make_config(db_path))
    with application.app_context():
        assert Firm.query.count() == 3
        assert SystemConfig.query.count() == 3
        assert CheckinSession.query.count() == 2
        assert AdminUser.query.filter_by(email="admin@funkeymonkey.in").one().firm_id is None


def test_legacy_bill_numbers_are_left_alone(upgraded_app):
    """Old numbers predate the firm-code prefix. They must not be rewritten —
    they are printed on receipts already in customers' hands."""
    numbers = {c.bill_number for c in CheckinSession.query.all()}
    assert numbers == {"RCPT-1770000000000", "RCPT-1770000001000"}


def test_the_upgraded_database_serves_its_history(upgraded_app):
    """End to end: the manager who existed before the change logs in and still
    sees the branch's history, with no firm header of their own."""
    from werkzeug.security import generate_password_hash

    manager = AdminUser.query.filter_by(email="mgr@funkeymonkey.in").one()
    manager.password_hash = generate_password_hash("pw12345")
    db.session.commit()

    client = upgraded_app.test_client()
    token = client.post(
        "/api/auth/login", json={"email": "mgr@funkeymonkey.in", "password": "pw12345"}
    ).get_json()["token"]
    auth = {"Authorization": f"Bearer {token}"}

    listed = client.get("/api/checkins", headers=auth).get_json()
    assert len(listed) == 2

    invoices = client.get("/api/invoices", headers=auth).get_json()
    assert [i["id"] for i in invoices] == ["INV-1770000000"]
    assert invoices[0]["billNumber"] == "RCPT-1770000000000"

    summary = client.get("/api/dashboard/manager-summary", headers=auth).get_json()
    assert summary["totalBills"] == 0  # those check-ins are from February, not today


# ---------------------------------------------------------------------------
# The shape production actually turned out to have: a second, never-read
# system_config row left over from the single-row era. The live prices are in
# id=1, because SystemConfig.query.get(1) is the only row the old code read.
# ---------------------------------------------------------------------------

SECOND_PRICING_ROW = """
INSERT INTO system_config (id, plan_30_price, plan_60_price, extension_price)
    VALUES (2, 250, 300, 50);
"""


@pytest.fixture
def upgraded_app_with_stray_pricing(tmp_path):
    db_path = tmp_path / "legacy2.db"
    connection = sqlite3.connect(db_path)
    connection.executescript(OLD_SCHEMA)
    connection.executescript(OLD_ROWS)
    connection.executescript(SECOND_PRICING_ROW)
    connection.commit()
    connection.close()

    application = create_app(make_config(db_path))
    with application.app_context():
        yield application


def test_a_stray_pricing_row_does_not_displace_the_live_one(upgraded_app_with_stray_pricing):
    """The live row must keep winning, and the new zones must inherit from it --
    not from whichever row an unordered first() happened to return."""
    from app.services.defaults import get_or_create_system_config

    firms = Firm.query.order_by(Firm.id).all()

    # 275/350/60 is OLD_ROWS' id=1; the stray is 250/300/50.
    live = get_or_create_system_config(firms[0].id)
    assert (live.plan_30_price, live.plan_60_price, live.extension_price) == (275, 350, 60)
    assert live.id == 1, "the lowest id is the row the single-row era read"

    for firm in firms[1:]:
        config = get_or_create_system_config(firm.id)
        assert (config.plan_30_price, config.plan_60_price, config.extension_price) == (
            275, 350, 60
        ), f"{firm.code} inherited the stray row's prices"


def test_no_extra_pricing_row_is_invented_for_the_first_firm(upgraded_app_with_stray_pricing):
    """The bug this guards: a stale ORM snapshot made _ensure_firm_configs blind
    to the backfill, so it decided the first firm had no pricing row and created
    a duplicate from model defaults -- losing the live prices."""
    firms = Firm.query.order_by(Firm.id).all()
    first_firm_rows = SystemConfig.query.filter_by(firm_id=firms[0].id).count()

    # The two pre-existing rows both get attributed to the first firm, and that
    # is all -- nothing new is created for it.
    assert first_firm_rows == 2, "a third row means one was invented"
    assert SystemConfig.query.count() == 4  # 2 legacy + 1 each for the new zones
    for firm in firms[1:]:
        assert SystemConfig.query.filter_by(firm_id=firm.id).count() == 1
