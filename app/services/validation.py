"""Input validation helpers (pure functions, no DB access)."""
import re
import unicodedata
from datetime import datetime

# An Indian mobile number is ten digits beginning 6, 7, 8 or 9 — the only
# ranges the TRAI numbering plan assigns to mobiles. The old ^[0-9]{10}$ asked
# only "ten digits?", so 0000000000 and 1234567890 were accepted as real
# numbers, and a customer saved under one can never be reached: it is the key
# reception looks a returning family up by, and the number WhatsApp receipts
# are sent to.
PHONE_RE = re.compile(r"^[6-9][0-9]{9}$")

# Deliberately looser, for *finding* a record rather than creating one. Numbers
# saved before the rule above existed are still ten digits, and they have to
# stay reachable — tightening a lookup stranded the very records this change
# stops anyone from adding more of.
LOOKUP_PHONE_RE = re.compile(r"^[0-9]{10}$")
# One address: a local part of ordinary characters with single dots between
# them (no leading, trailing or doubled dot), then a host of dot-separated
# labels that start and end with a letter or digit, ending in a top-level
# domain of two letters or more. The old "something@something.something" let
# a@b..com, a@b.c, a@-b.com and .a@b.com through -- addresses no mail server
# would deliver to, so the e-ticket or receipt silently went nowhere.
# Subdomains (first.last@mail.example.co.in) and +tags (name+fkm@gmail.com)
# are fine.
EMAIL_RE = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$"
)
EMAIL_MAX_LENGTH = 254
# The longest person name (parent, kid, emergency contact) accepted anywhere.
# Every column it lands in is at least this wide, so a longer name is refused
# with a message rather than cut short by the database.
NAME_MAX_LENGTH = 120
GENDERS = ("Male", "Female")

# Reception types a date of birth by hand (DD/MM/YYYY) rather than picking it
# out of a calendar — a parent reads it off a form and typing it is far
# quicker than clicking back through years. ISO is still accepted so any
# older client (and every stored value) keeps working.
DOB_FORMATS = ("%d/%m/%Y", "%Y-%m-%d")


def is_valid_phone(value):
    """Is this a number a *new* customer may be created with?"""
    return bool(value) and bool(PHONE_RE.match(value))


def is_lookup_phone(value):
    """Is this shaped like a number worth *searching* for? See LOOKUP_PHONE_RE."""
    return bool(value) and bool(LOOKUP_PHONE_RE.match(value))


def is_valid_gender(value):
    return value in GENDERS


def is_valid_email(value):
    return (bool(value) and len(value) <= EMAIL_MAX_LENGTH and len(value.split("@")[0]) <= 64
            and bool(EMAIL_RE.match(value)))


def is_full_name(value):
    """A non-empty name; each word (single name or multiple) must start with a
    letter, and nothing that could read as an HTML tag (see has_markup_chars) --
    parent and kid names are shown on every portal list.

    A letter in any script: Zoë, Ñuñez, Élodie and आरव are names, and the old
    A-Z test refused them, so such a family could neither sign the waiver nor
    be sold a ticket. Digits and symbols still can't start a word."""
    parts = (value or "").strip().split()
    return (
        len(parts) >= 1
        and all(p[0].isalpha() for p in parts)
        and not has_markup_chars(value)
    )


def tidy_name(value):
    """A typed name as it is stored: runs of spaces collapsed to one and the
    text in Unicode NFC form, so "Aarav  Kumar" and "Aarav Kumar" -- or a "ë"
    typed as one character and as e + accent -- are the same kid."""
    return " ".join(unicodedata.normalize("NFC", value or "").split())


def has_markup_chars(value):
    """True when free text carries '<' or '>'. Names, gift names, notes and
    reasons are shown on the portal to people other than whoever typed them
    (a Manager names a staff account, an Admin views it), so text that could be
    read as an HTML tag is refused at the door. The portal escapes on output as
    well; this keeps a rendering slip from becoming script in someone's session."""
    return isinstance(value, str) and ("<" in value or ">" in value)


def markup_chars_error(label):
    """The refusal for has_markup_chars, naming the field the way staff see it."""
    return f"{label} cannot contain < or >."


def normalize_name(value):
    """Case- and whitespace-insensitive form of a typed name, so "Aarav  Kumar"
    and "aarav kumar" compare equal. Comparison only — never stored."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value or "").strip()).lower()


def parse_dob(value):
    """Parses a typed date of birth into a `date`, or returns None if it is
    neither DD/MM/YYYY nor ISO YYYY-MM-DD. `strptime` is strict about which
    separator and field order it accepts, so "12/04/2019" can never be read
    as an ISO date (or the reverse) — the two formats can't be confused."""
    text = (value or "").strip()
    for fmt in DOB_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_optional_kid_details(gender, dob):
    """A kid's gender and typed DOB, both optional since Oct 2026 (the client
    asked for reception to be able to skip either). Returns
    ``(gender, dob_date, error)``: blank gender is "", blank DOB is None, and
    anything typed still has to be a real value -- the same rules and messages
    as when both were required, so every client shows the same refusal."""
    gender = (gender or "").strip()
    dob = (dob or "").strip()
    if gender and not is_valid_gender(gender):
        return "", None, "Please select the child's gender."
    if not dob:
        return gender, None, None
    dob_date = parse_dob(dob)
    if dob_date is None:
        return gender, None, "Please enter the date of birth as DD/MM/YYYY."
    if dob_date > datetime.utcnow().date():
        return gender, None, "The date of birth cannot be in the future."
    if dob_date.year < 2000:
        return gender, None, "The date of birth must be in the year 2000 or later."
    return gender, dob_date, None


def alt_phone_error(alt_phone, phone):
    """Why an alternate mobile number can't be saved, or None. Optional: blank
    is fine. Typed, it must be a real mobile number and not the primary one."""
    if not alt_phone:
        return None
    if not is_valid_phone(alt_phone):
        return "Please enter a valid 10-digit alternate mobile number starting with 6, 7, 8 or 9."
    if alt_phone == (phone or "").strip():
        return "The alternate mobile number must be different from the mobile number."
    return None
