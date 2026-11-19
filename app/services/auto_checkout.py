"""Checks out kids nobody checked out by hand.

The rule, as agreed with the client (2026-10-30): a kid still on the list an
hour (SystemConfig.auto_checkout_grace_minutes) after their play time ran out
-- 30 or 60 minutes, plus 30 if extended -- is checked out by the server.

* The bill is the plan price only. Nothing is charged for the hour over: the
  total is built from what the visit already carries, exactly as a check-out
  by hand builds it.
* The zone's return gift is given if it has one in stock (the client keeps a
  single kind for this), and the kid's package still allows one; otherwise
  the kid is checked out without a gift.
* The check-out time is the moment the grace hour ended, not when the job
  happened to run, so a late run records the same visit an on-time run would.

Run by ``flask run-scheduled`` from cron every few minutes. Safe to run as
often as anyone likes and from two places at once: each check-out goes
through services.visits.check_out, whose conditional UPDATE lets exactly one
caller win a visit; the other gets ALREADY_CHECKED_OUT and moves on.
"""
import logging
from datetime import datetime, timedelta

from ..extensions import db
from ..models import CheckinSession, Firm, GiftOption, SystemConfig
from . import packages, visits
from .features import new_features_enabled

logger = logging.getLogger(__name__)


def play_ends_at(checkin):
    minutes = (checkin.planned_duration or 0) + (30 if checkin.extended else 0)
    return checkin.check_in_time + timedelta(minutes=minutes)


def auto_gift(firm_id, checkin):
    """The gift to hand over on an automatic check-out, or None. The zone's
    active gift with the most left -- with one kind kept, simply that one.

    None where play starts at the sale: gifts are sold at the till then, not
    handed out free."""
    if not new_features_enabled(firm_id):
        return None
    from .fm_common import get_settings

    if get_settings(firm_id).play_starts_at_sale:
        return None
    if checkin.package_purchase_id and packages.gifts_left(checkin.package_purchase_id) == 0:
        return None
    option = (
        GiftOption.query
        .filter(GiftOption.firm_id == firm_id, GiftOption.active.is_(True), GiftOption.stock_quantity > 0)
        .order_by(GiftOption.stock_quantity.desc(), GiftOption.id)
        .first()
    )
    return option.name if option else None


def run(now=None):
    """Checks out every overdue kid in every zone that has this switched on.
    Where play starts at the sale (no gate) it is always on, with no grace:
    a visit nobody checked out ends when its play time does (there is no
    setting for it any more). Returns the visits it checked out."""
    from .fm_common import get_settings

    now = now or datetime.utcnow()
    done = []
    for config in SystemConfig.query.filter(SystemConfig.firm_id.isnot(None)).all():
        firm = db.session.get(Firm, config.firm_id)
        if firm is None:
            continue
        if get_settings(firm.id).play_starts_at_sale:
            grace = timedelta(0)
        elif config.auto_checkout:
            grace = timedelta(minutes=max(0, config.auto_checkout_grace_minutes or 0))
        else:
            continue
        # Coarse filter in SQL (no plan is longer than 90 minutes), exact one
        # below per visit.
        candidates = (
            CheckinSession.query
            .filter(
                CheckinSession.firm_id == firm.id,
                CheckinSession.status == "checked_in",
                CheckinSession.check_in_time <= now - grace - timedelta(minutes=30),
                # A ticket sold but never scanned in at the gate: the kid never
                # played, so there is nothing to check out (and no gift to give).
                # An unused ticket's session is closed when the ticket expires.
                ~CheckinSession.id.in_(visits.awaiting_gate_ids()),
            )
            .order_by(CheckinSession.check_in_time)
            .all()
        )
        for checkin in candidates:
            deadline = play_ends_at(checkin) + grace
            if deadline > now:
                continue
            gift = auto_gift(firm.id, checkin)
            try:
                visits.check_out(
                    checkin, firm,
                    return_gift=bool(gift), return_gift_name=gift, socks_taken=None,
                    at=deadline, tab_note="Auto check-out: the café tab was not collected",
                )
            except visits.VisitError as exc:
                # Checked out or cancelled by hand since the read: nothing to do.
                db.session.rollback()
                logger.info("Auto check-out skipped visit %s: %s", checkin.id, exc.error)
                continue
            CheckinSession.query.filter_by(id=checkin.id).update(
                {"auto_checked_out": True}, synchronize_session=False,
            )
            db.session.commit()
            done.append(checkin)
            logger.info("Auto checked out visit %s (%s)", checkin.id, checkin.bill_number)
    return done
