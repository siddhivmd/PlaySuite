"""Digital parent waivers: versioned consent text and signatures.

A signature points at the exact ``WaiverVersion`` that was shown, so editing
the text never rewrites what an earlier parent agreed to — a new text is a
new version, and only the active version counts for entry. A signature
covers a family (looked up by mobile number) for ``waiver_validity_days``.
"""
import base64
import binascii
import json
import struct
import zlib
from datetime import datetime, timedelta

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from ..extensions import db
from ..fm_models import WaiverSignature, WaiverVersion
from ..models import Customer
from .fm_common import FmError, find_or_create_child, find_or_create_customer, get_settings
from .validation import (
    NAME_MAX_LENGTH, has_markup_chars, is_full_name, is_valid_email, is_valid_phone, normalize_name, tidy_name,
)

MAX_SIGNATURE_BYTES = 200_000
MAX_CHILDREN = 10
SIGNATURE_PREFIX = "data:image/png;base64,"

# How long a signing link reception hands out (the counter QR, "Sign at
# counter", the gate's no-waiver link) stays good. Long enough for a parent
# to scan and fill the form in, short enough that a photo of the QR is no use
# to anyone later.
SIGNING_LINK_MINUTES = 60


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
        raise FmError(f"This signing link isn't valid. {help_}", 403, field="link")
    try:
        linked_phone, kind = _link_serializer().loads(token, max_age=SIGNING_LINK_MINUTES * 60)
    except SignatureExpired:
        raise FmError(f"This signing link has expired. {help_}", 403, field="link")
    except (BadSignature, TypeError, ValueError):
        raise FmError(f"This signing link isn't valid. {help_}", 403, field="link")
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


def sign(firm, data, ip_address=None, user_agent=None):
    """Records a parent's acceptance of the active version. Does not commit.

    ``data["k"]`` is the token of a signing link reception made (see
    signing_link); it is required to sign for a family already on file."""
    version = active_version(firm.id)
    if version is None:
        raise FmError("There is no waiver to sign right now", 409)
    try:
        version_id = int(data.get("versionId") or version.id)
    except (TypeError, ValueError):
        version_id = None
    if version_id != version.id:
        raise FmError("The waiver text has changed — please review the latest version and sign again", 409)

    def text(key):
        value = data.get(key)
        return value if isinstance(value, str) else ""

    parent_name = tidy_name(text("parentName"))
    phone = text("phone").strip()
    email = text("email").strip()
    if not is_full_name(parent_name):
        raise FmError("Please enter the parent or guardian's full name", field="parentName")
    if len(parent_name) > NAME_MAX_LENGTH:
        raise FmError(f"Your name is too long (up to {NAME_MAX_LENGTH} characters)", field="parentName")
    if not is_valid_phone(phone):
        raise FmError("Enter a valid 10-digit mobile number starting with 6, 7, 8 or 9", field="phone")
    if email and not is_valid_email(email):
        raise FmError("Please enter a valid email address", field="email")
    # A list of names. A plain string used to be split into its letters --
    # "Aarav" became five children called A, a, r, a and v.
    raw_children = data.get("children")
    if not isinstance(raw_children, list) or not all(isinstance(c, str) for c in raw_children):
        raise FmError("Add each child's name", field="children")
    children, seen = [], set()
    for child in (tidy_name(c) for c in raw_children):
        if child and normalize_name(child) not in seen:
            seen.add(normalize_name(child))
            children.append(child)
    if not children:
        raise FmError("Add at least one child", field="children")
    if len(children) > MAX_CHILDREN:
        raise FmError(f"Up to {MAX_CHILDREN} children per waiver", field="children")
    for child in children:
        if not is_full_name(child):
            raise FmError(f"“{child[:40]}” doesn't look like a name", field="children")
        if len(child) > NAME_MAX_LENGTH:
            raise FmError(f"A child's name is too long (up to {NAME_MAX_LENGTH} characters)", field="children")
    emergency_name = tidy_name(text("emergencyName"))
    emergency_phone = text("emergencyPhone").strip()
    if not emergency_name:
        raise FmError("Add an emergency contact name", field="emergencyName")
    if not is_full_name(emergency_name):
        raise FmError("The emergency contact's name doesn't look like a name", field="emergencyName")
    if len(emergency_name) > NAME_MAX_LENGTH:
        raise FmError(f"The emergency contact's name is too long (up to {NAME_MAX_LENGTH} characters)",
                      field="emergencyName")
    if not is_valid_phone(emergency_phone):
        raise FmError("Enter the emergency contact's 10-digit mobile number", field="emergencyPhone")
    if emergency_phone == phone:
        raise FmError("The emergency contact should be someone other than you (a different number)",
                      field="emergencyPhone")
    medical = text("medicalNotes").strip()
    if len(medical) > 500:
        raise FmError("Medical notes must be 500 characters or fewer", field="medicalNotes")
    for label, key, value in (("Name", "parentName", parent_name), ("Emergency contact", "emergencyName", emergency_name),
                              ("Medical notes", "medicalNotes", medical)):
        if has_markup_chars(value):
            raise FmError(f"{label} contains characters that aren't allowed (< > or similar)", field=key)
    if data.get("acceptedTerms") is not True or data.get("acceptedSafety") is not True:
        raise FmError("Please tick both consent boxes to accept the waiver", field="acceptedTerms")
    signature = data.get("signature") or ""
    if not isinstance(signature, str) or not signature.startswith(SIGNATURE_PREFIX):
        raise FmError("Please sign in the signature box", field="signature")
    if len(signature) > MAX_SIGNATURE_BYTES:
        raise FmError("The signature image is too large — please clear it and sign again", field="signature")
    if not signature_has_ink(signature):
        raise FmError("Please sign in the signature box", field="signature")

    token = data.get("k")
    channel = _link_channel(token, phone) if token else "self"
    if not token and Customer.query.filter_by(phone=phone).first() is not None:
        raise FmError("This mobile number is already registered with us. To keep the family's details safe, "
                      "please sign at the Funkey Monkey counter — reception will show you a QR code to scan.",
                      403, field="phone")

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
