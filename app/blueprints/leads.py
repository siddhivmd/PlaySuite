"""Leads API (the page at /admin/leads) and Meta's lead webhook.

    GET   /api/leads                 ?status= &centre=(id|none) &campaign= &form= &platform= &from= &to= &q= &page= &perPage=
    GET   /api/leads/meta            statuses, branches + managers, campaigns, forms, mock mode
    GET   /api/leads/<id>            one, with its answers and status history
    PATCH /api/leads/<id>            {name?, phone?, email?, city?, notes?}
    POST  /api/leads/<id>/assign     {centreId, managerId?}            (Super Admin)
    POST  /api/leads/<id>/status     {status, note?}
    POST  /api/leads/<id>/seen       marks it opened (clears "New")
    POST  /api/leads/test            "Add test lead"                    (MOCK_META_LEADS, Super Admin)

    GET   /webhooks/meta-leads       Meta's verification (hub.challenge)
    POST  /webhooks/meta-leads       Meta: a lead form was submitted (signed with META_APP_SECRET)

Super Admins see and do everything; a Manager or Party Manager sees their
branch's leads and can edit them and change the status, but not reassign.
"""
import hashlib
import hmac
import logging

from flask import Blueprint, current_app, g, jsonify, request

from ..lead_models import STATUSES
from ..security import role_required
from ..services import background
from ..services.leads import service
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

@leads_bp.route("/api/leads", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def list_leads():
    args = request.args
    status = (args.get("status") or "").strip().upper() or None
    if status and status not in STATUSES:
        raise LeadError("Please choose a valid status.")
    platform = (args.get("platform") or "").strip().lower() or None
    if platform and platform not in ("facebook", "instagram"):
        raise LeadError("Please choose Facebook or Instagram.")
    centre = (args.get("centre") or "").strip()
    return jsonify(service.list_leads(
        g.current_admin, status=status,
        centre_id="none" if centre == "none" else _int(centre, "centre", required=False),
        campaign=(args.get("campaign") or "").strip()[:200] or None, form=(args.get("form") or "").strip()[:200] or None,
        platform=platform, date_from=service.parse_date(args.get("from")), date_to=service.parse_date(args.get("to")),
        q=(args.get("q") or "").strip()[:80] or None,
        page=_int(args.get("page") or 1, "page", 1, 10000), per_page=_int(args.get("perPage") or 50, "perPage", 1, 200)))


@leads_bp.route("/api/leads/meta", methods=["GET"])
@role_required(*PAGE_ROLES, firm_optional=True)
def leads_meta():
    admin = g.current_admin
    branches = service.managers_by_branch()
    if admin.role != "super_admin":
        branches = [b for b in branches if b["id"] == admin.firm_id]
    return jsonify({"statuses": list(STATUSES), "branches": branches, **service.filter_options(admin),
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
    status = str(data.get("status") or "").strip().upper()
    note = _text(data.get("note"), "The note", 300)
    return jsonify(service.change_status(lead, g.current_admin, status, note).to_dict())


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
