"""Funkey Monkey modules: gate ticketing, party booking, café & retail POS,
and the shared money / audit / notification tables they write to.

Every table here is new, so ``db.create_all()`` creates it on startup and no
existing table is altered (see app._ensure_schema for the project's migration
approach). Everything operational is scoped to a branch through ``firm_id``,
the same way the original tables are.

Money conventions
-----------------
* Prices are **GST-inclusive** (what the parent sees is what they pay). The
  tax part of a line is ``price * rate / (100 + rate)``; see
  services.fm_common.split_gst.
* Revenue is the ``payments`` table: a row per money movement (``kind`` =
  payment or refund). Orders, bookings and tickets record what is *owed*;
  only a payment row says money arrived. That is what keeps a café order put
  on a play-session tab from being counted twice.
"""
import json
from datetime import datetime

from .extensions import db
from .models import to_iso_utc


def _money(value):
    return round(float(value or 0), 2)


def _loads(text, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


# ─────────────────────────────── settings ────────────────────────────────

class FmSettings(db.Model):
    """One row per branch: the business rules of the new modules."""
    __tablename__ = "fm_settings"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), unique=True, nullable=False)

    # Ticketing / gate
    waiver_required = db.Column(db.Boolean, nullable=False, default=True)
    waiver_validity_days = db.Column(db.Integer, nullable=False, default=365)
    # Refuse to sell a ticket until the family has a valid waiver (otherwise
    # the waiver is only checked at the gate).
    waiver_before_sale = db.Column(db.Boolean, nullable=False, default=False)
    # A ticket not used by then can no longer enter (same-day validity).
    ticket_validity_hours = db.Column(db.Integer, nullable=False, default=12)
    # What a pass costs extra, per child, to be sold as a network pass: usable
    # at any Funkey Monkey centre for 30 days (ticketing.quote, gate).
    network_pass_fee = db.Column(db.Integer, nullable=False, default=100)
    # What the kid's play & nutrition report costs (0: free).
    play_report_fee = db.Column(db.Integer, nullable=False, default=99)
    # Re-entry: out and back in, while play time is left, at most this often.
    reentry_allowed = db.Column(db.Boolean, nullable=False, default=True)
    max_reentries = db.Column(db.Integer, nullable=False, default=2)
    play_capacity = db.Column(db.Integer, nullable=False, default=120)
    staff_discount_limit_percent = db.Column(db.Integer, nullable=False, default=10)

    # Parties
    party_deposit_percent = db.Column(db.Integer, nullable=False, default=30)
    # "percent" (of the total) or "fixed" (party_deposit_amount, e.g. Rs 5,000;
    # never more than the total).
    party_deposit_mode = db.Column(db.String(10), nullable=False, default="percent")
    party_deposit_amount = db.Column(db.Integer, nullable=False, default=5000)
    party_hold_minutes = db.Column(db.Integer, nullable=False, default=15)
    party_min_days_ahead = db.Column(db.Integer, nullable=False, default=1)
    party_max_days_ahead = db.Column(db.Integer, nullable=False, default=120)
    party_free_cancel_days = db.Column(db.Integer, nullable=False, default=7)
    party_open_time = db.Column(db.String(5), nullable=False, default="10:00")
    party_close_time = db.Column(db.String(5), nullable=False, default="22:00")
    # Shared (non-private) parties held in the shared play area at once, per
    # time slot: they take no room of their own, so this is their only limit.
    party_shared_per_slot = db.Column(db.Integer, nullable=False, default=4)

    # POS
    pos_allow_tab = db.Column(db.Boolean, nullable=False, default=True)
    # Most a family may owe on tabs at once (rupees); 0 = no limit.
    pos_tab_limit = db.Column(db.Integer, nullable=False, default=0)
    # Refuse a new tab while the family still owes for an earlier day.
    pos_tab_block_old = db.Column(db.Boolean, nullable=False, default=False)
    # The gate refuses an exit scan while the kid's family has an unpaid tab
    # (a manager's manual exit still lets them out).
    gate_hold_unpaid_tab = db.Column(db.Boolean, nullable=False, default=False)
    # Play time starts when the ticket is bought: the sale enters every child
    # straight away (no gate), and needs each child on a signed waiver first.
    play_starts_at_sale = db.Column(db.Boolean, nullable=False, default=True)
    # No longer used: wristbands were removed (no scanner hardware); the
    # column stays so existing databases keep working.
    use_wristbands = db.Column(db.Boolean, nullable=False, default=True)
    # The branch's UPI ID (HDFC merchant VPA) and payee name: the counters show
    # a QR for the exact bill amount when UPI is chosen.
    upi_vpa = db.Column(db.String(100), nullable=False, default="")
    upi_payee_name = db.Column(db.String(100), nullable=False, default="")
    # Café and merchandise billed separately: a POS bill holds one kind only,
    # numbered in its own series (CAF- / MER-).
    separate_bills = db.Column(db.Boolean, nullable=False, default=False)
    gstin = db.Column(db.String(20), nullable=False, default="27AAAAA0000A1Z5")
    invoice_footer = db.Column(db.String(300), nullable=False,
                               default="Thank you for playing at Funkey Monkey!")

    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "waiverRequired": self.waiver_required,
            "waiverValidityDays": self.waiver_validity_days,
            "waiverBeforeSale": bool(self.waiver_before_sale),
            "ticketValidityHours": self.ticket_validity_hours,
            "networkPassFee": self.network_pass_fee if self.network_pass_fee is not None else 100,
            "playReportFee": self.play_report_fee if self.play_report_fee is not None else 99,
            "reentryAllowed": self.reentry_allowed,
            "maxReentries": self.max_reentries,
            "playCapacity": self.play_capacity,
            "staffDiscountLimitPercent": self.staff_discount_limit_percent,
            "partyDepositPercent": self.party_deposit_percent,
            "partyDepositMode": self.party_deposit_mode or "percent",
            "partyDepositAmount": self.party_deposit_amount or 0,
            "partyHoldMinutes": self.party_hold_minutes,
            "partyMinDaysAhead": self.party_min_days_ahead,
            "partyMaxDaysAhead": self.party_max_days_ahead,
            "partyFreeCancelDays": self.party_free_cancel_days,
            "partyOpenTime": self.party_open_time,
            "partyCloseTime": self.party_close_time,
            "partySharedPerSlot": self.party_shared_per_slot or 4,
            "posAllowTab": self.pos_allow_tab,
            "posTabLimit": self.pos_tab_limit or 0,
            "posTabBlockOld": bool(self.pos_tab_block_old),
            "gateHoldUnpaidTab": bool(self.gate_hold_unpaid_tab),
            "upiVpa": self.upi_vpa or "", "upiPayeeName": self.upi_payee_name or "",
            "separateBills": bool(self.separate_bills),
            "gstin": self.gstin,
            "invoiceFooter": self.invoice_footer,
        }


# ─────────────────────────────── ticketing ───────────────────────────────

class TicketType(db.Model):
    """A play pass on sale at the counter: 1 Hour, Full Day, Group…"""
    __tablename__ = "ticket_types"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    name = db.Column(db.String(60), nullable=False)
    description = db.Column(db.String(200), nullable=False, default="")
    minutes = db.Column(db.Integer, nullable=False)          # play time per kid
    price = db.Column(db.Numeric(10, 2), nullable=False)     # per kid, GST-inclusive (weekdays)
    # Saturday/Sunday and bank-holiday prices (services.pricing); None = the
    # weekday price.
    weekend_price = db.Column(db.Numeric(10, 2), nullable=True)
    holiday_price = db.Column(db.Numeric(10, 2), nullable=True)
    # Plays until the ticket expires instead of for ``minutes`` (e.g.
    # Wednesday unlimited).
    unlimited = db.Column(db.Boolean, nullable=False, default=False)
    # The days it is on sale: digits Monday=0 .. Sunday=6 ("2" = Wednesdays
    # only); blank = every day.
    sale_days = db.Column(db.String(7), nullable=False, default="")
    gst_rate = db.Column(db.Numeric(5, 2), nullable=False, default=18)
    min_kids = db.Column(db.Integer, nullable=False, default=1)  # a Group Pass needs >= N kids
    color = db.Column(db.String(12), nullable=False, default="#F59E0B")
    active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "description": self.description,
            "minutes": self.minutes, "price": _money(self.price),
            "weekendPrice": _money(self.weekend_price) if self.weekend_price is not None else None,
            "holidayPrice": _money(self.holiday_price) if self.holiday_price is not None else None,
            "unlimited": bool(self.unlimited), "saleDays": [int(d) for d in (self.sale_days or "")],
            "gstRate": _money(self.gst_rate), "minKids": self.min_kids,
            "color": self.color, "active": self.active, "sortOrder": self.sort_order,
        }


class Holiday(db.Model):
    """A bank holiday: passes are sold at their holiday price on this date, at
    every centre. Managed by the Admin."""
    __tablename__ = "holidays"

    id = db.Column(db.Integer, primary_key=True)
    day = db.Column(db.Date, nullable=False, unique=True)
    name = db.Column(db.String(80), nullable=False, default="")
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {"id": self.id, "date": self.day.isoformat(), "name": self.name}


class HappyHour(db.Model):
    """Cheaper play at set hours: ``percent`` off passes on ``days`` between
    ``start_time`` and ``end_time`` (IST, "HH:MM"). ``ticket_type_ids`` empty
    = every pass. Not on bank holidays."""
    __tablename__ = "happy_hours"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    name = db.Column(db.String(60), nullable=False)
    days = db.Column(db.String(7), nullable=False, default="01234")
    start_time = db.Column(db.String(5), nullable=False)
    end_time = db.Column(db.String(5), nullable=False)
    percent = db.Column(db.Integer, nullable=False)
    ticket_type_ids_json = db.Column(db.Text, nullable=False, default="[]")
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def ticket_type_ids(self):
        return [int(x) for x in _loads(self.ticket_type_ids_json, []) if str(x).isdigit()]

    def to_dict(self):
        return {"id": self.id, "name": self.name, "days": [int(d) for d in self.days],
                "startTime": self.start_time, "endTime": self.end_time, "percent": self.percent,
                "ticketTypeIds": self.ticket_type_ids, "active": self.active}


class TicketOrder(db.Model):
    """One sale at the counter: a family, one or more kids' tickets, one payment."""
    __tablename__ = "ticket_orders"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    order_number = db.Column(db.String(40), nullable=False, unique=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False, index=True)
    ticket_type_id = db.Column(db.Integer, db.ForeignKey("ticket_types.id"), nullable=True)
    ticket_type_name = db.Column(db.String(60), nullable=False, default="")
    kids_count = db.Column(db.Integer, nullable=False, default=1)
    subtotal = db.Column(db.Numeric(10, 2), nullable=False, default=0)   # before discount
    discount_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    discount_reason = db.Column(db.String(120), nullable=True)
    # Which price applied ("Weekend price · Happy hour 20% off"), and a
    # manager's override and its reason (services.pricing).
    price_note = db.Column(db.String(200), nullable=True)
    tax_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)  # GST inside total
    total = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    payment_method = db.Column(db.String(20), nullable=False, default="cash")
    status = db.Column(db.String(20), nullable=False, default="paid")  # paid | cancelled | refunded
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id, "orderNumber": self.order_number, "customerId": self.customer_id,
            "ticketTypeId": self.ticket_type_id, "ticketTypeName": self.ticket_type_name,
            "kidsCount": self.kids_count, "subtotal": _money(self.subtotal),
            "discountAmount": _money(self.discount_amount), "discountReason": self.discount_reason,
            "priceNote": self.price_note or "",
            "taxAmount": _money(self.tax_amount), "total": _money(self.total),
            "paymentMethod": self.payment_method, "status": self.status,
            "createdByName": self.created_by_name, "createdAt": to_iso_utc(self.created_at),
        }


class GateTicket(db.Model):
    """One kid's entry ticket. ``token`` is what the QR code carries: random,
    unguessable, and only meaningful to the server that issued it.

    Status: not_entered → active (scanned in) → exited; expired when the
    validity window passes unused or play time runs out; void when cancelled.
    The play session itself is the linked CheckinSession, so the ticket shows
    up everywhere the existing console lists sessions.
    """
    __tablename__ = "gate_tickets"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    ticket_number = db.Column(db.String(40), nullable=False, unique=True)
    token = db.Column(db.String(64), nullable=False, unique=True)
    order_id = db.Column(db.Integer, db.ForeignKey("ticket_orders.id"), nullable=True, index=True)
    checkin_id = db.Column(db.Integer, db.ForeignKey("checkin_sessions.id"), nullable=True, index=True)
    ticket_type_id = db.Column(db.Integer, db.ForeignKey("ticket_types.id"), nullable=True)
    ticket_type_name = db.Column(db.String(60), nullable=False, default="")
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False, index=True)
    child_id = db.Column(db.Integer, db.ForeignKey("children.id"), nullable=True)
    child_name = db.Column(db.String(200), nullable=False, default="")
    parent_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    minutes = db.Column(db.Integer, nullable=False, default=60)
    price = db.Column(db.Numeric(10, 2), nullable=False, default=0)  # this kid's share, after discount
    status = db.Column(db.String(20), nullable=False, default="not_entered")
    valid_until = db.Column(db.DateTime, nullable=False)
    entered_at = db.Column(db.DateTime, nullable=True)   # first entry
    play_ends_at = db.Column(db.DateTime, nullable=True)
    exited_at = db.Column(db.DateTime, nullable=True)    # latest exit
    reentry_count = db.Column(db.Integer, nullable=False, default=0)
    # Physically inside right now (entered and not yet scanned out), and when
    # the latest entry happened (first entry or a re-entry).
    inside = db.Column(db.Boolean, nullable=False, default=False)
    last_entered_at = db.Column(db.DateTime, nullable=True)
    void_reason = db.Column(db.String(200), nullable=True)
    # A network pass: usable at any centre. firm_id is the centre it is used
    # at (moved there on first use); sold_firm_id the one that sold it and
    # keeps the money; redeemed_at when it was first used.
    network = db.Column(db.Boolean, nullable=False, default=False)
    sold_firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True)
    redeemed_at = db.Column(db.DateTime, nullable=True)
    waiver_signature_id = db.Column(db.Integer, db.ForeignKey("waiver_signatures.id"), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id, "ticketNumber": self.ticket_number, "token": self.token,
            "orderId": self.order_id, "checkinId": self.checkin_id,
            "ticketTypeId": self.ticket_type_id, "ticketTypeName": self.ticket_type_name,
            "customerId": self.customer_id, "childId": self.child_id, "childName": self.child_name,
            "parentName": self.parent_name, "phone": self.phone, "minutes": self.minutes,
            "price": _money(self.price), "status": self.status,
            "validUntil": to_iso_utc(self.valid_until), "enteredAt": to_iso_utc(self.entered_at),
            "playEndsAt": to_iso_utc(self.play_ends_at), "exitedAt": to_iso_utc(self.exited_at),
            "reentryCount": self.reentry_count, "inside": self.inside,
            "lastEnteredAt": to_iso_utc(self.last_entered_at), "voidReason": self.void_reason,
            "waiverSignatureId": self.waiver_signature_id,
            "network": bool(self.network), "soldFirmId": self.sold_firm_id,
            "redeemedAt": to_iso_utc(self.redeemed_at),
            "createdByName": self.created_by_name, "createdAt": to_iso_utc(self.created_at),
        }


class Wristband(db.Model):
    """A printed band assigned to a ticket. ``band_code`` is printed in
    words on the band as a fallback when the QR is damaged."""
    __tablename__ = "wristbands"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey("gate_tickets.id"), nullable=False, index=True)
    band_code = db.Column(db.String(20), nullable=False, unique=True)
    template = db.Column(db.String(20), nullable=False, default="standard")
    status = db.Column(db.String(10), nullable=False, default="active")  # active | void
    print_count = db.Column(db.Integer, nullable=False, default=0)
    last_printed_at = db.Column(db.DateTime, nullable=True)
    last_printed_by = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id, "ticketId": self.ticket_id, "bandCode": self.band_code,
            "template": self.template, "status": self.status, "printCount": self.print_count,
            "lastPrintedAt": to_iso_utc(self.last_printed_at), "lastPrintedBy": self.last_printed_by,
            "createdAt": to_iso_utc(self.created_at),
        }


class GateScan(db.Model):
    """Every scan at the gate, accepted or not — the entry/exit audit trail."""
    __tablename__ = "gate_scans"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey("gate_tickets.id"), nullable=True, index=True)
    raw_code = db.Column(db.String(120), nullable=False, default="")
    direction = db.Column(db.String(10), nullable=False, default="in")  # in | out
    # valid | reentry | exit | invalid | expired | already_used | no_waiver | void | not_inside | unpaid_tab
    result = db.Column(db.String(20), nullable=False)
    message = db.Column(db.String(200), nullable=False, default="")
    manual = db.Column(db.Boolean, nullable=False, default=False)  # a manager override
    operator_name = db.Column(db.String(120), nullable=True)
    scanned_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    def to_dict(self):
        return {
            "id": self.id, "ticketId": self.ticket_id, "rawCode": self.raw_code,
            "direction": self.direction, "result": self.result, "message": self.message,
            "manual": self.manual, "operatorName": self.operator_name,
            "scannedAt": to_iso_utc(self.scanned_at),
        }


class WaiverVersion(db.Model):
    """The consent text parents agree to. Signatures point at the exact
    version signed, so editing creates a new version rather than rewriting."""
    __tablename__ = "waiver_versions"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    version = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(160), nullable=False)
    body = db.Column(db.Text, nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=False)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    __table_args__ = (db.UniqueConstraint("firm_id", "version", name="uq_waiver_version"),)

    def to_dict(self):
        return {
            "id": self.id, "version": self.version, "title": self.title, "body": self.body,
            "active": self.active, "createdByName": self.created_by_name,
            "createdAt": to_iso_utc(self.created_at),
        }


class WaiverSignature(db.Model):
    """A parent's acceptance of one waiver version, for one or more kids."""
    __tablename__ = "waiver_signatures"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    version_id = db.Column(db.Integer, db.ForeignKey("waiver_versions.id"), nullable=False)
    version_number = db.Column(db.Integer, nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    parent_name = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(30), nullable=False, index=True)
    email = db.Column(db.String(255), nullable=False, default="")
    children_json = db.Column(db.Text, nullable=False, default="[]")  # ["Aarav", "Diya"]
    # The family's Child ids this signature covers (services.waivers.covers).
    # NULL on signatures from before kids were recorded: those are matched by
    # name against children_json until they expire.
    child_ids_json = db.Column(db.Text, nullable=True)
    # The counter's request this was signed from, if any.
    request_id = db.Column(db.Integer, nullable=True)
    emergency_name = db.Column(db.String(120), nullable=False, default="")
    emergency_phone = db.Column(db.String(30), nullable=False, default="")
    medical_notes = db.Column(db.String(500), nullable=False, default="")
    accepted_terms = db.Column(db.Boolean, nullable=False, default=False)
    signature_data = db.Column(db.Text, nullable=True)   # PNG data URL from the signature pad
    channel = db.Column(db.String(10), nullable=False, default="self")  # self | counter
    ip_address = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    signed_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)

    @property
    def children(self):
        return _loads(self.children_json, [])

    @property
    def child_ids(self):
        """Covered Child ids, or None for an older signature (names only)."""
        return None if self.child_ids_json is None else _loads(self.child_ids_json, [])

    def to_dict(self, include_sensitive=False):
        data = {
            "id": self.id, "versionId": self.version_id, "versionNumber": self.version_number,
            "customerId": self.customer_id, "parentName": self.parent_name, "phone": self.phone,
            "children": self.children, "childIds": self.child_ids, "acceptedTerms": self.accepted_terms,
            "channel": self.channel, "signedAt": to_iso_utc(self.signed_at),
            "expiresAt": to_iso_utc(self.expires_at), "hasSignature": bool(self.signature_data),
        }
        if include_sensitive:
            data.update({
                "email": self.email, "emergencyName": self.emergency_name,
                "emergencyPhone": self.emergency_phone, "medicalNotes": self.medical_notes,
                "signatureData": self.signature_data, "ipAddress": self.ip_address,
            })
        return data


class WaiverRequest(db.Model):
    """What the ticket counter (or gate) asks a parent to sign: the branch,
    the family's mobile number and the kids, behind an unguessable token in
    the waiver link (/waiver?r=<token>). The waiver page fills itself in from
    it, so the parent doesn't retype (and misspell) anything, the number can't
    drift to another family, and the signature lands at the right branch.
    Nothing about a family can be looked up from a phone number alone."""
    __tablename__ = "waiver_requests"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    token = db.Column(db.String(40), nullable=False, unique=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True)
    phone = db.Column(db.String(30), nullable=False)
    parent_name = db.Column(db.String(200), nullable=False, default="")
    email = db.Column(db.String(255), nullable=False, default="")
    kids_json = db.Column(db.Text, nullable=False, default="[]")  # [{"childId": 3, "name": "Aarav"}, ...]
    # Emergency contact typed at the counter (optional); otherwise the waiver
    # fills in the one from the family's last signed waiver.
    emergency_name = db.Column(db.String(120), nullable=True)
    emergency_phone = db.Column(db.String(30), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    signed_at = db.Column(db.DateTime, nullable=True)

    @property
    def kids(self):
        return _loads(self.kids_json, [])


# ──────────────────────────────── parties ────────────────────────────────

class PartyRoom(db.Model):
    __tablename__ = "party_rooms"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(300), nullable=False, default="")
    max_kids = db.Column(db.Integer, nullable=False, default=25)
    max_guests = db.Column(db.Integer, nullable=False, default=50)  # kids + adults
    color = db.Column(db.String(12), nullable=False, default="#8B5CF6")
    active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    # The branch's "Shared play area" (one per branch, made at start-up by
    # fm_seed.ensure_shared_area): where every non-private party is held. It
    # is never offered as a room for a private party, and a shared booking
    # takes no slot lock in it -- party_shared_per_slot limits them instead.
    shared = db.Column(db.Boolean, nullable=False, default=False)

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "description": self.description,
            "maxKids": self.max_kids, "maxGuests": self.max_guests, "color": self.color,
            "active": self.active, "sortOrder": self.sort_order, "shared": bool(self.shared),
        }


class PartySlot(db.Model):
    """A bookable time window, offered in every room on the listed weekdays
    (``weekdays`` is a string of Python weekday digits, Monday = 0)."""
    __tablename__ = "party_slots"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    label = db.Column(db.String(40), nullable=False)
    start_time = db.Column(db.String(5), nullable=False)  # "HH:MM"
    end_time = db.Column(db.String(5), nullable=False)
    weekdays = db.Column(db.String(7), nullable=False, default="0123456")
    active = db.Column(db.Boolean, nullable=False, default=True)

    def to_dict(self):
        return {
            "id": self.id, "label": self.label, "startTime": self.start_time,
            "endTime": self.end_time, "weekdays": self.weekdays, "active": self.active,
        }


class BlackoutDate(db.Model):
    """A day (or a day in one room) closed to party bookings."""
    __tablename__ = "blackout_dates"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    room_id = db.Column(db.Integer, db.ForeignKey("party_rooms.id"), nullable=True)  # None = all rooms
    reason = db.Column(db.String(120), nullable=False, default="")

    def to_dict(self):
        return {"id": self.id, "date": self.date.isoformat(), "roomId": self.room_id, "reason": self.reason}


class PartyPackage(db.Model):
    __tablename__ = "party_packages"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    name = db.Column(db.String(60), nullable=False)
    tagline = db.Column(db.String(160), nullable=False, default="")
    price = db.Column(db.Numeric(10, 2), nullable=False)          # weekday, GST-inclusive
    weekend_price = db.Column(db.Numeric(10, 2), nullable=True)   # Sat/Sun; None = same
    included_kids = db.Column(db.Integer, nullable=False, default=15)
    max_kids = db.Column(db.Integer, nullable=False, default=25)
    extra_kid_price = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    # Private (the party area to themselves) or non-private (a shared area
    # alongside regular visitors): each package belongs to one, priced apart.
    category = db.Column(db.String(12), nullable=False, default="private")
    duration_minutes = db.Column(db.Integer, nullable=False, default=150)
    inclusions = db.Column(db.Text, nullable=False, default="")   # one per line
    gst_rate = db.Column(db.Numeric(5, 2), nullable=False, default=18)
    popular = db.Column(db.Boolean, nullable=False, default=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "tagline": self.tagline, "category": self.category or "private",
            "price": _money(self.price),
            "weekendPrice": _money(self.weekend_price) if self.weekend_price is not None else None,
            "includedKids": self.included_kids, "maxKids": self.max_kids,
            "extraKidPrice": _money(self.extra_kid_price), "durationMinutes": self.duration_minutes,
            "inclusions": [line for line in (self.inclusions or "").splitlines() if line.strip()],
            "gstRate": _money(self.gst_rate), "popular": self.popular, "active": self.active,
            "sortOrder": self.sort_order,
        }


class PartyAddon(db.Model):
    """A theme (pick one) or an extra service (pick any)."""
    __tablename__ = "party_addons"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False, default="service")  # theme | service
    name = db.Column(db.String(60), nullable=False)
    description = db.Column(db.String(200), nullable=False, default="")
    price = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    unit = db.Column(db.String(10), nullable=False, default="flat")  # flat | per_kid
    emoji = db.Column(db.String(8), nullable=False, default="🎈")
    gst_rate = db.Column(db.Numeric(5, 2), nullable=False, default=18)
    active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)

    def to_dict(self):
        return {
            "id": self.id, "kind": self.kind, "name": self.name, "description": self.description,
            "price": _money(self.price), "unit": self.unit, "emoji": self.emoji,
            "gstRate": _money(self.gst_rate), "active": self.active, "sortOrder": self.sort_order,
        }


PARTY_ACTIVE_STATUSES = ("pending", "partially_paid", "confirmed", "completed")


class PartyBooking(db.Model):
    """A party booking. ``slot_lock`` is the double-booking guard: it holds
    "room:date:slot" while the booking occupies the slot (pending hold,
    partially paid, confirmed, completed) and is NULL otherwise. Its unique
    index means two bookings can never occupy the same room-slot, however
    the requests interleave — on MySQL and SQLite alike."""
    __tablename__ = "party_bookings"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    booking_number = db.Column(db.String(40), nullable=False, unique=True)
    public_token = db.Column(db.String(64), nullable=False, unique=True)
    # pending | partially_paid | confirmed | completed | cancelled | refunded | expired
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    slot_lock = db.Column(db.String(60), nullable=True, unique=True)
    source = db.Column(db.String(10), nullable=False, default="online")  # online | counter
    # "private" (a room to itself, slot_lock set) or "non_private" (shared:
    # in the branch's shared play area, no slot lock), from the package.
    category = db.Column(db.String(12), nullable=False, default="private")

    room_id = db.Column(db.Integer, db.ForeignKey("party_rooms.id"), nullable=False)
    room_name = db.Column(db.String(80), nullable=False, default="")
    party_date = db.Column(db.Date, nullable=False, index=True)
    slot_id = db.Column(db.Integer, db.ForeignKey("party_slots.id"), nullable=False)
    start_time = db.Column(db.String(5), nullable=False)
    end_time = db.Column(db.String(5), nullable=False)

    package_id = db.Column(db.Integer, db.ForeignKey("party_packages.id"), nullable=True)
    package_name = db.Column(db.String(60), nullable=False, default="")
    theme_id = db.Column(db.Integer, db.ForeignKey("party_addons.id"), nullable=True)
    theme_name = db.Column(db.String(60), nullable=False, default="")
    addons_json = db.Column(db.Text, nullable=False, default="[]")  # priced snapshot
    # Every priced line (package, extra kids, theme, extras) with its amount
    # and GST rate, as booked. The GST-by-rate rows are worked out from these,
    # not from today's catalogue, so they always add up to the stored tax and
    # total. NULL on bookings made before it existed (see party_booking.gst_lines).
    price_lines_json = db.Column(db.Text, nullable=True)
    kids_count = db.Column(db.Integer, nullable=False, default=10)
    adults_count = db.Column(db.Integer, nullable=False, default=0)

    birthday_child = db.Column(db.String(120), nullable=False, default="")
    child_age = db.Column(db.Integer, nullable=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    parent_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    email = db.Column(db.String(255), nullable=False, default="")
    notes = db.Column(db.String(1000), nullable=False, default="")

    package_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    addons_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    discount_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    tax_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)   # GST inside total
    total = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    deposit_due = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    amount_paid = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    amount_refunded = db.Column(db.Numeric(10, 2), nullable=False, default=0)

    hold_expires_at = db.Column(db.DateTime, nullable=True)
    confirmed_at = db.Column(db.DateTime, nullable=True)
    cancelled_at = db.Column(db.DateTime, nullable=True)
    cancel_reason = db.Column(db.String(200), nullable=True)
    # Something staff must act on, e.g. money received for a slot that was
    # lost meanwhile (a refund is owed). Shown prominently in the admin.
    attention = db.Column(db.String(300), nullable=True)
    # The invitation card's own public link (services.invitations) -- never
    # public_token, which opens the family's booking and payment page.
    invite_token = db.Column(db.String(40), nullable=True, index=True)
    invite_sent_at = db.Column(db.DateTime, nullable=True)
    invite_design = db.Column(db.String(12), nullable=True)  # invitations.DESIGNS
    created_by_name = db.Column(db.String(120), nullable=True)
    # Where an online hold came from, so one connection can't hold every slot
    # (party_booking.hold_limit_problem). NULL for counter bookings.
    client_ip = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def addons(self):
        return _loads(self.addons_json, [])

    @property
    def price_lines(self):
        return _loads(self.price_lines_json, None)

    @property
    def balance_due(self):
        # A cancelled booking is owed nothing: whatever was kept under the
        # policy is not a debt. Negative means paid above the total (a refund
        # is due — party_booking flags it).
        if self.status in ("cancelled", "refunded"):
            return 0.0
        return round(_money(self.total) - _money(self.amount_paid) + _money(self.amount_refunded), 2)

    def to_dict(self):
        return {
            "id": self.id, "bookingNumber": self.booking_number, "publicToken": self.public_token,
            "status": self.status, "source": self.source, "category": self.category or "private",
            "roomId": self.room_id, "roomName": self.room_name,
            "partyDate": self.party_date.isoformat() if self.party_date else None,
            "slotId": self.slot_id, "startTime": self.start_time, "endTime": self.end_time,
            "packageId": self.package_id, "packageName": self.package_name,
            "themeId": self.theme_id, "themeName": self.theme_name, "addons": self.addons,
            "kidsCount": self.kids_count, "adultsCount": self.adults_count,
            "birthdayChild": self.birthday_child, "childAge": self.child_age,
            "customerId": self.customer_id, "parentName": self.parent_name, "phone": self.phone,
            "email": self.email, "notes": self.notes,
            "packageAmount": _money(self.package_amount), "addonsAmount": _money(self.addons_amount),
            "discountAmount": _money(self.discount_amount), "taxAmount": _money(self.tax_amount),
            "total": _money(self.total), "depositDue": _money(self.deposit_due),
            "amountPaid": _money(self.amount_paid), "amountRefunded": _money(self.amount_refunded),
            "balanceDue": self.balance_due,
            "holdExpiresAt": to_iso_utc(self.hold_expires_at),
            "confirmedAt": to_iso_utc(self.confirmed_at), "cancelledAt": to_iso_utc(self.cancelled_at),
            "cancelReason": self.cancel_reason, "attention": self.attention,
            "createdByName": self.created_by_name,
            "createdAt": to_iso_utc(self.created_at),
        }


# ─────────────────────────────────── POS ─────────────────────────────────

class ProductCategory(db.Model):
    __tablename__ = "product_categories"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    name = db.Column(db.String(60), nullable=False)
    kind = db.Column(db.String(10), nullable=False, default="cafe")  # cafe | retail
    emoji = db.Column(db.String(8), nullable=False, default="🍕")
    active = db.Column(db.Boolean, nullable=False, default=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)

    def to_dict(self):
        return {"id": self.id, "name": self.name, "kind": self.kind, "emoji": self.emoji,
                "active": self.active, "sortOrder": self.sort_order}


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("product_categories.id"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    sku = db.Column(db.String(40), nullable=False)
    barcode = db.Column(db.String(40), nullable=True)
    price = db.Column(db.Numeric(10, 2), nullable=False)       # GST-inclusive
    cost_price = db.Column(db.Numeric(10, 2), nullable=True)
    gst_rate = db.Column(db.Numeric(5, 2), nullable=False, default=5)
    emoji = db.Column(db.String(8), nullable=False, default="🍕")
    image_url = db.Column(db.String(255), nullable=True)
    track_stock = db.Column(db.Boolean, nullable=False, default=True)
    stock_qty = db.Column(db.Integer, nullable=False, default=0)
    low_stock_level = db.Column(db.Integer, nullable=False, default=5)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint("firm_id", "sku", name="uq_products_firm_sku"),
        db.UniqueConstraint("firm_id", "barcode", name="uq_products_firm_barcode"),
    )

    def to_dict(self):
        return {
            "id": self.id, "categoryId": self.category_id, "name": self.name, "sku": self.sku,
            "barcode": self.barcode, "price": _money(self.price),
            "costPrice": _money(self.cost_price) if self.cost_price is not None else None,
            "gstRate": _money(self.gst_rate), "emoji": self.emoji, "imageUrl": self.image_url,
            "trackStock": self.track_stock, "stockQty": self.stock_qty,
            "lowStockLevel": self.low_stock_level,
            "lowStock": bool(self.track_stock and self.stock_qty <= self.low_stock_level),
            "active": self.active,
        }


class PosOrder(db.Model):
    """A café/retail bill. ``status``: tab (open, owed on a play session or
    family), paid, void (rung up by mistake, items restocked), written_off
    (eaten but never paid, nothing restocked), refunded. Paid money lives in
    ``payments``."""
    __tablename__ = "pos_orders"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    order_number = db.Column(db.String(40), nullable=False, unique=True)
    channel = db.Column(db.String(10), nullable=False, default="cafe")  # cafe | retail | mixed
    status = db.Column(db.String(12), nullable=False, default="paid", index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    checkin_id = db.Column(db.Integer, db.ForeignKey("checkin_sessions.id"), nullable=True, index=True)
    gate_ticket_id = db.Column(db.Integer, db.ForeignKey("gate_tickets.id"), nullable=True, index=True)
    party_booking_id = db.Column(db.Integer, db.ForeignKey("party_bookings.id"), nullable=True, index=True)
    customer_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    table_number = db.Column(db.String(10), nullable=True)   # café orders: the table served
    subtotal = db.Column(db.Numeric(10, 2), nullable=False, default=0)   # sum of lines
    discount_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    tax_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    total = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    amount_refunded = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    notes = db.Column(db.String(300), nullable=False, default="")
    # Why a tab was let go unpaid at check-out, or written off.
    unpaid_note = db.Column(db.String(200), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    paid_at = db.Column(db.DateTime, nullable=True)

    lines = db.relationship("PosOrderLine", backref="order", lazy="selectin",
                            cascade="all, delete-orphan", order_by="PosOrderLine.id")

    def to_dict(self):
        return {
            "id": self.id, "orderNumber": self.order_number, "channel": self.channel,
            "status": self.status, "customerId": self.customer_id, "checkinId": self.checkin_id,
            "gateTicketId": self.gate_ticket_id, "partyBookingId": self.party_booking_id,
            "customerName": self.customer_name, "phone": self.phone, "tableNumber": self.table_number or "",
            "subtotal": _money(self.subtotal), "discountAmount": _money(self.discount_amount),
            "taxAmount": _money(self.tax_amount), "total": _money(self.total),
            "amountRefunded": _money(self.amount_refunded), "notes": self.notes,
            "unpaidNote": self.unpaid_note or "",
            "createdByName": self.created_by_name, "createdAt": to_iso_utc(self.created_at),
            "paidAt": to_iso_utc(self.paid_at), "lines": [line.to_dict() for line in self.lines],
        }


class PosOrderLine(db.Model):
    __tablename__ = "pos_order_lines"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("pos_orders.id"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=True)
    name = db.Column(db.String(80), nullable=False)
    kind = db.Column(db.String(10), nullable=False, default="cafe")  # cafe | retail
    unit_price = db.Column(db.Numeric(10, 2), nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=1)
    gst_rate = db.Column(db.Numeric(5, 2), nullable=False, default=5)
    line_total = db.Column(db.Numeric(10, 2), nullable=False)
    tax_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    # Units refunded so far, kept as a running count (column "refunded_qty")
    # alongside the per-refund rows below; refunded_qty reads both, so a
    # refund recorded before the per-refund rows existed still counts.
    refunded_qty_stored = db.Column("refunded_qty", db.Integer, nullable=False, default=0)

    # Every item refund of this line. The refunded quantity is what stops a
    # line being refunded (and restocked) more times than it was sold.
    refunds = db.relationship("PosRefundLine", backref="line", lazy="selectin",
                              cascade="all, delete-orphan", order_by="PosRefundLine.id")

    @property
    def refunded_qty(self):
        return max(self.refunded_qty_stored or 0, sum(r.quantity for r in self.refunds))

    @property
    def refunded_amount(self):
        return round(sum(_money(r.amount) for r in self.refunds), 2)

    def to_dict(self):
        return {
            "id": self.id, "productId": self.product_id, "name": self.name, "kind": self.kind,
            "unitPrice": _money(self.unit_price), "quantity": self.quantity,
            "gstRate": _money(self.gst_rate), "lineTotal": _money(self.line_total),
            "taxAmount": _money(self.tax_amount),
            "refundedQty": self.refunded_qty, "refundedAmount": self.refunded_amount,
        }


class PosRefundLine(db.Model):
    """The items one refund gave back: which line, how many, and the money
    for them. Ties a refund payment to the café/retail module of the items
    actually refunded (services.ledger), and caps each line at what was sold.
    A refund of an amount without items has no rows here."""
    __tablename__ = "pos_refund_lines"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey("pos_orders.id"), nullable=False, index=True)
    line_id = db.Column(db.Integer, db.ForeignKey("pos_order_lines.id"), nullable=False, index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=True, index=True)
    kind = db.Column(db.String(10), nullable=False, default="cafe")  # cafe | retail (copied from the line)
    quantity = db.Column(db.Integer, nullable=False)
    amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)  # part of the refund payment
    restocked = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class StockMovement(db.Model):
    """Every change to a product's stock: sale, purchase, adjustment, refund."""
    __tablename__ = "stock_movements"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False, index=True)
    delta = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.String(12), nullable=False)  # sale | purchase | adjustment | refund | void
    reference = db.Column(db.String(60), nullable=False, default="")
    note = db.Column(db.String(200), nullable=False, default="")
    stock_after = db.Column(db.Integer, nullable=False)
    unit_cost = db.Column(db.Numeric(10, 2), nullable=True)
    by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id, "productId": self.product_id, "delta": self.delta, "reason": self.reason,
            "reference": self.reference, "note": self.note, "stockAfter": self.stock_after,
            "unitCost": _money(self.unit_cost) if self.unit_cost is not None else None,
            "byName": self.by_name, "createdAt": to_iso_utc(self.created_at),
        }


# ─────────────────────────── money, audit, messages ──────────────────────

PAYMENT_SOURCES = ("ticket_order", "party_booking", "pos_order")
FM_PAYMENT_METHODS = ("cash", "upi", "card", "online")


class Payment(db.Model):
    """One money movement in the new modules. Revenue = successful payments
    minus successful refunds; nothing else is summed for revenue."""
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    payment_number = db.Column(db.String(40), nullable=False, unique=True)
    source_type = db.Column(db.String(20), nullable=False)  # ticket_order | party_booking | pos_order | membership
    source_id = db.Column(db.Integer, nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    kind = db.Column(db.String(10), nullable=False, default="payment")  # payment | refund
    method = db.Column(db.String(10), nullable=False)  # cash | upi | card | online
    amount = db.Column(db.Numeric(10, 2), nullable=False)  # always positive
    status = db.Column(db.String(10), nullable=False, default="success")  # success | failed
    gateway = db.Column(db.String(20), nullable=True)            # "simulated" for online
    gateway_order_id = db.Column(db.String(64), nullable=True, index=True)
    gateway_payment_id = db.Column(db.String(64), nullable=True, unique=True)
    reference = db.Column(db.String(120), nullable=False, default="")
    note = db.Column(db.String(200), nullable=False, default="")
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    __table_args__ = (db.Index("ix_payments_source", "source_type", "source_id"),)

    def to_dict(self):
        return {
            "id": self.id, "paymentNumber": self.payment_number, "sourceType": self.source_type,
            "sourceId": self.source_id, "customerId": self.customer_id, "kind": self.kind,
            "method": self.method, "amount": _money(self.amount), "status": self.status,
            "gateway": self.gateway, "gatewayOrderId": self.gateway_order_id,
            "gatewayPaymentId": self.gateway_payment_id, "reference": self.reference,
            "note": self.note, "createdByName": self.created_by_name,
            "createdAt": to_iso_utc(self.created_at),
        }


class GatewayOrder(db.Model):
    """An online payment attempt (services.payment_gateway). Shaped like a
    Razorpay order so the simulator can be swapped for the real thing."""
    __tablename__ = "gateway_orders"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    gateway = db.Column(db.String(20), nullable=False, default="simulated")
    order_ref = db.Column(db.String(64), nullable=False, unique=True)
    source_type = db.Column(db.String(20), nullable=False)
    source_id = db.Column(db.Integer, nullable=False)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="INR")
    purpose = db.Column(db.String(20), nullable=False, default="deposit")  # deposit | full | balance
    status = db.Column(db.String(10), nullable=False, default="created")  # created | paid | failed | expired
    gateway_payment_id = db.Column(db.String(64), nullable=True)
    failure_reason = db.Column(db.String(200), nullable=True)
    return_url = db.Column(db.String(255), nullable=False, default="/")
    description = db.Column(db.String(200), nullable=False, default="")
    customer_name = db.Column(db.String(200), nullable=False, default="")
    customer_phone = db.Column(db.String(30), nullable=False, default="")
    attempts = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    paid_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            "id": self.id, "gateway": self.gateway, "orderRef": self.order_ref,
            "sourceType": self.source_type, "sourceId": self.source_id,
            "amount": _money(self.amount), "currency": self.currency, "purpose": self.purpose,
            "status": self.status, "gatewayPaymentId": self.gateway_payment_id,
            "failureReason": self.failure_reason, "createdAt": to_iso_utc(self.created_at),
            "paidAt": to_iso_utc(self.paid_at),
        }


class AuditLog(db.Model):
    """Who did what that matters later: overrides, reprints, refunds,
    discounts, price and waiver changes."""
    __tablename__ = "audit_log"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    actor_name = db.Column(db.String(120), nullable=False, default="system")
    action = db.Column(db.String(60), nullable=False)
    entity_type = db.Column(db.String(40), nullable=False, default="")
    entity_id = db.Column(db.Integer, nullable=True)
    details_json = db.Column(db.Text, nullable=False, default="{}")
    ip_address = db.Column(db.String(64), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    def to_dict(self):
        return {
            "id": self.id, "actorName": self.actor_name, "action": self.action,
            "entityType": self.entity_type, "entityId": self.entity_id,
            "details": _loads(self.details_json, {}), "createdAt": to_iso_utc(self.created_at),
        }


class NotificationLog(db.Model):
    """Every message the notification service sent or simulated."""
    __tablename__ = "notification_log"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True, index=True)
    channel = db.Column(db.String(10), nullable=False)    # whatsapp | email
    provider = db.Column(db.String(20), nullable=False)   # mock | whatsapp | smtp
    event = db.Column(db.String(40), nullable=False)      # ticket_confirmation, party_confirmed…
    recipient = db.Column(db.String(255), nullable=False)
    subject = db.Column(db.String(200), nullable=False, default="")
    body = db.Column(db.Text, nullable=False, default="")
    status = db.Column(db.String(12), nullable=False, default="simulated")  # sent | failed | simulated
    error = db.Column(db.String(300), nullable=True)
    related_type = db.Column(db.String(20), nullable=True)
    related_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    def to_dict(self):
        return {
            "id": self.id, "channel": self.channel, "provider": self.provider, "event": self.event,
            "recipient": self.recipient, "subject": self.subject, "body": self.body,
            "status": self.status, "error": self.error, "relatedType": self.related_type,
            "relatedId": self.related_id, "createdAt": to_iso_utc(self.created_at),
        }


# ──────────────────────────────── memberships ───────────────────────────────

class MembershipPlan(db.Model):
    """A membership the Admin sells at every centre: free entry while valid.

    * ``kind="period"`` -- valid for ``days`` (30 = monthly, 90 = quarterly):
      one free session per day.
    * ``kind="visits"`` -- ``visits`` free sessions, within ``days``.

    ``ticket_type_names`` limits which passes it covers (by name, so one plan
    works at every centre); empty = every pass that isn't unlimited."""
    __tablename__ = "membership_plans"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(60), nullable=False, unique=True)
    kind = db.Column(db.String(10), nullable=False, default="period")   # period | visits
    days = db.Column(db.Integer, nullable=False, default=30)
    visits = db.Column(db.Integer, nullable=True)
    price = db.Column(db.Numeric(10, 2), nullable=False)
    gst_rate = db.Column(db.Numeric(5, 2), nullable=False, default=18)
    ticket_type_names_json = db.Column(db.Text, nullable=False, default="[]")
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def ticket_type_names(self):
        return [str(n) for n in _loads(self.ticket_type_names_json, []) if str(n).strip()]

    def to_dict(self):
        return {"id": self.id, "name": self.name, "kind": self.kind, "days": self.days, "visits": self.visits,
                "price": _money(self.price), "gstRate": _money(self.gst_rate),
                "ticketTypeNames": self.ticket_type_names, "active": self.active}


class Membership(db.Model):
    """One child's membership, found by the family's mobile at any centre."""
    __tablename__ = "memberships"

    id = db.Column(db.Integer, primary_key=True)
    membership_number = db.Column(db.String(40), nullable=False, unique=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)   # sold at
    plan_id = db.Column(db.Integer, db.ForeignKey("membership_plans.id"), nullable=False)
    plan_name = db.Column(db.String(60), nullable=False)
    kind = db.Column(db.String(10), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False, index=True)
    child_id = db.Column(db.Integer, db.ForeignKey("children.id"), nullable=False, index=True)
    child_name = db.Column(db.String(120), nullable=False, default="")
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date, nullable=False, index=True)
    visits_total = db.Column(db.Integer, nullable=True)
    visits_used = db.Column(db.Integer, nullable=False, default=0)
    price_paid = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    payment_method = db.Column(db.String(20), nullable=False, default="cash")
    status = db.Column(db.String(12), nullable=False, default="active")   # active | cancelled
    reminded_at = db.Column(db.DateTime, nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        left = None if self.visits_total is None else max(0, self.visits_total - self.visits_used)
        return {"id": self.id, "membershipNumber": self.membership_number, "firmId": self.firm_id,
                "planId": self.plan_id, "planName": self.plan_name, "kind": self.kind,
                "customerId": self.customer_id, "childId": self.child_id, "childName": self.child_name,
                "startsOn": self.starts_on.isoformat(), "endsOn": self.ends_on.isoformat(),
                "visitsTotal": self.visits_total, "visitsUsed": self.visits_used, "visitsLeft": left,
                "pricePaid": _money(self.price_paid), "paymentMethod": self.payment_method, "status": self.status,
                "createdAt": to_iso_utc(self.created_at)}


class MembershipVisit(db.Model):
    """A free session a membership paid for (one per child per day for a
    period plan)."""
    __tablename__ = "membership_visits"
    __table_args__ = (db.UniqueConstraint("membership_id", "day", name="uq_membership_visit_day"),)

    id = db.Column(db.Integer, primary_key=True)
    membership_id = db.Column(db.Integer, db.ForeignKey("memberships.id"), nullable=False, index=True)
    day = db.Column(db.Date, nullable=False)
    ticket_order_id = db.Column(db.Integer, db.ForeignKey("ticket_orders.id"), nullable=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class PartyRequest(db.Model):
    """A party a customer asked for on the website, before anyone has checked
    the day (the availability calendar is not shown to customers). The party
    team confirms it -- choosing the room and slot, which becomes a
    PartyBooking and sends the deposit link -- or declines it."""
    __tablename__ = "party_requests"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    request_number = db.Column(db.String(40), nullable=False, unique=True)
    token = db.Column(db.String(64), nullable=False, unique=True)
    status = db.Column(db.String(12), nullable=False, default="new", index=True)   # new | confirmed | declined
    category = db.Column(db.String(12), nullable=False, default="private")
    package_id = db.Column(db.Integer, db.ForeignKey("party_packages.id"), nullable=True)
    package_name = db.Column(db.String(60), nullable=False, default="")
    preferred_date = db.Column(db.Date, nullable=False, index=True)
    preferred_slot_id = db.Column(db.Integer, db.ForeignKey("party_slots.id"), nullable=True)
    preferred_time = db.Column(db.String(60), nullable=False, default="")
    kids = db.Column(db.Integer, nullable=False, default=10)
    adults = db.Column(db.Integer, nullable=False, default=0)
    theme_id = db.Column(db.Integer, db.ForeignKey("party_addons.id"), nullable=True)
    service_ids_json = db.Column(db.Text, nullable=False, default="[]")
    estimate = db.Column(db.Numeric(10, 2), nullable=False, default=0)   # the quote shown when asking
    parent_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    email = db.Column(db.String(255), nullable=False, default="")
    birthday_child = db.Column(db.String(120), nullable=False, default="")
    child_age = db.Column(db.Integer, nullable=True)
    notes = db.Column(db.String(1000), nullable=False, default="")
    booking_id = db.Column(db.Integer, db.ForeignKey("party_bookings.id"), nullable=True)
    decline_reason = db.Column(db.String(300), nullable=True)
    handled_by_name = db.Column(db.String(120), nullable=True)
    handled_at = db.Column(db.DateTime, nullable=True)
    client_ip = db.Column(db.String(45), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)

    @property
    def service_ids(self):
        return [int(x) for x in _loads(self.service_ids_json, []) if str(x).isdigit()]

    def to_dict(self, staff=True):
        data = {
            "requestNumber": self.request_number, "status": self.status, "category": self.category,
            "packageId": self.package_id, "packageName": self.package_name,
            "preferredDate": self.preferred_date.isoformat(), "preferredSlotId": self.preferred_slot_id,
            "preferredTime": self.preferred_time, "kids": self.kids, "adults": self.adults,
            "themeId": self.theme_id, "serviceIds": self.service_ids, "estimate": _money(self.estimate),
            "birthdayChild": self.birthday_child, "childAge": self.child_age,
            "createdAt": to_iso_utc(self.created_at), "declineReason": self.decline_reason or "",
        }
        if staff:
            data.update({"id": self.id, "parentName": self.parent_name, "phone": self.phone, "email": self.email,
                         "notes": self.notes, "bookingId": self.booking_id, "handledByName": self.handled_by_name,
                         "handledAt": to_iso_utc(self.handled_at)})
        return data


class PlayReport(db.Model):
    """A kid's play & nutrition report, filled in (optionally) at check-out
    and sent to the parent's WhatsApp as a PDF (services.play_reports).

    The answers are kept as given, with the BMI and its WHO z-score worked out
    at the time, so a later visit's report can show how the child has grown."""
    __tablename__ = "play_reports"
    __table_args__ = (db.Index("ix_play_reports_child", "child_id", "created_at"),)

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False, index=True)
    report_number = db.Column(db.String(40), nullable=False, unique=True)
    checkin_id = db.Column(db.Integer, db.ForeignKey("checkin_sessions.id"), nullable=True, index=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True, index=True)
    child_id = db.Column(db.Integer, db.ForeignKey("children.id"), nullable=True)
    child_name = db.Column(db.String(200), nullable=False)
    parent_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    sex = db.Column(db.String(6), nullable=True)               # boy | girl
    age_months = db.Column(db.Integer, nullable=True)
    height_cm = db.Column(db.Numeric(5, 1), nullable=True)
    weight_kg = db.Column(db.Numeric(5, 1), nullable=True)
    play_minutes = db.Column(db.Integer, nullable=True)         # today's visit
    exercise_minutes = db.Column(db.Integer, nullable=True)    # active play a day
    screen_minutes = db.Column(db.Integer, nullable=True)      # screen time a day
    fruit_veg_servings = db.Column(db.Integer, nullable=True)  # a day
    water_glasses = db.Column(db.Integer, nullable=True)       # a day
    milk_cups = db.Column(db.Integer, nullable=True)           # a day
    junk_per_week = db.Column(db.Integer, nullable=True)       # sugary drinks / junk food, times a week
    sleep_hours = db.Column(db.Numeric(3, 1), nullable=True)   # a night
    bmi = db.Column(db.Numeric(5, 2), nullable=True)
    bmi_z = db.Column(db.Numeric(5, 2), nullable=True)
    bmi_status = db.Column(db.String(30), nullable=True)
    # The report fee (Waivers & Rules > play report fee), if one was taken.
    fee_amount = db.Column(db.Numeric(10, 2), nullable=True)
    fee_method = db.Column(db.String(10), nullable=True)
    sent_status = db.Column(db.String(12), nullable=True)       # simulated | queued | sent | failed
    sent_at = db.Column(db.DateTime, nullable=True)
    whatsapp_message_id = db.Column(db.String(64), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
