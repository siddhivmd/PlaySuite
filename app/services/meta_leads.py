"""Meta webhooks (POST /webhooks/meta, once its signature is checked):

* ``object: "page"`` -- ``changes`` with ``field: "leadgen"`` (a Facebook or
  Instagram lead form; the webhook carries only ids, so the answers and the
  form's name come from the Graph API) and ``messaging`` (Messenger chats).
* ``object: "instagram"`` -- ``messaging`` (Instagram DMs).

Anything else (``whatsapp_business_account``: WhatsApp comes in through
Periskope; delivery and read receipts; our own echoes) is ignored.

The lead simulator hands its payloads straight to ``process``; only the
signature check in front of it is skipped.
"""
import logging

from . import lead_ingest
from . import meta_graph
from .lead_ingest import Lead, LeadResult

logger = logging.getLogger(__name__)

# The answers that name the person, in the order they are tried.
NAME_KEYS = ("full_name", "name", "your_name", "parent_name", "parent's_name")
PHONE_KEYS = ("phone_number", "phone", "mobile_number", "mobile", "whatsapp_number", "contact_number")
ATTACHMENT_TYPES = {"image": "image", "video": "video", "audio": "audio", "file": "document"}


def process(payload):
    """Every lead and message in one webhook body -> [LeadResult]."""
    if not isinstance(payload, dict):
        return []
    obj = payload.get("object")
    entries = payload.get("entry") if isinstance(payload.get("entry"), list) else []
    results = []
    if obj not in ("page", "instagram"):
        logger.info("Meta webhook ignored: object %s is not handled here", str(obj)[:40])
        return results
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if obj == "page":
            for change in entry.get("changes") or []:
                if isinstance(change, dict) and change.get("field") == "leadgen":
                    results.append(_leadgen(change.get("value")))
            results.extend(_messaging(entry, "messenger", "messenger"))
        else:
            results.extend(_messaging(entry, "instagram_dm", "instagram"))
    return results


def _str_id(value):
    """An id as text: Meta sends some as numbers, and int64 ids must not be
    rounded (json.loads keeps them exact as Python ints)."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.0f}"
    return str(value).strip()


def _field_values(field_data):
    """Graph field_data -> [(key, "value, value")], in form order."""
    pairs = []
    for item in field_data if isinstance(field_data, list) else []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("name") or "").strip()
        values = item.get("values")
        values = values if isinstance(values, list) else [values]
        text = ", ".join(str(v).strip() for v in values if v is not None and str(v).strip())
        if key and text:
            pairs.append((key, text))
    return pairs


def _leadgen(value):
    value = value if isinstance(value, dict) else {}
    leadgen_id = _str_id(value.get("leadgen_id"))
    if not leadgen_id:
        return LeadResult("ignored", reason="no_lead_id")
    lead_id = lead_ingest.fit_id(f"leadgen:{leadgen_id}")
    if lead_ingest.message_on_file(lead_id) is not None or lead_ingest.enquiry_on_file(lead_id) is not None:
        return LeadResult("duplicate")

    data = meta_graph.get_lead(leadgen_id)
    source = "instagram_form" if str(data.get("platform") or "").lower() == "ig" else "facebook_form"
    pairs = _field_values(data.get("field_data"))
    by_key = {key.lower(): text for key, text in pairs}

    def pick(keys):
        return next((by_key[k] for k in keys if by_key.get(k)), None)

    name = pick(NAME_KEYS) or " ".join(filter(None, [by_key.get("first_name"), by_key.get("last_name")])) or None
    form_name = meta_graph.get_form_name(data.get("form_id") or value.get("form_id"))
    answers = lead_ingest.answer_rows((lead_ingest.question_label(key), text) for key, text in pairs)
    extra = []
    if not data:
        # No token (or Meta refused): the lead still arrives, for a person to look up in Meta.
        extra.append(f"The answers could not be read from Meta (lead id {leadgen_id}). "
                     "Please open the lead in Meta Business Suite.")
    return lead_ingest.ingest_lead(Lead(
        source=source, lead_id=lead_id, name=name, phone=pick(PHONE_KEYS), answers=answers,
        form_name=form_name, campaign_name=data.get("campaign_name"), ad_name=data.get("ad_name"),
        body=lead_ingest.summary_text(source, form_name, answers, extra), channel="lead_form",
        sent_at=lead_ingest.lead_time(data.get("created_time") or value.get("created_time")),
        needs_review=not data,
    ))


def _messaging(entry, source, channel):
    """Messenger (object=page) and Instagram DMs (object=instagram) share
    the same ``messaging`` events."""
    results = []
    account_id = _str_id(entry.get("id"))
    for event in entry.get("messaging") or []:
        if not isinstance(event, dict):
            continue
        message = event.get("message")
        sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
        sender_id = _str_id(sender.get("id"))
        # Receipts, reactions and postbacks have no message; an echo is our own.
        if not isinstance(message, dict) or not message.get("mid") or not sender_id:
            continue
        if message.get("is_echo") or (account_id and sender_id == account_id):
            continue
        attachments = message.get("attachments") if isinstance(message.get("attachments"), list) else []
        first = attachments[0] if attachments and isinstance(attachments[0], dict) else {}
        payload = first.get("payload") if isinstance(first.get("payload"), dict) else {}
        text = message.get("text") if isinstance(message.get("text"), str) else ""
        message_type = "chat" if text or not first else ATTACHMENT_TYPES.get(first.get("type"), "document")
        results.append(lead_ingest.ingest_chat(
            source, channel, sender_id, _str_id(message.get("mid")), body=text, message_type=message_type,
            media_url=payload.get("url"), sent_at=lead_ingest.lead_time(event.get("timestamp")),
            resolve_name=lambda sid=sender_id: meta_graph.get_profile_name(sid, channel),
        ))
    return results
