"""Customer notifications for the Funkey Monkey modules.

One call, ``notify(event, ...)``, regardless of channel. Each channel picks a
provider from configuration:

* WhatsApp — ``mock`` unless ``NOTIFY_WHATSAPP_LIVE=true`` *and* the existing
  WhatsApp Cloud API credentials are set. New message types need Meta-approved
  templates before they can go live, so the demo runs on ``mock``.
* Email — SMTP when ``SMTP_HOST`` is set, otherwise ``mock``.

Every message, sent or simulated, is written to ``notification_log`` so the
demo can show exactly what the parent would have received. Sending never
raises: a notification failing must not fail the booking or sale behind it.
"""
import smtplib
from email.message import EmailMessage

from flask import current_app

from ..extensions import db
from ..fm_models import NotificationLog

TEMPLATES = {
    "party_request_received": (
        "We have received your party request",
        "Hello {name}, thank you for your party request {number} for {child} on {date}. Our party team will "
        "check availability and get back to you shortly.",
    ),
    "party_request_confirmed": (
        "Your party is confirmed - please pay the deposit",
        "Hello {name}, good news: {child}'s party is booked for {date}, {time}. Please pay the deposit of "
        "{deposit} here to confirm it: {link}",
    ),
    "party_request_declined": (
        "About your party request",
        "Hello {name}, we are sorry, we could not book your party on {date}: {reason}. Please call us and "
        "we will gladly find another date.",
    ),
    "membership_confirmation": (
        "Your Funkey Monkey membership",
        "Hello {name}, {child}'s {plan} membership is active until {until}. Just give your mobile number "
        "at the counter on each visit. We look forward to seeing you.",
    ),
    "membership_expiring": (
        "Your Funkey Monkey membership ends soon",
        "Hello {name}, {child}'s {plan} membership ends on {until}. Renew it at the counter on your next "
        "visit to keep playing free.",
    ),
    "ticket_confirmation": (
        "Your Funkey Monkey play tickets",
        "Hello {name}, your play tickets are ready: {tickets}. Play time has started. "
        "We have received your payment of {amount}. We hope you enjoy your visit.",
    ),
    "waiver_signed": (
        "Funkey Monkey safety waiver received",
        "Hello {name}, thank you for signing the Funkey Monkey safety waiver (version {version}) "
        "for {children}. It is valid until {expires}.",
    ),
    "network_pass_confirmation": (
        "Your Funkey Monkey network pass",
        "Hello {name}, your {pass_name} is ready: {tickets}. It can be used at any Funkey Monkey centre until "
        "{until}. Show the ticket or give your mobile number at the entrance. We have received your payment of "
        "{amount}.",
    ),
    "party_confirmed": (
        "Your Funkey Monkey party booking is confirmed",
        # {balance_line}: "Paid …, balance … payable at the venue." or, once
        # nothing is owed, "paid in full" (party_booking._notify_paid).
        "Hello {name}, {child}'s party is booked for {date} at {time} in the {room}. "
        "Your booking number is {number}. {balance_line}",
    ),
    "party_payment_receipt": (
        "Payment received — Funkey Monkey",
        "Hello {name}, thank you for your payment. We have received {amount} for booking {number}. "
        "{balance_line}",
    ),
    "party_reminder": (
        "Party reminder — Funkey Monkey",
        "Hello {name}, this is a reminder that {child}'s party is on {date} at {time}. "
        "We look forward to seeing you.",
    ),
    "party_cancelled": (
        "Your Funkey Monkey booking has been cancelled",
        "Hello {name}, your booking {number} for {date} has been cancelled. {refund_line}",
    ),
    "refund_processed": (
        "Refund processed — Funkey Monkey",
        # {method} is "cash", "UPI", "original payment method" or a split such
        # as "UPI (₹200) and cash (₹300)", so it follows a label, not "your".
        "Hello {name}, a refund of {amount} for {number} has been processed. Refund method: {method}.",
    ),
    "pos_receipt": (
        "Your Funkey Monkey receipt",
        "Hello {name}, thank you for your purchase ({number}). The total amount is {amount}.",
    ),
    "tab_reminder": (
        "Café bill reminder — Funkey Monkey",
        "Hello {name}, this is a friendly reminder that {amount} is still due for café orders "
        "placed since {since} ({orders}). Please pay at the counter on your next visit. Thank you.",
    ),
}


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def render(event, **params):
    subject, body = TEMPLATES.get(event, (event.replace("_", " ").title(), "{message}"))
    return subject, body.format_map(_SafeDict(params))


def _whatsapp_live():
    cfg = current_app.config
    return (str(cfg.get("NOTIFY_WHATSAPP_LIVE", "")).lower() == "true"
            and cfg.get("WHATSAPP_TOKEN") and cfg.get("WHATSAPP_PHONE_NUMBER_ID"))


def _send_email(to, subject, body):
    cfg = current_app.config
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.get("SMTP_FROM") or cfg.get("SMTP_USER") or "noreply@funkeymonkey.example"
    msg["To"] = to
    msg.set_content(body)
    port = int(cfg.get("SMTP_PORT") or 587)
    with smtplib.SMTP(cfg["SMTP_HOST"], port, timeout=10) as server:
        if port != 25:
            server.starttls()
        if cfg.get("SMTP_USER"):
            server.login(cfg["SMTP_USER"], cfg.get("SMTP_PASSWORD") or "")
        server.send_message(msg)


def notify(event, *, firm_id=None, phone=None, email=None, related_type=None, related_id=None,
           commit=False, **params):
    """Sends (or simulates) ``event`` to whichever of phone/email is given.
    Returns the log rows. Never raises."""
    subject, body = render(event, **params)
    rows = []
    if phone:
        provider, status, error = "mock", "simulated", None
        if _whatsapp_live():
            # Live sends of new message types need approved templates; until
            # those exist the attempt is recorded rather than half-sent.
            provider, status, error = "whatsapp", "failed", "There is no approved WhatsApp template for this message yet."
        rows.append(NotificationLog(
            firm_id=firm_id, channel="whatsapp", provider=provider, event=event, recipient=phone,
            subject=subject, body=body, status=status, error=error,
            related_type=related_type, related_id=related_id,
        ))
    if email:
        provider, status, error = "mock", "simulated", None
        if current_app.config.get("SMTP_HOST"):
            provider = "smtp"
            try:
                _send_email(email, subject, body)
                status = "sent"
            except Exception as exc:  # noqa: BLE001 — never fail the caller
                status, error = "failed", str(exc)[:300]
        rows.append(NotificationLog(
            firm_id=firm_id, channel="email", provider=provider, event=event, recipient=email,
            subject=subject, body=body, status=status, error=error,
            related_type=related_type, related_id=related_id,
        ))
    try:
        for row in rows:
            db.session.add(row)
        if commit:
            db.session.commit()
    except Exception as exc:  # noqa: BLE001
        current_app.logger.warning("Notification log failed: %s", exc)
    return rows
