"""One-off migration for multi-firm (three branches).

Most of this happens automatically. Importing ``create_app`` runs, in order:

1. ``app._ensure_schema`` — adds the nullable ``firm_id`` columns and creates
   the new ``firms`` table.
2. ``app._ensure_firms`` — seeds the three zones, attributes every existing
   session/invoice/cancellation/pricing row to the first of them
   (**Funkey Monkey**), points pre-existing managers and staff at it,
   clears it on super admins (NULL = every zone), and gives each zone a pricing
   row copied from the first zone's prices.

So the app self-heals on a plain deploy and this script is not a prerequisite
for it working. What it adds is the part ``_ensure_schema`` deliberately
refuses to do:

* the composite ``(firm_id, ...)`` indexes every scoped read now depends on —
  without them the per-firm lists and "today" analytics are full scans;
* tightening ``firm_id`` to ``NOT NULL`` now that it is populated, so a future
  code path can't insert an unattributed row;
* foreign keys from each ``firm_id`` to ``firms.id``.

Every statement is wrapped so it's safe to re-run — an already-applied change
is skipped rather than aborting the run. The NOT NULL statements are
self-guarding: if any row somehow still has a NULL ``firm_id``, MySQL rejects
the change and the script reports it instead of destroying data.

MySQL syntax. Run once from the project root:

    python scripts/migrate_multi_firm.py
"""
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.extensions import db
from app.models import CheckinSession, Firm, SystemConfig

# ---- Indexes: every scoped read leads with firm_id, so every index does too ----
INDEX_STATEMENTS = [
    "CREATE INDEX ix_checkins_firm_checkin_time ON checkin_sessions (firm_id, check_in_time)",
    "CREATE INDEX ix_checkins_firm_status ON checkin_sessions (firm_id, status)",
    "CREATE INDEX ix_checkins_firm_bill_number ON checkin_sessions (firm_id, bill_number)",
    "CREATE INDEX ix_checkins_firm_created_by ON checkin_sessions (firm_id, created_by_id)",
    "CREATE INDEX ix_cancellations_firm_cancelled_at ON cancellations (firm_id, cancelled_at)",
    "CREATE INDEX ix_invoices_firm_created_at ON invoices (firm_id, created_at)",
    # One pricing row per zone, enforced by the database and not just by
    # services.defaults.get_or_create_system_config.
    "CREATE UNIQUE INDEX uq_system_config_firm ON system_config (firm_id)",
]

# ---- Tighten the backfilled columns. Fails safely while any row is NULL. ----
NOT_NULL_STATEMENTS = [
    "ALTER TABLE checkin_sessions MODIFY firm_id INT NOT NULL",
    "ALTER TABLE invoices MODIFY firm_id INT NOT NULL",
    "ALTER TABLE cancellations MODIFY firm_id INT NOT NULL",
    "ALTER TABLE system_config MODIFY firm_id INT NOT NULL",
    # admin_users.firm_id stays nullable on purpose — NULL is what marks a
    # super admin as belonging to every zone.
]

FK_STATEMENTS = [
    "ALTER TABLE admin_users ADD CONSTRAINT fk_admin_users_firm "
    "FOREIGN KEY (firm_id) REFERENCES firms (id)",
    "ALTER TABLE checkin_sessions ADD CONSTRAINT fk_checkins_firm "
    "FOREIGN KEY (firm_id) REFERENCES firms (id)",
    "ALTER TABLE invoices ADD CONSTRAINT fk_invoices_firm "
    "FOREIGN KEY (firm_id) REFERENCES firms (id)",
    "ALTER TABLE cancellations ADD CONSTRAINT fk_cancellations_firm "
    "FOREIGN KEY (firm_id) REFERENCES firms (id)",
    "ALTER TABLE system_config ADD CONSTRAINT fk_system_config_firm "
    "FOREIGN KEY (firm_id) REFERENCES firms (id)",
]


def _run_all(conn, statements, heading):
    print(f"\n--- {heading} ---")
    for stmt in statements:
        try:
            conn.execute(text(stmt))
            conn.commit()
            print(f"[ok]   {stmt[:88]}")
        except Exception as exc:
            conn.rollback()
            print(f"[skip] {stmt[:88]}\n         -> {str(exc).splitlines()[0]}")


def _report_duplicate_pricing():
    """Names the extra pricing rows, rather than letting the unique index fail
    with a bare "Duplicate entry" the operator then has to go and decode.

    A database from the single-row era can hold more than one ``system_config``
    row, and the backfill attributes every unattributed one to the first firm.
    Only the lowest id was ever read (``SystemConfig.query.get(1)``), so that is
    the row holding the live prices and the others are inert -- but deleting
    pricing rows is not something a migration should do behind your back.
    """
    rows = SystemConfig.query.order_by(SystemConfig.firm_id, SystemConfig.id).all()
    by_firm = {}
    for row in rows:
        by_firm.setdefault(row.firm_id, []).append(row)

    extras = {firm_id: rs for firm_id, rs in by_firm.items() if len(rs) > 1}
    if not extras:
        return

    print("\n[warn] More than one pricing row for a branch. The unique index")
    print("       below will be skipped until this is resolved.")
    for firm_id, rs in extras.items():
        keep, drop = rs[0], rs[1:]
        firm = db.session.get(Firm, firm_id)
        print(f"\n  {firm.code if firm else firm_id}:")
        print(
            f"    keep   id={keep.id}  30m={keep.plan_30_price} "
            f"60m={keep.plan_60_price} ext={keep.extension_price}   <- live prices"
        )
        for row in drop:
            print(
                f"    unused id={row.id}  30m={row.plan_30_price} "
                f"60m={row.plan_60_price} ext={row.extension_price}"
            )
        ids = ", ".join(str(r.id) for r in drop)
        print(f"    Once you have checked those figures:  DELETE FROM system_config WHERE id IN ({ids});")
        print("    Then re-run this script to add the unique index.")


def _release_orm_locks():
    """Ends the ORM session's transaction before any DDL runs.

    The reporting queries above go through ``db.session``, and in MySQL an open
    transaction holds a *shared metadata lock* on every table it read. The DDL
    below runs on a separate connection and needs an exclusive metadata lock on
    those same tables -- so without this the script waits on a lock it is itself
    holding, and MySQL's default ``lock_wait_timeout`` is a year. It hung on
    CREATE INDEX rather than failing.
    """
    db.session.commit()
    db.session.close()
    db.session.remove()


def _fail_fast_on_locks(conn):
    """Ten seconds instead of a year.

    With the session closed above there should be nothing left to wait on, but a
    live gunicorn worker mid-request can hold the same lock. Better to report a
    clear failure on one statement than to hang the whole migration. MySQL-only;
    ignored elsewhere.
    """
    try:
        conn.execute(text("SET SESSION lock_wait_timeout = 10"))
        conn.commit()
    except Exception:
        conn.rollback()


def run():
    app = create_app()
    with app.app_context():
        # create_app has already added the columns, created the firms table,
        # seeded the zones and backfilled. Report what that left us with, so a
        # surprising number is visible before the irreversible parts run.
        firms = Firm.query.order_by(Firm.id).all()
        print("Branches:")
        for firm in firms:
            owned = CheckinSession.query.filter_by(firm_id=firm.id).count()
            print(f"  [{firm.id}] {firm.code}  {firm.name}  — {owned} check-in(s)")

        unattributed = CheckinSession.query.filter(CheckinSession.firm_id.is_(None)).count()
        if unattributed:
            print(
                f"\n[warn] {unattributed} check-in(s) still have no branch. "
                "The NOT NULL step below will be skipped until that is resolved."
            )

        _report_duplicate_pricing()

        # Must happen before the DDL below -- see the docstring.
        _release_orm_locks()

        with db.engine.connect() as conn:
            _fail_fast_on_locks(conn)
            _run_all(conn, INDEX_STATEMENTS, "Indexes")
            _run_all(conn, NOT_NULL_STATEMENTS, "Tighten firm_id to NOT NULL")
            _run_all(conn, FK_STATEMENTS, "Foreign keys")

        print("\n[done] Multi-firm migration complete.")


if __name__ == "__main__":
    run()
