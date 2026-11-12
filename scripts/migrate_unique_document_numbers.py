"""Make bill, invoice and refund numbers unique per branch — in the database.

The generators pick a millisecond stamp, ask whether it is taken, and insert.
Nothing holds the number between the asking and the inserting, so two
simultaneous check-ins can settle on the same one. Reproduced at 40 concurrent
check-ins in `tests/load/test_concurrency.py`; on MySQL, where writes genuinely
overlap rather than being serialised by a database-wide lock, it is easier to
hit, not harder.

Application code cannot close that window on its own — only the database can
arbitrate between two transactions. This adds the three unique indexes that let
it, and the application retries on the resulting IntegrityError.

Run it once, on the VPS, before deploying the code that expects the indexes:

    cd /var/www/funkeymonkey
    source venv/bin/activate
    python scripts/migrate_unique_document_numbers.py            # report only
    python scripts/migrate_unique_document_numbers.py --apply    # repair + index

Reporting is the default because the repair rewrites document numbers that have
already been printed on receipts. Read what it plans to do before letting it.

Existing duplicates are repaired first — the index cannot be created while they
are there. The *oldest* row of each colliding set keeps its number, on the
grounds that its receipt is likelier to have been handed over; the others are
re-stamped from the same series. Empty bill numbers, which predate the column
being populated, are filled the same way.
"""
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if not os.environ.get("DATABASE_URL") and not os.environ.get("USE_SQLITE"):
    # Nothing to force here: on the VPS the .env is the production database and
    # that is the intended target. Said out loud so it is never a surprise.
    print("Using the database configured in .env (production, on the VPS).")

from app import create_app  # noqa: E402
from app.config import config_by_name  # noqa: E402
from app.extensions import db  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

# (table, column, prefix, index name)
SERIES = [
    ("checkin_sessions", "bill_number", "RCPT", "uq_checkins_firm_bill_number"),
    ("invoices", "invoice_number", "INV", "uq_invoices_firm_invoice_number"),
    ("cancellations", "refund_number", "RFND", "uq_cancellations_firm_refund_number"),
]


def firm_codes(conn):
    return {row[0]: row[1] for row in conn.execute(text("SELECT id, code FROM firms"))}


def find_duplicates(conn, table, column):
    """Rows sharing a (firm_id, number), newest first — the ones to re-stamp."""
    rows = conn.execute(text(
        f"SELECT firm_id, {column}, COUNT(*) AS n FROM {table} "
        f"WHERE {column} IS NOT NULL AND {column} <> '' "
        f"GROUP BY firm_id, {column} HAVING COUNT(*) > 1"
    )).fetchall()
    out = []
    for firm_id, number, _count in rows:
        ids = [r[0] for r in conn.execute(text(
            f"SELECT id FROM {table} WHERE firm_id = :f AND {column} = :n ORDER BY id"
        ), {"f": firm_id, "n": number})]
        out.append((firm_id, number, ids[1:]))   # the first keeps it
    return out


def find_blanks(conn, table, column):
    return [(r[0], r[1]) for r in conn.execute(text(
        f"SELECT id, firm_id FROM {table} WHERE {column} IS NULL OR {column} = ''"
    ))] if column == "bill_number" else []


def next_free(conn, table, column, firm_id, prefix, code, seed):
    """The next unused number in this firm's series, starting from `seed`."""
    stamp = seed
    while True:
        candidate = f"{prefix}-{code}-{stamp}"
        taken = conn.execute(text(
            f"SELECT 1 FROM {table} WHERE firm_id = :f AND {column} = :n LIMIT 1"
        ), {"f": firm_id, "n": candidate}).first()
        if not taken:
            return candidate
        stamp += 1


def index_exists(inspector, table, name):
    try:
        return any(ix["name"] == name for ix in inspector.get_indexes(table))
    except Exception:                                          # noqa: BLE001
        return False


def main():
    apply_changes = "--apply" in sys.argv
    app = create_app(config_by_name.get(os.environ.get("APP_ENV", "production")))

    with app.app_context():
        inspector = inspect(db.engine)
        tables = set(inspector.get_table_names())
        with db.engine.begin() as conn:
            codes = firm_codes(conn)
            planned = 0

            for table, column, prefix, index_name in SERIES:
                if table not in tables:
                    print(f"- {table}: not present, skipping")
                    continue
                if column not in {c["name"] for c in inspector.get_columns(table)}:
                    print(f"- {table}.{column}: column not present, skipping")
                    continue

                print(f"\n{table}.{column}")
                # Seeded from the clock so a re-stamped number sits in the same range
                # as the rest of the series, instead of reading as "RCPT-FKM-3" beside
                # a column of millisecond stamps.
                seed = int(datetime.utcnow().timestamp() * 1000)
                for firm_id, number, ids in find_duplicates(conn, table, column):
                    code = codes.get(firm_id, "UNK")
                    print(f"  duplicate {number!r} on {len(ids) + 1} rows "
                          f"(zone {firm_id}); re-stamping ids {ids}")
                    planned += len(ids)
                    if apply_changes:
                        for row_id in ids:
                            replacement = next_free(conn, table, column, firm_id,
                                                    prefix, code, seed)
                            conn.execute(text(
                                f"UPDATE {table} SET {column} = :n WHERE id = :i"
                            ), {"n": replacement, "i": row_id})
                            print(f"    id {row_id} -> {replacement}")
                            seed += 1

                for row_id, firm_id in find_blanks(conn, table, column):
                    code = codes.get(firm_id, "UNK")
                    print(f"  blank {column} on id {row_id} (zone {firm_id})")
                    planned += 1
                    if apply_changes:
                        replacement = next_free(conn, table, column, firm_id,
                                                prefix, code, seed)
                        conn.execute(text(
                            f"UPDATE {table} SET {column} = :n WHERE id = :i"
                        ), {"n": replacement, "i": row_id})
                        print(f"    id {row_id} -> {replacement}")
                        seed += 1

                if index_exists(inspector, table, index_name):
                    print(f"  index {index_name} already present")
                elif apply_changes:
                    conn.execute(text(
                        f"CREATE UNIQUE INDEX {index_name} ON {table} (firm_id, {column})"
                    ))
                    print(f"  created unique index {index_name}")
                else:
                    print(f"  would create unique index {index_name}")

            if not apply_changes:
                print(f"\nDry run. {planned} row(s) would be re-stamped, "
                      f"then the unique indexes created.")
                print("Re-run with --apply once you are happy with the plan.")
            else:
                print(f"\nDone. {planned} row(s) re-stamped; unique indexes in place.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
