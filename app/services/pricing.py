"""The price of a play pass at a moment: weekday, weekend or bank-holiday
price, then any happy hour -- worked out by the system, not the counter.

    price = price_for(ticket_type, firm_id)           # now
    price["unitPrice"], price["label"]                # 449.0, "Weekend price · Happy hour (20% off)"

* **Day type** (IST): a date in the holiday calendar (``Holiday``, every
  centre) is a holiday; Saturday and Sunday are the weekend; the rest are
  weekdays. A pass without a weekend or holiday price uses its weekday price.
* **Happy hours** (``HappyHour``, per centre): a percentage off during set
  hours on set days, for every pass or chosen ones. Not on bank holidays.
  When two overlap, the bigger discount wins.
* **On sale**: a pass with ``sale_days`` (e.g. Wednesday unlimited) is only
  sold on those days.
"""
import re
from datetime import date, datetime

from ..extensions import db
from ..fm_models import HappyHour, Holiday
from . import fm_common as fm

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
LABELS = {"weekday": "Weekday price", "weekend": "Weekend price", "holiday": "Bank holiday price"}


def now_ist():
    return datetime.utcnow() + fm.IST_OFFSET


def holiday_on(day):
    return Holiday.query.filter_by(day=day).first()


def day_type(day):
    if holiday_on(day) is not None:
        return "holiday"
    return "weekend" if day.weekday() >= 5 else "weekday"


def on_sale(ticket_type, day):
    days = ticket_type.sale_days or ""
    return not days or str(day.weekday()) in days


def sale_days_text(ticket_type):
    days = ticket_type.sale_days or ""
    return "Every day" if not days else ", ".join(DAY_NAMES[int(d)] for d in days)


def _base_price(ticket_type, kind):
    if kind == "holiday" and ticket_type.holiday_price is not None:
        return fm.money(ticket_type.holiday_price)
    if kind in ("weekend", "holiday") and ticket_type.weekend_price is not None:
        # A holiday with no holiday price is charged like a weekend.
        return fm.money(ticket_type.weekend_price)
    return fm.money(ticket_type.price)


def happy_hour_for(ticket_type, firm_id, moment):
    """The best happy hour running at ``moment`` (IST) for this pass, or None."""
    hhmm = moment.strftime("%H:%M")
    best = None
    for row in HappyHour.query.filter_by(firm_id=firm_id, active=True).all():
        if str(moment.weekday()) not in (row.days or ""):
            continue
        if not row.start_time <= hhmm < row.end_time:
            continue
        if row.ticket_type_ids and ticket_type.id not in row.ticket_type_ids:
            continue
        if best is None or row.percent > best.percent:
            best = row
    return best


def price_for(ticket_type, firm_id, moment=None):
    """``{unitPrice, basePrice, dayType, happyHour, label}`` for one child."""
    moment = moment or now_ist()
    kind = day_type(moment.date())
    base = _base_price(ticket_type, kind)
    happy = happy_hour_for(ticket_type, firm_id, moment) if kind != "holiday" else None
    unit = round(base * (100 - happy.percent) / 100, 2) if happy else base
    label = LABELS[kind]
    holiday = holiday_on(moment.date()) if kind == "holiday" else None
    if holiday is not None and holiday.name:
        label += f" ({holiday.name})"
    if happy:
        label += f" · {happy.name} ({happy.percent}% off)"
    return {"unitPrice": unit, "basePrice": base, "dayType": kind,
            "happyHour": {"name": happy.name, "percent": happy.percent} if happy else None, "label": label}


# ── Validation for the setup screens ────────────────────────────────────

def parse_days(value, label="days"):
    """[0..6] as the stored digits ("024"); empty list = every day."""
    if value in (None, ""):
        return ""
    if not isinstance(value, list) or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6
                                          for d in value):
        raise fm.FmError(f"Please choose the {label} from Monday to Sunday.")
    return "".join(str(d) for d in sorted(set(value)))


def parse_time(value, label):
    value = str(value or "").strip()
    if not TIME_RE.match(value):
        raise fm.FmError(f"Please enter the {label} as HH:MM (24-hour), for example 14:00.")
    return value


def apply_happy_hour(row, data, firm_id):
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 60:
        raise fm.FmError("Please give the happy hour a name of up to 60 characters.")
    days = parse_days(data.get("days"))
    if not days:
        raise fm.FmError("Please choose at least one day for the happy hour.")
    start, end = parse_time(data.get("startTime"), "start time"), parse_time(data.get("endTime"), "end time")
    if start >= end:
        raise fm.FmError("The happy hour must end after it starts.")
    percent = data.get("percent")
    if isinstance(percent, bool) or not isinstance(percent, int) or not 1 <= percent <= 90:
        raise fm.FmError("Please enter the discount as a whole percentage from 1 to 90.")
    ids = data.get("ticketTypeIds") or []
    if not isinstance(ids, list) or any(isinstance(i, bool) or not isinstance(i, int) for i in ids):
        raise fm.FmError("Please choose the passes from the list.")
    from ..fm_models import TicketType
    known = {t.id for t in TicketType.query.filter_by(firm_id=firm_id).all()}
    if any(i not in known for i in ids):
        raise fm.FmError("One of the chosen passes could not be found. Please refresh the page.")
    import json
    row.name, row.days, row.start_time, row.end_time, row.percent = name, days, start, end, percent
    row.ticket_type_ids_json = json.dumps(sorted(set(ids)))
    if "active" in data:
        row.active = bool(data["active"])
    return row


def add_holiday(value, name, by_name):
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise fm.FmError("Please enter the holiday date as YYYY-MM-DD.")
    if not date(2000, 1, 1) <= day <= date(2099, 12, 31):
        raise fm.FmError("Please choose a date between 2000 and 2099.")
    name = str(name or "").strip()[:80]
    if holiday_on(day) is not None:
        raise fm.FmError("This date is already in the holiday calendar.", 409)
    row = Holiday(day=day, name=name, created_by_name=by_name)
    db.session.add(row)
    return row
