"""Digital parent waivers: versioned consent text and signatures.

A signature points at the exact ``WaiverVersion`` that was shown, so editing
the text never rewrites what an earlier parent agreed to — a new text is a
new version, and only the active version counts for entry. A signature
covers a family (looked up by mobile number) for ``waiver_validity_days``.
"""
import json
from datetime import datetime, timedelta

from ..extensions import db
from ..fm_models import WaiverSignature, WaiverVersion
from .fm_common import FmError, find_or_create_child, find_or_create_customer, get_settings
from .validation import has_markup_chars, is_full_name, is_valid_phone

MAX_SIGNATURE_BYTES = 200_000
MAX_CHILDREN = 10


def active_version(firm_id):
    return (WaiverVersion.query.filter_by(firm_id=firm_id, active=True)
            .order_by(WaiverVersion.version.desc()).first())


def versions(firm_id):
    return WaiverVersion.query.filter_by(firm_id=firm_id).order_by(WaiverVersion.version.desc()).all()


def create_version(firm_id, title, body, by_name):
    """Publishes new waiver text as the next version and makes it the only
    active one. Earlier signatures stay attached to their own version."""
    title = (title or "").strip()
    body = (body or "").strip()
    if not title or len(title) > 160:
        raise FmError("Enter a title (up to 160 characters)")
    if len(body) < 40:
        raise FmError("The waiver text looks too short")
    if len(body) > 20000:
        raise FmError("The waiver text is too long (20,000 characters max)")
    latest = WaiverVersion.query.filter_by(firm_id=firm_id).order_by(WaiverVersion.version.desc()).first()
    WaiverVersion.query.filter_by(firm_id=firm_id, active=True).update({"active": False})
    row = WaiverVersion(firm_id=firm_id, version=(latest.version + 1) if latest else 1, title=title,
                        body=body, active=True, created_by_name=by_name)
    db.session.add(row)
    db.session.flush()
    return row


def activate_version(firm_id, version_id):
    row = WaiverVersion.query.filter_by(firm_id=firm_id, id=version_id).first()
    if row is None:
        raise FmError("Waiver version not found", 404)
    WaiverVersion.query.filter_by(firm_id=firm_id, active=True).update({"active": False})
    row.active = True
    return row


def valid_signature(firm_id, phone=None, customer_id=None, now=None):
    """The newest signature of the active version that is still in date for
    this family, or None. With no active version nothing can be required."""
    now = now or datetime.utcnow()
    version = active_version(firm_id)
    if version is None:
        return None
    query = WaiverSignature.query.filter(
        WaiverSignature.firm_id == firm_id,
        WaiverSignature.version_id == version.id,
        WaiverSignature.expires_at > now,
    )
    if customer_id and phone:
        query = query.filter(db.or_(WaiverSignature.customer_id == customer_id, WaiverSignature.phone == phone))
    elif customer_id:
        query = query.filter(WaiverSignature.customer_id == customer_id)
    elif phone:
        query = query.filter(WaiverSignature.phone == phone)
    else:
        return None
    return query.order_by(WaiverSignature.signed_at.desc()).first()


def status(firm_id, phone=None, customer_id=None):
    settings = get_settings(firm_id)
    version = active_version(firm_id)
    sig = valid_signature(firm_id, phone=phone, customer_id=customer_id)
    return {
        "required": bool(settings.waiver_required and version is not None),
        "valid": sig is not None,
        "activeVersion": version.version if version else None,
        "signature": sig.to_dict() if sig else None,
    }


def sign(firm, data, ip_address=None, user_agent=None):
    """Records a parent's acceptance of the active version. Does not commit."""
    version = active_version(firm.id)
    if version is None:
        raise FmError("There is no waiver to sign right now", 409)
    if int(data.get("versionId") or version.id) != version.id:
        raise FmError("The waiver text has changed — please review the latest version and sign again", 409)

    parent_name = (data.get("parentName") or "").strip()
    phone = (data.get("phone") or "").strip()
    email = (data.get("email") or "").strip()
    if not is_full_name(parent_name):
        raise FmError("Please enter the parent or guardian's full name")
    if not is_valid_phone(phone):
        raise FmError("Enter a valid 10-digit mobile number starting with 6, 7, 8 or 9")
    children = [str(c or "").strip() for c in (data.get("children") or []) if str(c or "").strip()]
    if not children:
        raise FmError("Add at least one child")
    if len(children) > MAX_CHILDREN:
        raise FmError(f"Up to {MAX_CHILDREN} children per waiver")
    for child in children:
        if not is_full_name(child):
            raise FmError(f"“{child[:40]}” doesn't look like a name")
    emergency_name = (data.get("emergencyName") or "").strip()[:120]
    emergency_phone = (data.get("emergencyPhone") or "").strip()
    if not emergency_name or not is_valid_phone(emergency_phone):
        raise FmError("Add an emergency contact name and a valid 10-digit mobile number")
    if emergency_phone == phone:
        raise FmError("The emergency contact should be someone other than you (a different number)")
    medical = (data.get("medicalNotes") or "").strip()
    if len(medical) > 500:
        raise FmError("Medical notes must be 500 characters or fewer")
    for label, value in (("Name", parent_name), ("Emergency contact", emergency_name), ("Medical notes", medical)):
        if has_markup_chars(value):
            raise FmError(f"{label} contains characters that aren't allowed (< > or similar)")
    if data.get("acceptedTerms") is not True or data.get("acceptedSafety") is not True:
        raise FmError("Please tick both consent boxes to accept the waiver")
    signature = data.get("signature") or ""
    if not isinstance(signature, str) or not signature.startswith("data:image/png;base64,"):
        raise FmError("Please sign in the signature box")
    if len(signature) > MAX_SIGNATURE_BYTES:
        raise FmError("The signature image is too large — please clear it and sign again")
    if len(signature) < 400:
        raise FmError("Please sign in the signature box")
    channel = "counter" if data.get("channel") == "counter" else "self"

    customer = find_or_create_customer(phone, parent_name, email)
    for child in children:
        find_or_create_child(customer, child)
    settings = get_settings(firm.id)
    now = datetime.utcnow()
    row = WaiverSignature(
        firm_id=firm.id, version_id=version.id, version_number=version.version, customer_id=customer.id,
        parent_name=parent_name, phone=phone, email=email, children_json=json.dumps(children),
        emergency_name=emergency_name, emergency_phone=emergency_phone, medical_notes=medical,
        accepted_terms=True, signature_data=signature, channel=channel,
        ip_address=(ip_address or "")[:64] or None, user_agent=(user_agent or "")[:255] or None,
        signed_at=now, expires_at=now + timedelta(days=settings.waiver_validity_days or 365),
    )
    db.session.add(row)
    db.session.flush()
    return row


def search(firm_id, q=None, limit=200):
    query = WaiverSignature.query.filter_by(firm_id=firm_id)
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        query = query.filter(db.or_(WaiverSignature.phone.like(like), WaiverSignature.parent_name.ilike(like),
                                    WaiverSignature.children_json.ilike(like)))
    return query.order_by(WaiverSignature.signed_at.desc()).limit(limit).all()
