"""Digital parent waivers: versioned consent text and signatures.

A signature points at the exact ``WaiverVersion`` that was shown, so editing
the text never rewrites what an earlier parent agreed to — a new text is a
new version, and only the active version counts for entry. A signature
belongs to a family (looked up by mobile number) for ``waiver_validity_days``
and covers **the kids named on it** (``covers``): the gate lets a kid in only
when a valid signature names that kid.

The ticket counter and gate send the parent a *waiver request* link
(``/waiver?r=<token>``, ``create_request``) carrying the branch, the number
and the kids, so the waiver page fills itself in and nothing is retyped.
"""
import difflib
import json
import secrets
from datetime import datetime, timedelta

from ..extensions import db
from ..fm_models import WaiverRequest, WaiverSignature, WaiverVersion
from ..models import Child, Customer
from .fm_common import FmError, find_or_create_child, find_or_create_customer, get_settings
from .validation import has_markup_chars, is_full_name, is_valid_email, is_valid_phone

MAX_SIGNATURE_BYTES = 200_000
MAX_CHILDREN = 10
REQUEST_HOURS = 24
# "Arav" for "Aarav", "Dia" for "Diya": close enough to ask before creating a
# second kid on the family.
SIMILAR_NAME_RATIO = 0.8


class NameCheck(FmError):
    """A typed kid's name is very close to a kid the family already has:
    the parent is asked whether they meant that kid. ``suggestions`` =
    [{"typed", "childId", "name"}]."""

    def __init__(self, suggestions):
        names = ", ".join(f"{s['typed']} → {s['name']}?" for s in suggestions)
        super().__init__(f"Did you mean a child already on your family's record? ({names})", 409)
        self.suggestions = suggestions


def _norm(name):
    return " ".join(str(name or "").split()).lower()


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


def covers(signature, child_id=None, child_name=None):
    """Whether a signature names this kid: by Child id, or -- for a signature
    from before kids were recorded by id -- by name (case and spacing
    ignored)."""
    ids = signature.child_ids
    if ids is not None:
        return child_id is not None and child_id in ids
    return bool(child_name) and _norm(child_name) in {_norm(n) for n in signature.children}


def _family_signatures(firm_id, phone, customer_id, now, version_id=None, active=True):
    """In-date signatures of this family, newest first: of ``version_id`` (the
    active version) or, with ``active=False``, of any other version."""
    query = WaiverSignature.query.filter(WaiverSignature.firm_id == firm_id, WaiverSignature.expires_at > now)
    if version_id is not None:
        query = query.filter(WaiverSignature.version_id == version_id if active
                             else WaiverSignature.version_id != version_id)
    if customer_id and phone:
        query = query.filter(db.or_(WaiverSignature.customer_id == customer_id, WaiverSignature.phone == phone))
    elif customer_id:
        query = query.filter(WaiverSignature.customer_id == customer_id)
    elif phone:
        query = query.filter(WaiverSignature.phone == phone)
    else:
        return []
    return query.order_by(WaiverSignature.signed_at.desc()).all()


def valid_signature(firm_id, phone=None, customer_id=None, now=None, child_id=None, child_name=None):
    """The newest in-date signature of the active version for this family --
    and, when a kid is given, one that names that kid -- or None. With no
    active version nothing can be required."""
    now = now or datetime.utcnow()
    version = active_version(firm_id)
    if version is None:
        return None
    for sig in _family_signatures(firm_id, phone, customer_id, now, version.id):
        if (child_id is None and child_name is None) or covers(sig, child_id, child_name):
            return sig
    return None


def older_version_signature(firm_id, phone=None, customer_id=None, now=None):
    """An in-date signature of an earlier waiver text: the family signed, but
    the waiver has been updated since and has to be signed again."""
    now = now or datetime.utcnow()
    version = active_version(firm_id)
    if version is None:
        return None
    rows = _family_signatures(firm_id, phone, customer_id, now, version.id, active=False)
    return rows[0] if rows else None


def refusal_message(firm_id, phone, customer_id, child_name, now=None):
    """Why the gate turns a kid away for the waiver, in words staff can act on."""
    if valid_signature(firm_id, phone=phone, customer_id=customer_id, now=now) is not None:
        return (f"{child_name} isn't named on the family's waiver. Ask the parent to add {child_name} "
                "(scan the QR code to sign).")
    older = older_version_signature(firm_id, phone=phone, customer_id=customer_id, now=now)
    if older is not None:
        version = active_version(firm_id)
        return (f"The waiver was updated (now version {version.version}; the family signed version "
                f"{older.version_number}). Ask the parent to sign the new version.")
    return "No signed waiver — ask the parent to sign before entry"


def status(firm_id, phone=None, customer_id=None):
    """Waiver state of a family for the counter: whether one is required and
    signed, and which kids it covers (``kids``, plus ``coveredChildIds`` /
    ``coveredNames`` for kids typed at the counter but not saved yet)."""
    settings = get_settings(firm_id)
    version = active_version(firm_id)
    now = datetime.utcnow()
    sigs = _family_signatures(firm_id, phone, customer_id, now, version.id) if version else []
    kids = Child.query.filter_by(parent_id=customer_id).order_by(Child.id).all() if customer_id else []
    covered_ids, covered_names = set(), set()
    for sig in sigs:
        if sig.child_ids is None:
            covered_names.update(_norm(n) for n in sig.children)
        else:
            covered_ids.update(sig.child_ids)
    for kid in kids:
        if kid.id in covered_ids or _norm(kid.name) in covered_names:
            covered_ids.add(kid.id)
            covered_names.add(_norm(kid.name))
    older = None if sigs else older_version_signature(firm_id, phone=phone, customer_id=customer_id, now=now)
    return {
        "required": bool(settings.waiver_required and version is not None),
        "valid": bool(sigs),
        "activeVersion": version.version if version else None,
        "signature": sigs[0].to_dict() if sigs else None,
        # Signed an earlier text that has since been replaced.
        "needsResign": older is not None,
        "olderVersion": older.version_number if older else None,
        "coveredChildIds": sorted(covered_ids),
        "coveredNames": sorted(covered_names),
        "kids": [{"childId": k.id, "name": k.name, "covered": k.id in covered_ids} for k in kids],
    }


# ── Waiver requests (the link the counter / gate hands the parent) ──────

def create_request(firm, data, by_name=None, now=None):
    """A waiver link for a family: ``data`` = phone, parentName?, email?,
    kids [{childId?, name}]. Kids already on the family are matched by id;
    new names are kept as typed. A name or email that doesn't validate is
    left blank for the parent to fill in rather than refused. Does not
    commit."""
    now = now or datetime.utcnow()
    phone = str(data.get("phone") or "").strip()
    if not is_valid_phone(phone):
        raise FmError("Enter a valid 10-digit mobile number starting with 6, 7, 8 or 9")
    customer = Customer.query.filter_by(phone=phone).first()
    family = {k.id: k for k in Child.query.filter_by(parent_id=customer.id).all()} if customer else {}
    kids, seen = [], set()
    for raw in (data.get("kids") or [])[:MAX_CHILDREN]:
        raw = raw if isinstance(raw, dict) else {"name": raw}
        child_id = raw.get("childId")
        if child_id is not None:
            child = family.get(child_id)
            if child is None:
                raise FmError("That kid isn't on this family's record")
            entry = {"childId": child.id, "name": child.name}
        else:
            name = " ".join(str(raw.get("name") or "").split())
            if not is_full_name(name):
                raise FmError("Please enter each kid's name")
            match = next((k for k in family.values() if _norm(k.name) == _norm(name)), None)
            entry = {"childId": match.id, "name": match.name} if match else {"childId": None, "name": name}
        key = entry["childId"] or _norm(entry["name"])
        if key not in seen:
            seen.add(key)
            kids.append(entry)
    parent_name = " ".join(str(data.get("parentName") or "").split())
    if not is_full_name(parent_name) or has_markup_chars(parent_name):
        parent_name = (customer.name or "") if customer and is_full_name(customer.name or "") else ""
    email = str(data.get("email") or "").strip()
    if email and not is_valid_email(email):
        email = ""
    row = WaiverRequest(
        firm_id=firm.id, token=secrets.token_hex(16), customer_id=customer.id if customer else None,
        phone=phone, parent_name=parent_name[:200], email=email[:255] or (customer.email or "" if customer else ""),
        kids_json=json.dumps(kids), created_by_name=by_name, created_at=now,
        expires_at=now + timedelta(hours=REQUEST_HOURS),
    )
    db.session.add(row)
    db.session.flush()
    return row


def request_by_token(token, now=None):
    """The request behind a waiver link, or None when unknown or expired."""
    token = str(token or "").strip().lower()
    if not token or len(token) > 40:
        return None
    row = WaiverRequest.query.filter_by(token=token).first()
    if row is None or row.expires_at <= (now or datetime.utcnow()):
        return None
    return row


def request_for_ticket(ticket, now=None):
    """A waiver link for a kid the gate just refused: reuses an unsigned,
    unexpired request for the same family and kid, else makes one."""
    from ..models import Firm

    now = now or datetime.utcnow()
    kids = [{"childId": ticket.child_id, "name": ticket.child_name}]
    existing = (WaiverRequest.query
                .filter(WaiverRequest.firm_id == ticket.firm_id, WaiverRequest.phone == ticket.phone,
                        WaiverRequest.signed_at.is_(None), WaiverRequest.expires_at > now + timedelta(hours=1),
                        WaiverRequest.kids_json == json.dumps(kids))
                .order_by(WaiverRequest.id.desc()).first())
    if existing is not None:
        return existing
    customer = db.session.get(Customer, ticket.customer_id) if ticket.customer_id else None
    return create_request(db.session.get(Firm, ticket.firm_id),
                          {"phone": ticket.phone, "parentName": customer.name if customer else "", "kids": kids},
                          by_name="Gate", now=now)


def request_prefill(row):
    """What the waiver page fills in from a request: the family's details,
    the requested kids (ticked) and the family's other kids (to tick)."""
    family = Child.query.filter_by(parent_id=row.customer_id).order_by(Child.id).all() if row.customer_id else []
    requested = row.kids
    requested_ids = {k["childId"] for k in requested if k.get("childId")}
    return {
        "phone": row.phone, "parentName": row.parent_name, "email": row.email,
        "kids": requested,
        "otherKids": [{"childId": k.id, "name": k.name} for k in family if k.id not in requested_ids],
        "expiresAt": row.expires_at.isoformat() + "Z",
    }


def _resolve_children(customer, entries):
    """The Child rows a signature covers. ``entries``: names (strings) or
    {childId} / {name, confirmNew?}. A name very close to one of the family's
    kids raises NameCheck unless confirmNew says it really is another child."""
    family = Child.query.filter_by(parent_id=customer.id).all()
    by_id = {k.id: k for k in family}
    plan, suggestions = [], []
    for raw in entries:
        raw = raw if isinstance(raw, dict) else {"name": raw}
        if raw.get("childId") is not None:
            child = by_id.get(raw.get("childId"))
            if child is None:
                raise FmError("That child isn't on your family's record — please add them by name")
            plan.append(child)
            continue
        name = " ".join(str(raw.get("name") or "").split())
        if not is_full_name(name):
            raise FmError(f"“{name[:40]}” doesn't look like a name")
        exact = next((k for k in family if _norm(k.name) == _norm(name)), None)
        if exact is not None:
            plan.append(exact)
            continue
        if not raw.get("confirmNew"):
            close = max(family, key=lambda k: difflib.SequenceMatcher(None, _norm(k.name), _norm(name)).ratio(),
                        default=None)
            if close is not None and difflib.SequenceMatcher(None, _norm(close.name), _norm(name)).ratio() \
                    >= SIMILAR_NAME_RATIO:
                suggestions.append({"typed": name, "childId": close.id, "name": close.name})
                continue
        plan.append(name)
    if suggestions:
        raise NameCheck(suggestions)
    children, seen = [], set()
    for item in plan:
        child = item if isinstance(item, Child) else find_or_create_child(customer, item)
        if child.id not in seen:
            seen.add(child.id)
            children.append(child)
    return children


def sign(firm, data, ip_address=None, user_agent=None, request=None):
    """Records a parent's acceptance of the active version. Does not commit.

    ``request`` (a WaiverRequest from the counter's link) fixes the family's
    mobile number -- a waiver can't drift to another family by retyping it --
    and the caller passes its branch as ``firm``. ``children`` may be names
    or {childId} / {name, confirmNew}; the signature records the exact kids
    it covers."""
    version = active_version(firm.id)
    if version is None:
        raise FmError("There is no waiver to sign right now", 409)
    if int(data.get("versionId") or version.id) != version.id:
        raise FmError("The waiver text has changed — please review the latest version and sign again", 409)

    parent_name = (data.get("parentName") or "").strip()
    phone = request.phone if request is not None else (data.get("phone") or "").strip()
    email = (data.get("email") or "").strip()
    if not is_full_name(parent_name):
        raise FmError("Please enter the parent or guardian's full name")
    if not is_valid_phone(phone):
        raise FmError("Enter a valid 10-digit mobile number starting with 6, 7, 8 or 9")
    raw_children = data.get("children") or []
    if not isinstance(raw_children, list):
        raise FmError("Add at least one child")
    entries = [c for c in raw_children
               if (isinstance(c, dict) and (c.get("childId") is not None or str(c.get("name") or "").strip()))
               or (isinstance(c, str) and c.strip())]
    if not entries:
        raise FmError("Add at least one child")
    if len(entries) > MAX_CHILDREN:
        raise FmError(f"Up to {MAX_CHILDREN} children per waiver")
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
    children = _resolve_children(customer, entries)
    settings = get_settings(firm.id)
    now = datetime.utcnow()
    row = WaiverSignature(
        firm_id=firm.id, version_id=version.id, version_number=version.version, customer_id=customer.id,
        parent_name=parent_name, phone=phone, email=email,
        children_json=json.dumps([c.name for c in children]), child_ids_json=json.dumps([c.id for c in children]),
        request_id=request.id if request is not None else None,
        emergency_name=emergency_name, emergency_phone=emergency_phone, medical_notes=medical,
        accepted_terms=True, signature_data=signature, channel=channel,
        ip_address=(ip_address or "")[:64] or None, user_agent=(user_agent or "")[:255] or None,
        signed_at=now, expires_at=now + timedelta(days=settings.waiver_validity_days or 365),
    )
    db.session.add(row)
    if request is not None and request.signed_at is None:
        request.signed_at = now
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
