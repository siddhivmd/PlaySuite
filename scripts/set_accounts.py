"""Puts the agreed logins on a database, and makes them the only ones that can
sign in.

    Admin (every branch)          admin@funkeymonkey.in        Monkey@2026
    Manager, Funkey Monkey    manager@fkmfunkeymonkey.in   Monkey@2026
    Staff, Funkey Monkey      staff@fkmfunkeymonkey.in     Monkey@2026
    Manager, Second Test Branch         manager@fm2funkeymonkey.in  Monkey@2026
    Staff, Second Test Branch           staff@fm2funkeymonkey.in    Monkey@2026
    Manager, Third Test Branch     manager@fm3funkeymonkey.in   Monkey@2026
    Staff, Third Test Branch       staff@fm3funkeymonkey.in     Monkey@2026

    python scripts/set_accounts.py --database-url "mysql+pymysql://USER:PASS@HOST:3306/DBNAME"           # report only
    python scripts/set_accounts.py --database-url "mysql+pymysql://USER:PASS@HOST:3306/DBNAME" --apply   # do it

Meant for a database that `flask --app wsgi init-db` has already set up: the
tables and the three branches must exist. Nothing else is touched -- no
schema, no zones, no prices, no bookings.

Every other account -- another Admin, or a manager or staff login made in the
portal -- is removed, so that exactly these seven remain. An account that has
ever checked a kid in or processed a refund cannot be deleted without breaking
those records, so that one is deactivated instead: it can no longer sign in,
and its name stays on the bills it issued.

"Admin" is stored as the role `super_admin`. That is only the internal value the
permission checks look for; the portal and the app both display it as Admin.

The database is always named explicitly. On a developer machine .env points at
the live production database, and this script deletes accounts -- so it never
falls back to that.

Safe to re-run: an account that already matches is left as it is, apart from
its password being set again.
"""
import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ADMIN = {"email": "admin@funkeymonkey.in", "name": "Admin", "password": "Monkey@2026"}

# (firm code, role, email, display name, password). The name is what prints as
# "Served By" on a receipt; rename it in the portal once real people are known.
ZONE_ACCOUNTS = [
    ("FKM", "manager", "manager@fkmfunkeymonkey.in", "Manager", "Monkey@2026"),
    ("FKM", "staff", "staff@fkmfunkeymonkey.in", "Staff", "Monkey@2026"),
    ("FM2", "manager", "manager@fm2funkeymonkey.in", "Manager", "Monkey@2026"),
    ("FM2", "staff", "staff@fm2funkeymonkey.in", "Staff", "Monkey@2026"),
    ("FM3", "manager", "manager@fm3funkeymonkey.in", "Manager", "Monkey@2026"),
    ("FM3", "staff", "staff@fm3funkeymonkey.in", "Staff", "Monkey@2026"),
]

ADMIN_ROLE = "super_admin"


def masked(url):
    return make_url(url).render_as_string(hide_password=True)


def load_state(conn):
    tables = set(inspect(conn).get_table_names())
    missing = {"admin_users", "firms"} - tables
    if missing:
        raise SystemExit(
            f"This database has no {', '.join(sorted(missing))} table. "
            "Run `flask --app wsgi init-db` against it first."
        )
    firms = {r.code: r for r in conn.execute(text("SELECT id, code, name FROM firms"))}
    users = {
        r.email.lower(): r
        for r in conn.execute(text(
            "SELECT id, email, name, role, firm_id, active FROM admin_users"
        ))
    }
    return tables, firms, users


def references(conn, tables, user_id):
    """Rows that would be orphaned if this account were deleted."""
    counts = {}
    for table, column in (("checkin_sessions", "created_by_id"),
                          ("cancellations", "manager_id")):
        if table in tables:
            n = conn.execute(
                text(f"SELECT COUNT(*) FROM {table} WHERE {column} = :id"), {"id": user_id}
            ).scalar()
            if n:
                counts[table] = n
    return counts


def build_plan(conn, tables, firms, users):
    plan = []

    def upsert(email, name, role, firm, password):
        existing = users.get(email)
        firm_id = firm.id if firm else None
        where = firm.name if firm else "every branch"
        if existing is None:
            plan.append(("create", f"{email}  ({role_label(role)}, {where})",
                         {"email": email, "name": name, "role": role,
                          "firm_id": firm_id, "password": password}))
            return
        changes = []
        if existing.role != role:
            changes.append(f"role {role_label(existing.role)} -> {role_label(role)}")
        if existing.firm_id != firm_id:
            changes.append(f"zone -> {where}")
        if not existing.active:
            changes.append("reactivated")
        changes.append("password set")
        plan.append(("update", f"{email}  ({', '.join(changes)})",
                     {"id": existing.id, "role": role, "firm_id": firm_id,
                      "password": password}))

    upsert(ADMIN["email"], ADMIN["name"], ADMIN_ROLE, None, ADMIN["password"])

    for code, role, email, name, password in ZONE_ACCOUNTS:
        firm = firms.get(code)
        if firm is None:
            raise SystemExit(
                f"Branch {code} does not exist in this database. "
                "Run `flask --app wsgi init-db` against it first."
            )
        upsert(email, name, role, firm, password)

    # Nobody else. Named by role and zone in the plan, so an account the client
    # still relies on is recognisable before --apply.
    wanted = {ADMIN["email"]} | {email for _, _, email, _, _ in ZONE_ACCOUNTS}
    zone_names = {f.id: f.name for f in firms.values()}
    for email, user in sorted(users.items()):
        if email in wanted:
            continue
        who = f"{role_label(user.role)}, {zone_names.get(user.firm_id, 'every branch')}"
        refs = references(conn, tables, user.id)
        if refs:
            detail = ", ".join(f"{n} {t}" for t, n in refs.items())
            if user.active:
                plan.append(("deactivate",
                             f"{email}  ({who} -- kept for its records: {detail})",
                             {"id": user.id}))
        else:
            plan.append(("delete", f"{email}  ({who})", {"id": user.id}))

    return plan


def role_label(role):
    return "Admin" if role == ADMIN_ROLE else role.capitalize()


def apply_plan(conn, tables, plan):
    for action, _label, args in plan:
        if action == "create":
            conn.execute(text(
                "INSERT INTO admin_users (email, password_hash, name, role, active, firm_id, created_at) "
                "VALUES (:email, :hash, :name, :role, 1, :firm_id, CURRENT_TIMESTAMP)"
            ), {"email": args["email"], "hash": generate_password_hash(args["password"]),
                "name": args["name"], "role": args["role"], "firm_id": args["firm_id"]})
        elif action == "update":
            conn.execute(text(
                "UPDATE admin_users SET password_hash = :hash, role = :role, "
                "firm_id = :firm_id, active = 1 WHERE id = :id"
            ), {"hash": generate_password_hash(args["password"]), "role": args["role"],
                "firm_id": args["firm_id"], "id": args["id"]})
        elif action == "deactivate":
            conn.execute(text("UPDATE admin_users SET active = 0 WHERE id = :id"), {"id": args["id"]})
            # Signs out any session it still has.
            if "auth_tokens" in tables:
                conn.execute(text("UPDATE auth_tokens SET revoked = 1 WHERE admin_id = :id"),
                             {"id": args["id"]})
        elif action == "delete":
            # Its login sessions reference it, so they go first.
            if "auth_tokens" in tables:
                conn.execute(text("DELETE FROM auth_tokens WHERE admin_id = :id"), {"id": args["id"]})
            conn.execute(text("DELETE FROM admin_users WHERE id = :id"), {"id": args["id"]})


def main():
    parser = argparse.ArgumentParser(description="Set the Admin, manager and staff logins.")
    parser.add_argument("--database-url", required=True,
                        help="SQLAlchemy URL of the database, e.g. "
                             "mysql+pymysql://user:pass@host:3306/funkeymonkey")
    parser.add_argument("--apply", action="store_true",
                        help="make the changes (default is a read-only report)")
    args = parser.parse_args()

    print(f"Database: {masked(args.database_url)}\n")
    engine = create_engine(args.database_url, pool_pre_ping=True)
    with engine.connect() as conn:
        tables, firms, users = load_state(conn)
        plan = build_plan(conn, tables, firms, users)

        print("Plan:")
        for action, label, _ in plan:
            print(f"  {action:<10} {label}")

        if not args.apply:
            print("\nRead-only run -- nothing was changed. Re-run with --apply to do it.")
            return

        conn.rollback()  # end the read transaction; the writes get their own
        with conn.begin():
            apply_plan(conn, tables, plan)

        _, _, after = load_state(conn)
        admins = [u for u in after.values() if u.role == ADMIN_ROLE and u.active]
        print("\nDone. Active logins now:")
        for user in sorted(after.values(), key=lambda u: (u.role != ADMIN_ROLE, u.firm_id or 0, u.email)):
            if not user.active:
                continue
            zone = next((f.name for f in firms.values() if f.id == user.firm_id), "every branch")
            print(f"  {role_label(user.role):<8} {user.email:<30} {zone}")
        if len(admins) != 1:
            raise SystemExit(f"\nExpected exactly one active Admin, found {len(admins)}.")
        wanted = {ADMIN["email"]} | {email for _, _, email, _, _ in ZONE_ACCOUNTS}
        active = {email for email, u in after.items() if u.active}
        if active != wanted:
            raise SystemExit(
                f"\nActive logins do not match the agreed list. "
                f"Unexpected: {sorted(active - wanted)}  Missing: {sorted(wanted - active)}"
            )
    engine.dispose()


if __name__ == "__main__":
    main()
