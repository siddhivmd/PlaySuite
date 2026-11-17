"""Shared plumbing for the Funkey Monkey modules: roles, GST, document
numbers, tokens, the audit log, payment rows and family lookup.

Kept separate from the original services so the new modules can change
without touching the check-in/billing code the existing screens rely on.
"""
import json
import secrets
import string
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from flask import g, has_request_context, request

from ..extensions import db
from ..fm_models import AuditLog, FmSettings, Payment
from ..models import Child, Customer, Firm
from .validation import NAME_MAX_LENGTH, is_full_name, is_valid_email, is_valid_phone, normalize_name, tidy_name

IST_OFFSET = timedelta(hours=5, minutes=30)

# ── Roles ──────────────────────────────────────────────────────────────────
# The original three (super_admin = Admin, manager = Branch Manager,
# staff = Reception / Ticket Counter) plus the operational roles the new
# modules need. Every endpoint names the roles it admits, so a new role can
# reach nothing it is not explicitly given.
ADMIN = ("super_admin",)
MANAGERS = ("super_admin", "manager")
RECEPTION = ("super_admin", "manager", "staff")
GATE = ("super_admin", "manager", "staff", "gate_operator")
PARTY_ADMIN = ("super_admin", "manager", "party_manager")
# Not the Accountant (test plan §8): bookings carry phones, emails, notes,
# the child's age and the family's self-service pay link. Party money still
# reaches the Accountant through Overview, Transactions and Reports (FINANCE).
PARTY_VIEW = ("super_admin", "manager", "staff", "party_manager")
POS = ("super_admin", "manager", "staff", "cafe_staff", "retail_staff")
CATALOG_ADMIN = ("super_admin", "manager")
STOCK = ("super_admin", "manager", "cafe_staff", "retail_staff")
FINANCE = ("super_admin", "manager", "accountant")
CUSTOMER_VIEW = ("super_admin", "manager", "staff", "accountant", "party_manager")
EVERYONE = ("super_admin", "manager", "staff", "gate_operator", "party_manager",
            "cafe_staff", "retail_staff", "accountant")

NEW_ROLES = ("gate_operator", "party_manager", "cafe_staff", "retail_staff", "accountant")
ROLE_LABELS = {
    "super_admin": "Super Admin",
    "manager": "Branch Manager",
    "staff": "Reception",
    "gate_operator": "Gate Operator",
    "party_manager": "Party Manager",
    "cafe_staff": "Café Staff",
    "retail_staff": "Retail Staff",
    "accountant": "Accountant",
    "kiosk": "Kiosk Tablet",
}


class FmError(Exception):
    """A refusal worded for the person at the screen. ``field`` optionally
    names the form field it is about (the API key, e.g. "parentName"), so a
    long form can show the message beside that field."""

    def __init__(self, message, status=400, field=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.field = field


# ── Money ──────────────────────────────────────────────────────────────────

def money(value):
    return round(float(value or 0), 2)


def split_gst(amount, rate):
    """The GST inside a GST-inclusive ``amount`` at ``rate`` percent."""
    amount, rate = float(amount or 0), float(rate or 0)
    if amount <= 0 or rate <= 0:
        return 0.0
    return round(amount * rate / (100 + rate), 2)


def gst_breakdown(lines):
    """``lines`` = [(amount_incl_gst, rate)…] → per-rate taxable/CGST/SGST rows
    plus totals, for receipts and reports. Intra-state supply: GST is split
    equally into CGST and SGST."""
    by_rate = {}
    for amount, rate in lines:
        rate = float(rate or 0)
        row = by_rate.setdefault(rate, {"rate": rate, "gross": 0.0, "tax": 0.0})
        row["gross"] += float(amount or 0)
        row["tax"] += split_gst(amount, rate)
    rows = []
    for rate in sorted(by_rate):
        row = by_rate[rate]
        # CGST and SGST are each half the rate, so they are always equal: half
        # the GST, rounded half-up to the paisa. The GST is the two halves and
        # the taxable value is the rest of the price, so every row adds up:
        # taxable + CGST + SGST = the GST-inclusive amount.
        half = float((Decimal(str(round(row["tax"], 2))) / 2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        tax = round(half * 2, 2)
        rows.append({
            "rate": rate, "taxable": round(row["gross"] - tax, 2),
            "cgst": half, "sgst": half, "tax": tax,
        })
    return {"rows": rows, "tax": round(sum(r["tax"] for r in rows), 2),
            "taxable": round(sum(r["taxable"] for r in rows), 2)}


def rupees(amount):
    amount = money(amount)
    return f"Rs. {amount:,.0f}" if amount == int(amount) else f"Rs. {amount:,.2f}"


def inr(amount):
    """Money for the console's own screens, written the way they show it
    (fmMoney): "₹1,047", "₹449.10", "−₹499". ``rupees`` stays "Rs." for the
    WhatsApp/email texts."""
    amount = money(amount)
    sign, amount = ("−", -amount) if amount < 0 else ("", amount)
    return f"{sign}₹{amount:,.0f}" if amount == int(amount) else f"{sign}₹{amount:,.2f}"


# ── Numbers and tokens ─────────────────────────────────────────────────────

_CODE_ALPHABET = "".join(c for c in string.ascii_uppercase + string.digits if c not in "O0I1L")


def short_code(length=5):
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))


def new_token():
    """Unguessable reference for QR codes and public links (128 bits)."""
    return secrets.token_hex(16)


def next_number(model, column, prefix, firm=None):
    """A unique, human-readable document number: PREFIX-FKM-261112-K7P3Q.
    The date part (IST) makes it sortable and easy to read out over the
    phone; the random part keeps it unguessable and collision-free."""
    firm = firm or current_firm()
    day = (datetime.utcnow() + IST_OFFSET).strftime("%y%m%d")
    for _ in range(20):
        number = f"{prefix}-{firm.code}-{day}-{short_code()}"
        if not model.query.filter(column == number).first():
            return number
    raise FmError("A document number could not be created. Please try again.", 503)


# ── Request context ────────────────────────────────────────────────────────

def current_firm():
    return db.session.get(Firm, g.firm_id)


def actor_name():
    admin = getattr(g, "current_admin", None)
    if admin is None:
        return "Online"
    return admin.name or admin.email


def default_firm():
    """The branch public pages (party portal, waiver) work for. Funkey Monkey
    is one branch, so this is the first active one."""
    return Firm.query.filter_by(active=True).order_by(Firm.id).first()


def get_settings(firm_id):
    row = FmSettings.query.filter_by(firm_id=firm_id).first()
    if row is None:
        row = FmSettings(firm_id=firm_id)
        db.session.add(row)
        db.session.flush()
    return row


# ── Audit ──────────────────────────────────────────────────────────────────

def audit(action, entity_type="", entity_id=None, firm_id=None, **details):
    """Adds an audit row to the session (committed with the caller's work)."""
    admin = getattr(g, "current_admin", None) if has_request_context() else None
    row = AuditLog(
        firm_id=firm_id if firm_id is not None else getattr(g, "firm_id", None) if has_request_context() else None,
        actor_id=admin.id if admin else None,
        actor_name=(admin.name or admin.email) if admin else "Online",
        action=action, entity_type=entity_type, entity_id=entity_id,
        details_json=json.dumps(details, default=str),
        ip_address=(request.headers.get("X-Forwarded-For", request.remote_addr) or "")[:64]
        if has_request_context() else None,
    )
    db.session.add(row)
    return row


# ── Payments ───────────────────────────────────────────────────────────────

def record_payment(firm, *, source_type, source_id, customer_id, method, amount,
                   kind="payment", gateway=None, gateway_order_id=None,
                   gateway_payment_id=None, reference="", note=""):
    """Adds a successful payment (or refund) row. Does not commit."""
    from ..fm_models import FM_PAYMENT_METHODS

    if method not in FM_PAYMENT_METHODS:
        raise FmError("Please choose a payment method: cash, UPI, card or online.")
    amount = money(amount)
    if amount <= 0:
        raise FmError("The amount must be more than zero.")
    row = Payment(
        firm_id=firm.id,
        payment_number=next_number(Payment, Payment.payment_number,
                                   "PAY" if kind == "payment" else "RFD", firm),
        source_type=source_type, source_id=source_id, customer_id=customer_id,
        kind=kind, method=method, amount=amount, status="success",
        gateway=gateway, gateway_order_id=gateway_order_id,
        gateway_payment_id=gateway_payment_id, reference=reference or "", note=note or "",
        created_by_name=actor_name() if has_request_context() else "system",
    )
    db.session.add(row)
    return row


def payments_for(source_type, source_id):
    return (Payment.query.filter_by(source_type=source_type, source_id=source_id)
            .order_by(Payment.created_at).all())


def net_paid(source_type, source_id):
    total = 0.0
    for p in payments_for(source_type, source_id):
        if p.status != "success":
            continue
        total += money(p.amount) if p.kind == "payment" else -money(p.amount)
    return round(total, 2)


# ── Families ───────────────────────────────────────────────────────────────

def find_or_create_customer(phone, name="", email=""):
    """The family for this mobile number, created if new. Customers are
    chain-wide and identified by phone, exactly as the original console
    treats them. Does not commit."""
    phone = (phone or "").strip()
    if not is_valid_phone(phone):
        raise FmError("Please enter a valid 10-digit mobile number starting with 6, 7, 8 or 9.", field="phone")
    name = tidy_name(name)
    if name and not is_full_name(name):
        raise FmError("Please enter a valid parent's name.", field="parentName")
    if len(name) > NAME_MAX_LENGTH:
        raise FmError(f"The parent's name is too long. Please use up to {NAME_MAX_LENGTH} characters.",
                      field="parentName")
    email = (email or "").strip()
    if email and not is_valid_email(email):
        raise FmError("Please enter a valid email address.", field="email")
    customer = Customer.query.filter_by(phone=phone).first()
    if customer is None:
        customer = Customer(name=name, phone=phone, email=email, address="")
        db.session.add(customer)
        db.session.flush()
    else:
        if name and not (customer.name or "").strip():
            customer.name = name
        if email and not (customer.email or "").strip():
            customer.email = email
    return customer


KID_MAX_AGE = 17


def kid_age(age):
    """A typed kid's age as a whole number of years, None when left blank.
    It used to be stored as given -- -5 and 250 went in, and "abc" crashed
    the sale."""
    if age is None or (isinstance(age, str) and not age.strip()):
        return None
    if isinstance(age, str):
        age = int(age.strip()) if age.strip().isdigit() else None
    elif isinstance(age, float) and age.is_integer():
        age = int(age)
    if isinstance(age, bool) or not isinstance(age, int) or not 0 <= age <= KID_MAX_AGE:
        raise FmError(f"A child's age must be a whole number from 0 to {KID_MAX_AGE}.")
    return age


def find_or_create_child(customer, name, age=None):
    """A kid on this family's record, matched by name ignoring case and extra
    spaces ("Aarav  Kumar" is the Aarav Kumar already on file, not a second
    kid). Compared in Python, not SQL: SQLite's lower() only folds A-Z, so
    "ZOË" would not have matched "Zoë"."""
    name = tidy_name(name if isinstance(name, str) else "")
    if not is_full_name(name):
        raise FmError("Please enter each child's name.", field="children")
    if len(name) > NAME_MAX_LENGTH:
        raise FmError(f"A child's name is too long. Please use up to {NAME_MAX_LENGTH} characters.",
                      field="children")
    age = kid_age(age)
    key = normalize_name(name)
    child = next((c for c in Child.query.filter_by(parent_id=customer.id).order_by(Child.id)
                  if normalize_name(c.name) == key), None)
    if child is None:
        child = Child(parent_id=customer.id, name=name, gender="", age=age)
        db.session.add(child)
        db.session.flush()
    return child


# The days a date typed into a report or list may be. Anything outside is a
# typo (0001-01-01, 9999-12-31): datetime arithmetic overflows at the edges of
# the calendar, and MySQL refuses dates before the year 1000.
FIRST_DAY = date(2000, 1, 1)
LAST_DAY = date(2100, 12, 31)


def parse_ist_day(value, default=None):
    """A YYYY-MM-DD date from a query string or body, or ``default`` when it
    is blank. Raises FmError (400) for anything else, or for a day outside
    FIRST_DAY..LAST_DAY."""
    if value in (None, ""):
        return default
    try:
        day = datetime.strptime(value, "%Y-%m-%d").date() if isinstance(value, str) else None
    except ValueError:
        day = None
    if day is None:
        raise FmError("Please enter the date in the format YYYY-MM-DD.")
    if not FIRST_DAY <= day <= LAST_DAY:
        raise FmError(f"Please choose a date between {FIRST_DAY.year} and {LAST_DAY.year}.")
    return day


def ist_day_bounds(day=None):
    """UTC [start, end) of an IST calendar day (today by default). A day
    outside FIRST_DAY..LAST_DAY has nothing in it: an empty window, rather
    than an overflow (a 500) in whichever list asked."""
    if day is None:
        day = (datetime.utcnow() + IST_OFFSET).date()
    if not FIRST_DAY <= day <= LAST_DAY:
        edge = datetime(FIRST_DAY.year, 1, 1)
        return edge, edge
    start = datetime(day.year, day.month, day.day) - IST_OFFSET
    return start, start + timedelta(days=1)


def ist_today():
    return (datetime.utcnow() + IST_OFFSET).date()
