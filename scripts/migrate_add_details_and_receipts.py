"""
Adds the columns needed for: fuller parent/kid details (email, address, DOB)
and staff-attributed receipts (who checked a kid in). Purely additive — no
existing data is touched or removed. Safe to re-run.

Run once from the project root: python scripts/migrate_add_details_and_receipts.py
"""
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.extensions import db

STATEMENTS = [
    "ALTER TABLE customers ADD COLUMN email VARCHAR(255) NOT NULL DEFAULT ''",
    "ALTER TABLE customers ADD COLUMN address VARCHAR(500) NOT NULL DEFAULT ''",

    "ALTER TABLE children ADD COLUMN dob DATE NULL",

    "ALTER TABLE checkin_sessions ADD COLUMN created_by_id INT NULL",
    "ALTER TABLE checkin_sessions ADD COLUMN created_by_name VARCHAR(120) NULL",

    "ALTER TABLE invoices ADD COLUMN created_by_name VARCHAR(120) NULL",
]


def run():
    app = create_app()
    with app.app_context():
        with db.engine.connect() as conn:
            for stmt in STATEMENTS:
                try:
                    conn.execute(text(stmt))
                    conn.commit()
                    print(f"[ok] {stmt}")
                except Exception as e:
                    conn.rollback()
                    print(f"[skip] {stmt} -> {e}")
        print("[done] New columns added. Existing rows keep age (no DOB) and no staff attribution.")


if __name__ == "__main__":
    run()
