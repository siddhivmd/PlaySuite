"""Work that must not hold up the counter, run just after the request.

A WhatsApp receipt means building a PDF, uploading it to Meta and sending a
template -- seconds of waiting on someone else's servers. The checkout, sale or
cancellation it belongs to is already committed by then, so reception gets
their answer straight away and the message follows in a background thread with
its own app context and database session.

``WHATSAPP_SEND_IN_BACKGROUND = False`` (the tests) runs the job inline instead,
with the same guarantee: an error in it is logged, never raised to the caller.
"""
import logging
import threading

from flask import current_app

from ..extensions import db

logger = logging.getLogger(__name__)


def run_soon(job, *args):
    app = current_app._get_current_object()

    if not app.config.get("WHATSAPP_SEND_IN_BACKGROUND", True):
        try:
            job(*args)
        except Exception:  # noqa: BLE001 -- the action it follows has landed
            db.session.rollback()
            logger.exception("Background job %s failed", getattr(job, "__name__", job))
        return

    def work():
        with app.app_context():
            try:
                job(*args)
            except Exception:  # noqa: BLE001
                db.session.rollback()
                logger.exception("Background job %s failed", getattr(job, "__name__", job))
            finally:
                db.session.remove()

    threading.Thread(target=work, name=f"bg-{getattr(job, '__name__', 'job')}", daemon=True).start()
