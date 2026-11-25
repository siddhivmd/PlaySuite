"""The server's timed work, run by the app itself: automatic check-outs,
expired held entries, stale tablet requests and the gate's end-of-day close
of kids never scanned out every minute, and birthday wishes once a day (each
job's own module says what it does).

Started by the first request each worker process serves, so it works
however the app is run -- the dev server on a laptop, or gunicorn on the VPS
with any number of workers -- with no cron line to remember. Every job is
written to be safe run again, and from several processes at once (a
conditional UPDATE or a unique row decides who wins), so a worker each is
harmless. ``flask run-scheduled`` still runs one round by hand.

Off when ``SCHEDULER_ENABLED`` is False (the test suite, which drives the
jobs directly).
"""
import logging
import threading

from ..extensions import db

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 60

_started = False
_lock = threading.Lock()


def run_once():
    """One round of every job. Returns {job: result} for the CLI to print."""
    from ..blueprints.held_entries import purge_expired
    from . import auto_checkout, birthdays, checkin_requests, gate
    from . import invitations, memberships, party_booking
    from .leads.service import run_scheduled as leads_safety_check

    results = {}
    for label, job in (
        ("auto check-out", auto_checkout.run),
        ("held entries", purge_expired),
        ("tablet requests", checkin_requests.expire_stale),
        ("birthday wishes", birthdays.run),
        ("party holds", party_booking.run_scheduled),
        # Kids still "inside" from a previous day, never scanned out.
        ("gate end-of-day close", gate.close_previous_days),
        ("unused tickets", gate.expire_unused_tickets),
        # Families whose membership ends in a few days (once each).
        ("membership reminders", memberships.run_reminders),
        # Meta lead-form leads the webhook may have missed (every few minutes).
        ("meta leads", leads_safety_check),
        # Birthday invitation cards waiting to go on WhatsApp (live only).
        ("party invitations", invitations.send_queued),
    ):
        try:
            result = job()
            results[label] = len(result) if isinstance(result, list) else result
        except Exception:  # noqa: BLE001 -- one job failing never stops the others
            db.session.rollback()
            logger.exception("Scheduled job failed: %s", label)
            results[label] = "failed"
        finally:
            db.session.remove()
    return results


def _loop(app, stop):
    while not stop.wait(INTERVAL_SECONDS):
        with app.app_context():
            run_once()


def start_with_first_request(app):
    if not app.config.get("SCHEDULER_ENABLED", True):
        return

    @app.before_request
    def _start_scheduler():
        global _started
        if _started:
            return
        with _lock:
            if _started:
                return
            _started = True
        stop = threading.Event()
        threading.Thread(target=_loop, args=(app, stop), name="fkm-scheduler", daemon=True).start()
        logger.info("Scheduler started (every %ss)", INTERVAL_SECONDS)
