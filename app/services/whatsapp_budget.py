"""The monthly cap on what WhatsApp messages may cost, across every branch.

Meta bills per message and offers no hard limit of its own, so the server
counts what it sends (models.WhatsAppMessage) and stops once this calendar
month's (IST) estimated spend would pass the cap. Everything stops at the cap,
manual "Send on WhatsApp" included — the Admin raises the cap in Settings if
more is needed.

The spend is an estimate: messages sent x the per-message price in config
(WHATSAPP_PRICE_PER_MESSAGE). Meta's own invoice is the real figure.
"""
from datetime import datetime, timedelta

from flask import current_app

from ..extensions import db
from ..models import AppSetting, WhatsAppMessage

CAP_KEY = "whatsapp_monthly_cap"
IST_OFFSET = timedelta(hours=5, minutes=30)

LIMIT_REACHED_ERROR = (
    "This month's WhatsApp limit has been reached, so no more messages will be sent until next month. "
    "The Admin can raise the limit in Settings."
)


def price_per_message():
    return float(current_app.config.get("WHATSAPP_PRICE_PER_MESSAGE", 0.145))


def monthly_cap():
    """The cap in rupees: the Admin's setting, else the configured default."""
    row = db.session.get(AppSetting, CAP_KEY)
    if row is not None:
        try:
            return max(0, int(row.value))
        except (TypeError, ValueError):
            pass
    return int(current_app.config.get("WHATSAPP_MONTHLY_CAP", 1000))


def set_monthly_cap(rupees):
    row = db.session.get(AppSetting, CAP_KEY)
    if row is None:
        row = AppSetting(key=CAP_KEY, value=str(rupees))
        db.session.add(row)
    else:
        row.value = str(rupees)


def month_start_utc(now=None):
    """The start of the current calendar month in IST, as a UTC datetime."""
    now = now or datetime.utcnow()
    ist = now + IST_OFFSET
    return ist.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - IST_OFFSET


def messages_this_month(now=None):
    return WhatsAppMessage.query.filter(WhatsAppMessage.sent_at >= month_start_utc(now)).count()


def can_send(now=None):
    """Whether one more message stays within this month's cap."""
    return (messages_this_month(now) + 1) * price_per_message() <= monthly_cap() + 1e-9


def record(template, message_id):
    """Counts a message Meta accepted. In the caller's session: every caller
    commits after a successful send."""
    db.session.add(WhatsAppMessage(template=template, message_id=message_id))


def usage(now=None):
    sent = messages_this_month(now)
    price = price_per_message()
    cap = monthly_cap()
    spend = round(sent * price, 2)
    ist_month = (now or datetime.utcnow()) + IST_OFFSET
    return {
        "month": ist_month.strftime("%Y-%m"),
        "messagesSent": sent,
        "pricePerMessage": price,
        "estimatedSpend": spend,
        "monthlyCap": cap,
        "percentUsed": round(spend * 100 / cap, 1) if cap else 100.0,
        "limitReached": not can_send(now),
    }
