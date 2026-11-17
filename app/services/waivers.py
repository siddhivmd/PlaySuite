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
import base64
import binascii
import difflib
import json
import secrets
import struct
import zlib
from datetime import datetime, timedelta

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from ..extensions import db
from ..fm_models import WaiverRequest, WaiverSignature, WaiverVersion
from ..models import Child, Customer
from .fm_common import FmError, find_or_create_child, find_or_create_customer, get_settings
from .validation import (
    NAME_MAX_LENGTH, has_markup_chars, is_full_name, is_valid_email, is_valid_phone, normalize_name, tidy_name,
)

MAX_SIGNATURE_BYTES = 200_000
MAX_CHILDREN = 10
SIGNATURE_PREFIX = "data:image/png;base64,"
REQUEST_HOURS = 24
# How long a signed link ("k") from reception stays good.
SIGNING_LINK_MINUTES = 60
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
        raise FmError("Please enter a title of up to 160 characters.")
    if len(body) < 40:
        raise FmError("The waiver text is too short. Please enter at least 40 characters.")
    if len(body) > 20000:
        raise FmError("The waiver text is too long. Please keep it to 20,000 characters or fewer.")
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
        raise FmError("This waiver version could not be found. Please refresh the page and try again.", 404)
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
        return (f"{child_name} is not named on the family's waiver. Please ask the parent to scan the QR code "
                f"and add {child_name}.")
    older = older_version_signature(firm_id, phone=phone, customer_id=customer_id, now=now)
    if older is not None:
        version = active_version(firm_id)
        return (f"The waiver was updated to version {version.version}, and the family signed version "
                f"{older.version_number}. Please ask the parent to sign the new version.")
    return "There is no signed waiver for this family. Please ask the parent to scan the QR code and sign."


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


# ── Signing links ────────────────────────────────────────────────────────
#
# The waiver page is public, and a family is found by its mobile number, so
# without a check anyone who knew a parent's number could add children to
# that family and make their own details (emergency contact, medical notes)
# its current waiver. Reception therefore hands out the waiver as a signed
# link -- the QR shown at the counter, "Sign at counter", the gate's
# no-waiver link -- carrying the mobile number it was made for, which
# channel it is, and when; only the server can make one (SECRET_KEY).
#
# * A new mobile number needs no link: there is no family yet to change, so
#   a parent can still sign at home before a first visit.
# * A family already on file can only be signed for through a link reception
#   made for that number in the last SIGNING_LINK_MINUTES. Without one the
#   waiver is refused and the parent is sent to the counter.
# * The channel ("counter" = signed on reception's own screen) comes from
#   the link, never from the form.

def _link_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="fkm-waiver-link")


def signing_link(phone, channel="self"):
    """The /waiver link reception gives a family: the parent's phone (the QR)
    or ``channel="counter"`` for signing on the counter's own screen."""
    counter = channel == "counter"
    token = _link_serializer().dumps([phone, "c" if counter else "s"])
    return f"/waiver?phone={phone}&k={token}" + ("&channel=counter" if counter else "")


def _link_channel(token, phone):
    """The channel a valid signing link for ``phone`` was made for."""
    help_ = "Please ask reception for a new QR code."
    if not isinstance(token, str):
        raise FmError(f"This signing link is not valid. {help_}", 403, field="link")
    try:
        linked_phone, kind = _link_serializer().loads(token, max_age=SIGNING_LINK_MINUTES * 60)
    except SignatureExpired:
        raise FmError(f"This signing link has expired. {help_}", 403, field="link")
    except (BadSignature, TypeError, ValueError):
        raise FmError(f"This signing link is not valid. {help_}", 403, field="link")
    if linked_phone != phone:
        raise FmError(f"This signing link is for a different mobile number. {help_}", 403, field="phone")
    return "counter" if kind == "c" else "self"


# ── Signature image ──────────────────────────────────────────────────────
#
# The pad sends a PNG of the canvas. A blank pad is a perfectly valid PNG,
# several kilobytes long, so length says nothing: the image is decoded here
# (no imaging library -- zlib and the PNG format are enough for what a
# browser canvas writes) and must have some ink on it.

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}   # PNG colour type → bytes per pixel (8-bit)
MAX_SIGNATURE_PIXELS = 4_000_000              # a phone pad at 3x is ~0.6 million
# A pixel differing from the background counts as ink; a signature needs at
# least this many (and 1 in 2,000 of the pad), so a stray tap or a speck is
# not a signature. A real one has thousands.
MIN_INK_PIXELS = 30
INK_SHARE = 2000


def _unfilter(kind, line, prev, bpp, zero):
    """One scanline with its PNG filter undone. Blank rows -- most of a
    signature pad -- take the quick paths; only rows with ink are walked byte
    by byte."""
    if kind == 0:
        return line
    if line == zero:                      # nothing added to the prediction
        if kind == 1 or (kind == 3 and prev == zero):
            return zero
        if kind in (2, 4):                # Up and Paeth then repeat the row above
            return prev
    if kind == 2:
        return line if prev == zero else bytes((a + b) & 255 for a, b in zip(line, prev))
    if kind == 1 and line[bpp:] == zero[bpp:]:  # one colour across the row
        return line[:bpp] * (len(line) // bpp)
    row = bytearray(line)
    n = len(row)
    if kind == 1 or (kind == 4 and prev == zero):      # Paeth over a blank row is Sub
        for i in range(bpp, n):
            row[i] = (row[i] + row[i - bpp]) & 255
    elif kind == 3:
        for i in range(n):
            row[i] = (row[i] + (((row[i - bpp] if i >= bpp else 0) + prev[i]) >> 1)) & 255
    elif kind == 4:
        for i in range(n):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    else:
        raise ValueError("unknown PNG filter")
    return bytes(row)


def signature_has_ink(data_url):
    """True when the PNG data URL has a signature on it: enough pixels that
    differ from the pad's background (its top-left pixel). False for a blank
    pad, a single-colour image, a speck, or anything that isn't a readable
    8-bit, non-interlaced PNG (what every browser's canvas produces)."""
    try:
        png = base64.b64decode(data_url[len(SIGNATURE_PREFIX):], validate=True)
    except (binascii.Error, ValueError):
        return False
    if not png.startswith(_PNG_MAGIC):
        return False
    pos, header, idat = 8, None, []
    while pos + 8 <= len(png):
        length, kind = struct.unpack(">I4s", png[pos:pos + 8])
        body = png[pos + 8:pos + 8 + length]
        if len(body) != length:
            return False
        pos += 12 + length                 # length, type, data, CRC
        if kind == b"IHDR" and length == 13:
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if header is None or not idat:
        return False
    width, height, depth, colour, _compression, _filter, interlace = header
    if depth != 8 or colour not in _CHANNELS or interlace or not width or not height \
            or width * height > MAX_SIGNATURE_PIXELS:
        return False
    bpp = _CHANNELS[colour]
    stride = width * bpp
    expected = height * (stride + 1)
    try:
        raw = zlib.decompressobj().decompress(b"".join(idat), expected)   # capped: no zip bombs
    except zlib.error:
        return False
    if len(raw) < expected:
        return False
    has_alpha = colour in (4, 6)
    need = max(MIN_INK_PIXELS, width * height // INK_SHARE)
    zero = bytes(stride)
    prev, background, blank_row, ink = zero, None, None, 0
    try:
        for y in range(height):
            start = y * (stride + 1)
            row = _unfilter(raw[start], raw[start + 1:start + 1 + stride], prev, bpp, zero)
            if background is None:
                background = row[:bpp]
                blank_row = background * width
            if row != blank_row:
                for i in range(0, stride, bpp):
                    pixel = row[i:i + bpp]
                    # Two fully transparent pixels are the same blank, whatever
                    # colour an encoder left in them.
                    if pixel != background and not (has_alpha and pixel[-1] == 0 and background[-1] == 0):
                        ink += 1
                if ink >= need:
                    return True
            prev = row
    except ValueError:
        return False
    return False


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
        raise FmError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.")
    customer = Customer.query.filter_by(phone=phone).first()
    family = {k.id: k for k in Child.query.filter_by(parent_id=customer.id).all()} if customer else {}
    kids, seen = [], set()
    for raw in (data.get("kids") or [])[:MAX_CHILDREN]:
        raw = raw if isinstance(raw, dict) else {"name": raw}
        child_id = raw.get("childId")
        if child_id is not None:
            child = family.get(child_id)
            if child is None:
                raise FmError("That child is not on this family's record. Please refresh the page and try again.")
            entry = {"childId": child.id, "name": child.name}
        else:
            name = " ".join(str(raw.get("name") or "").split())
            if not is_full_name(name):
                raise FmError("Please enter each child's name.")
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
    # Optional, from the counter. Like the name and email, one that doesn't
    # validate is left for the parent to fill in rather than refused.
    emergency_name = tidy_name(str(data.get("emergencyName") or ""))
    if not is_full_name(emergency_name) or has_markup_chars(emergency_name) \
            or len(emergency_name) > NAME_MAX_LENGTH:
        emergency_name = ""
    emergency_phone = str(data.get("emergencyPhone") or "").strip()
    if not is_valid_phone(emergency_phone) or emergency_phone == phone:
        emergency_phone = ""
    row = WaiverRequest(
        firm_id=firm.id, token=secrets.token_hex(16), customer_id=customer.id if customer else None,
        phone=phone, parent_name=parent_name[:200], email=email[:255] or (customer.email or "" if customer else ""),
        kids_json=json.dumps(kids), emergency_name=emergency_name or None, emergency_phone=emergency_phone or None,
        created_by_name=by_name, created_at=now, expires_at=now + timedelta(hours=REQUEST_HOURS),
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


def last_signature(firm_id, phone=None, customer_id=None):
    """The family's most recent waiver at this branch, of any version and
    expired or not, or None -- what a new waiver can be filled in from."""
    query = WaiverSignature.query.filter(WaiverSignature.firm_id == firm_id)
    if customer_id and phone:
        query = query.filter(db.or_(WaiverSignature.customer_id == customer_id, WaiverSignature.phone == phone))
    elif customer_id:
        query = query.filter(WaiverSignature.customer_id == customer_id)
    elif phone:
        query = query.filter(WaiverSignature.phone == phone)
    else:
        return None
    return query.order_by(WaiverSignature.signed_at.desc(), WaiverSignature.id.desc()).first()


def request_prefill(row):
    """What the waiver page fills in from a request: the family's details,
    the requested kids (ticked) and the family's other kids (to tick), and
    the emergency contact and medical notes -- typed at the counter, else
    from the family's last signed waiver (``fromLastWaiver`` says which, so
    the page can ask the parent to check they're still right)."""
    family = Child.query.filter_by(parent_id=row.customer_id).order_by(Child.id).all() if row.customer_id else []
    requested = row.kids
    requested_ids = {k["childId"] for k in requested if k.get("childId")}
    last = last_signature(row.firm_id, phone=row.phone, customer_id=row.customer_id)
    emergency_name = row.emergency_name or (last.emergency_name if last else "") or ""
    emergency_phone = row.emergency_phone or (last.emergency_phone if last else "") or ""
    medical = (last.medical_notes if last else "") or ""
    from_last = bool(last) and (
        (not row.emergency_name and bool(last.emergency_name))
        or (not row.emergency_phone and bool(last.emergency_phone)) or bool(medical))
    return {
        "phone": row.phone,
        "parentName": row.parent_name or (last.parent_name if last else "") or "",
        "email": row.email or (last.email if last else "") or "",
        "kids": requested,
        "otherKids": [{"childId": k.id, "name": k.name} for k in family if k.id not in requested_ids],
        "emergencyName": emergency_name, "emergencyPhone": emergency_phone, "medicalNotes": medical,
        "fromLastWaiver": from_last,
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
                raise FmError("That child is not on your family's record. Please add them by name.")
            plan.append(child)
            continue
        name = " ".join(str(raw.get("name") or "").split())
        if not is_full_name(name):
            raise FmError(f"“{name[:40]}” does not look like a name. Please check the child's name.")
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
        raise FmError("There is no waiver to sign at the moment. Please ask at reception.", 409)
    try:
        version_id = int(data.get("versionId") or version.id)
    except (TypeError, ValueError):
        version_id = None
    if version_id != version.id:
        raise FmError("The waiver text has changed. Please reload the page, review the latest version and sign again.",
                      409)

    def text(key):
        value = data.get(key)
        return value if isinstance(value, str) else ""

    parent_name = tidy_name(text("parentName"))
    phone = request.phone if request is not None else text("phone").strip()
    email = text("email").strip()
    if not is_full_name(parent_name):
        raise FmError("Please enter the parent or guardian's full name.", field="parentName")
    if len(parent_name) > NAME_MAX_LENGTH:
        raise FmError(f"Your name is too long. Please use up to {NAME_MAX_LENGTH} characters.", field="parentName")
    if not is_valid_phone(phone):
        raise FmError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.", field="phone")
    if email and not is_valid_email(email):
        raise FmError("Please enter a valid email address.", field="email")
    # Names (strings) or {childId} / {name, confirmNew}. A plain string used
    # to be split into its letters, so it is refused.
    raw_children = data.get("children")
    if not isinstance(raw_children, list):
        raise FmError("Please add each child's name.", field="children")
    entries, seen = [], set()
    for c in raw_children:
        if isinstance(c, dict) and c.get("childId") is not None:
            entries.append(c)
            continue
        if isinstance(c, dict):
            name = tidy_name(c.get("name") if isinstance(c.get("name"), str) else "")
        elif isinstance(c, str):
            name = tidy_name(c)
        else:
            raise FmError("Please add each child's name.", field="children")
        if not name:
            continue
        if len(name) > NAME_MAX_LENGTH:
            raise FmError(f"A child's name is too long. Please use up to {NAME_MAX_LENGTH} characters.",
                          field="children")
        if not is_full_name(name):
            raise FmError(f"“{name[:40]}” does not look like a name. Please check the child's name.",
                          field="children")
        if normalize_name(name) in seen:
            continue
        seen.add(normalize_name(name))
        entries.append({**c, "name": name} if isinstance(c, dict) else name)
    if not entries:
        raise FmError("Please add at least one child.", field="children")
    if len(entries) > MAX_CHILDREN:
        raise FmError(f"One waiver can cover up to {MAX_CHILDREN} children. Please sign a second waiver for the "
                      "others.", field="children")
    emergency_name = tidy_name(text("emergencyName"))
    emergency_phone = text("emergencyPhone").strip()
    if not emergency_name:
        raise FmError("Please enter the name of an emergency contact.", field="emergencyName")
    if not is_full_name(emergency_name):
        raise FmError("The emergency contact's name does not look like a name. Please enter their full name.",
                      field="emergencyName")
    if len(emergency_name) > NAME_MAX_LENGTH:
        raise FmError(f"The emergency contact's name is too long. Please use up to {NAME_MAX_LENGTH} characters.",
                      field="emergencyName")
    if not is_valid_phone(emergency_phone):
        raise FmError("Please enter the emergency contact's 10-digit mobile number.", field="emergencyPhone")
    if emergency_phone == phone:
        raise FmError("The emergency contact should be someone other than you. Please enter a different mobile "
                      "number.", field="emergencyPhone")
    medical = text("medicalNotes").strip()
    if len(medical) > 500:
        raise FmError("Please keep the medical notes to 500 characters or fewer.", field="medicalNotes")
    for label, key, value in (("Your name", "parentName", parent_name),
                              ("The emergency contact's name", "emergencyName", emergency_name),
                              ("The medical notes", "medicalNotes", medical)):
        if has_markup_chars(value):
            raise FmError(f"{label} cannot include characters such as < or >. Please remove them.", field=key)
    if data.get("acceptedTerms") is not True or data.get("acceptedSafety") is not True:
        raise FmError("Please tick both consent boxes to accept the waiver.", field="acceptedTerms")
    signature = data.get("signature") or ""
    if not isinstance(signature, str) or not signature.startswith(SIGNATURE_PREFIX):
        raise FmError("Please add your signature in the signature box.", field="signature")
    if len(signature) > MAX_SIGNATURE_BYTES:
        raise FmError("The signature image is too large. Please clear it and sign again.", field="signature")
    if not signature_has_ink(signature):
        raise FmError("Please add your signature in the signature box.", field="signature")

    # A family already on file can only be signed for through a link from
    # reception: a signed link ("k") or a waiver request ("r", which also
    # fixes the phone). The channel comes from the link, never the bare form.
    token = data.get("k")
    if token:
        channel = _link_channel(token, phone)
    elif request is not None:
        channel = "counter" if data.get("channel") == "counter" else "self"
    else:
        channel = "self"
    if not token and request is None and Customer.query.filter_by(phone=phone).first() is not None:
        raise FmError("This mobile number is already registered with us. To keep your family's details safe, "
                      "please sign at the Funkey Monkey counter, where reception will show you a QR code to scan.",
                      403, field="phone")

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
