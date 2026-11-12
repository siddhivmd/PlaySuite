"""Serves the portal on a throwaway SQLite DB with enough data that every
screen has rows to lay out. Prints the tokens the browser harness needs, then
blocks.

Deliberately mirrors tests/conftest.py: USE_SQLITE before any app import, so
this can never touch the live MySQL.
"""
import os
import sys
import json
from pathlib import Path

os.environ["USE_SQLITE"] = "true"

# Defaults let this be run bare from the repo root.
BACKEND = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BACKEND))
DB = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else BACKEND / "layout-harness.db"
PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 8477

if DB.exists():
    DB.unlink()

from app import create_app                     # noqa: E402
from app.config import BaseConfig               # noqa: E402
from app.extensions import db                   # noqa: E402
from app.models import AdminUser, Child, Customer, Firm, GiftOption, PackagePlan  # noqa: E402
from app.services.defaults import get_or_create_system_config                    # noqa: E402
from werkzeug.security import generate_password_hash                             # noqa: E402


class Config(BaseConfig):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = f"sqlite:///{DB}"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    JWT_SECRET_KEY = "layout-harness"


app = create_app(Config)


def make_user(email, role, firm_id, name):
    u = AdminUser(
        email=email, password_hash=generate_password_hash("pw12345"),
        name=name, role=role, active=True, firm_id=firm_id,
    )
    db.session.add(u)
    db.session.commit()
    return u


with app.app_context():
    firms = Firm.query.order_by(Firm.id).all()
    # The browser tests drive this release's new features (Packages, Inventory,
    # Add Socks, the gift-name step), which only exist where the zone has them
    # switched on -- as Rajdeep does in production. Without this every one of
    # those screens shows "not enabled" and the tests fail before they start.
    get_or_create_system_config(firms[0].id).new_features = True
    db.session.commit()
    make_user("admin@x.in", "super_admin", None, "Chain Owner")
    make_user("mgr@x.in", "manager", firms[0].id, "Priyanka Deshpande")
    make_user("staff@x.in", "staff", firms[0].id, "Ravi")
    # The entrance tablet (the /kiosk page).
    make_user("tablet@x.in", "kiosk", firms[0].id, "Front Tablet")

    client = app.test_client()

    def token(email):
        r = client.post("/api/auth/login", json={"email": email, "password": "pw12345"})
        return r.get_json()["token"]

    admin_token = token("admin@x.in")
    mgr_token = token("mgr@x.in")

    # Point the admin's session at the first zone so its pages render like the
    # real thing instead of bouncing to the picker.
    client.post(
        "/api/auth/active-firm",
        json={"firmId": firms[0].id},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    auth = {"Authorization": f"Bearer {mgr_token}", "X-Firm-Id": str(firms[0].id)}

    # Long names/emails on purpose: the layout has to survive real-world text,
    # which is where overflow actually comes from.
    families = [
        ("9800000001", "Aaradhya Krishnamurthy", "Venkataraman Krishnamurthy"),
        ("9800000002", "Ish", "R Rao"),
        ("9800000003", "Siddharth Vishwanathan", "Lakshmi Vishwanathan"),
        ("9800000004", "Myra Chatterjee", "Debashish Chatterjee"),
        ("9800000005", "Vivaan Balasubramanian", "Padmanabhan Balasubramanian"),
    ]
    made = []
    for phone, kid, parent in families:
        c = Customer(name=parent, phone=phone, email=f"{phone}@example.com", address="Flat 402, Shivaji Nagar")
        db.session.add(c)
        db.session.commit()
        # A date of birth on each, in different months, so Events > Birthday
        # Party has rows whatever month the harness runs in.
        from datetime import date
        ch = Child(parent_id=c.id, name=kid, gender="Male", dob=date(2019, 1 + len(made) * 2, 10 + len(made)))
        db.session.add(ch)
        db.session.commit()
        made.append((c, ch))

    # A spread of sessions: some still playing, some checked out, one cancelled,
    # so Currently Playing / Checked Out / History / Cancelled Bills all have rows.
    # Field names match blueprints/checkins.create_checkin exactly. Getting them
    # wrong is silent here -- the POST just 400s and every table renders empty,
    # which is the one state a layout audit must NOT be run against, since an
    # empty table is the easy case and wide rows of real text are where
    # horizontal overflow actually comes from. So each response is asserted.
    created = []
    for i, (c, ch) in enumerate(made):
        r = client.post("/api/checkins", json={
            "customerId": c.id,
            "childIds": [ch.id],
            "plannedDuration": 30 if i % 2 else 60,
            "paymentMethod": "cash" if i % 2 else "upi",
        }, headers=auth)
        assert r.status_code in (200, 201), (r.status_code, r.get_json())
        payload = r.get_json()
        # create_checkin answers with a list when several kids go in together.
        created.extend(payload if isinstance(payload, list) else [payload])

    # Checked out -> these produce invoices, so Platform History and My History
    # have rows; one cancelled so Cancelled Bills does too; the rest stay on the
    # floor for Currently Playing.
    for row in created[:2]:
        r = client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)
        assert r.status_code == 200, (r.status_code, r.get_json())
    if len(created) > 2:
        r = client.post(f"/api/checkins/{created[2]['id']}/cancel",
                        json={"reason": "Kid unwell and had to leave early", "refundAmount": 100},
                        headers=auth)
        assert r.status_code == 200, (r.status_code, r.get_json())

    # Gift catalog + socks stock so the return-gift autosuggest has something to
    # offer and the Inventory page has real rows, not an empty state.
    db.session.add_all([
        GiftOption(firm_id=firms[0].id, name="Ball", stock_quantity=15),
        GiftOption(firm_id=firms[0].id, name="Popit", stock_quantity=8),
    ])
    get_or_create_system_config(firms[0].id).socks_stock = 40
    db.session.commit()

    # One package plan so the Packages page's plan table and Sell Package
    # picker both have something to show instead of their empty state.
    db.session.add(PackagePlan(firm_id=firms[0].id, name="10 Hours Pass", hours=10, price=500, validity_days=30))
    db.session.commit()

    print("HARNESS " + json.dumps({
        "adminToken": admin_token,
        "managerToken": mgr_token,
        "firmId": firms[0].id,
        "firmName": firms[0].name,
    }), flush=True)

app.run(port=PORT, threaded=True, use_reloader=False)
