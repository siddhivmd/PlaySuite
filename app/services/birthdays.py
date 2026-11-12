"""Kids' birthdays: the Events page's month list, and the WhatsApp wish sent
ahead of each one.

Which kids a zone sees is the same rule as its Customers list
(blueprints.customers.list_customers): the families who have checked in at
that zone. Only kids with a date of birth on file have a birthday to show.

The wish goes out ``SystemConfig.birthday_days_ahead`` days (15 by default)
before the day, once per kid per birthday: ``BirthdayNotice`` has a unique
(child, year) key, and the row is written before the send, so two runs at
once -- or a run repeated after a crash -- can never message a parent twice.
The message is a Meta-approved template (Marketing category: it invites a
party booking), with three body variables:

    {{1}} the kid's name, {{2}} the zone's contact number, {{3}} its address
    or address.

Sent once a day, from 10:00 IST, by ``flask run-scheduled``.
"""
import logging
from datetime import date, datetime, timedelta

from flask import current_app
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import AppSetting, BirthdayNotice, CheckinSession, Child, Customer, SystemConfig
from . import notifications

logger = logging.getLogger(__name__)

IST_OFFSET = timedelta(hours=5, minutes=30)
SEND_FROM_IST_HOUR = 10
LAST_RUN_KEY = "birthdays_last_run"


def ist_today(now=None):
    return ((now or datetime.utcnow()) + IST_OFFSET).date()


def next_birthday(dob, today):
    """The next time ``dob`` comes round, today included. A 29 February
    birthday is kept on the 28th in a year that has no 29th."""
    for year in (today.year, today.year + 1):
        try:
            day = dob.replace(year=year)
        except ValueError:
            day = date(year, 2, 28)
        if day >= today:
            return day
    return None


def kids_query(firm_id):
    """Kids with a DOB whose family has been to this zone (every zone when
    ``firm_id`` is None, a super admin with no zone picked)."""
    query = Child.query.filter(Child.dob.isnot(None))
    if firm_id is not None:
        query = query.filter(
            Child.parent_id.in_(
                db.session.query(CheckinSession.customer_id).filter(CheckinSession.firm_id == firm_id)
            )
        )
    return query


def birthday_rows(firm_id, month=None, today=None):
    """The Birthday Party list: every kid (or those born in ``month``),
    ordered by the day of the year their birthday falls on."""
    today = today or ist_today()
    query = kids_query(firm_id)
    kids = query.all()
    if month:
        kids = [k for k in kids if k.dob.month == month]
    parents = {
        c.id: c for c in Customer.query.filter(Customer.id.in_({k.parent_id for k in kids} or {0})).all()
    }
    rows = []
    for kid in kids:
        upcoming = next_birthday(kid.dob, today)
        parent = parents.get(kid.parent_id)
        rows.append({
            "childId": kid.id,
            "childName": kid.name,
            "dob": kid.dob.strftime("%Y-%m-%d"),
            "gender": kid.gender or "",
            "turns": upcoming.year - kid.dob.year if upcoming else None,
            "nextBirthday": upcoming.strftime("%Y-%m-%d") if upcoming else None,
            "daysToGo": (upcoming - today).days if upcoming else None,
            "parentName": parent.to_dict()["name"] if parent else "",
            "phone": parent.phone if parent else "",
            "altPhone": (parent.alt_phone or None) if parent else None,
        })
    rows.sort(key=lambda r: (r["dob"][5:], r["childName"].lower()))
    return rows


# ---------------------------------------------------------------- the wish

def send_wish(phone, child_name, config):
    template = (config.birthday_template or "").strip() or "birthday_wish"
    return notifications.send_whatsapp_template(
        phone, template,
        params=[child_name, config.birthday_contact or "-", config.birthday_website or "-"],
    )


def due(now=None):
    """Whether today's wishes are still to be sent: once a day, from 10:00 IST."""
    now = now or datetime.utcnow()
    local = now + IST_OFFSET
    if local.hour < SEND_FROM_IST_HOUR:
        return False
    row = db.session.get(AppSetting, LAST_RUN_KEY)
    return not row or row.value != local.date().isoformat()


def run(now=None, force=False):
    """Sends every wish that is due, in every zone that has them switched on.
    Returns how many were sent."""
    now = now or datetime.utcnow()
    if not force and not due(now):
        return 0
    today = ist_today(now)
    sent = 0
    for config in SystemConfig.query.filter(SystemConfig.birthday_messages.is_(True)).all():
        horizon = today + timedelta(days=max(0, config.birthday_days_ahead or 0))
        for kid in kids_query(config.firm_id).all():
            upcoming = next_birthday(kid.dob, today)
            if upcoming is None or upcoming > horizon:
                continue
            parent = db.session.get(Customer, kid.parent_id)
            phone = (parent.phone if parent else "").strip()
            if not phone:
                continue
            notice = BirthdayNotice(
                firm_id=config.firm_id, child_id=kid.id, birthday_year=upcoming.year,
                child_name=kid.name, phone=phone, birthday=upcoming,
            )
            db.session.add(notice)
            try:
                # Claimed before the send: a second run (or another zone the
                # same family visits) finds the row and skips the kid.
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                continue
            message_id = send_wish(phone, kid.name, config)
            if message_id:
                notice.message_id = message_id
                notice.sent = True
                db.session.commit()
                sent += 1
            else:
                # Not sent (WhatsApp not set up, the monthly limit, Meta said
                # no): let tomorrow's run try again rather than marking the
                # birthday done.
                db.session.delete(notice)
                db.session.commit()
    row = db.session.get(AppSetting, LAST_RUN_KEY)
    if row is None:
        row = AppSetting(key=LAST_RUN_KEY, value="")
        db.session.add(row)
    row.value = (now + IST_OFFSET).date().isoformat()
    db.session.commit()
    if sent:
        current_app.logger.info("Sent %s birthday wishes", sent)
    return sent
