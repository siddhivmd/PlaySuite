from flask import Blueprint, g, jsonify, request

from ..extensions import db
from ..models import Cancellation, CheckinSession, Invoice
from ..security import firm_required, firm_scope, role_required
from ..services import whatsapp_budget
from ..services.defaults import get_or_create_system_config

system_config_bp = Blueprint("system_config", __name__, url_prefix="/api/system-config")

FIELD_MAP = {
    "plan30Price": "plan_30_price",
    "plan60Price": "plan_60_price",
    "extensionPrice": "extension_price",
    "socksPrice": "socks_price",
}
# What each setting is called on the Settings page, for error messages.
FIELD_LABELS = {
    "plan30Price": "The 30-minute plan price",
    "plan60Price": "The 60-minute plan price",
    "extensionPrice": "The extension fee",
    "socksPrice": "The socks price",
    "birthdayTemplate": "The template name",
    "birthdayContact": "The contact number",
    "birthdayWebsite": "The address",
    "autoCheckoutGraceMinutes": "The grace period (in minutes)",
    "birthdayDaysAhead": "The number of days before the birthday",
}


def _as_bool(value):
    """A checkbox's value, however a client chose to send it.

    JSON true/false from both clients, but the strings are accepted too: a
    switch that silently reads "false" as on would start messaging real
    customers, which is the one mistake this setting must not make. Anything
    unrecognised is off, because off is the safe direction.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("true", "1", "yes", "on")


@system_config_bp.route("", methods=["GET"])
@role_required("super_admin", "manager", "staff")
@firm_required
def get_system_config():
    """The active zone's price list. Read by Register Kid to price a session.

    This endpoint had no role check at all while there was one global price
    list, so pricing was world-readable. Per-firm pricing needs to know *which*
    zone is asking, and the only callers are authenticated admin surfaces
    (the portal's Settings page and its Register Kid pricing sync, plus the
    Android app), so it is gated now.
    """
    return jsonify(get_or_create_system_config(g.firm_id).to_dict())


@system_config_bp.route("", methods=["POST"])
@role_required("super_admin")
@firm_required
def post_system_config():
    data = request.get_json(silent=True) or {}
    config = get_or_create_system_config(g.firm_id)

    # Not a price, so it is set before the integer loop below rather than being
    # squeezed through it — int(True) would "work" and then store 1 for any
    # truthy junk a client sent, including the string "false".
    if "whatsappReceipts" in data:
        config.whatsapp_receipts = _as_bool(data["whatsappReceipts"])
    # Rolls the features still on trial out to this zone (services.features).
    # Only ever read when present, so no existing client changes it by accident.
    if "newFeatures" in data:
        config.new_features = _as_bool(data["newFeatures"])
    switched_on = False
    if "autoCheckout" in data:
        switched_on = _as_bool(data["autoCheckout"]) and not config.auto_checkout
        config.auto_checkout = _as_bool(data["autoCheckout"])
    if "birthdayMessages" in data:
        config.birthday_messages = _as_bool(data["birthdayMessages"])
    # The birthday wish's template name and the details filled into it.
    for key, attr, limit in (
        ("birthdayTemplate", "birthday_template", 60),
        ("birthdayContact", "birthday_contact", 30),
        ("birthdayWebsite", "birthday_website", 200),
    ):
        if key in data:
            # One line: WhatsApp refuses a template variable with a line break.
            value = " ".join(str(data[key] or "").split())
            if len(value) > limit:
                return jsonify({"error": f"{FIELD_LABELS[key]} must be {limit} characters or fewer."}), 400
            if key == "birthdayTemplate" and value and not all(c.isalnum() or c == "_" for c in value):
                return jsonify({"error": "The template name can only contain lowercase letters, digits and underscores (_)."}), 400
            setattr(config, attr, value.lower() if key == "birthdayTemplate" else value)
    for key, attr, low, high in (
        ("autoCheckoutGraceMinutes", "auto_checkout_grace_minutes", 0, 600),
        ("birthdayDaysAhead", "birthday_days_ahead", 0, 60),
    ):
        if key in data:
            try:
                value = int(data[key])
            except (TypeError, ValueError):
                return jsonify({"error": f"{FIELD_LABELS[key]} must be a whole number."}), 400
            if not low <= value <= high:
                return jsonify({"error": f"{FIELD_LABELS[key]} must be between {low} and {high}."}), 400
            setattr(config, attr, value)

    for key, attr in FIELD_MAP.items():
        if key not in data:
            continue
        try:
            value = int(data[key])
        except (TypeError, ValueError):
            # Unreadable values were already being ignored rather than
            # rejected; kept that way so no existing client starts getting 400s
            # for a field it has always sent loosely.
            continue
        # A negative price is refused rather than stored. Every one of these
        # feeds an amount charged to a parent, and a negative would turn a sale
        # into a payout — on the bill, in the day's revenue and in the refund
        # ceiling. Zero is allowed: "socks are free today" is a real decision.
        if value < 0:
            return jsonify({"error": f"{FIELD_LABELS[key]} cannot be negative."}), 400
        setattr(config, attr, value)

    db.session.commit()
    # Turned on just now: kids already overdue go at once, not at the
    # scheduler's next round a minute later (services.auto_checkout).
    if switched_on:
        from ..services import auto_checkout, background
        background.run_soon(auto_checkout.run)
    return jsonify(config.to_dict())


@system_config_bp.route("/whatsapp-usage", methods=["GET"])
@role_required("super_admin")
def get_whatsapp_usage():
    """This month's WhatsApp messages and their estimated cost against the
    monthly cap -- for every branch together, since they share one account."""
    return jsonify(whatsapp_budget.usage())


@system_config_bp.route("/whatsapp-usage", methods=["POST"])
@role_required("super_admin")
def set_whatsapp_cap():
    data = request.get_json(silent=True) or {}
    raw = data.get("monthlyCap")
    if isinstance(raw, bool):
        return jsonify({"error": "Please enter the monthly limit as a whole number of rupees."}), 400
    try:
        cap = int(raw)
    except (TypeError, ValueError):
        return jsonify({"error": "Please enter the monthly limit as a whole number of rupees."}), 400
    if cap < 0 or cap > 1_000_000:
        return jsonify({"error": "The monthly limit must be between ₹0 and ₹10,00,000."}), 400
    whatsapp_budget.set_monthly_cap(cap)
    db.session.commit()
    return jsonify(whatsapp_budget.usage())


@system_config_bp.route("/reset-data", methods=["POST"])
@role_required("super_admin")
@firm_required
def reset_data():
    """Wipes the **active zone's** check-in and billing records. Admin accounts
    and pricing settings are left untouched.

    **No client exposes this any more.** The "Danger Zone" card was removed from
    both the portal's Settings page and the app's, at the client's request, once
    the zones held real takings — a one-tap button that deletes a branch's books
    does not belong on a screen reception can reach. What is left is a
    developer-only action: it needs a super-admin bearer token and a
    hand-written POST, which nobody does by accident.

    Kept rather than deleted because it is still the only way to clear a zone
    that has been seeded with test data, and because the firm-scoping below is
    worth keeping under test (see test_firm_isolation). Deleting the route is a
    one-line change if that ever stops being true.

    Two things this deliberately does not do:

    * It never touches another zone. The deletes used to be unfiltered, which
      with three firms would have wiped all of them from whichever one the
      admin happened to be looking at.
    * It no longer deletes customers or children at all. Those records are
      shared across every zone (see blueprints.customers), so clearing one
      branch's day cannot take another branch's families with it. The
      confirmation copy in both clients says so.
    """
    # Cancellation.checkin_id and Invoice.checkin_id both reference
    # checkin_sessions.id — deleted before CheckinSession itself so the
    # foreign key doesn't reject the delete. Cancellation was missing here
    # entirely, so this failed outright as soon as any session had ever been
    # cancelled.
    #
    # synchronize_session=False: these are bulk deletes on a filtered query and
    # nothing in this request reads the rows afterwards.
    #
    # The newer modules point at play sessions too: a gate ticket's checkin_id
    # is its play session, and café orders and offline-sync records can name
    # one. Left alone they pointed at deleted rows (and on MySQL the foreign
    # keys refuse the delete outright), so they are detached first. A ticket
    # still waiting to enter or still inside loses the session it would have
    # played on, so it is voided rather than left looking usable at the gate.
    from ..fm_models import GateTicket, PosOrder
    from ..models import ClientAction

    firm_scope(GateTicket.query, GateTicket).filter(
        GateTicket.status.in_(("not_entered", "active"))
    ).update({GateTicket.status: "void", GateTicket.inside: False,
              GateTicket.void_reason: "Cleared by a data reset"}, synchronize_session=False)
    for model in (GateTicket, PosOrder, ClientAction):
        firm_scope(model.query, model).filter(model.checkin_id.isnot(None)).update(
            {model.checkin_id: None}, synchronize_session=False)
    firm_scope(Cancellation.query, Cancellation).delete(synchronize_session=False)
    firm_scope(Invoice.query, Invoice).delete(synchronize_session=False)
    firm_scope(CheckinSession.query, CheckinSession).delete(synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True})


@system_config_bp.route("/birthday-test", methods=["POST"])
@role_required("super_admin")
@firm_required
def send_birthday_test():
    """Sends this zone's birthday wish to a number the Admin types (their own),
    so the template and its details can be checked before parents get it.
    Counts against the monthly WhatsApp limit like any send."""
    from ..services import birthdays
    from ..services.validation import is_valid_phone
    phone = str((request.get_json(silent=True) or {}).get("phone") or "").strip()
    if not is_valid_phone(phone):
        return jsonify({"error": "Please enter a valid 10-digit mobile number."}), 400
    message_id = birthdays.send_wish(phone, "Aarav", get_or_create_system_config(g.firm_id))
    if not message_id:
        return jsonify({
            "error": "WhatsApp did not accept the test message. Please check that the WhatsApp access token on "
                     "the server is still valid, that the template name is approved in Meta, and that "
                     "this month's WhatsApp limit has not been reached.",
        }), 502
    return jsonify({"ok": True, "messageId": message_id})
