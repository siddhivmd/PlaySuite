from datetime import timedelta

import jwt
from flask import Blueprint, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from ..extensions import db
from ..models import AdminUser, AuthToken, Cancellation, CheckinSession, Firm
from ..services import ratelimit
from ..services.features import NOT_ENABLED, new_features_enabled
from ..services.validation import has_markup_chars, markup_chars_error
from ..security import (
    FirmScopeError,
    decode_token,
    get_bearer_token,
    get_current_admin,
    issue_jwt,
    role_required,
    set_session_firm,
)

# Only these two can be created here — a super admin is seeded, never made
# through the API (see app._seed_super_admin).
ASSIGNABLE_ROLES = (
    "manager", "staff", "kiosk",
    # Funkey Monkey operational roles (services.fm_common).
    "gate_operator", "party_manager", "cafe_staff", "retail_staff", "accountant",
)
# A Branch Manager staffs their own branch: reception and the operational
# roles, never another manager or a kiosk.
MANAGER_CREATABLE_ROLES = (
    "staff", "gate_operator", "party_manager", "cafe_staff", "retail_staff", "accountant",
)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


# Password-guessing brake: this many wrong passwords in the window, for one
# email from one IP (or from one IP across all emails), and that caller must
# wait until the window has passed.
# Keyed by email *and* IP as well as by IP alone: a guesser somewhere else
# can't lock the real person out at the counter.
LOGIN_WINDOW = timedelta(minutes=15)
MAX_FAILURES_PER_EMAIL_IP = 10
MAX_FAILURES_PER_IP = 30


def login_blocked(email, ip):
    return (ratelimit.too_many("login_ip", ip, MAX_FAILURES_PER_IP, LOGIN_WINDOW)
            or ratelimit.too_many("login_email_ip", f"{email}|{ip}", MAX_FAILURES_PER_EMAIL_IP, LOGIN_WINDOW))


@auth_bp.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()[:255]
    password = data.get("password") or ""
    ip = ratelimit.client_ip()

    if login_blocked(email, ip):
        minutes = int(LOGIN_WINDOW.total_seconds() // 60)
        return jsonify({"error": f"Too many wrong passwords. Wait {minutes} minutes and try again."}), 429

    admin = AdminUser.query.filter_by(email=email).first()
    if not admin or not check_password_hash(admin.password_hash, password):
        ratelimit.record("login_ip", ip)
        ratelimit.record("login_email_ip", f"{email}|{ip}")
        db.session.commit()
        return jsonify({"error": "Invalid email or password"}), 401
    ratelimit.clear("login_email_ip", f"{email}|{ip}")
    if not admin.active:
        return jsonify({"error": "This account has been deactivated"}), 403

    token = issue_jwt(admin)
    result = admin.to_dict()
    result["token"] = token
    # A super admin has no zone until they pick one (see /active-firm).
    result["newFeatures"] = admin.role != "super_admin" and new_features_enabled(admin.firm_id)
    return jsonify(result)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    token = get_bearer_token()
    if token:
        try:
            payload = decode_token(token)
            token_row = db.session.get(AuthToken, int(payload.get("jti")))
            if token_row:
                token_row.revoked = True
                db.session.commit()
        except (jwt.PyJWTError, TypeError, ValueError):
            pass
    return jsonify({"ok": True})


def _with_active_firm(admin):
    """The account, plus which zone *this login* is working in.

    ``firmId`` is the account's own zone (null for a super admin); ``activeFirmId``
    is the zone currently selected on this session. Clients decide whether to
    show the picker from activeFirmId, so that decision no longer depends on the
    browser having successfully stored anything.
    """
    payload = admin.to_dict()
    token_row = getattr(g, "auth_token", None)
    active_id = token_row.active_firm_id if token_row is not None else None
    if admin.role != "super_admin":
        # Their zone is fixed, so it is also the active one — no picker for them.
        active_id = admin.firm_id
    active_firm = db.session.get(Firm, active_id) if active_id else None
    payload["activeFirmId"] = active_firm.id if active_firm else None
    payload["activeFirmName"] = active_firm.name if active_firm else None
    # Whether this zone has the features still on trial (services.features), so
    # the portal and the app can show them only where the server will accept them.
    payload["newFeatures"] = new_features_enabled(active_firm.id) if active_firm else False
    return payload


@auth_bp.route("/me", methods=["GET"])
def me():
    admin = get_current_admin()
    if not admin:
        return jsonify({"error": "Authentication required"}), 401
    return jsonify(_with_active_firm(admin))


@auth_bp.route("/active-firm", methods=["POST"])
@role_required("super_admin", firm_optional=True)
def set_active_firm():
    """Records which branch this login is working in.

    Send ``{"firmId": 2}`` to choose one, or ``{"firmId": null}`` to clear it and
    be offered the picker again. Only a super admin has a choice to make — a
    manager or staff member's zone comes from their own account.
    """
    data = request.get_json(silent=True) or {}
    if "firmId" not in data:
        return jsonify({"error": "firmId is required"}), 400
    try:
        set_session_firm(data.get("firmId"))
    except FirmScopeError as exc:
        return jsonify({"error": str(exc)}), exc.status
    return jsonify(_with_active_firm(g.current_admin))


# ---------- Admin account management ----------
# Super Admin manages both managers and staff, chain-wide or per zone. A
# Manager only ever reaches their own zone's STAFF accounts here (never
# another manager, never an admin) -- resolve_firm_id already pins a
# manager's g.firm_id to their own zone and nothing a client sends can move
# it, so the one thing still worth guarding explicitly is role: a manager
# must never create, promote to, edit, or delete a manager/admin account,
# and must never transfer a staff member to a different zone.


def _manager_not_enabled():
    """Managers reaching staff accounts at all is one of the features still on
    trial (services.features) -- before it, this was Admin-only. Returns the
    refusal to send, or None."""
    if g.current_admin.role == "manager" and not new_features_enabled(g.firm_id):
        return jsonify({"error": NOT_ENABLED}), 403
    return None


def _resolve_target_firm(raw_firm_id):
    """Validates a firm id supplied in a request body. Returns (firm, error),
    exactly one of which is None."""
    try:
        firm_id = int(raw_firm_id)
    except (TypeError, ValueError):
        return None, (jsonify({"error": "Select which branch this account is for"}), 400)
    firm = db.session.get(Firm, firm_id)
    if not firm:
        return None, (jsonify({"error": "Branch not found"}), 404)
    if not firm.active:
        return None, (jsonify({"error": "This branch is no longer active"}), 400)
    return firm, None


@auth_bp.route("/users", methods=["GET"])
@role_required("super_admin", "manager", firm_optional=True)
def list_admin_users():
    """Manager and staff accounts. Scoped to the selected branch, or every
    zone when none is selected — each row carries its own firmId/firmName
    either way, so the clients can show which zone an account belongs to."""
    refusal = _manager_not_enabled()
    if refusal:
        return refusal
    query = AdminUser.query
    if g.firm_id is not None:
        query = query.filter(AdminUser.firm_id == g.firm_id)
    users = query.order_by(AdminUser.created_at.desc(), AdminUser.id.desc()).all()
    return jsonify([u.to_dict() for u in users])


@auth_bp.route("/users", methods=["POST"])
@role_required("super_admin", "manager", firm_optional=True)
def create_admin_user():
    refusal = _manager_not_enabled()
    if refusal:
        return refusal
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    name = (data.get("name") or "").strip()
    role = (data.get("role") or "").strip()

    if not email or not password or not name:
        return jsonify({"error": "name, email and password are required"}), 400
    if has_markup_chars(name):
        return jsonify({"error": markup_chars_error("Name")}), 400
    if role not in ASSIGNABLE_ROLES:
        return jsonify({"error": "role must be one of: " + ", ".join(ASSIGNABLE_ROLES)}), 400
    if g.current_admin.role == "manager" and role not in MANAGER_CREATABLE_ROLES:
        return jsonify({"error": "Forbidden"}), 403
    if AdminUser.query.filter_by(email=email).first():
        return jsonify({"error": "An account with this email already exists"}), 409

    # Which branch this manager/staff member works at. Taken from the body
    # rather than from g.firm_id: creating an account is exactly the moment the
    # zone is chosen, and a super admin does it from a form that names it.
    # Falls back to the zone currently in scope, which is what the clients rely
    # on when the form has no picker of its own.
    #
    # `.get("firmId") or g.firm_id`, not `.get("firmId", g.firm_id)`: an explicit
    # null has to mean "not specified" too. The Android app's CreateStaffRequest
    # carries a nullable firmId, and while Moshi happens to omit nulls today, the
    # two-argument form would turn any client that did send one into a hard 400.
    raw_firm_id = data.get("firmId")
    if raw_firm_id is None:
        raw_firm_id = g.firm_id
    # A manager's own zone is the only one resolve_firm_id ever gives them, but
    # nothing stops a client from sending a *different* firmId in the body --
    # the check below is what actually keeps a manager from staffing a zone
    # they don't run.
    if g.current_admin.role == "manager" and int(raw_firm_id) != g.firm_id:
        return jsonify({"error": "Forbidden"}), 403
    firm, error = _resolve_target_firm(raw_firm_id)
    if error:
        return error

    user = AdminUser(
        email=email,
        password_hash=generate_password_hash(password),
        name=name,
        role=role,
        active=True,
        firm_id=firm.id,
    )
    db.session.add(user)
    db.session.commit()
    return jsonify(user.to_dict()), 201


@auth_bp.route("/users/<int:user_id>", methods=["PATCH"])
@role_required("super_admin", "manager", firm_optional=True)
def update_admin_user(user_id):
    refusal = _manager_not_enabled()
    if refusal:
        return refusal
    user = db.session.get(AdminUser, user_id)
    if not user:
        return jsonify({"error": "Not found"}), 404
    if user.role == "super_admin":
        return jsonify({"error": "Admin accounts cannot be edited here"}), 403
    # A zone-scoped admin session can only touch its own zone's accounts. Same
    # reasoning as security.get_scoped: answer 404 rather than confirming that
    # the account exists somewhere they can't see.
    if g.firm_id is not None and user.firm_id != g.firm_id:
        return jsonify({"error": "Not found"}), 404
    # Same "answer 404, not 403" reasoning for a manager reaching a fellow
    # manager's account: it exists, just not somewhere this login can see it.
    if g.current_admin.role == "manager" and user.role not in MANAGER_CREATABLE_ROLES:
        return jsonify({"error": "Not found"}), 404

    data = request.get_json(silent=True) or {}
    # Before anything is changed, so a refused rename leaves the rest of the
    # edit unapplied too.
    if has_markup_chars(data.get("name")):
        return jsonify({"error": markup_chars_error("Name")}), 400
    if "role" in data:
        if g.current_admin.role == "manager":
            return jsonify({"error": "Forbidden"}), 403
        if data["role"] not in ASSIGNABLE_ROLES:
            return jsonify({"error": "role must be one of: " + ", ".join(ASSIGNABLE_ROLES)}), 400
        user.role = data["role"]
    if "active" in data:
        next_active = bool(data["active"])
        # Only the active -> inactive transition is checked: re-saving an
        # already-inactive account, or reactivating one, never needs to look
        # at Currently Playing. A disabled login can't create new sessions,
        # but it must not be locked out while a kid it already checked in is
        # still on the premises with nobody accountable able to sign back in
        # to check them out or handle an issue.
        if user.active and not next_active:
            still_playing = CheckinSession.query.filter_by(
                created_by_id=user.id, status="checked_in"
            ).first()
            if still_playing:
                return jsonify({
                    "error": f"Kid under this {user.role} is currently playing and cannot be disabled."
                }), 409
        user.active = next_active
    if "name" in data and data["name"].strip():
        user.name = data["name"].strip()
    if "password" in data and data["password"]:
        user.password_hash = generate_password_hash(data["password"])
        # A reset is usually because someone else may know the old password:
        # sign that account out everywhere (except the request making the
        # change, if someone resets their own).
        this_login = getattr(g, "auth_token", None)
        others = AuthToken.query.filter(AuthToken.admin_id == user.id, AuthToken.revoked.is_(False))
        if this_login is not None:
            others = others.filter(AuthToken.id != this_login.id)
        others.update({AuthToken.revoked: True}, synchronize_session=False)
    # Transferring someone between zones is a real event (a branch opens, a
    # manager moves), so it's allowed — but only explicitly, and only to a
    # zone that exists and is still open.
    #
    # A null firmId is "leave them where they are", not a transfer to nowhere.
    # The app's UpdateStaffRequest carries a nullable firmId that is null on every
    # ordinary edit (rename, deactivate, reset password), so keying off presence
    # alone would reject those outright the moment a client serialised it.
    if data.get("firmId") is not None:
        if g.current_admin.role == "manager":
            return jsonify({"error": "Forbidden"}), 403
        firm, error = _resolve_target_firm(data.get("firmId"))
        if error:
            return error
        user.firm_id = firm.id

    db.session.commit()
    return jsonify(user.to_dict())


@auth_bp.route("/users/<int:user_id>", methods=["DELETE"])
@role_required("super_admin", "manager", firm_optional=True)
def delete_admin_user(user_id):
    """Removes a manager/staff account outright — the Edit screen can only
    deactivate one. An account that has ever checked a kid in or processed a
    cancellation can't go without breaking those records' attribution, so
    that one is refused here and has to be deactivated instead (see
    update_admin_user); this is only for a login that never did either."""
    refusal = _manager_not_enabled()
    if refusal:
        return refusal
    user = db.session.get(AdminUser, user_id)
    if not user:
        return jsonify({"error": "Not found"}), 404
    if user.role == "super_admin":
        return jsonify({"error": "Admin accounts cannot be deleted here"}), 403
    if g.firm_id is not None and user.firm_id != g.firm_id:
        return jsonify({"error": "Not found"}), 404
    if g.current_admin.role == "manager" and user.role not in MANAGER_CREATABLE_ROLES:
        return jsonify({"error": "Not found"}), 404
    if not new_features_enabled(user.firm_id):
        return jsonify({"error": NOT_ENABLED}), 403

    if CheckinSession.query.filter_by(created_by_id=user.id).first():
        return jsonify({
            "error": "This account has checked kids in and cannot be deleted — deactivate it instead."
        }), 409
    if Cancellation.query.filter_by(manager_id=user.id).first():
        return jsonify({
            "error": "This account has processed a cancellation and cannot be deleted — deactivate it instead."
        }), 409

    AuthToken.query.filter_by(admin_id=user.id).delete()
    db.session.delete(user)
    db.session.commit()
    return jsonify({"ok": True})


# ---------- Change your own password ----------
# Every role, for their own account only. Resetting someone else's password is
# the Staff / Managers screens' job (update_admin_user above).

MIN_PASSWORD_LENGTH = 6


@auth_bp.route("/change-password", methods=["POST"])
@role_required("super_admin", "manager", "staff", "gate_operator", "party_manager",
               "cafe_staff", "retail_staff", "accountant", firm_optional=True)
def change_own_password():
    """``{"currentPassword": "...", "newPassword": "..."}``.

    The current password is asked for even though the request is already
    signed in: a phone left logged in at the counter must not let whoever picks
    it up lock its owner out. A wrong one is a 400, not a 401 — the session is
    still good, and a 401 would sign the person out mid-form.

    On success every *other* login of this account is signed out (a password
    is usually changed because someone else knows it); this one stays in."""
    data = request.get_json(silent=True) or {}
    current = data.get("currentPassword") or ""
    new = data.get("newPassword") or ""
    admin = g.current_admin

    if not isinstance(current, str) or not isinstance(new, str):
        return jsonify({"error": "Passwords must be text"}), 400
    if not current or not check_password_hash(admin.password_hash, current):
        return jsonify({"error": "Your current password is not correct"}), 400
    if len(new) < MIN_PASSWORD_LENGTH:
        return jsonify({"error": f"The new password must be at least {MIN_PASSWORD_LENGTH} characters"}), 400
    if new.strip() != new:
        return jsonify({"error": "The new password cannot start or end with a space"}), 400
    if new == current:
        return jsonify({"error": "The new password must be different from the current one"}), 400

    admin.password_hash = generate_password_hash(new)
    this_login = getattr(g, "auth_token", None)
    others = AuthToken.query.filter(AuthToken.admin_id == admin.id, AuthToken.revoked.is_(False))
    if this_login is not None:
        others = others.filter(AuthToken.id != this_login.id)
    others.update({AuthToken.revoked: True}, synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True})
