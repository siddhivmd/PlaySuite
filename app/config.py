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
    # Birthday invitation cards (services.invitations): an approved utility
    # template with an IMAGE header and two body parameters, {{1}} the parent's
    # name and {{2}} the birthday child's name.
    WHATSAPP_INVITATION_TEMPLATE = os.environ.get("WHATSAPP_INVITATION_TEMPLATE", "party_invitation")
    # The kid's play & nutrition report (services.play_reports): an approved
    # utility template with a DOCUMENT header and one body parameter, {{1}}
    # the child's name.
    WHATSAPP_PLAY_REPORT_TEMPLATE = os.environ.get("WHATSAPP_PLAY_REPORT_TEMPLATE", "play_report")
    # The site's public address (https://…), for links in messages sent from a
    # background job. Blank: taken from the request when there is one.
    PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "")
    # Spending cap (services.whatsapp_budget): what Meta charges per utility
    # message in India, and the monthly limit until an Admin sets one in
    # Settings. Check the current rate in WhatsApp Manager; this is an estimate.
    WHATSAPP_PRICE_PER_MESSAGE = float(os.environ.get("WHATSAPP_PRICE_PER_MESSAGE", "0.145"))
    WHATSAPP_MONTHLY_CAP = int(os.environ.get("WHATSAPP_MONTHLY_CAP", "1000"))
    # ---- Leads from Meta lead-form ads (app/services/leads, docs/META_LEADS.md) ----
    # MOCK_META_LEADS=true never calls Meta and turns on "Add test lead", so the
    # page can be tried before the Facebook Page is connected. On unless false.
    MOCK_META_LEADS = os.environ.get("MOCK_META_LEADS", "true").lower() != "false"
    META_PAGE_ID = os.environ.get("META_PAGE_ID", "")
    # A long-lived Page access token with leads_retrieval permission.
    META_PAGE_ACCESS_TOKEN = os.environ.get("META_PAGE_ACCESS_TOKEN", "")
    # The Meta app's secret: Meta signs every lead webhook with it.
    META_APP_SECRET = os.environ.get("META_APP_SECRET", "")
    # Any long random text, typed in the Meta app's webhook settings too.
    META_LEADS_VERIFY_TOKEN = os.environ.get("META_LEADS_VERIFY_TOKEN", "")
    META_GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v20.0")
    # How often the safety check asks Meta for leads the webhook may have missed.
    META_LEADS_SYNC_MINUTES = int(os.environ.get("META_LEADS_SYNC_MINUTES", "10") or 10)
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
    # The simulator lets anyone "pay" without money moving, so outside
    # development, tests and the DEMO=1 client demo it is switched off unless
    # this is set to true on purpose (services.payment_gateway.simulator_enabled).
    PAYMENT_SIMULATOR_ALLOWED = os.environ.get("PAYMENT_SIMULATOR_ALLOWED", "false").lower() == "true"
    DEMO_MODE = os.environ.get("DEMO") == "1"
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

    # ---- Birthday party enquiries (WhatsApp inbox via Periskope) ----
    # Off switch for the whole module: false hides the menu item and the Overview card,
    # stops the polling, and every enquiry page, API and webhook answers 404.
    ENQUIRIES_ENABLED = os.environ.get("ENQUIRIES_ENABLED", "true").lower() != "false"
    # Periskope -> Settings -> Integrations -> Webhooks -> Signing Key. Without it the
    # webhook refuses everything (503).
    PERISKOPE_SIGNING_KEY = os.environ.get("PERISKOPE_SIGNING_KEY", "")
    # Periskope -> Settings -> Integrations -> API. Optional in phase 1 (contact names).
    PERISKOPE_API_KEY = os.environ.get("PERISKOPE_API_KEY", "")
    # The central business number as Periskope knows it: country code + number, digits
    # only (e.g. 919876512340). Messages on any other number of the workspace are ignored.
    PERISKOPE_PHONE = os.environ.get("PERISKOPE_PHONE", "")
    # Optional: ignore events from any other Periskope workspace.
    PERISKOPE_ORG_ID = os.environ.get("PERISKOPE_ORG_ID", "")
    PERISKOPE_API_BASE = os.environ.get("PERISKOPE_API_BASE", "https://api.periskope.app/v1")
    # The "send a test message" tool and the "Simulate a lead" menu. Always on in
    # development, tests and DEMO=1; on a real server only when this is true on purpose.
    ENQUIRY_SIMULATOR_ALLOWED = os.environ.get("ENQUIRY_SIMULATOR_ALLOWED", "false").lower() == "true"

    # ---- Lead sources (Facebook / Instagram / Messenger / Google Ads / agencies) ----
    # The birthday enquiries' Meta webhook (/webhooks/meta) uses the same Meta app and
    # Page as the Leads page, so META_APP_SECRET, META_PAGE_ACCESS_TOKEN and
    # META_GRAPH_VERSION are the ones defined above. When META_APP_SECRET is set, every
    # POST to /webhooks/meta must carry a valid X-Hub-Signature-256; when blank it is
    # refused (503) unless the enquiry simulator is allowed. For Messenger names the Page
    # token also needs pages_messaging.
    # Any random string; type the same one into the Meta app's webhook "Verify token"
    # for the callback https://<server>/webhooks/meta.
    META_VERIFY_TOKEN = os.environ.get("META_VERIFY_TOKEN", "")
    # The "Key" typed into the Google Ads lead form's webhook. Blank is accepted only
    # while the enquiry simulator is allowed.
    GOOGLE_LEAD_KEY = os.environ.get("GOOGLE_LEAD_KEY", "")
    # WhatsApp numbers of party agencies, comma-separated, each optionally followed by
    # =Agency name: "919900000001=PartyWala Agency, 919900000002". A message from one
    # of these is read as a list of leads (one enquiry per person), not as a customer.
    AGENCY_NUMBERS = os.environ.get("AGENCY_NUMBERS", "")
    # Where files kept with an enquiry (an agency's Excel sheet) are stored.
    ENQUIRY_MEDIA_DIR = os.environ.get("ENQUIRY_MEDIA_DIR", "") or str(ROOT_DIR / "instance" / "enquiry_media")



class DevelopmentConfig(BaseConfig):
    DEBUG = True


class ProductionConfig(BaseConfig):
    DEBUG = False
    # create_app refuses to start on placeholder secrets (see WEAK_SECRETS).
    ENFORCE_SECRETS = True


# Values that must never sign tokens on a real server: with a known key anyone
# can forge a login (create_app refuses to start with them in production).
WEAK_SECRETS = {"", "CHANGE_ME", "changeme", "secret", "dev"}


def insecure_settings(config):
    """Names of secret settings still on a placeholder value."""
    return [name for name in ("SECRET_KEY", "JWT_SECRET_KEY")
            if str(config.get(name) or "").strip() in WEAK_SECRETS or len(str(config.get(name) or "")) < 16]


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
