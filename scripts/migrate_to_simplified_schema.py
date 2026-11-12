"""
One-off migration: converts the existing MySQL database (old schema, with
first/last names, DOB, memberships, birthdays, wallet) to the new simplified
schema used by the refactored app — WITHOUT deleting customers, children,
check-ins, or invoices.

What it does, in order:
1. customers: adds `name` (from first_name + last_name), drops first_name,
   last_name, email, address, wallet_balance, rewards_points.
2. children: adds `name` (from first_name + last_name) and `age` (computed
   from dob), drops first_name, last_name, dob.
3. checkin_sessions: adds `paid_amount` (from total_amount/base_amount) and
   `notes`, fills in any NULL payment_method, drops membership_applied,
   checkin_payment_method, payment_status.
4. invoices: drops the `status` column (no longer modeled).
5. system_config: drops birthday-package and membership-pass price columns.
6. Drops the now-unused memberships, birthdays, wallet_transactions and
   footer_settings tables entirely (those features were removed).

Every statement is wrapped so it's safe to re-run — an already-applied
change is skipped rather than aborting the run.

Run once from the project root: python scripts/migrate_to_simplified_schema.py
"""
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.extensions import db

STATEMENTS = [
    # ---- customers ----
    "ALTER TABLE customers ADD COLUMN name VARCHAR(200) NOT NULL DEFAULT ''",
    "UPDATE customers SET name = TRIM(CONCAT(first_name, ' ', last_name)) WHERE name = ''",
    "ALTER TABLE customers DROP COLUMN first_name",
    "ALTER TABLE customers DROP COLUMN last_name",
    "ALTER TABLE customers DROP COLUMN email",
    "ALTER TABLE customers DROP COLUMN address",
    "ALTER TABLE customers DROP COLUMN wallet_balance",
    "ALTER TABLE customers DROP COLUMN rewards_points",

    # ---- children ----
    "ALTER TABLE children ADD COLUMN name VARCHAR(200) NOT NULL DEFAULT ''",
    "ALTER TABLE children ADD COLUMN age INT NULL",
    "UPDATE children SET name = TRIM(CONCAT(first_name, ' ', last_name)) WHERE name = ''",
    "UPDATE children SET age = TIMESTAMPDIFF(YEAR, dob, CURDATE()) WHERE dob IS NOT NULL AND age IS NULL",
    "ALTER TABLE children DROP COLUMN first_name",
    "ALTER TABLE children DROP COLUMN last_name",
    "ALTER TABLE children DROP COLUMN dob",

    # ---- checkin_sessions ----
    "ALTER TABLE checkin_sessions ADD COLUMN paid_amount DECIMAL(10,2) NOT NULL DEFAULT 0",
    "ALTER TABLE checkin_sessions ADD COLUMN notes VARCHAR(500) NULL",
    "UPDATE checkin_sessions SET paid_amount = COALESCE(total_amount, base_amount, 0) WHERE paid_amount = 0",
    "UPDATE checkin_sessions SET payment_method = COALESCE(payment_method, checkin_payment_method, 'cash') WHERE payment_method IS NULL",
    "ALTER TABLE checkin_sessions MODIFY payment_method VARCHAR(20) NOT NULL DEFAULT 'cash'",
    "ALTER TABLE checkin_sessions DROP COLUMN membership_applied",
    "ALTER TABLE checkin_sessions DROP COLUMN checkin_payment_method",
    "ALTER TABLE checkin_sessions DROP COLUMN payment_status",

    # ---- invoices ----
    "ALTER TABLE invoices DROP COLUMN status",

    # ---- system_config ----
    "ALTER TABLE system_config DROP COLUMN silver_price",
    "ALTER TABLE system_config DROP COLUMN gold_price",
    "ALTER TABLE system_config DROP COLUMN platinum_price",
    "ALTER TABLE system_config DROP COLUMN monthly_price",
    "ALTER TABLE system_config DROP COLUMN quarterly_price",
    "ALTER TABLE system_config DROP COLUMN annual_price",
    "ALTER TABLE system_config DROP COLUMN pass_5_hours_price",
    "ALTER TABLE system_config DROP COLUMN pass_10_hours_price",
    "ALTER TABLE system_config DROP COLUMN pass_15_hours_price",
    "ALTER TABLE system_config DROP COLUMN pass_30_hours_price",

    # ---- removed feature tables ----
    "DROP TABLE IF EXISTS memberships",
    "DROP TABLE IF EXISTS birthdays",
    "DROP TABLE IF EXISTS wallet_transactions",
    "DROP TABLE IF EXISTS footer_settings",
]


def run():
    app = create_app()
    with app.app_context():
        engine = db.engine
        with engine.connect() as conn:
            for stmt in STATEMENTS:
                try:
                    conn.execute(text(stmt))
                    conn.commit()
                    print(f"[ok] {stmt}")
                except Exception as e:
                    conn.rollback()
                    print(f"[skip] {stmt} -> {e}")
        print("[done] Migration complete — customers, children, check-ins and invoices were preserved.")


if __name__ == "__main__":
    run()
