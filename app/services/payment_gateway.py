"""Online payments — a **simulated** gateway shaped exactly like Razorpay.

The demo takes no real money (decided 12 Nov 2026). What it does keep is the
real-gateway *protocol*, so swapping in Razorpay later replaces one class:

1. The server creates an order for an amount it computed itself
   (``create_order``) — the browser never names the amount.
2. The customer pays on a checkout screen. Razorpay's popup returns
   ``payment_id`` + ``signature`` = HMAC-SHA256(secret, "order_id|payment_id");
   the simulator's checkout page does the same (``simulate_checkout``).
3. The server verifies the signature in constant time and only then applies
   the payment (``verify_and_capture``). A forged or replayed callback cannot
   confirm anything; a second callback for the same payment is a no-op.
   Before the "bank" takes anything, the module that owns the order is asked
   whether it can still be paid (a lapsed hold, a booking already paid or
   cancelled): if not, the order is withdrawn and no money moves. Money that
   the gateway reports taken is always recorded — anything wrong with it is
   flagged for staff by the capture handler, never dropped.
4. A webhook (``handle_webhook``) is the safety net for a closed tab. Its body
   is signed with the webhook secret, checked before anything is read, and
   capture is idempotent, so webhook + callback never double-count.

To go live with Razorpay: implement ``RazorpayGateway`` with the same three
methods (POST /v1/orders, verify ``razorpay_signature``, verify
``X-Razorpay-Signature``), set ``PAYMENT_GATEWAY=razorpay`` and the keys in
``.env``. Nothing that calls this module changes.
"""
import hashlib
import hmac
import json
import secrets
from datetime import datetime

from flask import current_app

from ..extensions import db
from ..fm_models import GatewayOrder
from .fm_common import FmError, money

SIMULATED = "simulated"

# source_type -> fn(order, payment_id) that applies a captured payment to
# whatever it paid for (a party booking, a POS order…). Registered by the
# module that owns the source type.
_CAPTURE_HANDLERS = {}
# source_type -> fn(order) returning why the order can't be paid right now
# (a message for the customer), or None.
_PAYABLE_CHECKS = {}


def register_capture_handler(source_type, fn, check=None):
    _CAPTURE_HANDLERS[source_type] = fn
    if check is not None:
        _PAYABLE_CHECKS[source_type] = check


def simulator_enabled():
    """The simulator confirms payments without money moving, so it only runs
    where that is intended: development, tests, the DEMO=1 client demo, or a
    server that set PAYMENT_SIMULATOR_ALLOWED=true on purpose. Any other
    PAYMENT_GATEWAY value has no implementation yet and is refused rather
    than silently simulated."""
    cfg = current_app.config
    if (cfg.get("PAYMENT_GATEWAY") or SIMULATED).strip().lower() != SIMULATED:
        return False
    return bool(cfg.get("DEBUG") or cfg.get("TESTING") or cfg.get("DEMO_MODE")
                or cfg.get("PAYMENT_SIMULATOR_ALLOWED"))


def _require_gateway():
    if not simulator_enabled():
        raise FmError("Online payment is not available yet. Please pay at the counter.", 503)


def _secret():
    return (current_app.config.get("PAYMENT_SIM_SECRET")
            or hashlib.sha256(("sim:" + str(current_app.config.get("SECRET_KEY"))).encode()).hexdigest())


def _webhook_secret():
    return (current_app.config.get("PAYMENT_SIM_WEBHOOK_SECRET")
            or hashlib.sha256(("simhook:" + str(current_app.config.get("SECRET_KEY"))).encode()).hexdigest())


def sign(order_ref, payment_id):
    message = f"{order_ref}|{payment_id}".encode()
    return hmac.new(_secret().encode(), message, hashlib.sha256).hexdigest()


def sign_webhook(raw_body):
    return hmac.new(_webhook_secret().encode(), raw_body, hashlib.sha256).hexdigest()


def create_order(firm, *, source_type, source_id, amount, purpose, return_url,
                 description="", customer_name="", customer_phone=""):
    """Creates the gateway order for a server-computed amount. Does not commit."""
    _require_gateway()
    amount = money(amount)
    if amount <= 0:
        raise FmError("Nothing to pay")
    order = GatewayOrder(
        firm_id=firm.id, gateway=SIMULATED, order_ref="order_SIM" + secrets.token_hex(8),
        source_type=source_type, source_id=source_id, amount=amount, purpose=purpose,
        return_url=return_url, description=description[:200],
        customer_name=customer_name[:200], customer_phone=customer_phone[:30],
    )
    db.session.add(order)
    db.session.flush()
    return order


def withdraw_open_orders(source_type, source_id, reason):
    """Marks every still-payable order for ``source_id`` expired, with
    ``reason`` shown on its checkout page. Does not commit."""
    rows = GatewayOrder.query.filter(GatewayOrder.source_type == source_type, GatewayOrder.source_id == source_id,
                                     GatewayOrder.status.in_(("created", "failed"))).all()
    for row in rows:
        row.status = "expired"
        row.failure_reason = reason[:200]
    return len(rows)


def checkout_payload(order):
    """What the browser needs to open checkout. No secrets in here."""
    return {
        "gateway": order.gateway,
        "orderRef": order.order_ref,
        "amount": money(order.amount),
        "currency": order.currency,
        "checkoutUrl": f"/pay/checkout/{order.order_ref}",
        "testMode": True,
    }


def expire_open_orders(source_type, source_id):
    """Retires every unpaid checkout for one booking/bill, so an old payment
    link can't be completed after the amount owed has changed (a newer link
    was opened, or the balance was paid at the counter). Does not commit."""
    for order in GatewayOrder.query.filter(
            GatewayOrder.source_type == source_type, GatewayOrder.source_id == source_id,
            GatewayOrder.status.in_(("created", "failed"))).with_for_update():
        order.status = "expired"
        order.failure_reason = "Replaced by a newer payment"


def get_order(order_ref, lock=False):
    query = GatewayOrder.query.filter_by(order_ref=order_ref)
    if lock:
        query = query.with_for_update()
    order = query.first()
    if order is None:
        raise FmError("Payment not found", 404)
    return order


def simulate_checkout(order_ref, outcome, method="upi"):
    """The simulator's stand-in for the customer paying in the gateway popup.
    Returns what Razorpay's checkout hands the browser on success, or a
    failure description. Never applies the payment — the browser must bring
    the signature back to ``verify_and_capture``, exactly as with Razorpay."""
    _require_gateway()
    order = get_order(order_ref)
    if order.status == "paid":
        raise FmError("This payment has already been completed — you've already paid, and nothing more was taken.",
                      409)
    if order.status == "expired":
        raise FmError(order.failure_reason or "This payment link has expired. Please start again.", 410)
    check = _PAYABLE_CHECKS.get(order.source_type)
    problem = check(order) if check else None
    if problem:
        # Withdrawn for good: the page that sent this is out of date.
        order.status = "expired"
        order.failure_reason = problem[:200]
        db.session.commit()
        raise FmError(problem, 409)
    order.attempts += 1
    if outcome != "success":
        order.status = "failed"
        order.failure_reason = "Payment declined by the bank (simulated)"
        db.session.commit()
        return {"ok": False, "error": order.failure_reason}
    payment_id = "pay_SIM" + secrets.token_hex(8)
    # The payment method the customer picked is remembered on the order only
    # so the capture can label it; it does not change the signature.
    order.failure_reason = None
    order.status = "created"
    db.session.commit()
    return {"ok": True, "orderRef": order.order_ref, "paymentId": payment_id,
            "signature": sign(order.order_ref, payment_id), "method": method}


def verify_and_capture(order_ref, payment_id, signature):
    """Checks the signature and applies the payment once. Returns the order."""
    _require_gateway()
    # Locked: the browser callback and the webhook can arrive together.
    order = get_order(order_ref, lock=True)
    expected = sign(order.order_ref, payment_id or "")
    if not signature or not hmac.compare_digest(expected, signature):
        raise FmError("Payment verification failed", 400)
    return _capture(order, payment_id)


def _capture(order, payment_id):
    if order.status == "paid":
        if order.gateway_payment_id == payment_id:
            return order  # the same payment reported twice: nothing more to do
        raise FmError("This order was already paid by another payment", 409)
    # An expired (withdrawn) order is still captured: a valid signature means
    # the bank took the money before it was withdrawn, so it is recorded and
    # the handler flags whatever is wrong (slot gone, booking cancelled,
    # paid twice) for staff to refund.
    handler = _CAPTURE_HANDLERS.get(order.source_type)
    if handler is None:
        raise FmError("Nothing is registered to receive this payment", 500)
    order.status = "paid"
    order.gateway_payment_id = payment_id
    order.paid_at = datetime.utcnow()
    handler(order, payment_id)
    db.session.commit()
    return order


def handle_webhook(raw_body, signature_header):
    """``payment.captured`` / ``payment.failed`` events. Signature first."""
    _require_gateway()
    expected = sign_webhook(raw_body or b"")
    if not signature_header or not hmac.compare_digest(expected, signature_header):
        raise FmError("Invalid webhook signature", 401)
    try:
        event = json.loads(raw_body)
    except ValueError:
        raise FmError("Invalid webhook body", 400)
    entity = ((event.get("payload") or {}).get("payment") or {}).get("entity") or {}
    order_ref, payment_id = entity.get("order_id"), entity.get("id")
    if not order_ref or not payment_id:
        raise FmError("Webhook is missing the order or payment id", 400)
    order = get_order(order_ref, lock=True)
    if event.get("event") == "payment.captured":
        _capture(order, payment_id)
        return {"status": "captured", "orderRef": order_ref}
    if event.get("event") == "payment.failed" and order.status != "paid":
        order.status = "failed"
        order.failure_reason = (entity.get("error_description") or "Payment failed")[:200]
        db.session.commit()
        return {"status": "failed", "orderRef": order_ref}
    return {"status": "ignored"}
