"""Application configuration.

A single `.env` at the project root feeds environment-specific config
classes. Select one via the ``APP_ENV`` environment variable (see
``wsgi.py``) or by passing the class to ``create_app``.
"""
import os
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv

# app/config.py -> app -> project root
ROOT_DIR = Path(__file__).resolve().parent.parent

load_dotenv(ROOT_DIR / ".env")

DEMO_DB_PATH = ROOT_DIR / "demo" / "funkeymonkey_demo.db"


def _database_uri():
    """Build the SQLAlchemy URI. Set ``USE_SQLITE=true`` for a zero-setup
    local database; otherwise a remote MySQL URI is assembled from DB_*.

    ``DEMO=1`` always wins: the client demo runs on its own SQLite file
    (demo/funkeymonkey_demo.db, built by scripts/seed_funkeymonkey_demo.py),
    so sample data can never mix with a real branch's records."""
    if os.environ.get("DEMO") == "1":
        return f"sqlite:///{DEMO_DB_PATH}"
    if os.environ.get("USE_SQLITE") == "true":
        return f"sqlite:///{ROOT_DIR / 'funkeymonkey.db'}"

    user = quote_plus(os.environ.get("DB_USER", "CHANGE_ME"))
    password = quote_plus(os.environ.get("DB_PASSWORD", "CHANGE_ME"))
    host = os.environ.get("DB_HOST", "localhost")
    port = os.environ.get("DB_PORT", "3306")
    name = os.environ.get("DB_NAME", "funkeymonkey")
    return f"mysql+pymysql://{user}:{password}@{host}:{port}/{name}"


class BaseConfig:
    SQLALCHEMY_DATABASE_URI = _database_uri()
    # pool_pre_ping validates a pooled connection before use; pool_recycle
    # closes connections older than the value (seconds) so we never hand out a
    # link the MySQL server has already dropped (wait_timeout on shared/remote
    # MySQL is often as low as 300s). Together they prevent "server has gone
    # away" errors on idle gunicorn workers.
    #
    # pool_size/max_overflow are stated rather than left to SQLAlchemy's
    # defaults (5 and 10) so the total connection count is arithmetic instead of
    # a surprise. The pool is **per worker process**, so the ceiling is
    # gunicorn workers x (pool_size + max_overflow) — with the 2 workers and 4
    # threads DEPLOYMENT.md recommends, that is 2 x 10 = 20 against MySQL's
    # default limit of 151, and 10 per worker comfortably covers 4 threads.
    # Raise the worker count and this has to be recalculated: exhausting the
    # server's limit takes the whole site down, and it presents as a hang
    # rather than as an error.
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 280,
        "pool_size": 5,
        "max_overflow": 5,
    }
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "CHANGE_ME")
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", "CHANGE_ME")
    # Whether create_app refuses to start on a missing or placeholder secret
    # (see check_secrets below). Only ProductionConfig turns it on, so a
    # developer's machine and the test suite keep working without a .env.
    REQUIRE_STRONG_SECRETS = False
    # Meta's "App Secret" for the WhatsApp app. When set, the status webhook
    # (blueprints.webhooks) only accepts calls carrying a valid
    # X-Hub-Signature-256; left blank, it behaves as before.
    WHATSAPP_APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "")
    # How long a login lasts.
    #
    # It used to be 12 hours flat, which meant reception signed in again most
    # shifts — the token expired, the next request came back 401, and the app
    # wiped the session and bounced to the login screen. Nobody had done
    # anything wrong; the clock had simply run out.
    #
    # Sessions now slide: any authenticated request pushes the expiry out again
    # (see security._extend_session), so a device in regular use stays signed in
    # until someone actually logs out. The idle window only bites a device that
    # goes untouched for that long, and the absolute cap bounds even a device
    # used every day.
    SESSION_IDLE_DAYS = int(os.environ.get("SESSION_IDLE_DAYS", "60"))
    SESSION_ABSOLUTE_DAYS = int(os.environ.get("SESSION_ABSOLUTE_DAYS", "365"))
    # Once a token is this close to its absolute ceiling, any authenticated
    # request gets a fresh one back in the X-Renewed-Token response header
    # (security.renew_token_if_due), for the same login -- so a device in use
    # never reaches the ceiling and is never signed out by it.
    SESSION_RENEW_WITHIN_DAYS = int(os.environ.get("SESSION_RENEW_WITHIN_DAYS", "30"))
    # Sign-in throttling (blueprints.auth.LoginThrottle): this many wrong
    # passwords for one email from one address within the window, and that
    # pair waits until the oldest of them is LOGIN_LOCKOUT_MINUTES old.
    LOGIN_MAX_FAILURES = int(os.environ.get("LOGIN_MAX_FAILURES", "10"))
    LOGIN_LOCKOUT_MINUTES = int(os.environ.get("LOGIN_LOCKOUT_MINUTES", "15"))

    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@funkeymonkey.in")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "CHANGE_ME")

    # WhatsApp (Meta Cloud API) — parent notifications, e.g. cancellations.
    # Left unset in dev; services.notifications skips sending (logged) when
    # either is missing, so this is safe to leave blank until Meta approval.
    WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
    WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
    WHATSAPP_API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v20.0")
    # Shared secret Meta sends back during the webhook verification handshake
    # (app/blueprints/webhooks.py) — set this to whatever value you enter as
    # "Verify Token" when registering the webhook URL in Meta's dashboard.
    WHATSAPP_VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
    # The approved template each message uses, by its exact name in WhatsApp
    # Manager. Meta never lets a template be renamed, so a name created with a
    # typo is matched here rather than re-submitted for another review.
    WHATSAPP_CANCELLED_TEMPLATE = os.environ.get("WHATSAPP_CANCELLED_TEMPLATE", "session_cancelled")
    WHATSAPP_RECEIPT_TEMPLATE = os.environ.get("WHATSAPP_RECEIPT_TEMPLATE", "visit_receipt")
    WHATSAPP_PACKAGE_RECEIPT_TEMPLATE = os.environ.get("WHATSAPP_PACKAGE_RECEIPT_TEMPLATE", "package_receipt")
    WHATSAPP_EVENT_RECEIPT_TEMPLATE = os.environ.get("WHATSAPP_EVENT_RECEIPT_TEMPLATE", "event_receipt")
    # Spending cap (services.whatsapp_budget): what Meta charges per utility
    # message in India, and the monthly limit until an Admin sets one in
    # Settings. Check the current rate in WhatsApp Manager; this is an estimate.
    WHATSAPP_PRICE_PER_MESSAGE = float(os.environ.get("WHATSAPP_PRICE_PER_MESSAGE", "0.145"))
    WHATSAPP_MONTHLY_CAP = int(os.environ.get("WHATSAPP_MONTHLY_CAP", "1000"))
    # Automatic sends (receipts at checkout and package sale, cancellation
    # notices) go out in a background thread so the counter isn't kept waiting
    # on Meta (services.background). The tests run them inline.
    WHATSAPP_SEND_IN_BACKGROUND = True
    # The app's own timed work (services.scheduler): automatic check-out,
    # held entries, tablet requests, birthday wishes. On by default.
    SCHEDULER_ENABLED = os.environ.get("SCHEDULER_ENABLED", "true").lower() != "false"

    # ---- Funkey Monkey modules ----
    # Online payments run on the simulated gateway (services.payment_gateway);
    # these sign its callbacks and webhooks. Derived from SECRET_KEY if unset.
    PAYMENT_GATEWAY = os.environ.get("PAYMENT_GATEWAY", "simulated")
    PAYMENT_SIM_SECRET = os.environ.get("PAYMENT_SIM_SECRET", "")
    PAYMENT_SIM_WEBHOOK_SECRET = os.environ.get("PAYMENT_SIM_WEBHOOK_SECRET", "")
    # Customer notifications (services.notify): simulated and logged unless
    # configured. Email goes out when SMTP_HOST is set.
    NOTIFY_WHATSAPP_LIVE = os.environ.get("NOTIFY_WHATSAPP_LIVE", "false")
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = os.environ.get("SMTP_PORT", "587")
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_FROM = os.environ.get("SMTP_FROM", "")



class DevelopmentConfig(BaseConfig):
    DEBUG = True


class ProductionConfig(BaseConfig):
    DEBUG = False
    REQUIRE_STRONG_SECRETS = True


class TestingConfig(BaseConfig):
    TESTING = True


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}


# ---- Signing secrets ----
# SECRET_KEY and JWT_SECRET_KEY sign every staff login token and (through
# services.payment_gateway) the simulated gateway's callbacks. With the
# "CHANGE_ME" fallback above, anyone who has read .env.example can mint a
# token for the Super Admin, so a production start without real values is
# refused outright rather than allowed to run insecurely.
MIN_SECRET_LENGTH = 32  # HS256 wants a key of at least 32 bytes
_PLACEHOLDER_SECRETS = {"change_me", "changeme", "secret", "dev", "test", "password"}
_SECRET_ENV_NAMES = {"SECRET_KEY": "FLASK_SECRET_KEY", "JWT_SECRET_KEY": "JWT_SECRET_KEY"}


def weak_secrets(config):
    """Environment-variable names of the signing secrets that are missing, a
    placeholder, or shorter than MIN_SECRET_LENGTH."""
    weak = []
    for key, env_name in _SECRET_ENV_NAMES.items():
        value = str(config.get(key) or "").strip()
        if not value or value.lower() in _PLACEHOLDER_SECRETS or len(value) < MIN_SECRET_LENGTH:
            weak.append(env_name)
    return weak


def check_secrets(app):
    """Stops a production start with a plain explanation when a signing
    secret is not real. Development and testing are never blocked."""
    if not app.config.get("REQUIRE_STRONG_SECRETS") or app.debug or app.testing:
        return
    weak = weak_secrets(app.config)
    if weak:
        raise RuntimeError(
            "Refusing to start in production: " + " and ".join(weak)
            + f" must be set in .env to a random value of at least {MIN_SECRET_LENGTH} characters"
            " (not CHANGE_ME). Generate one with:"
            " python -c \"import secrets; print(secrets.token_hex(32))\""
        )
