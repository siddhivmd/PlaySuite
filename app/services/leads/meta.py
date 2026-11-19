"""Meta's Graph API, for lead-form leads (Facebook / Instagram Instant Forms).

    fetch_lead(leadgen_id)          -> one lead with its answers, ad and campaign
    form_name(form_id)              -> the form's name (cached)
    page_forms()                    -> the Page's lead forms
    form_leads(form_id, since)      -> the form's leads since a time (safety check, import)

Needs META_PAGE_ACCESS_TOKEN (a Page token with leads_retrieval). In
MOCK_META_LEADS mode nothing here is called: test leads are made locally.
"""
import json
import logging
from datetime import datetime

import requests
from flask import current_app

logger = logging.getLogger("leads.meta")

LEAD_FIELDS = "id,created_time,field_data,ad_id,ad_name,adset_name,campaign_name,form_id,platform,is_organic"
TIMEOUT = 15
MAX_PAGES = 50   # 50 pages x 100 leads: plenty for one sync, and never an endless loop

_form_names = {}


class MetaError(Exception):
    pass


def configured():
    cfg = current_app.config
    return not cfg.get("MOCK_META_LEADS", True) and bool(cfg.get("META_PAGE_ACCESS_TOKEN"))


def _get(path, params=None, url=None):
    cfg = current_app.config
    token = cfg.get("META_PAGE_ACCESS_TOKEN")
    if not token:
        raise MetaError("META_PAGE_ACCESS_TOKEN is not set.")
    version = cfg.get("META_GRAPH_VERSION") or "v20.0"
    try:
        if url:   # a "next" page link already carries every parameter
            response = requests.get(url, timeout=TIMEOUT)
        else:
            response = requests.get(f"https://graph.facebook.com/{version}/{path}",
                                    params={**(params or {}), "access_token": token}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise MetaError(f"Meta could not be reached: {exc.__class__.__name__}") from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code >= 400 or (isinstance(data, dict) and data.get("error")):
        error = (data.get("error") or {}) if isinstance(data, dict) else {}
        raise MetaError(f"Meta refused the request: {error.get('message') or response.status_code}")
    return data


def fetch_lead(leadgen_id):
    return _get(str(leadgen_id), {"fields": LEAD_FIELDS})


def form_name(form_id):
    if not form_id:
        return ""
    if form_id not in _form_names:
        try:
            _form_names[form_id] = str(_get(str(form_id), {"fields": "name"}).get("name") or "")
        except MetaError as exc:
            logger.warning("Form %s name not read: %s", form_id, exc)
            return ""
    return _form_names[form_id]


def _paged(path, params):
    data = _get(path, params)
    for _ in range(MAX_PAGES):
        for row in data.get("data") or []:
            yield row
        nxt = (data.get("paging") or {}).get("next")
        if not nxt:
            return
        data = _get(None, url=nxt)


def page_forms():
    page_id = current_app.config.get("META_PAGE_ID")
    if not page_id:
        raise MetaError("META_PAGE_ID is not set.")
    return list(_paged(f"{page_id}/leadgen_forms", {"fields": "id,name,status", "limit": 100}))


def form_leads(form_id, since=None):
    params = {"fields": LEAD_FIELDS, "limit": 100}
    if since is not None:
        stamp = int((since - datetime(1970, 1, 1)).total_seconds())
        params["filtering"] = json.dumps([{"field": "time_created", "operator": "GREATER_THAN", "value": stamp}])
    return _paged(f"{form_id}/leads", params)
