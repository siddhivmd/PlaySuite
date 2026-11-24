"""Meta's Graph API, read-only: lead form answers, form names and the names
of Messenger / Instagram senders.

Lookups answer, in this order, from:
1. what the lead simulator stored for this id (only while the simulator is
   allowed -- services.lead_sim_data), so a simulated lead never calls Meta;
2. the Graph API, with META_PAGE_ACCESS_TOKEN;
3. nothing ({} / None) when no token is set: logged, never raised.

Never raises, and never logs a token, a name or an answer.
"""
import logging
import re
from urllib.parse import quote

import requests
from flask import current_app

from . import lead_sim_data

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.facebook.com"
TIMEOUT_SECONDS = 10
LEAD_FIELDS = "id,created_time,field_data,ad_id,ad_name,adset_name,campaign_name,form_id,platform,is_organic"

# Form names barely ever change: kept per process so a busy campaign asks once.
_form_names = {}
_FORM_CACHE_MAX = 500


def configured():
    return bool(str(current_app.config.get("META_PAGE_ACCESS_TOKEN") or "").strip())


def _version():
    version = str(current_app.config.get("META_GRAPH_VERSION") or "").strip()
    return version if re.fullmatch(r"v\d+\.\d+", version) else "v21.0"


def get_object(object_id, fields):
    """The Graph object ``object_id`` with ``fields``, or {}."""
    object_id = str(object_id or "").strip()
    if not object_id:
        return {}
    simulated = lead_sim_data.graph(object_id)
    if simulated is not None:
        return dict(simulated)
    token = str(current_app.config.get("META_PAGE_ACCESS_TOKEN") or "").strip()
    if not token:
        logger.warning("Meta Graph lookup skipped: META_PAGE_ACCESS_TOKEN is not set")
        return {}
    url = f"{GRAPH_BASE}/{_version()}/{quote(object_id, safe='')}"
    try:
        response = requests.get(url, params={"fields": fields}, headers={"Authorization": f"Bearer {token}"},
                                timeout=TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        logger.warning("Meta Graph lookup failed: %s", type(exc).__name__)
        return {}
    if response.status_code >= 400:
        code = None
        try:
            code = (response.json().get("error") or {}).get("code")
        except (ValueError, AttributeError):
            pass
        logger.warning("Meta Graph lookup answered %s (error code %s)", response.status_code, code)
        return {}
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def get_lead(leadgen_id):
    return get_object(leadgen_id, LEAD_FIELDS)


def get_form_name(form_id):
    form_id = str(form_id or "").strip()
    if not form_id:
        return None
    simulated = lead_sim_data.graph(form_id)
    if simulated is not None:
        name = simulated.get("name")
        return (name.strip() or None) if isinstance(name, str) else None
    if form_id in _form_names:
        return _form_names[form_id]
    name = get_object(form_id, "name").get("name")
    name = (name.strip() or None) if isinstance(name, str) else None
    if name:
        if len(_form_names) >= _FORM_CACHE_MAX:
            _form_names.clear()
        _form_names[form_id] = name
    return name


def get_profile_name(user_id, channel):
    """A Messenger sender's first and last name, or an Instagram sender's
    name (else username). None when Meta will not say."""
    fields = "name,username" if channel == "instagram" else "first_name,last_name"
    data = get_object(user_id, fields)
    name = data.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    parts = [data.get("first_name"), data.get("last_name")]
    full = " ".join(p.strip() for p in parts if isinstance(p, str) and p.strip())
    if full:
        return full
    username = data.get("username")
    return username.strip() if isinstance(username, str) and username.strip() else None
