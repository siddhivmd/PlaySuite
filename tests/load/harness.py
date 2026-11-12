"""A seeded Kids Branch server, in-process, for load and concurrency testing.

Never points at production. Forces ``USE_SQLITE`` before ``app.config`` is
imported for the same reason ``tests/conftest.py`` does — that module builds
``SQLALCHEMY_DATABASE_URI`` at import time from the project ``.env``, which on a
developer machine points at the live MySQL.

Two caveats that matter when reading any number this produces:

* **SQLite, not MySQL.** Writes take a database-wide lock, so write throughput
  here is a floor, not a forecast. Read numbers are the meaningful ones.
* **Flask's threaded server, not gunicorn.** gunicorn is POSIX-only and this is
  a Windows machine. Absolute throughput will differ from the VPS; relative
  behaviour under rising concurrency still tells you where things bend.

What it *is* good for is correctness under concurrency, which does not depend on
either caveat: two requests racing for the same row race the same way.
"""
import logging
import os
import socket
import tempfile
import threading
import uuid
from pathlib import Path

os.environ["USE_SQLITE"] = "true"

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from werkzeug.security import generate_password_hash  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.config import BaseConfig  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AdminUser, Child, Customer, Firm  # noqa: E402

PASSWORD = "pw12345"

# A load run makes tens of thousands of requests; the access log is noise that
# also costs real time in the measurement.
logging.getLogger("werkzeug").setLevel(logging.ERROR)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_config(db_path):
    class LoadConfig(BaseConfig):
        TESTING = False
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        # Threaded server + file-backed SQLite: connections cross threads, and a
        # writer holds a database-wide lock. Without the timeout, every request
        # that arrives mid-write fails instantly with "database is locked" and
        # the run measures lock contention instead of the application.
        SQLALCHEMY_ENGINE_OPTIONS = {
            "connect_args": {"check_same_thread": False, "timeout": 30},
        }
        JWT_SECRET_KEY = "load-test-secret"

    return LoadConfig


class LoadServer:
    """A running server plus the ids the scenarios need to drive it."""

    def __init__(self, families=40):
        self.families = families
        self.db_path = Path(tempfile.mkdtemp(prefix="fkm-load-")) / "load.db"
        self.app = create_app(make_config(self.db_path))
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self._server = None
        self._thread = None
        self.firms = []
        self.customers = []          # [(customer_id, [child_id, ...]), ...]

    def seed(self):
        with self.app.app_context():
            # create_app already seeded the three zones and their pricing rows.
            self.firms = [f.id for f in Firm.query.order_by(Firm.id).all()]

            people = [("admin@load.test", "super_admin", None)]
            people += [(f"manager{i}@load.test", "manager", self.firms[i]) for i in range(len(self.firms))]
            people += [(f"staff{i}@load.test", "staff", self.firms[i % len(self.firms)]) for i in range(4)]
            for email, role, firm_id in people:
                db.session.add(AdminUser(
                    email=email,
                    password_hash=generate_password_hash(PASSWORD),
                    name=email.split("@")[0],
                    role=role,
                    active=True,
                    firm_id=firm_id,
                ))
            db.session.commit()

            for i in range(self.families):
                phone = f"9{i:09d}"
                customer = Customer(name=f"Parent {i}", phone=phone, email="", address="")
                db.session.add(customer)
                db.session.commit()
                kids = []
                for k in range(2):
                    child = Child(parent_id=customer.id, name=f"Kid {i}-{k}", gender="Male")
                    db.session.add(child)
                    db.session.commit()
                    kids.append(child.id)
                self.customers.append((customer.id, kids))
        return self

    def start(self):
        self._server = make_server("127.0.0.1", self.port, self.app, threaded=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
        if self._thread:
            self._thread.join(timeout=5)

    def fresh_family(self):
        """A customer nobody else in this run is touching, so a scenario's
        writes can't be confused with another's."""
        with self.app.app_context():
            phone = f"8{uuid.uuid4().int % 10**9:09d}"
            customer = Customer(name="Load Parent", phone=phone, email="", address="")
            db.session.add(customer)
            db.session.commit()
            child = Child(parent_id=customer.id, name="Load Kid", gender="Male")
            db.session.add(child)
            db.session.commit()
            return customer.id, child.id
