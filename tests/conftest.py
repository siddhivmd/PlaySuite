"""Test harness.

Forces SQLite before ``app.config`` is imported: that module builds
``SQLALCHEMY_DATABASE_URI`` at import time from the project ``.env``, which on a
developer machine points at the **live MySQL**. Setting this first is what keeps
a test run from connecting to production.
"""
import os
import sys
from pathlib import Path

# Must happen before any `app.*` import — see the module docstring.
os.environ["USE_SQLITE"] = "true"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

from app import create_app  # noqa: E402
from app.config import BaseConfig  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AdminUser, Child, Customer, Firm  # noqa: E402
from app.services.defaults import TEST_SEED_FIRMS  # noqa: E402


def make_config(db_path):
    class TestConfig(BaseConfig):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        # pool_pre_ping / pool_recycle exist for remote MySQL; irrelevant here.
        SQLALCHEMY_ENGINE_OPTIONS = {}
        JWT_SECRET_KEY = "test-secret"
        # WhatsApp sends run inline, so a test sees their result straight away.
        WHATSAPP_SEND_IN_BACKGROUND = False
        # The tests drive the timed jobs themselves; a thread doing it too
        # would race them.
        SCHEDULER_ENABLED = False
        # Production is one branch; the suite keeps two more so the
        # branch-isolation tests still have something to isolate from.
        SEED_FIRMS = TEST_SEED_FIRMS

    return TestConfig


@pytest.fixture
def app(tmp_path):
    """A fresh app on its own SQLite file. ``create_app`` seeds the three fun
    zones and their pricing rows on the way up (see app._ensure_firms)."""
    application = create_app(make_config(tmp_path / "test.db"))
    with application.app_context():
        yield application


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "play_at_sale: keep the branch default where play time starts when the ticket is sold (no gate)",
    )
    config.addinivalue_line(
        "markers",
        "new_features_off: leave every zone's trial switch (system_config.new_features) "
        "at its default, off, instead of turning it on",
    )


@pytest.fixture(autouse=True)
def _gate_flow_unless_marked(request):
    """Branches now start play when the ticket is sold (no gate). Most tests
    were written for the gate flow (sell, then let the child in), which the
    code still has (Play Sessions' manual entry uses it), so they keep running
    with the setting off. Tests marked ``play_at_sale`` see the new default."""
    if "app" not in request.fixturenames or request.node.get_closest_marker("play_at_sale"):
        return
    request.getfixturevalue("app")
    from app.fm_models import FmSettings
    from app.services.fm_common import get_settings
    for firm in Firm.query.all():
        get_settings(firm.id)
    FmSettings.query.update({FmSettings.play_starts_at_sale: False})
    db.session.commit()


@pytest.fixture(autouse=True)
def _new_features_on(request):
    """Switches the trial features (services.features) on for every zone, so the
    tests written for them keep exercising them. Production starts with them on
    for one zone only; tests marked ``new_features_off`` see that default."""
    if "app" not in request.fixturenames or request.node.get_closest_marker("new_features_off"):
        return
    request.getfixturevalue("app")
    from app.models import SystemConfig
    from app.services.defaults import get_or_create_system_config

    for firm in Firm.query.all():
        get_or_create_system_config(firm.id)
    # Plenty of socks on the shelf: with the new features a sale of more socks
    # than Inventory holds is refused, and only test_socks_stock_rule.py (and
    # tests that set their own count) are about that.
    SystemConfig.query.update({SystemConfig.new_features: True, SystemConfig.socks_stock: 1000})
    db.session.commit()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def firms(app):
    """The three seeded zones, in id order."""
    return Firm.query.order_by(Firm.id).all()


def make_user(email, role, firm_id, password="pw12345", name=None):
    user = AdminUser(
        email=email,
        password_hash=generate_password_hash(password),
        name=name or email.split("@")[0],
        role=role,
        active=True,
        firm_id=firm_id,
    )
    db.session.add(user)
    db.session.commit()
    return user


def make_family(phone, kid_name="Aarav"):
    customer = Customer(name="Parent", phone=phone, email="", address="")
    db.session.add(customer)
    db.session.commit()
    child = Child(parent_id=customer.id, name=kid_name, gender="Male")
    db.session.add(child)
    db.session.commit()
    return customer, child


def login(client, email, password="pw12345"):
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.get_json()
    return response.get_json()["token"]


def stock_gifts(*names, stock=100):
    """Puts ``names`` in every zone's gift Inventory with plenty of stock, for
    tests about something other than the stock rule (test_gift_stock_rule.py):
    a zone with the new features refuses a gift that isn't on the shelf."""
    from app.models import GiftOption

    for firm in Firm.query.all():
        for name in names:
            db.session.add(GiftOption(firm_id=firm.id, name=name, stock_quantity=stock, active=True))
    db.session.commit()


def headers(token, firm_id=None):
    result = {"Authorization": f"Bearer {token}"}
    if firm_id is not None:
        result["X-Firm-Id"] = str(firm_id)
    return result
