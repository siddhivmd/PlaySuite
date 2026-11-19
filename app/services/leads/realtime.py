"""Socket.IO for the Leads page (namespace ``/leads``).

A connection is accepted only with a valid login token (the admin API's JWT,
sent as ``auth: {token}``) from a Super Admin, Manager or Party Manager.

* ``admins``            -- Super Admins: every lead.
* ``centre:<firm_id>``  -- that branch's managers: its leads only.
* ``user:<admin_id>``   -- one person (a lead sent to them).

A lead not yet sent to a branch goes to ``admins`` only.
"""
import logging
from datetime import datetime

import jwt
from flask_socketio import ConnectionRefusedError, join_room

from ...extensions import db, socketio

logger = logging.getLogger("leads.realtime")

NAMESPACE = "/leads"
ROLES = ("super_admin", "manager", "party_manager")


def admin_for_token(token):
    """The active staff account behind a login token, or None."""
    from ...models import AdminUser, AuthToken
    from ...security import decode_token

    if not token or not isinstance(token, str):
        return None
    try:
        payload = decode_token(token)
        admin_id, jti = int(payload.get("sub")), int(payload.get("jti"))
    except (jwt.PyJWTError, TypeError, ValueError):
        return None
    row = db.session.get(AuthToken, jti)
    if not row or row.revoked or row.admin_id != admin_id or row.expires_at < datetime.utcnow():
        return None
    admin = db.session.get(AdminUser, admin_id)
    return admin if admin and admin.active else None


def rooms_for(admin):
    if admin.role == "super_admin":
        return ["admins", f"user:{admin.id}"]
    return [f"user:{admin.id}"] + ([f"centre:{admin.firm_id}"] if admin.firm_id else [])


def lead_rooms(lead):
    return ["admins"] + ([f"centre:{lead.firm_id}"] if lead.firm_id else [])


def push(event_name, data, rooms):
    for room in rooms:
        try:
            socketio.emit(event_name, data, to=room, namespace=NAMESPACE)
        except Exception:  # noqa: BLE001 -- a live update must never break the action
            logger.exception("Socket push %s to %s failed", event_name, room)


def push_lead(event_name, lead, extra=None):
    push(event_name, {"lead": lead.to_dict(), **(extra or {})}, lead_rooms(lead))


@socketio.on("connect", namespace=NAMESPACE)
def on_connect(auth=None):
    admin = admin_for_token((auth or {}).get("token") if isinstance(auth, dict) else None)
    if admin is None or admin.role not in ROLES:
        raise ConnectionRefusedError("Please sign in as an Admin or Manager to see leads.")
    for room in rooms_for(admin):
        join_room(room)
