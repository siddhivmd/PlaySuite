from datetime import date, datetime

from .extensions import db


def calc_age(dob):
    if not dob:
        return None
    today = date.today()
    years = today.year - dob.year
    if (today.month, today.day) < (dob.month, dob.day):
        years -= 1
    return max(0, years)


def to_iso_utc(dt):
    if not dt:
        return None
    iso_str = dt.isoformat() if hasattr(dt, 'isoformat') else str(dt)
    iso_str = iso_str.strip()
    if " " in iso_str and "T" not in iso_str:
        iso_str = iso_str.replace(" ", "T")
    if not iso_str.endswith("Z") and "+" not in iso_str and "-" not in iso_str[10:]:
        iso_str += "Z"
    return iso_str


class Firm(db.Model):
    """One branch — a separately-run branch with its own staff, pricing,
    bills and books.

    Everything operational (check-ins, invoices, cancellations, pricing)
    belongs to exactly one firm. Customers and their kids are deliberately
    *not* firm-scoped: a family is identified by phone across the whole
    chain, so visiting a second zone finds the existing record instead of
    registering the kid's DOB and gender again. A firm's own view of its
    families is derived from where they actually checked in
    (CheckinSession.firm_id), not from a column on the customer.
    """
    __tablename__ = "firms"

    id = db.Column(db.Integer, primary_key=True)
    # Short, immutable slug that goes into every bill and invoice number
    # (see checkins._next_bill_number) so a receipt says which zone issued
    # it, and so two zones can never mint the same number.
    code = db.Column(db.String(8), unique=True, nullable=False)
    name = db.Column(db.String(160), nullable=False)
    # Printed on receipts and refund slips.
    address = db.Column(db.String(500), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    gstin = db.Column(db.String(20), nullable=False, default="")
    # Per-firm receipt logo, relative to app/static/images. Null falls back to
    # the shared logo.png (see services.receipts).
    logo_filename = db.Column(db.String(120), nullable=True)
    # A closed zone is deactivated rather than deleted — its invoices and
    # cancellations are permanent records.
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "code": self.code,
            "name": self.name,
            "address": self.address,
            "phone": self.phone,
            "gstin": self.gstin,
            "active": self.active,
        }


class AdminUser(db.Model):
    __tablename__ = "admin_users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    name = db.Column(db.String(120), nullable=False, default="")
    role = db.Column(db.String(20), nullable=False, default="staff")
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Which branch this account belongs to. NULL means "every firm" and is
    # only valid for a super admin — a manager or staff member always belongs
    # to exactly one zone, and security.resolve_firm_id reads the firm off
    # this column for them rather than trusting anything the client sent.
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True)

    # Eager-joined: this row is loaded on every authenticated request (see
    # security.get_current_admin) and the firm's name goes out with it, so a
    # lazy load here would be a guaranteed second query per request — and an
    # N+1 in the account-management list.
    firm = db.relationship("Firm", lazy="joined")

    def to_dict(self):
        return {
            "id": self.id,
            "email": self.email,
            "name": self.name,
            "role": self.role,
            "active": self.active,
            "createdAt": self.created_at.strftime("%Y-%m-%d") if self.created_at else None,
            "firmId": self.firm_id,
            "firmName": self.firm.name if self.firm else None,
        }


class AuthToken(db.Model):
    """One row per issued JWT so a login can be revoked (logout, or an
    admin deactivating an account) even though the token itself is
    stateless and self-verifying — the JWT's `jti` claim points here, and
    every request checks this row is still un-revoked and unexpired,
    in addition to verifying the token's signature."""
    __tablename__ = "auth_tokens"

    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=False)
    issued_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    revoked = db.Column(db.Boolean, nullable=False, default=False)
    # Which branch this *login* is working in — only ever set for a super
    # admin, who picks one after signing in.
    #
    # Deliberately server-side rather than remembered by the client. The browser
    # held it in localStorage at first, and a browser that would not persist it
    # produced an unbreakable loop: pick a zone, land back on the picker, with
    # nothing observable to explain why. Keeping it on the session removes the
    # browser from the critical path entirely — it survives a refresh, a new tab
    # and a cleared cache, and it cannot be edited from devtools.
    #
    # Per token, not per user, so signing in on two devices lets each sit in a
    # different zone; and a fresh login starts with NULL, which is exactly the
    # "choose a zone" state we want without any extra bookkeeping.
    active_firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=True)


class RateEvent(db.Model):
    """One row per counted attempt (services.ratelimit): wrong passwords,
    public waiver signings, public party holds. Shared by every worker
    process, unlike an in-memory counter. Rows older than the longest window
    are pruned as new ones are written."""
    __tablename__ = "rate_events"
    __table_args__ = (db.Index("ix_rate_events_action_key_at", "action", "key", "created_at"),)

    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(30), nullable=False)
    key = db.Column(db.String(300), nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class Customer(db.Model):
    """A parent/guardian. Phone number is the single lookup key used at
    check-in — a family is always found (or created) by phone."""
    __tablename__ = "customers"
    # Named, so app._ensure_schema adds the same index to an older database.
    __table_args__ = (db.Index("ix_customers_alt_phone", "alt_phone"),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), unique=True, nullable=False)
    # A second number for the same family -- the other parent's, or one to try
    # when the first is unreachable. Optional, and only ever a way to *find*
    # the family: receipts and WhatsApp still go to `phone`. Not unique: two
    # households can share a grandparent's number, and a lookup by it simply
    # lists both (see blueprints.customers).
    alt_phone = db.Column(db.String(30), nullable=True)
    email = db.Column(db.String(255), nullable=False, default="")
    address = db.Column(db.String(500), nullable=False, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    children = db.relationship("Child", backref="parent", lazy=True)

    def to_dict(self):
        name = (self.name or "").strip()
        digits = name.replace("+", "").replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
        if not name or name == (self.phone or "").strip() or (digits.isdigit() and len(digits) >= 7):
            name = "—"
        return {
            "id": self.id,
            "name": name,
            "phone": self.phone,
            "altPhone": self.alt_phone or None,
            "email": self.email,
            "address": self.address,
            "created": self.created_at.strftime("%Y-%m-%d") if self.created_at else None,
        }


class Child(db.Model):
    __tablename__ = "children"

    id = db.Column(db.Integer, primary_key=True)
    parent_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False)
    name = db.Column(db.String(200), nullable=False, default="")
    dob = db.Column(db.Date, nullable=True)
    # Kept for kids added before DOB capture existed; to_dict() prefers an
    # age computed from dob and only falls back to this stored value.
    age = db.Column(db.Integer, nullable=True)
    # Only "Male" / "Female" are accepted going forward (see services.validation);
    # rows created before this restriction may still hold an older value. Blank
    # ("") when reception skipped it -- gender is optional since Oct 2026, and
    # the column stays NOT NULL so every older reader still gets a string.
    gender = db.Column(db.String(20), nullable=False, default="")

    def to_dict(self):
        return {
            "id": self.id,
            "parentId": self.parent_id,
            "name": self.name,
            "dob": self.dob.strftime("%Y-%m-%d") if self.dob else None,
            "age": calc_age(self.dob) if self.dob else self.age,
            # "" when skipped, never null: the 1.5 app on reception phones reads
            # it as a non-null string.
            "gender": self.gender or "",
        }


class CheckinSession(db.Model):
    __tablename__ = "checkin_sessions"

    # Every read of this table now filters on firm_id first, so each index
    # leads with it: without these, the per-firm lists and the "today"
    # analytics queries all degrade to full scans as the table grows.
    __table_args__ = (
        db.Index("ix_checkins_firm_checkin_time", "firm_id", "check_in_time"),
        db.Index("ix_checkins_firm_status", "firm_id", "status"),
        db.Index("ix_checkins_firm_bill_number", "firm_id", "bill_number"),
        # A bill number is the only handle on a receipt: receipt_pdf looks one up
        # *by number*, so two families sharing one cannot be told apart. The
        # generator probes for a free number and then inserts, which two
        # simultaneous check-ins can both pass before either commits — only the
        # database can arbitrate that, so it does.
        db.UniqueConstraint("firm_id", "bill_number", name="uq_checkins_firm_bill_number"),
        db.Index("ix_checkins_firm_created_by", "firm_id", "created_by_id"),
        # The app's own id for a visit made through /api/sync (see
        # blueprints.sync). Unique so a visit can never be created twice under
        # one id; NULL on every visit made any other way, which a unique index
        # allows any number of. Named, so app._ensure_schema can add the very
        # same index to a database that predates the column.
        db.Index("uq_checkins_client_id", "client_id", unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    # Which branch this session happened at. Every read of this table is
    # filtered by it (see security.firm_scope) — a manager or staff member
    # only ever sees their own zone's sessions.
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False)
    child_id = db.Column(db.Integer, db.ForeignKey("children.id"), nullable=False)
    child_name = db.Column(db.String(255), nullable=False)
    parent_name = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(30), nullable=False)
    bill_number = db.Column(db.String(30), nullable=False, default="")
    # Which admin account checked this kid in — lets managers/super admins
    # see who generated a receipt, and lets a staff member pull up "My
    # History". Nullable because rows created before this field existed
    # have no attribution.
    created_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)

    check_in_time = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    # The real first entry of a visit reopened by a gate re-entry. While such a
    # kid is back inside, check_in_time is the countdown base (time left +
    # planned minutes, which the Android app also counts down from), so lists,
    # exports and reports show this instead (``entered_at``).
    first_entry_at = db.Column(db.DateTime, nullable=True)
    planned_duration = db.Column(db.Integer, nullable=False)
    base_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    paid_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    payment_method = db.Column(db.String(20), nullable=False, default="cash")
    # The UPI part of a Cash + UPI ("split") bill; the cash part is the rest
    # (services.payments). Null for a bill paid one way.
    upi_amount = db.Column(db.Numeric(10, 2), nullable=True)
    notes = db.Column(db.String(500), nullable=True)

    # "checked_in" -> "checked_out" (normal flow) or "cancelled" (manager/
    # super-admin cancel+refund, see Cancellation below).
    status = db.Column(db.String(20), nullable=False, default="checked_in")
    check_out_time = db.Column(db.DateTime, nullable=True)
    actual_duration = db.Column(db.Integer, nullable=True)
    total_amount = db.Column(db.Numeric(10, 2), nullable=True)
    # A 30-minute plan may be extended once to 60 minutes for a flat fee
    # (see blueprints.checkins.extend_checkin). Never set for a 60-min plan.
    extended = db.Column(db.Boolean, nullable=False, default=False)
    extension_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    # How the extension fee was paid (cash/upi) — independent of the
    # check-in's own payment_method, since a parent may pay the extension
    # differently. Null until a session is actually extended.
    extension_payment_method = db.Column(db.String(20), nullable=True)
    # The UPI part of an extension fee paid Cash + UPI, as upi_amount above.
    extension_upi_amount = db.Column(db.Numeric(10, 2), nullable=True)
    # Socks sold with this booking. Optional: 0 on every session where reception
    # did not add any, which is why the default is 0 and not 1 -- a default of 1
    # would quietly add the socks price to every bill in the building.
    #
    # `socks_amount` is stored, not derived from quantity x today's price. The
    # price is per branch and editable by the Admin, so recomputing it later
    # would silently rewrite what a parent was actually charged last month --
    # on their receipt, in Platform History and in every revenue total. This
    # column is what was charged; SystemConfig.socks_price is only what the
    # *next* sale will cost.
    socks_quantity = db.Column(db.Integer, nullable=False, default=0)
    socks_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    # Of socks_quantity above, how many pairs were sold *after* check-in (see
    # blueprints.checkins.add_socks) rather than at it. Kept separately so the
    # Add Socks screen can remind reception what was already on the bill from
    # each moment -- at check-in versus added since -- without either figure
    # drifting from socks_quantity, which stays the single source of truth for
    # billing, receipts and refunds exactly as before this column existed.
    socks_added_after_checkin = db.Column(db.Integer, nullable=False, default=0)
    # The sizes of the socks sold ("1-3", "3-7", "7-13", "L", "G"),
    # comma-joined, one per pair that had one picked -- at check-in, and any
    # added later. Optional: NULL when none were picked, and on older visits.
    socks_sizes = db.Column(db.String(255), nullable=True)

    # An extra gift sold at check-out, beyond the free return gift: named and
    # priced by reception there (Rs. 0 allowed). The price is in paid_amount
    # and total_amount like every other charge, and is paid by its own method
    # -- the visit itself was paid at check-in, possibly another way -- the
    # same arrangement as an extension (see services.payments.cash_upi). All
    # empty / 0 on every visit without one.
    extra_gift_name = db.Column(db.String(120), nullable=True)
    extra_gift_price = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    extra_gift_payment_method = db.Column(db.String(20), nullable=True)
    extra_gift_upi_amount = db.Column(db.Numeric(10, 2), nullable=True)

    # The receipt sent to the parent on WhatsApp, if one was.
    #
    # `receipt_whatsapp_message_id` is Meta's id for that message, which is the
    # only handle the delivery webhook has to find this row again (the same
    # role whatsapp_message_id plays for a Cancellation). `receipt_sent` starts
    # as "the send call succeeded" and the webhook upgrades it to "WhatsApp
    # actually delivered it", or back to False when Meta reports a failure.
    #
    # Null/False on every session where no receipt was sent, which is all of
    # them until someone turns this on — see SystemConfig.whatsapp_receipts.
    receipt_whatsapp_message_id = db.Column(db.String(64), nullable=True)
    receipt_sent = db.Column(db.Boolean, nullable=False, default=False)
    receipt_sent_at = db.Column(db.DateTime, nullable=True)

    # Whether the kid was given a return gift on the way out, answered by
    # reception in the check-out popup. Three states, not two: True / False is
    # what they chose, and None means the question was never put -- every visit
    # before this existed, every cancelled one, and any check-out from an older
    # app that does not ask. Receipts and lists show nothing for None rather
    # than a "No" nobody gave.
    return_gift = db.Column(db.Boolean, nullable=True)
    # What was actually handed over, typed by reception when return_gift is
    # True. Optional even then — a zone that doesn't bother naming it can
    # leave it blank — and always None when return_gift is not True, so a
    # stray name can never survive a later correction back to "no gift".
    return_gift_name = db.Column(db.String(120), nullable=True)
    # Whether the kid actually took their socks home, answered by reception in
    # the check-out popup -- same three-state shape as return_gift and for the
    # same reason: None means "never asked" (every visit before this existed,
    # and any check-out from an older app build), not "No". Only meaningful
    # when socks_quantity > 0; asking it of a kid who bought none would just
    # be noise, so the popup never does.
    socks_taken = db.Column(db.Boolean, nullable=True)

    # Play time paid from the kid's package instead of money (see
    # services.packages). package_minutes is how much of planned_duration the
    # package covered -- 0, 30 or 60, plus 30 more if an extension was taken
    # from it too -- and is what a cancellation hands back to the package. The
    # package's name and number are snapshotted for the receipt, the same way
    # child_name is. All empty on every visit that did not use a package.
    package_purchase_id = db.Column(db.Integer, db.ForeignKey("package_purchases.id"), nullable=True)
    package_minutes = db.Column(db.Integer, nullable=False, default=0)
    package_name = db.Column(db.String(60), nullable=True)
    package_number = db.Column(db.String(30), nullable=True)
    # Package minutes the app counted on (offline) that the package no longer
    # had when the visit reached the server -- spent on another phone, say.
    # Kept apart from package_minutes, which is only what was actually spent
    # and so exactly what a cancellation may give back.
    package_shortfall_minutes = db.Column(db.Integer, nullable=False, default=0)

    # Offline mode (blueprints.sync). client_id is the app's id for the visit;
    # offline marks a visit any part of which was recorded without internet;
    # synced_at is when the last offline part reached the server; device_id
    # the phone that sent it; sync_note what the server flagged on the way in
    # (a price that differed from what was collected, a package shortfall, a
    # late sync) for a Manager to look at. All empty on every other visit.
    client_id = db.Column(db.String(64), nullable=True)
    offline = db.Column(db.Boolean, nullable=False, default=False)
    synced_at = db.Column(db.DateTime, nullable=True)
    device_id = db.Column(db.String(64), nullable=True)
    sync_note = db.Column(db.String(500), nullable=True)
    # Checked out by the server (services.auto_checkout), not by reception: the
    # kid was still on the list an hour after their play time ran out. False
    # on every visit checked out by hand, and on every older one.
    auto_checked_out = db.Column(db.Boolean, nullable=False, default=False)

    # Joined, not lazy: every list of visits shows the family's alternate
    # number beside the main one, and a lazy load would be a query per row.
    customer = db.relationship("Customer", lazy="joined", foreign_keys=[customer_id])

    @property
    def entered_at(self):
        """When the kid really came in (first_entry_at while a re-entered kid
        is back inside, else check_in_time)."""
        if self.status == "checked_in" and self.first_entry_at is not None:
            return self.first_entry_at
        return self.check_in_time

    def to_dict(self):
        return {
            "id": self.id,
            "firmId": self.firm_id,
            "customerId": self.customer_id,
            "childId": self.child_id,
            "childName": self.child_name,
            "parentName": self.parent_name,
            "phone": self.phone,
            # The family's second number, read live from the family (it can be
            # added after the visit), so reception can reach them either way.
            "altPhone": (self.customer.alt_phone or None) if self.customer else None,
            "billNumber": self.bill_number,
            "createdByName": self.created_by_name,
            "checkInTime": to_iso_utc(self.check_in_time),
            # When the kid really came in: for display. checkInTime stays the
            # countdown base (see first_entry_at).
            "enteredAt": to_iso_utc(self.entered_at),
            "plannedDuration": self.planned_duration,
            "baseAmount": float(self.base_amount),
            "paidAmount": float(self.paid_amount) if self.paid_amount is not None else 0,
            "paymentMethod": self.payment_method,
            # Where the money went, whichever way it was paid: what the
            # receipt and every report count (services.payments.cash_upi).
            "cashAmount": self.cash_upi[0],
            "upiAmount": self.cash_upi[1],
            "notes": self.notes,
            "status": self.status,
            "checkOutTime": to_iso_utc(self.check_out_time),
            "actualDuration": self.actual_duration,
            "totalAmount": float(self.total_amount) if self.total_amount is not None else None,
            "extended": self.extended,
            "extensionAmount": float(self.extension_amount) if self.extension_amount is not None else 0,
            "extensionPaymentMethod": self.extension_payment_method,
            "extensionUpiAmount": float(self.extension_upi_amount) if self.extension_upi_amount is not None else None,
            "socksQuantity": self.socks_quantity or 0,
            "socksAmount": float(self.socks_amount) if self.socks_amount is not None else 0,
            # The same total split by when it was sold, for the Add Socks
            # reminder -- at check-in versus added since. The subtraction, not
            # a second stored "at check-in" column, is what keeps these two
            # numbers unable to drift apart: socks_quantity is still the one
            # figure every other total is built from.
            "socksAddedAfterCheckin": self.socks_added_after_checkin or 0,
            "socksCheckedInQuantity": (self.socks_quantity or 0) - (self.socks_added_after_checkin or 0),
            # The most a cancellation may give back: everything collected except
            # the socks, which leave on the kid's feet and cannot be returned.
            #
            # Served rather than left to each client to work out as
            # paidAmount - socksAmount. The rule is enforced in
            # checkins.cancel_checkin, and a client that computed its own ceiling
            # would eventually disagree with it — offering reception a refund the
            # server then refuses, or worse, quietly offering less than is owed.
            "refundableAmount": self.refundable_amount,
            "receiptSent": bool(self.receipt_sent),
            "receiptSentAt": to_iso_utc(self.receipt_sent_at),
            # Set only on the answer to a checkout whose automatic WhatsApp
            # receipt is on its way in the background (services.visits.check_out):
            # the client says "sending" instead of offering a second, paid send.
            "receiptQueued": bool(getattr(self, "receipt_queued", False)),
            "returnGift": self.return_gift,
            "returnGiftName": self.return_gift_name,
            "socksTaken": self.socks_taken,
            "socksSizes": self.socks_sizes.split(",") if self.socks_sizes else [],
            "extraGiftName": self.extra_gift_name,
            "extraGiftPrice": float(self.extra_gift_price or 0),
            "extraGiftPaymentMethod": self.extra_gift_payment_method,
            "extraGiftUpiAmount": (
                float(self.extra_gift_upi_amount) if self.extra_gift_upi_amount is not None else None
            ),
            # How many more return gifts this visit's package allows (see
            # services.packages.gifts_left); None for a visit no package paid for.
            "packageGiftsLeft": self.package_gifts_left,
            "packagePurchaseId": self.package_purchase_id,
            "packageMinutes": self.package_minutes or 0,
            "packageName": self.package_name,
            "packageNumber": self.package_number,
            "packageShortfallMinutes": self.package_shortfall_minutes or 0,
            "clientId": self.client_id,
            "offline": bool(self.offline),
            "syncedAt": to_iso_utc(self.synced_at),
            "syncNote": self.sync_note,
            "autoCheckedOut": bool(self.auto_checked_out),
        }

    @property
    def cash_upi(self):
        from .services.payments import cash_upi
        return cash_upi(self)

    @property
    def refundable_amount(self):
        """Play fee plus any extension — never the socks or an extra gift,
        which both leave with the kid. Floored at zero for a zone that has
        priced play at 0 and sold only socks."""
        paid = float(self.paid_amount or 0)
        socks = float(self.socks_amount or 0)
        gift = float(self.extra_gift_price or 0)
        return max(0.0, paid - socks - gift)

    @property
    def package_gifts_left(self):
        if not self.package_purchase_id:
            return None
        from .services.packages import gifts_left
        return gifts_left(self.package_purchase_id)


class Invoice(db.Model):
    """Billing history ledger — one row per completed check-out payment."""
    __tablename__ = "invoices"

    __table_args__ = (
        db.Index("ix_invoices_firm_created_at", "firm_id", "created_at"),
        db.UniqueConstraint("firm_id", "invoice_number", name="uq_invoices_firm_invoice_number"),
    )

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    invoice_number = db.Column(db.String(30), nullable=False)
    checkin_id = db.Column(db.Integer, db.ForeignKey("checkin_sessions.id"), nullable=True)
    customer_name = db.Column(db.String(255), nullable=False)
    child_name = db.Column(db.String(255), nullable=False)
    date = db.Column(db.String(30), nullable=False)
    amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    payment_method = db.Column(db.String(20), nullable=True)
    # The UPI part of `amount`, worked out at check-out from the visit
    # (services.payments.cash_upi). Null on invoices written before it existed,
    # which were all paid one way.
    upi_amount = db.Column(db.Numeric(10, 2), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        amount = float(self.amount)
        if self.upi_amount is not None:
            upi = float(self.upi_amount)
        else:
            upi = amount if self.payment_method == "upi" else 0.0
        return {
            "id": self.invoice_number,
            "checkinId": self.checkin_id,
            "customerName": self.customer_name,
            "childName": self.child_name,
            "date": self.date,
            "amount": amount,
            "paymentMethod": self.payment_method,
            "cashAmount": round(amount - upi, 2),
            "upiAmount": round(upi, 2),
            "createdByName": self.created_by_name,
        }


class SystemConfig(db.Model):
    """Pricing configuration for play-zone sessions — **one row per firm**, so
    each branch prices independently. Only two flat plans exist: 30 minutes
    and 60 minutes (no weekday/weekend split).

    This used to be a hardcoded single row (id=1); it is now keyed by
    ``firm_id``, and every read goes through
    ``services.defaults.get_or_create_system_config(firm_id)`` rather than
    fetching row 1.
    """
    __tablename__ = "system_config"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), unique=True, nullable=False)
    plan_30_price = db.Column(db.Integer, nullable=False, default=250)
    plan_60_price = db.Column(db.Integer, nullable=False, default=300)
    # Flat fee to extend a 30-minute plan to 60 minutes, once, per session.
    extension_price = db.Column(db.Integer, nullable=False, default=50)
    # Price of one pair of socks, sold alongside a booking. Per firm like every
    # other price here, so one zone can charge differently from another. What a
    # given sale actually cost is snapshotted on the session itself -- see
    # CheckinSession.socks_amount.
    socks_price = db.Column(db.Integer, nullable=False, default=30)
    # Pairs of socks actually on the shelf at this zone right now. Decremented
    # as socks are sold (at check-in and via add-socks), and edited directly
    # on the Inventory page when new stock comes in. Unlike socks_price (what
    # the *next* sale costs) this is a live count, not a snapshot — there is
    # nothing on a past sale that should change if this is corrected.
    socks_stock = db.Column(db.Integer, nullable=False, default=0)
    # Send the receipt to the parent on WhatsApp automatically at check-out.
    #
    # Off by default, and deliberately so: switching this on starts messaging
    # real customers and spending real money (a utility message is charged per
    # send), so deploying the feature must change nothing until someone decides
    # otherwise. Per firm like every other setting here — one zone can run it
    # while the others do not.
    #
    # Reception can always send a receipt by hand regardless of this flag; this
    # only controls whether it also happens on its own.
    whatsapp_receipts = db.Column(db.Boolean, nullable=False, default=False)
    # Whether this zone has the features still being trialled -- see
    # services.features. Off by default, so a new zone starts on the proven set.
    new_features = db.Column(db.Boolean, nullable=False, default=False)
    # Automatic check-out (services.auto_checkout): a kid still on the list
    # this many minutes after their play time ran out is checked out by the
    # server. Off by default, so deploying it changes nothing until the Admin
    # switches it on for a zone.
    auto_checkout = db.Column(db.Boolean, nullable=False, default=False)
    auto_checkout_grace_minutes = db.Column(db.Integer, nullable=False, default=60)
    # Birthday wishes on WhatsApp (services.birthdays). Off by default for the
    # same reason as whatsapp_receipts: switching it on messages real parents
    # and spends real money. The template is Meta-approved and only its name
    # lives here; the contact number and the address are filled into it.
    birthday_messages = db.Column(db.Boolean, nullable=False, default=False)
    birthday_template = db.Column(db.String(60), nullable=False, default="birthday_wish")
    # The client's party-enquiry number (given 2026-11-02); each zone's Admin
    # can change it in Settings.
    birthday_contact = db.Column(db.String(30), nullable=False, default="9000012345")
    # Where to visit, {{3}} in the wish: the client's address (given
    # 2026-11-02), one line -- WhatsApp refuses a variable with a line break.
    # Named "website" because it began as one; the API field keeps the name.
    birthday_website = db.Column(db.String(200), nullable=False, default="Funkey Monkey Play Arena, Demo Branch")
    birthday_days_ahead = db.Column(db.Integer, nullable=False, default=15)

    def to_dict(self):
        return {
            "plan30Price": self.plan_30_price,
            "plan60Price": self.plan_60_price,
            "extensionPrice": self.extension_price,
            "socksPrice": self.socks_price,
            "socksStock": self.socks_stock,
            "whatsappReceipts": bool(self.whatsapp_receipts),
            "newFeatures": bool(self.new_features),
            "autoCheckout": bool(self.auto_checkout),
            "autoCheckoutGraceMinutes": self.auto_checkout_grace_minutes,
            "birthdayMessages": bool(self.birthday_messages),
            "birthdayTemplate": self.birthday_template or "",
            "birthdayContact": self.birthday_contact or "",
            "birthdayWebsite": self.birthday_website or "",
            "birthdayDaysAhead": self.birthday_days_ahead,
        }


class GiftOption(db.Model):
    """One return-gift the zone can hand out at check-out, with its own
    stock count — the Inventory page's gift side, and what the return-gift
    autosuggest offers (see blueprints.checkins). Per firm, like every other
    priced/stocked thing in this app: a physical shelf of gifts belongs to
    one zone, not the whole chain.

    ``active`` is how a gift is retired from new offers without breaking the
    free-text history already on old sessions (CheckinSession.return_gift_name
    is a plain string, not a foreign key here, precisely so a deleted or
    renamed catalog entry never orphans a past receipt).
    """
    __tablename__ = "gift_options"
    __table_args__ = (
        db.UniqueConstraint("firm_id", "name", name="uq_gift_options_firm_name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    name = db.Column(db.String(60), nullable=False)
    stock_quantity = db.Column(db.Integer, nullable=False, default=0)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "firmId": self.firm_id,
            "name": self.name,
            "stockQuantity": self.stock_quantity,
            "active": self.active,
        }


class PackagePlan(db.Model):
    """An hour-based pass a zone sells (e.g. "10 Hours Pass") — the catalog
    Admin edits in the Packages page. Per firm, same as every other priced
    thing here.

    A sale copies ``hours`` onto the PackagePurchase, and that copy is the kid's
    balance that check-in spends -- see PackagePurchase and services.packages.

    ``active`` retires a plan from new sales the same way GiftOption.active
    does: PackagePurchase snapshots name/hours/price/validity at sale time
    rather than reading them live off this row, so retiring (or editing) a
    plan never rewrites what an earlier buyer actually paid for.
    """
    __tablename__ = "package_plans"
    __table_args__ = (
        db.UniqueConstraint("firm_id", "name", name="uq_package_plans_firm_name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    name = db.Column(db.String(60), nullable=False)
    hours = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Integer, nullable=False, default=0)
    validity_days = db.Column(db.Integer, nullable=False, default=30)
    benefits = db.Column(db.String(300), nullable=False, default="")
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "firmId": self.firm_id,
            "name": self.name,
            "hours": self.hours,
            "price": self.price,
            "validityDays": self.validity_days,
            "benefits": self.benefits,
            "active": self.active,
        }


class PackagePurchase(db.Model):
    """One hour-pass sale, for one named kid, and that kid's balance.

    Check-in spends it (services.packages): the plan booked comes off
    ``minutes_used`` -- 30 or 60 minutes per visit, 30 more for an extension --
    and a cancelled visit puts its minutes back. Only the kid it was sold for
    can use it, only at the zone that sold it, and only until ``expires_at``.
    A purchase with no ``child_id`` predates kid-named packages and is never
    spent.

    Plan name/hours/price/validity are snapshotted at sale time rather than
    joined live off PackagePlan, for the same reason CheckinSession.socks_amount
    is stored rather than recomputed: a later price edit or retirement must
    never rewrite what this parent already paid and was given a receipt for.
    Customer name/phone are snapshotted the same way CheckinSession stores
    child_name/parent_name, so a purchase still reads correctly even if the
    customer record is later edited.
    """
    __tablename__ = "package_purchases"
    __table_args__ = (
        db.Index("ix_package_purchases_firm_purchased_at", "firm_id", "purchased_at"),
        # Check-in's lookup of a kid's package (services.packages.usable_package).
        db.Index("ix_package_purchases_firm_child", "firm_id", "child_id"),
        db.UniqueConstraint("firm_id", "purchase_number", name="uq_package_purchases_firm_number"),
    )

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    purchase_number = db.Column(db.String(30), nullable=False, default="")
    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=False)
    customer_name = db.Column(db.String(200), nullable=False, default="")
    customer_phone = db.Column(db.String(30), nullable=False, default="")
    # Nullable so a plan can still be deleted once no purchase references it
    # any more (see blueprints.packages.delete_plan) without ever having to
    # cascade through this table — a plan with purchases already against it
    # can only be retired, never deleted, so this stays populated for every
    # purchase actually sold against a still-known plan.
    plan_id = db.Column(db.Integer, db.ForeignKey("package_plans.id"), nullable=True)
    plan_name = db.Column(db.String(60), nullable=False)
    hours = db.Column(db.Integer, nullable=False)
    price_paid = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    payment_method = db.Column(db.String(20), nullable=False, default="cash")
    # The UPI part of a Cash + UPI sale, as CheckinSession.upi_amount.
    upi_amount = db.Column(db.Numeric(10, 2), nullable=True)
    purchased_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    # The kid whose hours these are, snapshotted by name like customer_name.
    child_id = db.Column(db.Integer, db.ForeignKey("children.id"), nullable=True)
    child_name = db.Column(db.String(255), nullable=True)
    # Spent so far, in minutes. Only ever moved by an atomic UPDATE in
    # services.packages, never read-modify-written, so two counters checking
    # the same kid in at once cannot both spend the last hour.
    minutes_used = db.Column(db.Integer, nullable=False, default=0)
    # The purchase receipt on WhatsApp, same shape as CheckinSession's:
    # receipt_sent is "the send was accepted", refined by the delivery webhook.
    receipt_whatsapp_message_id = db.Column(db.String(64), nullable=True)
    receipt_sent = db.Column(db.Boolean, nullable=False, default=False)
    receipt_sent_at = db.Column(db.DateTime, nullable=True)

    @property
    def minutes_total(self):
        return (self.hours or 0) * 60

    @property
    def minutes_left(self):
        return max(0, self.minutes_total - (self.minutes_used or 0))

    def _cash_upi(self):
        from .services.payments import purchase_cash_upi
        return purchase_cash_upi(self)

    def status_at(self, now):
        if not self.child_id:
            return "unassigned"
        if self.expires_at is not None and self.expires_at <= now:
            return "expired"
        if self.minutes_left <= 0:
            return "used_up"
        return "active"

    def to_dict(self):
        return {
            "id": self.id,
            "firmId": self.firm_id,
            "purchaseNumber": self.purchase_number,
            "customerId": self.customer_id,
            "customerName": self.customer_name,
            "customerPhone": self.customer_phone,
            "childId": self.child_id,
            "childName": self.child_name,
            "planId": self.plan_id,
            "planName": self.plan_name,
            "hours": self.hours,
            "minutesTotal": self.minutes_total,
            "minutesUsed": self.minutes_used or 0,
            "minutesLeft": self.minutes_left,
            "status": self.status_at(datetime.utcnow()),
            "pricePaid": float(self.price_paid),
            "paymentMethod": self.payment_method,
            "cashAmount": self._cash_upi()[0],
            "upiAmount": self._cash_upi()[1],
            "purchasedAt": to_iso_utc(self.purchased_at),
            "expiresAt": to_iso_utc(self.expires_at),
            "createdByName": self.created_by_name,
            "receiptSent": bool(self.receipt_sent),
            "receiptSentAt": to_iso_utc(self.receipt_sent_at),
            # See CheckinSession.to_dict: the automatic receipt is on its way.
            "receiptQueued": bool(getattr(self, "receipt_queued", False)),
            # One return gift per package hour (services.packages.gifts_left).
            "giftLimit": self.hours,
            "giftsGiven": self._gifts_given(),
        }

    def _gifts_given(self):
        from .services.packages import gifts_given
        return gifts_given(self.id) if self.id else 0


class Cancellation(db.Model):
    """A cancelled/refunded check-in, recorded by the manager or super admin
    who processed it. The parent is notified over WhatsApp when this is
    created (see services.notifications)."""
    __tablename__ = "cancellations"

    __table_args__ = (
        db.Index("ix_cancellations_firm_cancelled_at", "firm_id", "cancelled_at"),
        # Nullable, and NULLs do not collide under a unique constraint in either
        # MySQL or SQLite — so rows cancelled before refund numbers existed are
        # unaffected.
        db.UniqueConstraint("firm_id", "refund_number", name="uq_cancellations_firm_refund_number"),
    )

    # Offered to staff as one-tap suggestions, not a closed set: the app also lets
    # them type their own reason, because a refund that doesn't fit one of five
    # buckets was previously recorded as the nearest wrong one.
    REASONS = ("Kid injured", "Kid crying", "Emergency", "Parent request", "Other")

    # Matches the `reason` column width below; the API trims to this rather than
    # letting the database truncate a reason silently.
    REASON_MAX_LENGTH = 50

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    checkin_id = db.Column(db.Integer, db.ForeignKey("checkin_sessions.id"), nullable=False)
    # The original booking's receipt number — kept for traceability back to
    # the check-in this cancellation belongs to, but never printed as *this*
    # transaction's own number (see refund_number below).
    bill_number = db.Column(db.String(30), nullable=False, default="")
    # A cancellation is its own transaction (a refund), not the receipt for
    # whichever sibling checked in on the same bill. Two kids can share a
    # bill_number when they're registered together, and if one is cancelled
    # while the other checks out normally, printing bill_number on both the
    # refund slip and the sibling's receipt gave two unrelated documents the
    # same number. Generated once, independently of bill_number, so it never
    # collides with any receipt or another refund. Nullable because rows
    # cancelled before this column existed have no value to backfill.
    refund_number = db.Column(db.String(30), nullable=True)
    customer_name = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(30), nullable=False)
    child_name = db.Column(db.String(255), nullable=False)
    cancelled_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    manager_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    manager_name = db.Column(db.String(120), nullable=True)
    refund_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    # Package minutes this cancellation gave back to the kid's package — the
    # manager's choice, like the refund amount (a kid who played most of the
    # visit needn't get all of it back). NULL on rows from before the choice
    # existed, and from clients that don't send it: those gave back everything
    # the visit had spent, which is what undoing them takes again.
    package_minutes_returned = db.Column(db.Integer, nullable=True)
    reason = db.Column(db.String(50), nullable=False, default="Other")
    # Whether the WhatsApp notice to the parent was sent/delivered — set
    # optimistically when the send call succeeds, then corrected by the
    # WhatsApp delivery-status webhook once it fires (see blueprints.webhooks).
    notified = db.Column(db.Boolean, nullable=False, default=False)
    whatsapp_message_id = db.Column(db.String(64), nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "checkinId": self.checkin_id,
            "billNumber": self.bill_number,
            "refundNumber": self.refund_number,
            "customerName": self.customer_name,
            "phone": self.phone,
            "childName": self.child_name,
            "cancelledAt": to_iso_utc(self.cancelled_at),
            "managerName": self.manager_name,
            "refundAmount": float(self.refund_amount) if self.refund_amount is not None else 0,
            "packageMinutesReturned": self.package_minutes_returned,
            "reason": self.reason,
            "notified": self.notified,
        }


class WhatsAppMessage(db.Model):
    """One WhatsApp message the server sent (Meta accepted it) — the ledger the
    monthly spending cap counts (services.whatsapp_budget). Meta charges per
    message, so every send is one row, whatever it was: a visit receipt, a
    package receipt or a cancellation notice."""
    __tablename__ = "whatsapp_messages"
    __table_args__ = (db.Index("ix_whatsapp_messages_sent_at", "sent_at"),)

    id = db.Column(db.Integer, primary_key=True)
    template = db.Column(db.String(60), nullable=False)
    message_id = db.Column(db.String(64), nullable=True)
    sent_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class AppSetting(db.Model):
    """Settings that belong to the whole installation rather than one branch
    (SystemConfig is per zone) — e.g. the WhatsApp monthly spending cap."""
    __tablename__ = "app_settings"

    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.String(255), nullable=False, default="")


class ClientAction(db.Model):
    """One action the Android app sent through ``POST /api/sync/action``, and
    the answer it got -- what makes sending the same action twice harmless.

    The app gives every action its own id (``client_id``, a UUID) and keeps
    sending it until it hears back, so a timeout followed by a retry is
    normal, not an error. This row is written **in the same transaction** as
    the action's own changes, so the two can never disagree: either the visit
    was created and this row says so, or neither happened. A repeat of the
    same id reads ``status_code``/``response_json`` back instead of acting
    again. The unique index on ``client_id`` is what settles two copies of the
    same action arriving at two gunicorn workers at once: the loser's insert
    fails, its whole transaction rolls back, and it answers with the winner's
    result.

    Only accepted actions are kept. A refused one changed nothing, so a repeat
    of it is simply judged again.
    """
    __tablename__ = "client_actions"

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    client_id = db.Column(db.String(64), nullable=False, unique=True)
    action_type = db.Column(db.String(30), nullable=False)
    checkin_id = db.Column(db.Integer, db.ForeignKey("checkin_sessions.id"), nullable=True)
    status_code = db.Column(db.Integer, nullable=True)
    response_json = db.Column(db.Text, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("admin_users.id"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class StockEntry(db.Model):
    """Stock added to the shelf -- the day's delivery of gifts or socks, typed
    in by whoever received it. The live count stays on GiftOption /
    SystemConfig.socks_stock; this is the record of what came in, when and by
    whom, for the Inventory page's daily log."""
    __tablename__ = "stock_entries"
    __table_args__ = (db.Index("ix_stock_entries_firm_created", "firm_id", "created_at"),)

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    # "gift" or "socks"; gift_id is null for socks. item_name is snapshotted so
    # a renamed or deleted gift still reads right in an old day's log.
    item_type = db.Column(db.String(10), nullable=False)
    gift_id = db.Column(db.Integer, nullable=True)
    item_name = db.Column(db.String(60), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    stock_after = db.Column(db.Integer, nullable=False)
    added_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "itemType": self.item_type,
            "giftId": self.gift_id,
            "itemName": self.item_name,
            "quantity": self.quantity,
            "stockAfter": self.stock_after,
            "addedByName": self.added_by_name,
            "createdAt": to_iso_utc(self.created_at),
        }


class HeldEntry(db.Model):
    """A registration reception has filled in but not checked in yet -- the
    family went to fetch socks, or to pay. Kept for 30 minutes
    (services.held_entries.HOLD_MINUTES) and then dropped from the list.

    ``form_json`` is the Register Kid form as the client left it (parent,
    numbers, kids with their plans, socks); the server reads only enough of it
    to show the list. A held entry is never a visit: nothing is billed, no
    kid is on the floor, and the check-in it turns into goes through the
    normal check-in like any other."""
    __tablename__ = "held_entries"
    __table_args__ = (db.Index("ix_held_entries_firm_expires", "firm_id", "expires_at"),)

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    phone = db.Column(db.String(30), nullable=False, default="")
    parent_name = db.Column(db.String(200), nullable=False, default="")
    kid_names = db.Column(db.String(500), nullable=False, default="")
    form_json = db.Column(db.Text, nullable=False)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)

    def to_dict(self):
        import json
        return {
            "id": self.id,
            "phone": self.phone,
            "parentName": self.parent_name,
            "kidNames": self.kid_names,
            "form": json.loads(self.form_json or "{}"),
            "createdByName": self.created_by_name,
            "createdAt": to_iso_utc(self.created_at),
            "expiresAt": to_iso_utc(self.expires_at),
        }


class Event(db.Model):
    """A booking in the Events section: a birthday party, a school picnic, or
    anything else (``category`` "birthday_party", "school_picnic", "other").
    Simple fields, as agreed with the client -- what, when, who to call -- and
    the money: how much and how it was paid, with a receipt of its own
    (``receipt_number``, services.receipts.build_event_receipt_pdf)."""
    __tablename__ = "events"
    __table_args__ = (db.Index("ix_events_firm_date", "firm_id", "event_date"),)

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    category = db.Column(db.String(20), nullable=False, default="other")
    title = db.Column(db.String(120), nullable=False)
    event_date = db.Column(db.Date, nullable=False)
    contact_name = db.Column(db.String(120), nullable=False, default="")
    contact_phone = db.Column(db.String(30), nullable=False, default="")
    amount = db.Column(db.Numeric(10, 2), nullable=False, default=0)
    # cash / upi / split, as for a visit (services.payments); upi_amount is the
    # UPI part of a split.
    payment_method = db.Column(db.String(20), nullable=False, default="cash")
    upi_amount = db.Column(db.Numeric(10, 2), nullable=True)
    receipt_number = db.Column(db.String(30), nullable=True)
    # The receipt sent on WhatsApp to the contact number, as for a visit
    # (CheckinSession.receipt_*): the webhook confirms or clears receipt_sent.
    receipt_whatsapp_message_id = db.Column(db.String(64), nullable=True)
    receipt_sent = db.Column(db.Boolean, nullable=False, default=False)
    receipt_sent_at = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.String(1000), nullable=False, default="")
    # A Birthday Party booking's birthday child and start time, for the
    # invitation card sent to the contact number (services.invitations).
    child_name = db.Column(db.String(120), nullable=True)
    child_age = db.Column(db.Integer, nullable=True)
    start_time = db.Column(db.String(5), nullable=True)  # "HH:MM"
    invite_token = db.Column(db.String(40), nullable=True, index=True)
    invite_sent_at = db.Column(db.DateTime, nullable=True)
    # Which of the invitation designs (services.invitations.DESIGNS).
    invite_design = db.Column(db.String(12), nullable=True)
    created_by_name = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def cash_upi(self):
        amount = float(self.amount or 0)
        method = (self.payment_method or "cash").lower()
        if method == "upi":
            upi = amount
        elif method == "split":
            upi = min(max(float(self.upi_amount or 0), 0.0), amount)
        else:
            upi = 0.0
        return round(amount - upi, 2), round(upi, 2)

    def to_dict(self):
        cash, upi = self.cash_upi()
        return {
            "id": self.id,
            "category": self.category,
            "receiptNumber": self.receipt_number,
            "receiptSent": bool(self.receipt_sent),
            "receiptSentAt": to_iso_utc(self.receipt_sent_at),
            # The automatic WhatsApp receipt is on its way (blueprints.events).
            "receiptQueued": bool(getattr(self, "receipt_queued", False)),
            "paymentMethod": self.payment_method,
            "cashAmount": cash,
            "upiAmount": upi,
            "title": self.title,
            "date": self.event_date.strftime("%Y-%m-%d"),
            "contactName": self.contact_name,
            "contactPhone": self.contact_phone,
            "amount": float(self.amount or 0),
            "notes": self.notes,
            "childName": self.child_name or "",
            "childAge": self.child_age,
            "startTime": self.start_time or "",
            "inviteSentAt": to_iso_utc(self.invite_sent_at),
            "inviteDesign": self.invite_design or "balloons",
            "createdByName": self.created_by_name,
            "createdAt": to_iso_utc(self.created_at),
        }


class BirthdayNotice(db.Model):
    """A birthday wish sent (or tried) for one kid's birthday in one year. The
    unique key is what stops a kid getting the same wish twice however often
    the job runs: the insert of a second row for the same birthday fails."""
    __tablename__ = "birthday_notices"
    __table_args__ = (
        db.UniqueConstraint("child_id", "birthday_year", name="uq_birthday_notices_child_year"),
    )

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    child_id = db.Column(db.Integer, db.ForeignKey("children.id"), nullable=False)
    birthday_year = db.Column(db.Integer, nullable=False)
    child_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False, default="")
    birthday = db.Column(db.Date, nullable=False)
    message_id = db.Column(db.String(64), nullable=True)
    sent = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "childId": self.child_id,
            "childName": self.child_name,
            "phone": self.phone,
            "birthday": self.birthday.strftime("%Y-%m-%d"),
            "sent": bool(self.sent),
            "createdAt": to_iso_utc(self.created_at),
        }


class CheckinRequest(db.Model):
    """A parent's own registration from the tablet at the entrance (the kiosk
    account, services.checkin_requests). Pending until reception takes the
    money and approves it, which is the moment it becomes a real check-in --
    the play timer starts then, not when the parent pressed Submit. A pending
    or rejected request is never a visit."""
    __tablename__ = "checkin_requests"
    __table_args__ = (db.Index("ix_checkin_requests_firm_status", "firm_id", "status"),)

    id = db.Column(db.Integer, primary_key=True)
    firm_id = db.Column(db.Integer, db.ForeignKey("firms.id"), nullable=False)
    # pending -> approved | rejected
    status = db.Column(db.String(10), nullable=False, default="pending")
    parent_name = db.Column(db.String(200), nullable=False, default="")
    phone = db.Column(db.String(30), nullable=False)
    alt_phone = db.Column(db.String(30), nullable=True)
    # [{"name", "dob" (ISO or null), "gender", "plannedDuration"}]
    kids_json = db.Column(db.Text, nullable=False)
    submitted_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    decided_at = db.Column(db.DateTime, nullable=True)
    decided_by_name = db.Column(db.String(120), nullable=True)
    reject_reason = db.Column(db.String(200), nullable=True)
    # The visits approval created, comma-joined ids.
    checkin_ids = db.Column(db.String(200), nullable=True)

    def to_dict(self):
        import json
        return {
            "id": self.id,
            "status": self.status,
            "parentName": self.parent_name,
            "phone": self.phone,
            "altPhone": self.alt_phone,
            "kids": json.loads(self.kids_json or "[]"),
            "submittedAt": to_iso_utc(self.submitted_at),
            "decidedAt": to_iso_utc(self.decided_at),
            "decidedByName": self.decided_by_name,
            "rejectReason": self.reject_reason,
            "checkinIds": [int(i) for i in self.checkin_ids.split(",")] if self.checkin_ids else [],
        }
