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
│   ├── enquiries.py     birthday enquiry inbox rules; lead_ingest.py files leads from every source
│   ├── lead_simulator.py  the "Simulate a lead" menu (see Lead sources & simulation)
│   └── …                ticketing, gate, waivers, party_booking, pos, fm_analytics, fm_seed
├── templates/public/    landing page, party portal, waiver, checkout
└── templates/admin/     staff console
```

* **Stack:** Python 3.12, Flask 3, SQLAlchemy, MySQL (SQLite for dev/tests), vanilla JS, Bootstrap Icons, Chart.js — all vendored, no CDN, no build step.
* **Money rule:** prices are GST-inclusive. Revenue is read only from `payments` (+ the original console's own bills); orders on a tab are owed, not revenue, until settled. See `app/services/ledger.py`.
* **Schema changes:** new tables are created by `db.create_all()` on startup; existing tables only ever get additive, nullable columns (`app/__init__.py::_ensure_schema`). Nothing is dropped or rewritten.
* **API reference:** [docs/FUNKEY_MONKEY_API.md](docs/FUNKEY_MONKEY_API.md).

## Lead sources & simulation

**Admin → Birthday Enquiries** (`/admin/enquiries`) collects birthday-party leads from every source into one inbox.
Each lead becomes one enquiry; the Super Admin assigns it to a branch's manager. The page opens on **All** and lists
every enquiry in the portal's usual table, one line per row: S. No., Name, Mobile, Source, Status, Enquiry, Party,
Received and Assigned to. Source and Status are coloured labels; Status shows the one thing to act on (New, Reply
pending, Reply overdue, New · overdue, Booked and so on). A long value ends in "..." and shows in full on hover and
in the enquiry panel. The table is as wide as the page and scrolls with it; on narrower screens Party, Mobile,
S. No. and Assigned to drop out in that order, and on a phone it keeps Name, the source's icon and Status. Search,
the **Source** dropdown (each option shows its count, for example "WhatsApp (3)") and **Filters** (branch, manager,
dates) sit at the top of the table. Clicking a row opens the enquiry in a panel on the right (full screen on a
phone); Close, Escape or a click outside the panel returns to the table.

| Source | How it arrives | Code |
|---|---|---|
| WhatsApp (customer) | Periskope → `POST /webhooks/periskope` | `services/periskope.py`, `services/enquiries.py` |
| Facebook / Instagram lead form | Meta → `POST /webhooks/meta` (leadgen), answers read from the Graph API | `services/meta_leads.py`, `services/meta_graph.py` |
| Messenger chat / Instagram DM | Meta → `POST /webhooks/meta` (messaging) | `services/meta_leads.py` |
| Google Ads lead form | Google → `POST /webhooks/google-leads` | `services/google_leads.py` |
| Agency message / Excel file | WhatsApp (Periskope) from a number in `AGENCY_NUMBERS`: one enquiry per person or sheet row | `services/agency.py` |

All sources follow the WhatsApp rules (`services/lead_ingest.py`): one open enquiry per contact, the family on file
matched by mobile number, and a lead or message delivered twice is stored once. A lead whose phone number already
has an open enquiry is **added to that enquiry** as a message ("Submitted Facebook lead form …"), not filed twice.
The party date and number of children are filled in from the form answers when they are there. Messenger and
Instagram senders have no phone number: their enquiries show "Messenger contact (no phone number)" and have no
Call or WhatsApp button. An agency message nothing could be read from becomes one enquiry marked **Needs review**.

### Simulating leads (until the real accounts are connected)

The Super Admin sees **Simulate a lead** next to Settings, only where the simulator is allowed (development,
tests, `DEMO=1`, or `ENQUIRY_SIMULATOR_ALLOWED=true`). Each click creates **one new lead** with Indian names, +91
mobiles, this installation's own branch names, party dates, numbers of children, ages and themes. It builds the
platform's exact webhook body and passes it to the same code the real webhook uses. Afterwards the new enquiry
opens and a short confirmation appears.

| Menu item | What it does |
|---|---|
| WhatsApp message | A Periskope `message.created` from a random customer |
| Facebook lead form | A Meta `leadgen` webhook; the answers and form name ("Birthday Party Enquiry", "Weekend Play Pass", …) come from the simulator instead of the Graph API |
| Instagram lead form | The same, with `platform: ig` (first and last name fields) |
| Messenger chat | A Meta `object: page` message; the sender's name comes from the simulator's profile lookup |
| Instagram DM | A Meta `object: instagram` message |
| Google Ads lead form | Your browser posts a Google-format sample lead to `/webhooks/google-leads`, the same request Google makes |
| Agency message | A WhatsApp text from an agency ("PartyWala Agency", "Happy Events Co.") listing two people → two enquiries |
| Agency Excel file | A WhatsApp `.xlsx` from an agency with 2–4 rows → one enquiry per row; the file is kept and can be downloaded from each enquiry |
| Clear simulated… | After a confirmation, deletes **only** simulated data: ids starting `sim-` (and sample Google leads `sample-`), their messages, notes, history and stored files. Real enquiries are never touched. |

Simulated ids start with `sim-`. Nothing else marks a lead as simulated. If `AGENCY_NUMBERS` is empty, the
simulator's own agency numbers count as agencies only for that one click.

**Sample data for the demo:** `scripts/seed_funkeymonkey_demo.py` now also adds about 20 enquiries from every
source, spread over the last three days, with some assigned and one closed. To add them to a demo database built
earlier, run `python scripts/seed_demo_enquiries.py`; use `--more` if it already has enquiries. They are simulated
leads, so **Clear simulated…** removes them.

### Switching to real data

Only configuration changes, no code. In `.env` on the server:

1. **Clear the test data:** press **Simulate a lead → Clear simulated…** while the simulator is still on.
2. **Meta (Facebook / Instagram lead forms, Messenger, Instagram DMs):** set `META_APP_SECRET` (Meta app → Settings → Basic),
   `META_VERIFY_TOKEN` (any random string) and `META_PAGE_ACCESS_TOKEN` (a Page token with `leads_retrieval` and
   `pages_messaging`). In the Meta app → Webhooks, set the callback URL to `https://<your server>/webhooks/meta` with
   the same verify token. Subscribe the **Page** to `leadgen` and `messages`, and **Instagram** to `messages`. Once
   `META_APP_SECRET` is set, every call must carry a valid `X-Hub-Signature-256`.
3. **Google Ads lead forms:** set `GOOGLE_LEAD_KEY` to a random string. In the lead form → Lead delivery → Webhook,
   enter the URL `https://<your server>/webhooks/google-leads` and the same key, then press **Send test data**.
4. **Agencies:** set `AGENCY_NUMBERS`, for example `919900000001=PartyWala Agency,919900000002=Happy Events Co.`
   (country code + number; the name after `=` is optional). Messages from these numbers on the Periskope
   WhatsApp number become one enquiry per person or row.
5. **Turn the simulator off:** leave `ENQUIRY_SIMULATOR_ALLOWED` unset or `false`, and run with `APP_ENV=production`
   (not `DEMO=1`). The menu disappears and its endpoints answer 404. The webhooks then refuse calls that are not
   signed or keyed (Meta 503 without a secret, Google 401 without the key).
6. Restart the app. **Birthday Enquiries → Settings** shows which of these the server has, and the webhook URLs to copy.

Files kept with enquiries (agency sheets) go to `ENQUIRY_MEDIA_DIR` (default `instance/enquiry_media`). Back that
folder up with the database.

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
