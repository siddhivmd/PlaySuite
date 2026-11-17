"""Held Entries on Register Kid: a filled-in registration put to one side for
up to 30 minutes, then picked up and checked in without typing it again.

The form itself is the client's (``form``); the server keeps it whole and
reads only the number, the parent's name and the kids' names out of it to
list. Both clients write the same shape:

    {"phone", "altPhone", "parentName", "customerId",
     "kids": [{"childId", "name", "dob", "gender", "plannedDuration"}],
     "socksQuantity", "socksSizes", "notes"}

Holding is not checking in: nothing is billed, and no kid is on the floor.
"""
import json
from datetime import datetime, timedelta

from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..models import HeldEntry
from ..security import firm_required, role_required
from ..services.validation import has_markup_chars, markup_chars_error, normalize_name

held_entries_bp = Blueprint("held_entries", __name__, url_prefix="/api/held-entries")

HOLD_MINUTES = 30
FORM_MAX_LENGTH = 8000


def _hold_key(phone, kid_names):
    names = sorted(normalize_name(n) for n in (kid_names or "").split(",") if n.strip())
    return (phone or "").strip(), tuple(names)


def purge_expired(now=None):
    """Removes held entries past their 30 minutes (services.scheduler); the
    list never shows one anyway."""
    now = now or datetime.utcnow()
    removed = HeldEntry.query.filter(HeldEntry.expires_at <= now).delete(synchronize_session=False)
    db.session.commit()
    return removed


@held_entries_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def list_held():
    now = datetime.utcnow()
    rows = (
        HeldEntry.query
        .filter(HeldEntry.firm_id == g.firm_id, HeldEntry.expires_at > now)
        .order_by(HeldEntry.created_at.desc())
        .all()
    )
    return jsonify([r.to_dict() for r in rows])


@held_entries_bp.route("", methods=["POST"])
@role_required("super_admin", "manager", "staff")
@firm_required
def hold():
    data = request.get_json(silent=True) or {}
    form = data.get("form")
    if not isinstance(form, dict):
        return jsonify({"error": "The registration details are missing. Please try again."}), 400
    form_json = json.dumps(form)
    if len(form_json) > FORM_MAX_LENGTH:
        return jsonify({"error": "This registration is too large to hold. Please check it in instead."}), 400

    phone = form.get("phone") if isinstance(form.get("phone"), str) else ""
    parent_name = form.get("parentName") if isinstance(form.get("parentName"), str) else ""
    kids = form.get("kids") if isinstance(form.get("kids"), list) else []
    kid_names = ", ".join(
        k["name"].strip() for k in kids if isinstance(k, dict) and isinstance(k.get("name"), str) and k["name"].strip()
    )
    if not phone.strip() and not kid_names:
        return jsonify({"error": "Please enter the mobile number or a child's name before holding."}), 400
    for label, value in (("Parent name", parent_name), ("Child name", kid_names)):
        if has_markup_chars(value):
            return jsonify({"error": markup_chars_error(label)}), 400

    now = datetime.utcnow()
    # The same family with the same kids is held once: a second hold of it
    # would list the family twice and invite checking them in twice.
    # A picked-up entry held again names itself (replaceId) and is replaced.
    replace_id = data.get("replaceId") if isinstance(data.get("replaceId"), int) else None
    if replace_id:
        HeldEntry.query.filter_by(id=replace_id, firm_id=g.firm_id).delete(synchronize_session=False)
    wanted = _hold_key(phone, kid_names)
    for existing in HeldEntry.query.filter(HeldEntry.firm_id == g.firm_id, HeldEntry.expires_at > now).all():
        if _hold_key(existing.phone, existing.kid_names) == wanted:
            db.session.rollback()
            return jsonify({
                "error": "This registration is already in Held Entries. Please open it from there.",
                "heldEntryId": existing.id,
            }), 409
    entry = HeldEntry(
        firm_id=g.firm_id,
        phone=phone.strip()[:30],
        parent_name=parent_name.strip()[:200],
        kid_names=kid_names[:500],
        form_json=form_json,
        created_by_name=g.current_admin.name or g.current_admin.email,
        created_at=now,
        expires_at=now + timedelta(minutes=HOLD_MINUTES),
    )
    db.session.add(entry)
    db.session.commit()
    return jsonify(entry.to_dict()), 201


@held_entries_bp.route("/<int:entry_id>", methods=["DELETE"])
@role_required("super_admin", "manager", "staff")
@firm_required
def release(entry_id):
    """Picked up (and checked in) or thrown away. Gone already is fine: two
    counters picking up the same entry both get on with the check-in, which
    then refuses the second (the kid is already inside)."""
    HeldEntry.query.filter_by(id=entry_id, firm_id=g.firm_id).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True})
