"""Authentication, authorization & firm (tenant) scoping helpers.

DB-backed JWTs: the token is a stateless, signed bearer credential, but its
``jti`` claim points at an ``auth_tokens`` row so a login can still be revoked
on demand (logout, or deactivating an account).

Firm scoping lives here too, because it is an authorization concern and it has
exactly one rule that must never be bent:

    **The client never decides the firm for a manager or staff member.**

Their firm is read off their own ``admin_users`` row, so an ``X-Firm-Id``
header they send is ignored outright. Only a super admin — who legitimately
works across all three zones — gets to pick, and even then the value is
validated against the ``firms`` table before it is trusted.
"""
from datetime import datetime, timedelta, timezone
from functools import wraps

import jwt
from flask import current_app, g, jsonify, request

from .extensions import db
from .models import AdminUser, AuthToken, Firm

# "kiosk" is the tablet at the entrance (services.checkin_requests): it can
# reach only the routes that name it, which is the /api/kiosk ones.
VALID_ROLES = ("super_admin", "manager", "staff", "kiosk")

# A kiosk tablet is signed in once and stays signed in; it is signed out from
# the server (the account deactivated, or its session revoked), never by
# lapsing in the middle of a busy afternoon.
KIOSK_SESSION_DAYS = 3650

# Set by the Android app's AuthInterceptor and the web portal's
# adminAuthHeaders() — one choke point each, which is why scoping needed no
# change to any route path.
FIRM_HEADER = "X-Firm-Id"

# Shown when an endpoint needs a concrete firm but none is selected. Only ever
# reachable by a super admin who hasn't picked a zone yet (or a legacy
# manager/staff row with no firm), so it reads as an instruction, not an error.
NO_FIRM_SELECTED = "Please select a branch first."


RENEWED_TOKEN_HEADER = "X-Renewed-Token"


def issue_jwt(admin):
    now = datetime.utcnow()
    # Two horizons, doing different jobs. `expires_at` on the row is the idle
    # window and slides forward on use (see _extend_session), so it is what
    # actually decides whether a session is still good. The JWT's own `exp` is an
    # absolute ceiling that no amount of use extends — it has to outlast the idle
    # window, or a perfectly active session would die when the token expired
    # underneath it.
    idle_expiry = now + timedelta(days=current_app.config["SESSION_IDLE_DAYS"])
    absolute_expiry = now + timedelta(days=current_app.config["SESSION_ABSOLUTE_DAYS"])
    if admin.role == "kiosk":
        idle_expiry = absolute_expiry = now + timedelta(days=KIOSK_SESSION_DAYS)

    token_row = AuthToken(admin_id=admin.id, issued_at=now, expires_at=idle_expiry, revoked=False)
    db.session.add(token_row)
    db.session.commit()

    # sub/jti are strings per RFC 7519 (PyJWT rejects a non-string "sub").
    payload = {"sub": str(admin.id), "jti": str(token_row.id), "iat": now, "exp": absolute_expiry}
    return jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")


def decode_token(token):
    return jwt.decode(token, current_app.config["JWT_SECRET_KEY"], algorithms=["HS256"])


def get_bearer_token():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    return header[len("Bearer "):].strip()


def get_current_admin():
    token = get_bearer_token()
    if not token:
        return None
    try:
        payload = decode_token(token)
        admin_id = int(payload.get("sub"))
        jti = int(payload.get("jti"))
    except (jwt.PyJWTError, TypeError, ValueError):
        return None

    token_row = db.session.get(AuthToken, jti)
    if not token_row or token_row.revoked or token_row.admin_id != admin_id:
        return None
    if token_row.expires_at < datetime.utcnow():
        return None
    _extend_session(token_row)

    admin = db.session.get(AdminUser, token_row.admin_id)
    if not admin or not admin.active:
        return None
    # Kept for resolve_firm_id: the login session is where a super admin's
    # chosen zone lives, so the firm is resolved off this row rather than off
    # anything the client sends.
    g.auth_token = token_row
    _renew_token_if_due(payload, token_row)
    return admin


def _renew_token_if_due(payload, token_row):
    """A fresh JWT for the **same login** once this one is near its absolute
    ceiling, handed back in the ``X-Renewed-Token`` response header (see
    add_renewed_token_header). A client that knows the header swaps it in; one
    that doesn't (the Play build, the portal) simply ignores it and carries on
    with the old token, exactly as before.

    Same ``jti``, so it is the same ``auth_tokens`` row: logout or an admin
    deactivating the account revokes the old and the new token together, and
    the idle window on the row still applies. Only the JWT's own ``exp``
    moves. Never raises -- this is a courtesy on top of a request that has
    already been authenticated."""
    try:
        exp = datetime.fromtimestamp(int(payload["exp"]), timezone.utc).replace(tzinfo=None)
        now = datetime.utcnow()
        if exp - now > timedelta(days=current_app.config.get("SESSION_RENEW_WITHIN_DAYS", 30)):
            return
        fresh = {
            "sub": str(token_row.admin_id),
            "jti": str(token_row.id),
            "iat": now,
            "exp": now + timedelta(days=current_app.config["SESSION_ABSOLUTE_DAYS"]),
        }
        g.renewed_token = jwt.encode(fresh, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")
    except Exception:  # noqa: BLE001
        current_app.logger.warning("Could not renew session %s", getattr(token_row, "id", None))


def add_renewed_token_header(response):
    """``after_request`` hook: puts a token renewed during this request on the
    response, and makes it readable to a browser client if CORS is in play."""
    token = g.get("renewed_token")
    if token and response.status_code < 400:
        response.headers[RENEWED_TOKEN_HEADER] = token
        if "Access-Control-Allow-Origin" in response.headers:
            exposed = response.headers.get("Access-Control-Expose-Headers", "")
            names = [h.strip() for h in exposed.split(",") if h.strip()]
            if RENEWED_TOKEN_HEADER not in names:
                names.append(RENEWED_TOKEN_HEADER)
            response.headers["Access-Control-Expose-Headers"] = ", ".join(names)
    return response


def _extend_session(token_row):
    """Push a live session's idle expiry back out to the full window.

    Only once it has run down past halfway. Sliding on *every* request would mean
    a write on every request, which is a lot of writes to say "still here" — and
    halfway is early enough that a session in any regular use is never close to
    lapsing.

    Committing here is safe: it happens before the view runs, so a later rollback
    in the request cannot undo it, and nothing else in the request depends on the
    old value.

    A failure to slide is swallowed on purpose. This is a bookkeeping write that
    nothing in the request needs: the session is already known to be valid, and
    the only cost of not extending it is that it will be extended on the next
    request instead. Letting it raise turned every transient write failure —
    a dropped connection, a lock wait timeout, a restarting database — into a
    500 on *every authenticated endpoint*, ``/api/auth/me`` included. The web portal
    draws its sidebar from that one endpoint, so a failed slide could blank the
    sidebar on an otherwise perfectly healthy request. Rolling back leaves the
    session usable for the rest of the request.
    """
    window = timedelta(days=current_app.config["SESSION_IDLE_DAYS"])
    now = datetime.utcnow()
    if token_row.expires_at - now > window / 2:
        return
    previous_expiry = token_row.expires_at
    token_row.expires_at = now + window
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        # rollback() expires the instance; put the in-memory value back so the
        # rest of the request sees a coherent row rather than a re-fetch.
        token_row.expires_at = previous_expiry
        current_app.logger.warning("Could not extend session %s; leaving its expiry as-is.", token_row.id)


class FirmScopeError(Exception):
    """Raised when a super admin names a firm that can't be honored. Never
    raised for a manager/staff member — their firm comes from their own row and
    can't be wrong."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _validated_firm_id(raw):
    """Turns a client-supplied firm id into a real one, or raises."""
    try:
        firm_id = int(str(raw).strip())
    except (TypeError, ValueError):
        raise FirmScopeError("This branch is not valid. Please choose a branch from the list.")

    firm = db.session.get(Firm, firm_id)
    if not firm:
        raise FirmScopeError("This branch could not be found. Please choose a branch from the list.", status=404)
    if not firm.active:
        raise FirmScopeError("This branch is no longer active. Please choose another branch.", status=403)
    return firm.id


def resolve_firm_id(admin):
    """The active firm for this request, or None if a super admin hasn't chosen.

    A manager or staff member is pinned to their own zone and nothing the client
    sends is consulted — this is the boundary that makes it safe to accept a
    firm from an untrusted client at all.

    For a super admin the zone comes from **their login session**
    (``auth_tokens.active_firm_id``), set by ``POST /api/auth/active-firm``.
    Server-side because the browser proved unable to hold it reliably: when the
    choice lived in localStorage, a browser that silently refused to persist it
    produced an endless pick-a-zone loop with nothing observable to diagnose.

    ``X-Firm-Id`` is still honoured, but only as a fallback when the session has
    no zone recorded — that keeps app builds that predate the session endpoint
    working, and lets ``?firmId=`` scope a one-off link.
    """
    if admin.role != "super_admin":
        return admin.firm_id

    token_row = getattr(g, "auth_token", None)
    if token_row is not None and token_row.active_firm_id:
        return token_row.active_firm_id

    raw = request.headers.get(FIRM_HEADER)
    if raw is None:
        raw = request.args.get("firmId")
    if raw is None or str(raw).strip() == "":
        return None
    return _validated_firm_id(raw)


def set_session_firm(firm_id):
    """Records the zone this login is working in. ``None`` clears it, which is
    what "switch zone" does before showing the picker again."""
    token_row = getattr(g, "auth_token", None)
    if token_row is None:
        raise FirmScopeError("Please sign in to continue.", status=401)
    token_row.active_firm_id = _validated_firm_id(firm_id) if firm_id is not None else None
    db.session.commit()
    return token_row.active_firm_id


def role_required(*roles, firm_optional=False):
    """Authenticates, checks the role, and pins the request to exactly one fun
    zone on ``g.firm_id``.

    **A concrete firm is required by default**, for reads as much as for writes.
    An unset firm used to mean "every firm", which sounded like a harmless bonus
    (a consolidated owner view) and was in practice a trap: any client that
    failed to send ``X-Firm-Id`` — an older app build, a stale cached script —
    silently received all three zones' records merged together instead of an
    error. Wrong numbers that look right are far worse than a refusal, so the
    merge is gone: no zone selected is now a 400 everywhere.

    ``firm_optional=True`` is only for the handful of endpoints that genuinely
    precede the choice, such as listing the zones to choose from.
    """
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            admin = get_current_admin()
            if not admin:
                return jsonify({"error": "Please sign in to continue."}), 401
            if roles and admin.role not in roles:
                return jsonify({"error": "You do not have permission to perform this action."}), 403
            g.current_admin = admin
            try:
                g.firm_id = resolve_firm_id(admin)
            except FirmScopeError as exc:
                return jsonify({"error": str(exc)}), exc.status
            if not firm_optional and g.firm_id is None:
                return jsonify({"error": NO_FIRM_SELECTED}), 400
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def firm_required(fn):
    """Refuses the request unless a single concrete firm is in scope.

    Every write goes through this. A check-in, invoice or refund has to belong
    to one zone, and guessing which one is worse than asking: a super admin who
    hasn't selected a zone gets told to, instead of having their bill filed
    under whichever firm happened to be first.

    Stacks *under* [role_required], which is what populates ``g.firm_id``:

        @bp.route(...)
        @role_required("super_admin", "manager", "staff")
        @firm_required
        def view(): ...
    """
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if getattr(g, "firm_id", None) is None:
            return jsonify({"error": NO_FIRM_SELECTED}), 400
        return fn(*args, **kwargs)

    return wrapper


def firm_scope(query, model):
    """Filters a query to the active firm, or leaves it alone for an all-firms
    read. Use on every query against a firm-scoped table."""
    firm_id = getattr(g, "firm_id", None)
    if firm_id is None:
        return query
    return query.filter(model.firm_id == firm_id)


def get_scoped(model, row_id):
    """Primary-key fetch that respects the firm boundary.

    A bare ``db.session.get(Model, id)`` was safe while there was one firm;
    with three it lets a zone-A user act on a zone-B row just by guessing an
    integer. Every by-id lookup on a firm-scoped table goes through this
    instead.

    A row belonging to another firm returns None — the same as "doesn't
    exist" — so callers 404 rather than confirming that the id is real
    somewhere else.
    """
    row = db.session.get(model, row_id)
    if row is None:
        return None
    firm_id = getattr(g, "firm_id", None)
    if firm_id is not None and row.firm_id != firm_id:
        return None
    return row
