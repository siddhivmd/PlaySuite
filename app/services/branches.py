"""Opening a new branch (centre). The engine is multi-branch -- every table
is firm-scoped -- and only the one Admin (super_admin) can add a branch.

A new branch starts ready to trade: its pricing row (copied from the first
branch), its features switched on, its default catalogue (passes, waiver,
party rooms, packages, café and retail products), the "Merchandise & gifts"
layout and its shared play area for shared parties. Its Centre Manager and
Front Desk accounts are added on Team & Roles.
"""
import re

from ..extensions import db
from ..models import Firm, SystemConfig
from . import fm_common as fm
from .validation import has_markup_chars

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]{1,5}$")
PHONE_RE = re.compile(r"^\d{10}$")


class BranchError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def _text(data, key, label, limit, required=False):
    value = data.get(key)
    value = value.strip() if isinstance(value, str) else ""
    if required and not value:
        raise BranchError(f"Please enter the {label}.")
    if len(value) > limit or has_markup_chars(value):
        raise BranchError(f"Please enter the {label} in up to {limit} characters, using letters, numbers "
                          "and simple punctuation.")
    return value


def create(data):
    """Adds a branch and sets it up. ``data``: name, code, address, phone,
    gstin. Returns the Firm."""
    name = _text(data, "name", "branch name", 120, required=True)
    code = _text(data, "code", "branch code", 6, required=True).upper()
    if not CODE_RE.match(code):
        raise BranchError("Please enter a short branch code: 2 to 6 letters or numbers, starting with a letter "
                          "(for example KHR). It appears on every bill number.")
    if Firm.query.filter(db.func.upper(Firm.code) == code).first():
        raise BranchError("Another branch already uses this code. Please choose a different one.", 409)
    if Firm.query.filter(db.func.lower(Firm.name) == name.lower()).first():
        raise BranchError("Another branch already has this name. Please choose a different one.", 409)
    address = _text(data, "address", "address", 500)
    phone = _text(data, "phone", "phone number", 10)
    if phone and not PHONE_RE.match(phone):
        raise BranchError("Please enter a 10-digit phone number, or leave it blank.")
    gstin = _text(data, "gstin", "GSTIN", 15).upper()

    firm = Firm(code=code, name=name, address=address, phone=phone, gstin=gstin, active=True)
    db.session.add(firm)
    db.session.flush()
    setup(firm)
    fm.audit("branch.create", "firm", firm.id, firm_id=firm.id, name=name, code=code)
    db.session.commit()
    return firm


def setup(firm):
    """Everything a branch needs to trade. Safe to run again."""
    from .defaults import get_or_create_system_config
    from .fm_seed import ensure_catalog, ensure_merch_and_gifts, ensure_shared_area

    if not SystemConfig.query.filter_by(firm_id=firm.id).first():
        template = (SystemConfig.query.filter(SystemConfig.firm_id.isnot(None), SystemConfig.firm_id != firm.id)
                    .order_by(SystemConfig.firm_id, SystemConfig.id).first())
        config = get_or_create_system_config(firm.id)
        if template is not None:
            for column in ("plan_30_price", "plan_60_price", "extension_price", "socks_price"):
                if hasattr(config, column) and hasattr(template, column):
                    setattr(config, column, getattr(template, column))
    config = SystemConfig.query.filter_by(firm_id=firm.id).order_by(SystemConfig.id).first()
    config.new_features = True
    db.session.flush()
    ensure_catalog(firm)
    ensure_merch_and_gifts(firm.id)
    ensure_shared_area(firm.id)
