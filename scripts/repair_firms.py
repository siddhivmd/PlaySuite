"""Rebuilds deleted rows in ``firms`` without disturbing anything else.

Why this can work at all: no foreign key to ``firms`` uses ON DELETE CASCADE
(see scripts/migrate_multi_firm.py), so deleting a firm cannot take its
check-ins, invoices or cancellations with it. Those rows are still there --
they are merely pointing at a firm id that no longer exists. Put the id back
and the books reappear exactly as they were.

Which id belonged to which zone is recoverable from the data itself: every
document number embeds the firm's code (RCPT-FKM-..., INV-FM2-..., RFND-FM3-...
-- see checkins._next_bill_number). So this reads the surviving rows, works out
firm_id -> code from the numbers already printed on real receipts, and rebuilds
each firm at the id its own records expect.

    python scripts/repair_firms.py              # read-only report, changes nothing
    python scripts/repair_firms.py --apply      # rebuild the firms

IMPORTANT -- this deliberately does NOT import create_app(). Building the app
runs app._ensure_firms, which re-seeds the three zones at *fresh* auto-increment
ids; doing that before the repair is what turns "the firms are missing" into
"the firms are back but every bill is orphaned". Connecting straight to the
configured database is the whole point.

What cannot be recovered here: a firm's ``address``, ``phone``, ``gstin`` and
``logo_filename``. Those were only ever in the deleted row, and nothing else in
the database carries a copy. They are printed on receipts, so re-enter them
afterwards (Super Admin, or PATCH /api/firms/<id>). The script reports them as
blank so it is obvious what still needs doing.
"""
import argparse
import re
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Safe to import: app.config only reads .env, it opens no connection and runs
# no bootstrap. Importing `app` itself would.
from app.config import BaseConfig  # noqa: E402
from app.services.defaults import SEED_FIRMS  # noqa: E402

SEED_NAMES = {seed["code"]: seed["name"] for seed in SEED_FIRMS}
# The order firms were originally seeded in, which is also the id order on an
# untouched install. Only used to *explain* an id, never to assign one.
SEED_ORDER = [seed["code"] for seed in SEED_FIRMS]

# Tables carrying a firm_id, and the column whose value embeds the firm code.
DOC_SOURCES = [
    ("checkin_sessions", "firm_id", "bill_number"),
    ("invoices", "firm_id", "invoice_number"),
    ("cancellations", "firm_id", "refund_number"),
]
# Tables that reference a firm but prove nothing about its code.
PLAIN_SOURCES = [
    ("system_config", "firm_id"),
    ("admin_users", "firm_id"),
    ("auth_tokens", "active_firm_id"),
]

DOC_NUMBER_RE = re.compile(r"^(?:RCPT|INV|RFND)-([A-Za-z0-9]{1,8})-")


def _tables(conn):
    return set(inspect(conn.engine).get_table_names())


def read_state(conn):
    """Everything the plan is built from, in one read-only pass."""
    tables = _tables(conn)

    firms = []
    if "firms" in tables:
        firms = [
            dict(row._mapping)
            for row in conn.execute(
                text("SELECT id, code, name, address, phone, gstin, active FROM firms ORDER BY id")
            )
        ]

    # firm_id -> {table: row count}
    references = {}
    # firm_id -> {code: how many documents say so}
    evidence = {}

    for table, column, number_column in DOC_SOURCES:
        if table not in tables:
            continue
        rows = conn.execute(
            text(f"SELECT {column} AS firm_id, {number_column} AS number "
                 f"FROM {table} WHERE {column} IS NOT NULL")
        )
        for row in rows:
            firm_id = row.firm_id
            references.setdefault(firm_id, {}).setdefault(table, 0)
            references[firm_id][table] += 1
            match = DOC_NUMBER_RE.match(row.number or "")
            if match:
                code = match.group(1).upper()
                evidence.setdefault(firm_id, {}).setdefault(code, 0)
                evidence[firm_id][code] += 1

    for table, column in PLAIN_SOURCES:
        if table not in tables:
            continue
        rows = conn.execute(
            text(f"SELECT {column} AS firm_id, COUNT(*) AS n FROM {table} "
                 f"WHERE {column} IS NOT NULL GROUP BY {column}")
        )
        for row in rows:
            references.setdefault(row.firm_id, {})[table] = row.n

    return {"tables": tables, "firms": firms, "references": references, "evidence": evidence}


def build_plan(state):
    """What has to happen, decided entirely from the surviving rows."""
    present_by_id = {f["id"]: f for f in state["firms"]}
    present_by_code = {f["code"]: f for f in state["firms"]}

    rebuild, unidentified, ambiguous = [], [], []

    for firm_id in sorted(state["references"]):
        if firm_id in present_by_id:
            continue  # this zone is fine

        codes = state["evidence"].get(firm_id, {})
        if not codes:
            # Referenced only by rows that carry no document number (a pricing
            # row, a staff account). Nothing proves which zone it was.
            unidentified.append(firm_id)
            continue
        if len(codes) > 1:
            ambiguous.append((firm_id, codes))
            continue

        code = next(iter(codes))
        rebuild.append({
            "id": firm_id,
            "code": code,
            "name": SEED_NAMES.get(code, code),
            "known_code": code in SEED_NAMES,
            "documents": codes[code],
            "references": state["references"][firm_id],
            # The app may already have re-seeded this code at a fresh id.
            "duplicate_at": present_by_code[code]["id"] if code in present_by_code else None,
        })

    return {"rebuild": rebuild, "unidentified": unidentified, "ambiguous": ambiguous}


def report(state, plan):
    print("=" * 72)
    print("FIRMS CURRENTLY IN THE DATABASE")
    print("=" * 72)
    if not state["firms"]:
        print("  (none -- the table is empty)")
    for firm in state["firms"]:
        referenced = sum(state["references"].get(firm["id"], {}).values())
        print(f"  id={firm['id']:<4} {firm['code']:<5} {firm['name']:<24} "
              f"active={bool(firm['active'])}  rows pointing here: {referenced}")

    print()
    print("=" * 72)
    print("ROWS STILL POINTING AT A MISSING FIRM")
    print("=" * 72)
    missing = [fid for fid in sorted(state["references"]) if fid not in {f["id"] for f in state["firms"]}]
    if not missing:
        print("  None. Every firm_id in the data resolves to a firm that exists.")
    for firm_id in missing:
        counts = state["references"][firm_id]
        detail = ", ".join(f"{table}={n}" for table, n in sorted(counts.items()))
        print(f"  firm_id={firm_id}:  {detail}")

    print()
    print("=" * 72)
    print("PLAN")
    print("=" * 72)
    if not plan["rebuild"] and not plan["unidentified"] and not plan["ambiguous"]:
        print("  Nothing to do.")
    for item in plan["rebuild"]:
        print(f"  Rebuild firm id={item['id']} as {item['code']} ({item['name']})")
        print(f"      evidence: {item['documents']} document number(s) "
              f"reading <TYPE>-{item['code']}-...")
        if not item["known_code"]:
            print(f"      NOTE: '{item['code']}' is not one of the seeded codes "
                  f"({', '.join(SEED_ORDER)}). Name will be set to the code itself.")
        if item["duplicate_at"] is not None:
            print(f"      NOTE: code {item['code']} already exists at id="
                  f"{item['duplicate_at']} -- the app re-seeded it after the delete.")
            print(f"            That row must be removed first (--apply handles it "
                  f"only if nothing references it).")
    for firm_id in plan["unidentified"]:
        print(f"  CANNOT IDENTIFY firm_id={firm_id}: it is referenced, but no bill, "
              f"invoice or refund number survives to say which zone it was.")
    for firm_id, codes in plan["ambiguous"]:
        print(f"  AMBIGUOUS firm_id={firm_id}: documents disagree -- {codes}")

    if plan["rebuild"]:
        print()
        print("  Not recoverable by this script (they existed only on the deleted row):")
        print("      address, phone, gstin, logo_filename")
        print("      -> re-enter them afterwards via PATCH /api/firms/<id>.")


def apply_plan(conn, state, plan):
    """Rebuilds the firms. Runs inside the caller's transaction."""
    done = []
    for item in plan["rebuild"]:
        # A code the app re-created at a new id has to go first: `code` is
        # unique, so the rebuild at the original id would collide with it.
        if item["duplicate_at"] is not None:
            dup_id = item["duplicate_at"]
            blocking = {t: n for t, n in state["references"].get(dup_id, {}).items() if n}
            # A pricing row is the one reference the app creates by itself
            # (_ensure_firm_configs) and the one this may clear: it holds
            # default prices for a zone that never traded, while the real
            # prices are on the original firm_id's own row.
            unexpected = {t: n for t, n in blocking.items() if t != "system_config"}
            if unexpected:
                raise SystemExit(
                    f"Refusing to touch the duplicate firm id={dup_id} ({item['code']}): "
                    f"real rows already reference it ({unexpected}). "
                    f"Re-run without --apply and resolve this by hand."
                )
            if blocking.get("system_config"):
                conn.execute(text("DELETE FROM system_config WHERE firm_id = :id"),
                             {"id": dup_id})
            conn.execute(text("DELETE FROM firms WHERE id = :id"), {"id": dup_id})

        conn.execute(
            text("INSERT INTO firms (id, code, name, address, phone, gstin, active) "
                 "VALUES (:id, :code, :name, '', '', '', 1)"),
            {"id": item["id"], "code": item["code"], "name": item["name"]},
        )
        done.append(item)
    return done


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true",
                        help="actually rebuild the firms (default is a read-only report)")
    parser.add_argument("--database-url", default=None,
                        help="override the configured database -- use it to rehearse "
                             "the repair against a restored dump before touching live")
    args = parser.parse_args()

    uri = args.database_url or BaseConfig.SQLALCHEMY_DATABASE_URI
    print(f"Database: {re.sub(r'//[^@]*@', '//***@', uri)}\n")

    engine = create_engine(uri, pool_pre_ping=True)
    with engine.connect() as conn:
        state = read_state(conn)
        if "firms" not in state["tables"]:
            raise SystemExit("No `firms` table in this database -- wrong database?")
        plan = build_plan(state)
        report(state, plan)

        if not args.apply:
            print()
            print("Read-only run -- nothing was changed. Re-run with --apply to rebuild.")
            return

        if not plan["rebuild"]:
            print("\nNothing to apply.")
            return

        # read_state's queries autobegan a transaction; end it so the write
        # below gets an explicit one of its own.
        conn.rollback()
        with conn.begin():
            done = apply_plan(conn, state, plan)

        print()
        print("=" * 72)
        print("APPLIED")
        print("=" * 72)
        for item in done:
            print(f"  Rebuilt firm id={item['id']} {item['code']} ({item['name']})")

        after = read_state(conn)
        still_missing = [
            fid for fid in sorted(after["references"])
            if fid not in {f["id"] for f in after["firms"]}
        ]
        print()
        print("  Orphaned firm_ids remaining:",
              still_missing if still_missing else "none")
        print()
        print("  NEXT: set each zone's address / phone / GSTIN again -- they are")
        print("        printed on every receipt and this script had nothing to")
        print("        restore them from.")


if __name__ == "__main__":
    main()
