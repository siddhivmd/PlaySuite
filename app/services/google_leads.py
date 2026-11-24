"""Google Ads lead form webhook (POST /webhooks/google-leads).

The body is the whole lead (developers.google.com/google-ads/webhook/docs):
``lead_id``, ``user_column_data`` [{column_id, string_value, column_name?}],
``api_version``, ``form_id``, ``campaign_id``, ``adgroup_id``,
``creative_id``, ``google_key``, ``is_test``, ``gcl_id``,
``lead_submit_time``. Ids are int64 and stay exact (json.loads keeps them as
Python ints; they are stored as text). Unknown fields are ignored, and
``google_key`` is never stored or logged.

Google expects 200 with "{}"; a 4xx is not retried, a 5xx is. The webhook
carries no campaign or form names (those need the Google Ads API), so they
are filed as "Google campaign <id>" / "Google form <id>".
"""
import hmac
import json
import logging

from flask import current_app

from . import enquiries as enq
from . import lead_ingest
from .lead_ingest import Lead

logger = logging.getLogger(__name__)

SOURCE = "google_form"
# lead_id prefix of the sample leads the "Simulate a lead" menu sends.
SAMPLE_PREFIX = "sample-"


def decode(raw):
    """The body as a dict, or None when it is not a JSON object."""
    try:
        data = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def key_valid(given):
    """GOOGLE_LEAD_KEY, compared in constant time. With no key set, only a
    server where the simulator is allowed accepts the call."""
    expected = str(current_app.config.get("GOOGLE_LEAD_KEY") or "")
    if not expected:
        return enq.simulator_allowed()
    return isinstance(given, str) and hmac.compare_digest(expected.encode("utf-8"), given.encode("utf-8"))


def _id(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.0f}"
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def columns(payload):
    """[(column_id, question label, answer)] in form order."""
    rows = []
    for column in payload.get("user_column_data") or []:
        if not isinstance(column, dict):
            continue
        column_id = str(column.get("column_id") or "").strip().upper()
        value = column.get("string_value")
        value = str(value).strip() if value is not None and not isinstance(value, (dict, list)) else ""
        if not value:
            continue
        label = column.get("column_name")
        label = label.strip() if isinstance(label, str) and label.strip() else lead_ingest.question_label(
            column_id.lower())
        rows.append((column_id, label, value))
    return rows


def process(payload):
    """One lead -> LeadResult (``duplicate`` for a lead_id already on file)."""
    lead_id = _id(payload.get("lead_id"))
    cols = columns(payload)
    by_id = {}
    for column_id, _label, value in cols:
        by_id.setdefault(column_id, value)
    name = by_id.get("FULL_NAME") or " ".join(filter(None, [by_id.get("FIRST_NAME"), by_id.get("LAST_NAME")]))
    form_id, campaign_id, adgroup_id = _id(payload.get("form_id")), _id(payload.get("campaign_id")), _id(
        payload.get("adgroup_id"))
    form_name = f"Google form {form_id}" if form_id else None
    answers = lead_ingest.answer_rows((label, value) for _cid, label, value in cols)
    extra = ["(A test lead sent from Google Ads.)"] if payload.get("is_test") is True else []
    return lead_ingest.ingest_lead(Lead(
        source=SOURCE, lead_id=f"google:{lead_id}", name=name or None,
        phone=by_id.get("PHONE_NUMBER") or by_id.get("WORK_PHONE"), answers=answers, form_name=form_name,
        campaign_name=f"Google campaign {campaign_id}" if campaign_id else None,
        ad_name=f"Ad group {adgroup_id}" if adgroup_id else None,
        body=lead_ingest.summary_text(SOURCE, form_name, answers, extra), channel="lead_form",
        sent_at=lead_ingest.lead_time(payload.get("lead_submit_time")),
    ))
