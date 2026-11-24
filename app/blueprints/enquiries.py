"""Birthday party enquiries: the WhatsApp inbox fed by Periskope.

Page
    GET   /admin/enquiries[?e=<id>]               the inbox (auth by the page's JS guard)
Webhooks (no sign-in)
    POST  /webhooks/periskope                     WhatsApp, signed with PERISKOPE_SIGNING_KEY;
                                                  a message from an AGENCY_NUMBERS number is
                                                  an agency's list of leads
    GET   /webhooks/meta                          Meta's subscription handshake (META_VERIFY_TOKEN)
    POST  /webhooks/meta                          lead forms, Messenger, Instagram DMs
                                                  (X-Hub-Signature-256 with META_APP_SECRET)
    POST  /webhooks/google-leads                  Google Ads lead forms (google_key = GOOGLE_LEAD_KEY);
                                                  the only route here that answers CORS
Staff API (Super Admin and Branch Managers; services.enquiries decides who
sees which enquiry, and an enquiry someone may not see is a 404)
    GET   /api/enquiries                          one page of a tab
    GET   /api/enquiries/summary                  counts for tabs, cards and the sidebar badge
    GET   /api/enquiries/<id>                     detail: conversation, activity, permissions
    PATCH /api/enquiries/<id>                     name, party date, children, notes
    POST  /api/enquiries/<id>/notes               add a note
    POST  /api/enquiries/<id>/assign              Super Admin: assign / reassign
    POST  /api/enquiries/<id>/status              Super Admin: close / reopen
    GET   /api/enquiries/assignees                Super Admin: branches and their managers
    GET   /api/enquiries/settings                 Super Admin
    PATCH /api/enquiries/settings                 Super Admin
    POST  /api/enquiries/simulate                 Super Admin: a test message (where allowed)
    GET   /api/enquiries/<id>/messages/<mid>/file a file kept with the enquiry (an agency's sheet)
"Simulate a lead" (Super Admin, and only where the simulator is allowed: else 404)
    POST  /api/enquiries/simulate/<kind>          one lead from a source (services.lead_simulator.KINDS)
    GET   /api/enquiries/simulate/lookup?leadId=  the enquiry a sample Google lead became
    POST  /api/enquiries/simulate/clear           delete simulated data only

With ENQUIRIES_ENABLED false every one of these answers 404.
"""
import hashlib
import hmac
import json
import logging
import os
import traceback
from functools import wraps

from flask import Blueprint, Response, abort, current_app, g, jsonify, render_template, request, send_file, url_for

from ..enquiry_models import BirthdayEnquiry, WaMessage
from ..extensions import db
from ..security import FirmScopeError, get_current_admin, resolve_firm_id
from ..services import agency
from ..services import enquiries as enq
from ..services import google_leads
from ..services import lead_simulator
from ..services import meta_leads
from ..services import periskope
from ..services import periskope_inbound
from ..services.fm_common import FmError

enquiries_bp = Blueprint("enquiries", __name__)

logger = logging.getLogger(__name__)

STAFF = ("super_admin", "manager")
NOT_FOUND = "Not found."


@enquiries_bp.before_request
def _module_switch():
    """ENQUIRIES_ENABLED=false: the whole module is gone -- page, API and
    webhook alike answer 404."""
    if current_app.config.get("ENQUIRIES_ENABLED", True):
        return None
    if request.path.startswith(("/api/", "/webhooks/")):
        return jsonify({"error": NOT_FOUND}), 404
    abort(404)


def _staff(fn):
    """security.role_required("super_admin", "manager", firm_optional=True),
    except that the branch a Super Admin has selected never refuses the
    request. The inbox shows the Super Admin every branch whatever is
    selected, and security.resolve_firm_id would read this API's own
    ``?firmId=`` filter (which also takes "none") as a branch selection and
    refuse it. Admin-only actions are checked in services.enquiries, which
    tells a manager "Only the Super Admin can …" (403)."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        admin = get_current_admin()
        if not admin:
            return jsonify({"error": "Please sign in to continue."}), 401
        if admin.role not in STAFF:
            return jsonify({"error": "You do not have permission to perform this action."}), 403
        g.current_admin = admin
        try:
            g.firm_id = resolve_firm_id(admin)
        except FirmScopeError:
            g.firm_id = None
        return fn(*args, **kwargs)

    return wrapper


def _err(exc):
    db.session.rollback()
    body = {"error": exc.message}
    if getattr(exc, "field", None):
        body["field"] = exc.field
    return jsonify(body), exc.status


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


# ── Page ─────────────────────────────────────────────────────────────────

@enquiries_bp.route("/admin/enquiries")
def admin_enquiries_page():
    # The "Simulate a lead" menu is only drawn where the simulator is
    # allowed (and the page script shows it to the Super Admin only).
    shorts = {s["code"]: s["short"] for s in enq.source_list()}
    simulate = [{"kind": kind, "source": source, "label": label, "short": shorts.get(source, source)}
                for kind, (source, label) in lead_simulator.KINDS.items()] if enq.simulator_allowed() else []
    return render_template("admin/enquiries.html", active_page="enquiries", simulate_items=simulate,
                           enquiry_sources=enq.source_list())


# ── Webhook ──────────────────────────────────────────────────────────────

def _log_failure(what, exc):
    """Where it failed, without the exception's text: a database error's
    text carries the statement's parameters -- the customer's message and
    phone number."""
    frames = "".join(traceback.format_tb(exc.__traceback__)).rstrip()
    logger.error("%s (%s)\n%s", what, type(exc).__name__, frames)


@enquiries_bp.route("/webhooks/periskope", methods=["POST"])
def periskope_webhook():
    """Every message on the workspace's phones (Periskope's message.created).
    Answers 200 only once the message is saved (or deliberately ignored), so
    a redelivery after any failure can still succeed; a repeat of a message
    already saved changes nothing."""
    key = str(current_app.config.get("PERISKOPE_SIGNING_KEY") or "").strip()
    if not key:
        logger.warning("Periskope webhook refused: PERISKOPE_SIGNING_KEY is not set")
        return jsonify({"error": "The Periskope webhook is not set up on this server yet. "
                                 "Please set PERISKOPE_SIGNING_KEY."}), 503
    raw = request.get_data(cache=True)
    if not periskope.signature_valid(raw, request.headers.get(periskope.SIGNATURE_HEADER), key):
        logger.warning("Periskope webhook refused: the %s header is missing or does not match the body",
                       periskope.SIGNATURE_HEADER)
        return jsonify({"error": "The x-periskope-signature header is missing or does not match the "
                                 "request body."}), 401
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    try:
        result = periskope_inbound.handle(payload)
    except Exception as exc:  # noqa: BLE001 -- a 500 lets a redelivery try again
        db.session.rollback()
        _log_failure("Periskope webhook: the message could not be saved", exc)
        return jsonify({"error": "The message could not be saved. Please try again."}), 500
    if result.result == "agency":
        return jsonify({"ok": True, "result": "agency", "enquiries": len(result.enquiry_ids)})
    return jsonify({"ok": True, "result": result.result, "reason": result.reason})


# ── Webhook: Meta (Facebook & Instagram lead forms, Messenger, Instagram DMs) ──

def _meta_signature_valid(raw, header_value, secret):
    """X-Hub-Signature-256: "sha256=" + the hex HMAC-SHA256 of the raw body,
    keyed with the app secret. Constant-time."""
    if not isinstance(header_value, str) or not header_value.strip():
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw or b"", hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), header_value.strip().lower().encode("utf-8", "replace"))


@enquiries_bp.route("/webhooks/meta", methods=["GET"])
def meta_webhook_verify():
    """The handshake Meta does when the callback URL is saved: echo
    hub.challenge only for the right hub.verify_token."""
    token = str(current_app.config.get("META_VERIFY_TOKEN") or "")
    given = request.args.get("hub.verify_token", "")
    if (request.args.get("hub.mode") == "subscribe" and token
            and hmac.compare_digest(token.encode("utf-8"), given.encode("utf-8"))):
        return Response(request.args.get("hub.challenge", "")[:200], 200, mimetype="text/plain")
    logger.warning("Meta webhook verification refused (verify token %s)", "set" if token else "not set")
    return jsonify({"error": "The verify token does not match."}), 403


@enquiries_bp.route("/webhooks/meta", methods=["POST"])
def meta_webhook():
    """Every lead form, Messenger message and Instagram DM Meta sends.
    Answers 200 once everything in it is saved (a repeat changes nothing),
    and 500 otherwise so that Meta delivers it again."""
    secret = str(current_app.config.get("META_APP_SECRET") or "")
    raw = request.get_data(cache=True)
    if secret:
        if not _meta_signature_valid(raw, request.headers.get("X-Hub-Signature-256"), secret):
            logger.warning("Meta webhook refused: the X-Hub-Signature-256 header is missing or does not match")
            return jsonify({"error": "The X-Hub-Signature-256 header is missing or does not match the "
                                     "request body."}), 401
    elif not enq.simulator_allowed():
        logger.warning("Meta webhook refused: META_APP_SECRET is not set")
        return jsonify({"error": "The Meta webhook is not set up on this server yet. Please set "
                                 "META_APP_SECRET."}), 503
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        return jsonify({"error": "The request body must be a JSON object."}), 400
    try:
        results = meta_leads.process(payload)
    except Exception as exc:  # noqa: BLE001 -- a 500 lets Meta deliver it again
        db.session.rollback()
        _log_failure("Meta webhook: the lead could not be saved", exc)
        return jsonify({"error": "The lead could not be saved. Please try again."}), 500
    logger.info("Meta webhook (%s): %s", str(payload.get("object"))[:40],
                ", ".join(r.result for r in results) or "nothing to file")
    return Response("EVENT_RECEIVED", 200, mimetype="text/plain")


# ── Webhook: Google Ads lead forms ───────────────────────────────────────

def _cors(response):
    """Google Ads' "Send test data" and online testers post from a browser,
    which reports "Failed to fetch" without these. Safe here: the route
    checks google_key and uses no cookies. No other route sends them."""
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Access-Control-Max-Age"] = "600"
    return response


def _google_error(message, status):
    return _cors(jsonify({"message": message})), status


@enquiries_bp.route("/webhooks/google-leads", methods=["POST", "OPTIONS"])
def google_leads_webhook():
    """Google expects 200 with "{}"; a 4xx is not retried, a 5xx is."""
    if request.method == "OPTIONS":
        return _cors(Response(status=204))
    payload = google_leads.decode(request.get_data(cache=True))
    if payload is None:
        return _google_error("The request body must be a JSON object.", 400)
    if not google_leads.key_valid(payload.get("google_key")):
        logger.warning("Google lead refused: google_key does not match (key %s)",
                       "set" if current_app.config.get("GOOGLE_LEAD_KEY") else "not set")
        return _google_error("Invalid google_key.", 401)
    lead_id = payload.get("lead_id")
    if isinstance(lead_id, bool) or not isinstance(lead_id, (str, int)) or not str(lead_id).strip() \
            or len(str(lead_id)) > 255:
        return _google_error("lead_id is required.", 400)
    try:
        result = google_leads.process(payload)
    except Exception as exc:  # noqa: BLE001 -- a 500 lets Google deliver it again
        db.session.rollback()
        _log_failure("Google lead webhook: the lead could not be saved", exc)
        return _google_error("The lead could not be saved. Please try again.", 500)
    # Ids only: never a name, a number or an answer.
    logger.info("Google lead %s: %s (enquiry %s, test %s)", hashlib.sha1(str(lead_id).encode()).hexdigest()[:10],
                result.result, result.enquiry_id, payload.get("is_test") is True)
    return _cors(Response("{}", 200, mimetype="application/json"))


# ── Staff API ────────────────────────────────────────────────────────────

@enquiries_bp.route("/api/enquiries", methods=["GET"])
@_staff
def list_enquiries():
    try:
        return jsonify(enq.list_enquiries(g.current_admin, request.args))
    except FmError as exc:
        return _err(exc)


@enquiries_bp.route("/api/enquiries/summary", methods=["GET"])
@_staff
def enquiry_summary():
    return jsonify(enq.summary(g.current_admin))


@enquiries_bp.route("/api/enquiries/<int:enquiry_id>", methods=["GET"])
@_staff
def enquiry_detail(enquiry_id):
    try:
        return jsonify(enq.detail(g.current_admin, enquiry_id))
    except FmError as exc:
        return _err(exc)


@enquiries_bp.route("/api/enquiries/<int:enquiry_id>", methods=["PATCH"])
@_staff
def enquiry_update(enquiry_id):
    try:
        enquiry = enq.update_details(g.current_admin, enquiry_id, _body())
        return jsonify(enq.detail_view(g.current_admin, enquiry))
    except FmError as exc:
        return _err(exc)


@enquiries_bp.route("/api/enquiries/<int:enquiry_id>/notes", methods=["POST"])
@_staff
def enquiry_note(enquiry_id):
    try:
        enquiry = enq.add_note(g.current_admin, enquiry_id, _body())
        return jsonify(enq.detail_view(g.current_admin, enquiry))
    except FmError as exc:
        return _err(exc)


@enquiries_bp.route("/api/enquiries/<int:enquiry_id>/assign", methods=["POST"])
@_staff
def enquiry_assign(enquiry_id):
    try:
        enquiry = enq.assign(g.current_admin, enquiry_id, _body())
        return jsonify(enq.detail_view(g.current_admin, enquiry))
    except FmError as exc:
        return _err(exc)


@enquiries_bp.route("/api/enquiries/<int:enquiry_id>/status", methods=["POST"])
@_staff
def enquiry_status(enquiry_id):
    try:
        enquiry = enq.change_status(g.current_admin, enquiry_id, _body())
        return jsonify(enq.detail_view(g.current_admin, enquiry))
    except FmError as exc:
        return _err(exc)


@enquiries_bp.route("/api/enquiries/assignees", methods=["GET"])
@_staff
def enquiry_assignees():
    try:
        return jsonify(enq.assignees(g.current_admin))
    except FmError as exc:
        return _err(exc)


def _settings_response():
    return jsonify(enq.settings_view(
        url_for("enquiries.periskope_webhook", _external=True),
        {"meta": url_for("enquiries.meta_webhook", _external=True),
         "google": url_for("enquiries.google_leads_webhook", _external=True)}))


@enquiries_bp.route("/api/enquiries/settings", methods=["GET"])
@_staff
def enquiry_settings():
    if not enq.is_admin(g.current_admin):
        return jsonify({"error": "Only the Super Admin can open the enquiry settings."}), 403
    return _settings_response()


@enquiries_bp.route("/api/enquiries/settings", methods=["PATCH"])
@_staff
def enquiry_settings_update():
    try:
        enq.update_settings(g.current_admin, _body())
    except FmError as exc:
        return _err(exc)
    return _settings_response()


@enquiries_bp.route("/api/enquiries/simulate", methods=["POST"])
@_staff
def enquiry_simulate():
    if not enq.simulator_allowed():
        return jsonify({"error": NOT_FOUND}), 404
    try:
        return jsonify(enq.simulate(g.current_admin, _body()))
    except FmError as exc:
        return _err(exc)


# ── Files kept with an enquiry ───────────────────────────────────────────

@enquiries_bp.route("/api/enquiries/<int:enquiry_id>/messages/<int:message_id>/file", methods=["GET"])
@_staff
def enquiry_message_file(enquiry_id, message_id):
    """A file kept on this server with one of the enquiry's messages (an
    agency's lead sheet). The same visibility as the enquiry itself."""
    try:
        enquiry = enq.get_visible(g.current_admin, enquiry_id)
    except FmError as exc:
        return _err(exc)
    message = WaMessage.query.filter(WaMessage.id == message_id, WaMessage.enquiry_id == enquiry.id).first()
    path = agency.stored_path(message.stored_file) if message is not None and message.stored_file else None
    if not path or not os.path.isfile(path):
        return jsonify({"error": "This file is no longer on the server."}), 404
    return send_file(path, as_attachment=True, download_name=message.media_name or os.path.basename(path),
                     mimetype=message.media_mime or "application/octet-stream", max_age=0)


# ── "Simulate a lead" (Super Admin, where the simulator is allowed) ──────

def _simulator_gate():
    """404 where the simulator is not allowed (as if the routes were not
    there), 403 for anyone but the Super Admin."""
    if not enq.simulator_allowed():
        return jsonify({"error": NOT_FOUND}), 404
    if not enq.is_admin(g.current_admin):
        return jsonify({"error": "Only the Super Admin can simulate leads."}), 403
    return None


@enquiries_bp.route("/api/enquiries/simulate/clear", methods=["POST"])
@_staff
def enquiry_simulate_clear():
    refused = _simulator_gate()
    if refused:
        return refused
    try:
        removed, messages = lead_simulator.clear()
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _log_failure("Clear simulated leads failed", exc)
        return jsonify({"error": "The simulated leads could not be removed. Please try again."}), 500
    return jsonify({"removedEnquiries": removed, "removedMessages": messages})


@enquiries_bp.route("/api/enquiries/simulate/lookup", methods=["GET"])
@_staff
def enquiry_simulate_lookup():
    """The enquiry a sample Google lead (sent by the browser) became."""
    refused = _simulator_gate()
    if refused:
        return refused
    lead_id = (request.args.get("leadId") or "").strip()
    if not lead_id.startswith(google_leads.SAMPLE_PREFIX) or len(lead_id) > 180:
        return jsonify({"error": "Please give the id of a sample lead."}), 400
    row = db.session.query(WaMessage.enquiry_id).filter(WaMessage.periskope_message_id == f"google:{lead_id}").first()
    enquiry = db.session.get(BirthdayEnquiry, row.enquiry_id) if row is not None and row.enquiry_id else None
    if enquiry is None:
        return jsonify({"error": NOT_FOUND}), 404
    return jsonify({"enquiryId": enquiry.id, "name": lead_simulator.describe(enquiry)})


@enquiries_bp.route("/api/enquiries/simulate/<kind>", methods=["POST"])
@_staff
def enquiry_simulate_lead(kind):
    """One realistic lead from ``kind``, through the real pipeline. The
    Google item is sent by the browser: it gets the body to post."""
    refused = _simulator_gate()
    if refused:
        return refused
    if kind not in lead_simulator.KINDS:
        return jsonify({"error": NOT_FOUND}), 404
    source, label = lead_simulator.KINDS[kind]
    if kind in lead_simulator.BROWSER_KINDS:
        lead_id, body = lead_simulator.browser_payload()
        return jsonify({"mode": "browser", "kind": kind, "source": source, "label": label, "leadId": lead_id,
                        "webhookUrl": url_for("enquiries.google_leads_webhook"), "body": body})
    try:
        ids = lead_simulator.run(kind)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        _log_failure(f"Simulated {kind} lead could not be saved", exc)
        return jsonify({"error": "The simulated lead could not be saved. Please try again."}), 500
    enquiry = db.session.get(BirthdayEnquiry, ids[0]) if ids else None
    return jsonify({"mode": "server", "kind": kind, "source": source, "label": label,
                    "enquiryId": enquiry.id if enquiry is not None else None, "enquiryIds": ids,
                    "name": lead_simulator.describe(enquiry)})
