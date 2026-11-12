# Funkey Monkey — Play Zone Management System

One Flask application that runs an indoor play arena end to end:

| Module | What it does | Where |
|---|---|---|
| **Fast Gate Ticketing** | Walk-in ticket sales, QR/barcode tickets, wristband printing, digital parent waiver, gate scanning with duplicate/expiry/re-entry rules, live play sessions | `/admin/ticket-counter`, `/admin/gate`, `/admin/entries`, `/waiver` |
| **Birthday Party Booking Engine** | 24/7 public booking portal with real-time room/slot availability, packages, themes and add-ons, slot holds during checkout, online deposit (simulated gateway), booking management | `/party/book`, `/admin/parties`, `/admin/party-setup` |
| **Unified Café & Retail POS** | Touch POS for café and shop, barcode scanning, link a sale to a play session / wristband / party / family, pay now or run a tab, stock, receipts, refunds | `/admin/pos`, `/admin/products` |
| **Central administration** | Overview dashboard, unified ledger & cash reconciliation, reports with CSV, family 360° profiles, team & roles, messages, audit log | `/admin/overview`, `/admin/transactions`, `/admin/reports`, `/admin/families`, `/admin/team` |

The original play-zone console (quick check-in, live floor, hour packages, events, kiosk tablet, receipts, WhatsApp) is still there and shares the same families, sessions and branch.

## Quick start (local demo)

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env            # macOS/Linux: cp .env.example .env

# Build a separate demo database full of realistic sample data
python scripts/seed_funkeymonkey_demo.py

# Run it against the demo database
$env:DEMO='1'; flask --app wsgi run           # PowerShell · macOS/Linux: DEMO=1 flask --app wsgi run
```

Demo logins, the three rehearsed demo journeys and talking points are in
[docs/FUNKEY_MONKEY_DEMO.md](docs/FUNKEY_MONKEY_DEMO.md).

## Architecture

```
app/
├── __init__.py          create_app(): config, schema top-up, branch + catalogue seeding, blueprints
├── models.py            original tables (families, kids, play sessions, packages, events…)
├── fm_models.py         Funkey Monkey tables (tickets, waivers, parties, POS, payments, audit…)
├── security.py          DB-backed JWT auth, role_required, branch scoping
├── blueprints/          one blueprint per area; fm_gate / fm_party / fm_pos / fm_core / fm_payments are new
├── services/            business logic
│   ├── fm_common.py     roles, GST, numbering, audit, payment rows, family lookup
│   ├── ledger.py        the single source of truth for money across every module
│   ├── payment_gateway.py  simulated gateway with the Razorpay protocol (orders, signatures, webhooks)
│   ├── notify.py        WhatsApp/email notifications (simulated + logged unless configured)
│   └── …                ticketing, gate, waivers, party_booking, pos, fm_analytics, fm_seed
├── templates/public/    landing page, party portal, waiver, checkout
└── templates/admin/     staff console
```

* **Stack:** Python 3.12, Flask 3, SQLAlchemy, MySQL (SQLite for dev/tests), vanilla JS, Bootstrap Icons, Chart.js — all vendored, no CDN, no build step.
* **Money rule:** prices are GST-inclusive. Revenue is read only from `payments` (+ the original console's own bills); orders on a tab are owed, not revenue, until settled. See `app/services/ledger.py`.
* **Schema changes:** new tables are created by `db.create_all()` on startup; existing tables only ever get additive, nullable columns (`app/__init__.py::_ensure_schema`). Nothing is dropped or rewritten.
* **API reference:** [docs/FUNKEY_MONKEY_API.md](docs/FUNKEY_MONKEY_API.md).

## Roles

Super Admin · Branch Manager · Reception · Gate Operator · Party Manager · Café Staff · Retail Staff · Accountant (plus the kiosk tablet).
Every API endpoint names the roles it admits; the menu only shows what a role may open. The matrix is on **Administration → Team & Roles**.

## Production

```bash
flask --app wsgi init-db          # tables + branch + super admin from ADMIN_EMAIL / ADMIN_PASSWORD
gunicorn --bind 0.0.0.0:5000 wsgi:app        # Windows: waitress-serve --listen=0.0.0.0:5000 wsgi:app
```

Set real `FLASK_SECRET_KEY`, `JWT_SECRET_KEY`, `ADMIN_PASSWORD` and `PAYMENT_SIM_*` secrets in `.env`.
Deployment notes: [DEPLOYMENT.md](DEPLOYMENT.md).

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests --ignore=tests/load -q
```
