"""Meta AI Ads API (the page at /admin/leads) and Meta's lead webhook.

    GET   /api/leads                 ?status=(NOT_REPLIED|REPLIED) &outcome=(BOOKED|NOT_INTERESTED|none)
                                     &source=(meta_form|whatsapp) &centre=(id|none) &campaign= &form= &platform=
                                     &from= &to= &q= &page= &perPage=   -> items, total, summary (the tiles)
    GET   /api/leads/count           leads not replied to yet (the sidebar badge)
    GET   /api/leads/export.csv      the filtered leads as CSV (formula-safe)
    GET   /api/leads/meta            statuses, outcomes, sources, centres + managers, campaigns, forms
    GET   /api/leads/<id>            one, with its answers / messages and history
    PATCH /api/leads/<id>            {name?, phone?, email?, city?, notes?}
    POST  /api/leads/<id>/assign     {centreId, managerId?}            (Admin)
    POST  /api/leads/<id>/status     {status?, outcome?, note?}        replied / not replied, outcome
    POST  /api/leads/<id>/seen       marks it opened (clears "New")
    POST  /api/leads/import          multipart "file": Meta's leads CSV (Admin)
    POST  /api/leads/test            "Add test lead"                    (MOCK_META_LEADS, Admin)
    POST  /api/leads/samples         "Generate sample leads", ~25       (MOCK_META_LEADS, Admin)
    DELETE /api/leads/samples        "Remove sample leads": every is_test lead and its history (Admin)
    POST  /api/leads/simulate-whatsapp  {name, phone, message}: a pretend incoming WhatsApp message,
                                     through the WhatsApp webhook's own code (MOCK_META_LEADS, Admin)

    GET   /webhooks/meta-leads       Meta's verification (hub.challenge)
    POST  /webhooks/meta-leads       Meta: a lead form was submitted (signed with META_APP_SECRET)

WhatsApp leads arrive on the WhatsApp webhook (blueprints/webhooks.py).

The Admin (super_admin) sees every lead and sends leads to centres; a Centre
Manager sees only their centre's leads and can reply, edit and change the
status, but not send a lead elsewhere.
"""
import hashlib
import hmac
import logging
import time
import uuid

from flask import Blueprint, Response, current_app, g, jsonify, request

from ..extensions import db
from ..lead_models import OUTCOMES, SOURCES, STATUSES, Lead
from ..security import role_required
from ..services import background
from ..services.leads import csv_import, service
from ..services.leads.service import LeadError
from ..services.validation import has_markup_chars, is_valid_email, is_valid_phone

leads_bp = Blueprint("leads", __name__)
logger = logging.getLogger(__name__)

PAGE_ROLES = service.PAGE_ROLES


@leads_bp.errorhandler(LeadError)
def _lead_error(exc):
    return jsonify({"error": exc.message}), exc.status


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise LeadError("The details must be sent as a JSON object.")
    return data


def _int(value, name, low=1, high=10**9, required=True):
    if value in (None, "") and not required:
        return None
    if isinstance(value, bool):
        raise LeadError(f"{name} must be a whole number.")
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise LeadError(f"{name} must be a whole number.")
    if not low <= number <= high:
        raise LeadError(f"{name} must be between {low} and {high}.")
    return number


def _text(value, label, limit):
    if value is not None and not isinstance(value, str):
        raise LeadError(f"{label} must be text.")
    value = " ".join((value or "").split())
    if len(value) > limit:
        raise LeadError(f"{label} can be up to {limit} characters.")
    if has_markup_chars(value):
        raise LeadError(f"{label} cannot contain < or >.")
    return value


# ── The page's API ──────────────────────────────────────────────────────

def _filters():
    args = request.args
    status = (args.get("status") or "").strip().upper() or None
    if status and status not in STATUSES:
        raise LeadError("Please choose Replied or Not replied.")
    outcome = (args.get("outcome") or "").strip().upper() or None
    if outcome == "NONE":
        outcome = "none"
    elif outcome and outcome not in OUTCOMES:
        raise LeadError("Please choose Booked, Not interested or no outcome.")
    source = (args.get("source") or "").strip().lower() or None
    if source and source not in SOURCES:
        raise LeadError("Please choose Meta form or WhatsApp.")
    platform = (args.get("platform") or "").strip().lower() or None
    if platform and platform not in ("facebook", "instagram", "whatsapp"):
        raise LeadError("Please choose Facebook, Instagram or WhatsApp.")
    centre = (args.get("centre") or "").strip()
    return dict(
        status=status, outcome=outcome, source=source,
        centre_id="none" if centre == "none" else _int(centre, "centre", required=False),
        campaign=(args.get("campaign") or "").strip()[:200] or None, form=(args.get("form") or "").strip()[:200] or None,
        platform=platform, date_from=service.parse_date(args.get("from")), date_to=service.parse_date(args.get("to")),
        q=(args.get("q") or "").strip()[:80] or None)


@leads_bp.route("/api/leads", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def list_leads():
    args = request.args
    return jsonify(service.list_leads(
        g.current_admin, page=_int(args.get("page") or 1, "page", 1, 10000),
        per_page=_int(args.get("perPage") or 50, "perPage", 1, 200), **_filters()))


@leads_bp.route("/api/leads/count", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def count_leads():
    return jsonify({"notReplied": service.unreplied_count(g.current_admin)})


@leads_bp.route("/api/leads/export.csv", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def export_leads():
    body = csv_import.export_csv(service.export_rows(g.current_admin, **_filters()))
    return Response(body, mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="meta-ai-ads-leads.csv"',
                             "Cache-Control": "no-store"})


@leads_bp.route("/api/leads/import", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def import_leads():
    """Meta's Leads Center CSV. Small and text only."""
    if request.content_length and request.content_length > csv_import.MAX_BYTES + 64 * 1024:
        raise LeadError("The file is too large. Please upload a CSV of up to 2 MB.", 413)
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        raise LeadError("Please choose a CSV file.")
    if not upload.filename.lower().endswith((".csv", ".tsv", ".txt")):
        raise LeadError("Please upload a .csv file.")
    data = upload.stream.read(csv_import.MAX_BYTES + 1)
    return jsonify(csv_import.import_csv(data))


@leads_bp.route("/api/leads/meta", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def leads_meta():
    admin = g.current_admin
    branches = service.managers_by_branch()
    if admin.role != "super_admin":
        branches = [b for b in branches if b["id"] == admin.firm_id]
    return jsonify({"statuses": list(STATUSES), "outcomes": list(OUTCOMES), "sources": list(SOURCES),
                    "branches": branches, **service.filter_options(admin),
                    "mock": bool(current_app.config.get("MOCK_META_LEADS", True)),
                    "canAssign": admin.role == "super_admin", "role": admin.role, "userId": admin.id})


@leads_bp.route("/api/leads/<int:lead_id>", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def get_lead(lead_id):
    return jsonify(service.detail(service.get_visible(g.current_admin, lead_id)))


@leads_bp.route("/api/leads/<int:lead_id>", methods=["PATCH"])
@role_required(*PAGE_ROLES, firm_optional=True)
def update_lead(lead_id):
    lead = service.get_visible(g.current_admin, lead_id)
    data = _body()
    fields = {}
    if "name" in data:
        fields["name"] = _text(data.get("name"), "Name", 200)
        if not fields["name"]:
            raise LeadError("Please enter the lead's name.")
    if "phone" in data:
        phone = service.local_phone(_text(data.get("phone"), "Phone", 20))
        if phone and not is_valid_phone(phone):
            raise LeadError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
        fields["phone"] = phone
    if "email" in data:
        email = _text(data.get("email"), "Email", 255).lower()
        if email and not is_valid_email(email):
            raise LeadError("Please enter a valid email address, such as name@example.com.")
        fields["email"] = email
    if "city" in data:
        fields["city"] = _text(data.get("city"), "City", 120)
    if "notes" in data:
        notes = data.get("notes")
        if notes is not None and not isinstance(notes, str):
            raise LeadError("Notes must be text.")
        notes = (notes or "").strip()
        if len(notes) > 2000:
            raise LeadError("Notes can be up to 2000 characters.")
        if has_markup_chars(notes):
            raise LeadError("Notes cannot contain < or >.")
        fields["notes"] = notes
    if not fields:
        raise LeadError("Nothing to update. Please change the name, phone, email, city or notes.")
    return jsonify(service.update_details(lead, fields).to_dict())


@leads_bp.route("/api/leads/<int:lead_id>/assign", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def assign_lead(lead_id):
    lead = service.get_visible(g.current_admin, lead_id)
    data = _body()
    return jsonify(service.assign(lead, g.current_admin, _int(data.get("centreId"), "Branch"),
                                  _int(data.get("managerId"), "Manager", required=False)).to_dict())


@leads_bp.route("/api/leads/<int:lead_id>/status", methods=["POST"])
@role_required(*PAGE_ROLES, firm_optional=True)
def change_status(lead_id):
    lead = service.get_visible(g.current_admin, lead_id)
    data = _body()
    status = str(data.get("status") or "").strip().upper() or None
    note = _text(data.get("note"), "The note", 300)
    kwargs = {}
    if "outcome" in data:
        outcome = data.get("outcome")
        if outcome is not None and not isinstance(outcome, str):
            raise LeadError("Please choose Booked, Not interested or no outcome.")
        kwargs["outcome"] = (outcome or "").strip().upper() or None
    if status is None and not kwargs and not note:
        raise LeadError("Please choose Replied or Not replied, or an outcome.")
    return jsonify(service.set_reply(lead, g.current_admin, status=status, note=note, **kwargs).to_dict())


@leads_bp.route("/api/leads/<int:lead_id>/seen", methods=["POST"])
@role_required(*PAGE_ROLES, firm_optional=True)
def mark_seen(lead_id):
    return jsonify(service.mark_seen(service.get_visible(g.current_admin, lead_id)).to_dict())


@leads_bp.route("/api/leads/test", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def add_test_lead():
    """A pretend lead-form submission, through the same code as a real one."""
    if not current_app.config.get("MOCK_META_LEADS", True):
        raise LeadError("Test leads can only be added while MOCK_META_LEADS is on. "
                        "Use Meta's Lead Ads Testing Tool instead.", 404)
    data = _body()
    name = _text(data.get("name"), "Name", 200)
    phone = service.local_phone(_text(data.get("phone"), "Phone", 20))
    email = _text(data.get("email"), "Email", 255).lower()
    if not name:
        raise LeadError("Please enter the lead's name.")
    if not is_valid_phone(phone):
        raise LeadError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
    if email and not is_valid_email(email):
        raise LeadError("Please enter a valid email address, such as name@example.com.")
    answers = {}
    for key, label in (("partyDate", "party_date"), ("kids", "number_of_kids")):
        value = _text(data.get(key), label, 100)
        if value:
            answers[label] = value
    platform = (data.get("platform") or "facebook").strip().lower()
    lead = service.add_test_lead(
        name=name, phone=phone, email=email, city=_text(data.get("city"), "City", 120), answers=answers,
        campaign=_text(data.get("campaign"), "Campaign", 200), ad=_text(data.get("ad"), "Ad", 200),
        form=_text(data.get("form"), "Form", 200), platform=platform if platform in ("facebook", "instagram") else "facebook")
    return jsonify(lead.to_dict()), 201


# ── Mock mode: sample leads and a pretend WhatsApp message ─────────────

def _mock_only():
    if not current_app.config.get("MOCK_META_LEADS", True):
        raise LeadError("Sample leads are only for trying the page while MOCK_META_LEADS is on.", 403)


@leads_bp.route("/api/leads/samples", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def generate_samples():
    _mock_only()
    from ..services.leads.demo import generate_samples as generate

    return jsonify({"added": generate(g.current_admin)}), 201


@leads_bp.route("/api/leads/samples", methods=["DELETE"])
@role_required("super_admin", firm_optional=True)
def remove_samples():
    """Deletes sample and test leads only (is_test), never a real one."""
    from ..services.leads.demo import remove_samples as remove

    return jsonify({"removed": remove()})


@leads_bp.route("/api/leads/simulate-whatsapp", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def simulate_whatsapp():
    """Builds the body WhatsApp's Cloud API would post for one incoming text
    message and hands it to the webhook's own handler -- only the signature
    check is skipped, as nothing comes from outside. A second message from
    the same mobile within 30 days is added to the same lead."""
    _mock_only()
    from . import webhooks

    data = _body()
    name = _text(data.get("name"), "Name", 200)
    phone = service.local_phone(_text(data.get("phone"), "Mobile", 20))
    message = data.get("message")
    if message is not None and not isinstance(message, str):
        raise LeadError("The message must be text.")
    message = (message or "").strip()
    if not is_valid_phone(phone):
        raise LeadError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
    if not message:
        raise LeadError("Please type the message they sent.")
    if len(message) > 1000:
        raise LeadError("The message can be up to 1000 characters.")
    if has_markup_chars(message):
        raise LeadError("The message cannot contain < or >.")
    wa_id = f"91{phone}"
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "MOCK-WABA", "changes": [{
        "field": "messages", "value": {
            "messaging_product": "whatsapp", "metadata": {"phone_number_id": "MOCK"},
            "contacts": [{"profile": {"name": name}, "wa_id": wa_id}],
            "messages": [{"from": wa_id, "id": f"wamid.MOCK{uuid.uuid4().hex[:24]}", "timestamp": str(int(time.time())),
                          "type": "text", "text": {"body": message}}]}}]}]}
    before = {lid for (lid,) in db.session.query(Lead.id).filter(Lead.phone == phone).all()}
    webhooks.process_payload(payload, signed=False)
    db.session.expire_all()
    lead = (Lead.query.filter(Lead.phone == phone, Lead.source == "whatsapp")
            .order_by(Lead.last_message_at.desc(), Lead.id.desc()).first())
    if lead is None:
        raise LeadError("The message could not be stored. Please try again.", 500)
    lead.is_test = True   # removable with "Remove sample leads"
    db.session.commit()
    return jsonify({"lead": lead.to_dict(), "created": lead.id not in before}), 200


# ── Meta's webhook ──────────────────────────────────────────────────────

@leads_bp.route("/webhooks/meta-leads", methods=["GET"])
def verify_meta_webhook():
    token = current_app.config.get("META_LEADS_VERIFY_TOKEN")
    if (request.args.get("hub.mode") == "subscribe" and token
            and hmac.compare_digest(str(request.args.get("hub.verify_token") or ""), token)):
        return request.args.get("hub.challenge", ""), 200
    return jsonify({"error": "Webhook verification failed. The mode or verify token does not match."}), 403


def _signature_ok(secret):
    sent = request.headers.get("X-Hub-Signature-256", "")
    if not sent.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), request.get_data(cache=True), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sent[len("sha256="):].strip().lower(), expected)


@leads_bp.route("/webhooks/meta-leads", methods=["POST"])
def meta_leads_webhook():
    secret = current_app.config.get("META_APP_SECRET")
    if secret and not _signature_ok(secret):
        logger.warning("Meta lead webhook refused: missing or wrong X-Hub-Signature-256")
        return jsonify({"error": "The X-Hub-Signature-256 header is missing or does not match the request body."}), 401
    if not secret and not current_app.config.get("MOCK_META_LEADS", True):
        # Connected to Meta but unsigned: anyone could post fake leads.
        logger.error("Meta lead webhook refused: META_APP_SECRET is not set")
        return jsonify({"error": "The webhook is not configured."}), 503
    payload = request.get_json(silent=True)
    if service.parse_webhook(payload):
        # Answered at once; the lead is fetched from Meta just after.
        background.run_soon(service.ingest_webhook, payload)
    return jsonify({"ok": True})
