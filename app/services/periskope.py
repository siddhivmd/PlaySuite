"""Periskope: the WhatsApp tool the central business number runs on.

Two directions:

* In. Periskope posts every message on the workspace's phones to
  ``/webhooks/periskope`` (blueprints.enquiries). ``signature_valid`` checks
  that a call really came from Periskope, and ``parse_event`` turns the
  payload into a ``ParsedMessage``, or says in a word why it is not one for
  the enquiries inbox (a group, another workspace, a deleted message...).
* Out. A small REST client: ``get_contact_name`` now, ``send_text`` for
  replying from the portal later. With PERISKOPE_API_KEY empty (the default,
  and always in the tests) it never makes a call.

Only fields Periskope documents are read (docs.periskope.app: the webhook
introduction, message.created, the message object, send message, get
contact). Nothing here logs a message body, a full phone number or a key.
"""
import hashlib
import hmac
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import quote

import requests
from flask import current_app

from .fm_common import FmError

logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.periskope.app/v1"
TIMEOUT_SECONDS = 10
MESSAGE_CREATED = "message.created"
SIGNATURE_HEADER = "x-periskope-signature"

# A one-to-one chat: country code + number, then @c.us. Groups end in @g.us,
# and status updates come from status@broadcast.
ONE_TO_ONE_CHAT = re.compile(r"^(\d{7,15})@c\.us$")

# WhatsApp's own notices in a chat ("messages are end-to-end encrypted", a
# group change, a deleted message's stub): never something a customer typed.
SYSTEM_MESSAGE_TYPES = frozenset({
    "e2e_notification", "notification", "notification_template", "group_notification", "gp2",
    "protocol", "broadcast_notification", "debug", "revoked", "reaction",
})

# Column widths in wa_messages (enquiry_models.WaMessage).
MESSAGE_ID_MAX = 191
UNIQUE_ID_MAX = 100
MESSAGE_TYPE_MAX = 20
MEDIA_URL_MAX = 1000
MEDIA_MIME_MAX = 100
MEDIA_NAME_MAX = 255
SENDER_LABEL_MAX = 255
# A Text column holds 65,535 bytes, and an emoji is 4 of them in utf8mb4.
# WhatsApp texts are far shorter; this only stops a freak one failing to save.
BODY_MAX = 16000

# What the person at the screen is told when a call to Periskope fails.
NOT_CONFIGURED = "The Periskope API is not set up on this server yet. Please set PERISKOPE_API_KEY."
PHONE_OFF = ("The WhatsApp phone connected to Periskope is switched off or cannot be reached. "
             "Please check it in Periskope and try again.")
BAD_KEY = "Periskope did not accept the API key. Please check PERISKOPE_API_KEY."
REFUSED = "Periskope did not accept the message. Please check it and try again."
BUSY = "Periskope is busy at the moment. Please try again in a minute."
FAILED = "Periskope could not process the request. Please try again shortly."
UNREACHABLE = "Periskope could not be reached. Please try again shortly."


class PeriskopeError(FmError):
    """A call to Periskope that failed, worded for the person at the screen.

    ``status`` is what the portal should answer with (502 when Periskope
    refused, 503 when it could not be reached, was busy or is not set up)
    -- never Periskope's own 401, which the portal would read as "you are
    signed out". Periskope's status and error code are kept beside it."""

    def __init__(self, message, status=502, upstream_status=None, code=None):
        super().__init__(message, status)
        self.upstream_status = upstream_status
        self.code = code


@dataclass
class ParsedMessage:
    """One message from a one-to-one chat on the business number."""
    message_id: str
    chat_id: str
    # Country code + number, digits only.
    phone: str
    from_me: bool = False
    # "" when the message has no text.
    body: str = ""
    message_type: str = "chat"
    unique_id: str | None = None
    # http(s) links only.
    media_url: str | None = None
    media_mime: str | None = None
    media_name: str | None = None
    # Naive UTC.
    sent_at: datetime = field(default_factory=datetime.utcnow)
    performed_by: str | None = None


def digits(value):
    """Only the digits of ``value`` ("+91 98765-43210" -> "919876543210")."""
    return re.sub(r"\D", "", str(value or ""))


# ── Webhook: signature ────────────────────────────────────────────────────

def _hex_hmac(secret, body):
    return hmac.new(secret, body, hashlib.sha256).hexdigest().encode("ascii")


def _compact_json(raw):
    """The body as JavaScript's JSON.stringify writes it, which is what
    Periskope's own sample signs; None when it is not JSON."""
    try:
        return json.dumps(json.loads(raw), separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        return None


def signature_valid(raw, header_value, key):
    """Whether ``header_value`` (x-periskope-signature) is the hex HMAC-SHA256
    of this request body, keyed with the workspace's signing key.

    Checked against the raw bytes first and, failing that, against the body
    re-serialised compactly: Periskope's sample computes the signature over
    ``JSON.stringify`` of the parsed body, which can differ from the bytes on
    the wire only in spacing. An optional ``sha256=`` prefix is accepted.
    Constant-time comparisons throughout."""
    if not key or not isinstance(header_value, str):
        return False
    sent = header_value.strip()
    if sent[:7].lower() == "sha256=":
        sent = sent[7:].strip()
    if not sent:
        return False
    sent = sent.lower().encode("utf-8", "replace")
    secret = key.encode("utf-8")
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    raw = raw or b""
    if hmac.compare_digest(_hex_hmac(secret, raw), sent):
        return True
    compact = _compact_json(raw)
    return compact is not None and compact != raw and hmac.compare_digest(_hex_hmac(secret, compact), sent)


# ── Webhook: timestamps ───────────────────────────────────────────────────

_TIMESTAMP = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|[+-]\d{2}(?::?\d{2})?)?$",
    re.IGNORECASE,
)
_EPOCH = datetime(1970, 1, 1)


def _from_epoch(number):
    # Milliseconds once the number is past what seconds could be (year 5138).
    seconds = number / 1000 if abs(number) >= 100_000_000_000 else number
    return _EPOCH + timedelta(seconds=seconds)


def _parse_timestamp(value):
    """Naive UTC, or None when ``value`` is not a time."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return _from_epoch(value)
        if not isinstance(value, str):
            return None
        text = value.strip()
        if re.fullmatch(r"\d+(\.\d+)?", text):
            return _from_epoch(float(text))
        match = _TIMESTAMP.match(text)
        if not match:
            return None
        year, month, day, hour, minute, second, fraction, zone = match.groups()
        moment = datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0),
                          int((fraction or "0")[:6].ljust(6, "0")))
        if zone and zone.upper() != "Z":
            sign = -1 if zone[0] == "-" else 1
            zone_digits = zone[1:].replace(":", "")
            offset = timedelta(hours=int(zone_digits[:2]), minutes=int(zone_digits[2:4] or 0))
            moment -= sign * offset
        return moment
    except (ValueError, OverflowError, OSError):
        return None


def parse_timestamp(value):
    """A Periskope time as naive UTC. Accepts the forms seen in its payloads
    ("2024-05-13 11:19:34+00", "2026-01-15T09:30:00+00:00"), with or without
    fractional seconds, "Z" or any offset ("+05:30", "+0530", "+05"), and
    epoch seconds or milliseconds. Anything unreadable is taken as now."""
    parsed = _parse_timestamp(value)
    return parsed if parsed is not None else datetime.utcnow()


def _plausible(moment):
    """A message time to keep: anything before 2000 or more than a day ahead
    is a broken clock or a misread number, and would pin the enquiry's
    "latest message" to a nonsense date. Such a message is filed as now."""
    now = datetime.utcnow()
    if moment.year < 2000 or moment > now + timedelta(days=1):
        return now
    return moment


# ── Webhook: the event ────────────────────────────────────────────────────

def _text(value, limit):
    """A short optional string field: None when absent or blank."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    value = str(value).strip()
    return value[:limit] or None


def _http_url(value):
    """A media link worth keeping: http(s) only (older payloads carry a
    relative /storage/... path, useless outside Periskope), whole, and short
    enough for the column -- a link cut short would be a broken one."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value.lower().startswith(("https://", "http://")) or len(value) > MEDIA_URL_MAX:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        return None
    return value


def _truthy(value):
    return value is True or value == 1 or (isinstance(value, str) and value.strip().lower() == "true")


def _fit_message_id(message_id):
    """WhatsApp ids are ~60 characters; one longer than the column keeps its
    start and a hash of the whole, so it still matches its own redelivery."""
    if len(message_id) <= MESSAGE_ID_MAX:
        return message_id
    return message_id[:MESSAGE_ID_MAX - 41] + "#" + hashlib.sha1(message_id.encode("utf-8")).hexdigest()


def parse_event(payload):
    """``(ParsedMessage, None)`` for a message in a one-to-one chat on the
    business number, else ``(None, reason)`` with a short machine reason:

    event_type      not a message.created event
    other_org       PERISKOPE_ORG_ID is set and this is another workspace
    other_phone     PERISKOPE_PHONE is set and this is another phone of it
    not_one_to_one  a group, status@broadcast or anything not <number>@c.us
    deleted         the message was deleted
    system_message  a WhatsApp notice, not something anyone typed
    no_message_id   no message id (or no readable message at all)

    ``data`` may arrive as a JSON string as well as an object."""
    if not isinstance(payload, dict) or payload.get("event_type") != MESSAGE_CREATED:
        return None, "event_type"
    data = payload.get("data")
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data)
        except (ValueError, TypeError, RecursionError):
            data = None
    if not isinstance(data, dict):
        return None, "no_message_id"

    cfg = current_app.config
    org_id = str(cfg.get("PERISKOPE_ORG_ID") or "").strip().lower()
    if org_id:
        sent_org = payload.get("org_id") or data.get("org_id")
        if str(sent_org or "").strip().lower() != org_id:
            return None, "other_org"
    business_phone = digits(cfg.get("PERISKOPE_PHONE"))
    if business_phone and digits(data.get("org_phone")) != business_phone:
        return None, "other_phone"

    chat_id = data.get("chat_id")
    match = ONE_TO_ONE_CHAT.match(chat_id.strip()) if isinstance(chat_id, str) else None
    if not match:
        return None, "not_one_to_one"
    if data.get("is_deleted"):
        return None, "deleted"
    message_type = _text(data.get("message_type"), MESSAGE_TYPE_MAX) or "chat"
    if message_type.lower() in SYSTEM_MESSAGE_TYPES:
        return None, "system_message"
    message_id = data.get("message_id")
    message_id = str(message_id).strip() if isinstance(message_id, (str, int)) and not isinstance(
        message_id, bool) else ""
    if not message_id:
        return None, "no_message_id"

    body = data.get("body")
    if body is None or isinstance(body, (dict, list)):
        body = ""
    body = str(body)[:BODY_MAX]
    media = data.get("media") if isinstance(data.get("media"), dict) else {}
    return ParsedMessage(
        message_id=_fit_message_id(message_id),
        unique_id=_text(data.get("unique_id"), UNIQUE_ID_MAX),
        chat_id=match.group(0),
        phone=match.group(1),
        from_me=_truthy(data.get("from_me")),
        body=body,
        message_type=message_type,
        media_url=_http_url(media.get("path")),
        media_mime=_text(media.get("mimetype"), MEDIA_MIME_MAX),
        media_name=_text(media.get("filename"), MEDIA_NAME_MAX),
        sent_at=_plausible(parse_timestamp(data.get("timestamp") or payload.get("timestamp"))),
        performed_by=_text(data.get("performed_by"), SENDER_LABEL_MAX),
    ), None


# ── REST API ──────────────────────────────────────────────────────────────

def api_configured():
    """Whether an API key is set. Without one nothing here calls Periskope."""
    return bool(str(current_app.config.get("PERISKOPE_API_KEY") or "").strip())


def _masked(path):
    """A request path fit for the log: a phone number in it keeps only its
    last four digits."""
    return re.sub(r"\d{6,}", lambda m: "…" + m.group(0)[-4:], path)


def _error_code(response):
    """Periskope's error code (e.g. UNAUTHORIZED_ERROR) for the log, if the
    body has one; its message is not logged, as it may quote the request."""
    try:
        code = response.json().get("code")
    except (ValueError, AttributeError):
        return None
    return code[:40] if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", code[:40]) else None


def _failure(status):
    """(message, the portal's status) for Periskope answering ``status``."""
    if status == 400:
        return PHONE_OFF, 502
    if status in (401, 403):
        return BAD_KEY, 502
    if status == 422:
        return REFUSED, 502
    if status == 429:
        return BUSY, 503
    return FAILED, 502


def _request(method, path, json=None):
    """Calls the Periskope API and returns the decoded JSON body. Raises
    PeriskopeError on any failure, after logging it (method, masked path,
    status and Periskope's error code -- never the key or a message body)."""
    cfg = current_app.config
    key = str(cfg.get("PERISKOPE_API_KEY") or "").strip()
    if not key:
        raise PeriskopeError(NOT_CONFIGURED, 503)
    base = (str(cfg.get("PERISKOPE_API_BASE") or "").strip() or DEFAULT_API_BASE).rstrip("/")
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    phone = digits(cfg.get("PERISKOPE_PHONE"))
    if phone:
        headers["x-phone"] = phone
    where = f"{method} {_masked(path)}"
    try:
        response = requests.request(method, base + path, json=json, headers=headers, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        # The exception's own text names the URL, phone number included.
        logger.warning("Periskope %s failed: %s", where, type(exc).__name__)
        raise PeriskopeError(UNREACHABLE, 503)
    status = response.status_code
    if status >= 400:
        code = _error_code(response)
        logger.warning("Periskope %s answered %s (%s)", where, status, code or "no error code")
        message, our_status = _failure(status)
        raise PeriskopeError(message, our_status, upstream_status=status, code=code)
    try:
        return response.json()
    except ValueError:
        logger.warning("Periskope %s answered %s with a body that is not JSON", where, status)
        raise PeriskopeError(FAILED, 502, upstream_status=status)


def get_contact_name(chat_id):
    """The name Periskope has for this contact (``contact_name``), or None.
    Never raises: a failed lookup is logged and simply leaves the name
    blank."""
    if not api_configured():
        return None
    try:
        data = _request("GET", "/contacts/" + quote(str(chat_id or ""), safe="@."))
    except PeriskopeError:
        return None  # already logged
    except Exception as exc:  # noqa: BLE001 -- a name is never worth an error
        logger.warning("Periskope contact lookup failed: %s", type(exc).__name__)
        return None
    name = data.get("contact_name") if isinstance(data, dict) else None
    if not isinstance(name, str):
        return None
    return name.strip() or None


def send_text(chat_id, text):
    """Queues a text message to ``chat_id`` from the business number.
    Returns Periskope's answer (``{"status": "queued", "unique_id", "queue_id",
    ...}``); raises PeriskopeError on failure."""
    data = _request("POST", "/message/send", json={"chat_id": chat_id, "message": text})
    if not isinstance(data, dict):
        raise PeriskopeError(FAILED, 502)
    return data
