"""Online payment endpoints (simulated gateway — see services.payment_gateway).

Public on purpose: the parent paying is not signed in. Every endpoint works
off the unguessable ``order_ref`` the server issued, never off an amount or an
id the browser chose, and nothing is applied without a valid signature.

    GET  /api/payments/orders/<order_ref>          what the checkout screen shows
    POST /api/payments/simulate/<order_ref>        the "bank" step: {outcome, method}
    POST /api/payments/verify                      {orderRef, paymentId, signature}
    POST /api/payments/webhook                     signed event (X-Simulated-Signature)
"""
from flask import Blueprint, jsonify, request

from ..extensions import db
from ..services import payment_gateway as gateway
from ..services.fm_common import FmError

payments_bp = Blueprint("fm_payments", __name__, url_prefix="/api/payments")


def _error(exc):
    db.session.rollback()
    return jsonify({"error": exc.message}), exc.status


@payments_bp.route("/orders/<order_ref>", methods=["GET"])
def order_info(order_ref):
    try:
        order = gateway.get_order(order_ref)
    except FmError as exc:
        return _error(exc)
    return jsonify({
        "orderRef": order.order_ref, "amount": float(order.amount), "currency": order.currency,
        "status": order.status, "description": order.description, "purpose": order.purpose,
        "customerName": order.customer_name, "returnUrl": order.return_url,
        "failureReason": order.failure_reason, "testMode": True,
    })


@payments_bp.route("/simulate/<order_ref>", methods=["POST"])
def simulate(order_ref):
    data = request.get_json(silent=True) or {}
    outcome = "success" if data.get("outcome") == "success" else "failure"
    method = (data.get("method") or "upi")[:10]
    try:
        result = gateway.simulate_checkout(order_ref, outcome, method)
    except FmError as exc:
        return _error(exc)
    return jsonify(result), 200 if result.get("ok") else 402


@payments_bp.route("/verify", methods=["POST"])
def verify():
    data = request.get_json(silent=True) or {}
    try:
        order = gateway.verify_and_capture(data.get("orderRef") or "", data.get("paymentId") or "",
                                           data.get("signature") or "")
    except FmError as exc:
        return _error(exc)
    return jsonify({"status": order.status, "returnUrl": order.return_url})


@payments_bp.route("/webhook", methods=["POST"])
def webhook():
    try:
        result = gateway.handle_webhook(request.get_data(), request.headers.get("X-Simulated-Signature"))
    except FmError as exc:
        return _error(exc)
    return jsonify(result)
