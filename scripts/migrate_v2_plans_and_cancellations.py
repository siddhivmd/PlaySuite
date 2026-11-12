"""One-off migration for the flat-plan / cancellation refactor.

The columns the app actually depends on at runtime (system_config's new
price columns, checkin_sessions' extended/extension_amount, the new
cancellations table) are already added automatically at app startup — see
app._ensure_schema in app/__init__.py — so the app keeps working even if this
script is never run.

This script only does the *optional cleanup* that ``_ensure_schema``
deliberately doesn't do (it's additive-only): dropping the columns that no
longer mean anything under the new business rules. Leaving them in place is
harmless (SQLAlchemy only selects columns declared on the model), so running
this is a nice-to-have, not a blocker.

What it drops, in order:
1. system_config: weekday_rate, weekend_rate, overtime_rate, grace_period
   (replaced by plan_30_price / plan_60_price / extension_price).
2. checkin_sessions: overtime_amount, overtime_payment_method (replaced by
   extended / extension_amount).

Every statement is wrapped so it's safe to re-run — an already-applied
change is skipped rather than aborting the run.

Run once from the project root: python scripts/migrate_v2_plans_and_cancellations.py
"""
import sys
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app
from app.extensions import db

STATEMENTS = [
    # ---- system_config: drop the old weekday/weekend/overtime fields ----
    "ALTER TABLE system_config DROP COLUMN weekday_rate",
    "ALTER TABLE system_config DROP COLUMN weekend_rate",
    "ALTER TABLE system_config DROP COLUMN overtime_rate",
    "ALTER TABLE system_config DROP COLUMN grace_period",

    # ---- checkin_sessions: drop the old per-minute overtime fields ----
    "ALTER TABLE checkin_sessions DROP COLUMN overtime_amount",
    "ALTER TABLE checkin_sessions DROP COLUMN overtime_payment_method",
]


def run():
    app = create_app()
    with app.app_context():
        # Creates the new "cancellations" table and the new system_config /
        # checkin_sessions columns if _ensure_schema hasn't run yet for some
        # reason. Safe no-op otherwise.
        db.create_all()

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
        print("[done] Old weekday/weekend/overtime columns dropped (or already gone).")


if __name__ == "__main__":
    run()
