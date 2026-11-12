# Funkey Monkey — Audit, Gap Report & Implementation Plan

Client demo: **Monday 16 November 2026**. Written 12 November 2026.
Status (12 Nov, evening): **implemented.** Decisions taken: simulated payments only, single
branch, our own waiver text and GST rates, full rebrand with no Kids FunZone details. See
[FUNKEY_MONKEY_DEMO.md](FUNKEY_MONKEY_DEMO.md) (runbook) and [FUNKEY_MONKEY_API.md](FUNKEY_MONKEY_API.md)
(API + database). The original plan follows unchanged for reference.

---

## 1. The three features in plain language

### 1.1 Fast Gate Ticketing
**What it is.** Today reception registers a kid, takes money, and the kid walks in; nothing checks
them at the door. Gate ticketing adds a *ticket* per kid that can be checked by a machine:

1. Counter sells a pass (1 hr / 2 hr / Full Day / Group). The system creates a ticket with a
   random, unguessable code and prints it as a **QR code** on a paper ticket or a **wristband**.
2. Before entry, the parent signs a **digital waiver** (safety consent) — on their own phone by
   scanning a QR at the counter, or on the counter tablet. The waiver text has a version number,
   so we can prove later exactly what they agreed to and when.
3. At the gate, staff scan the wristband. The **server** (never the browser) answers:
   VALID → entry time recorded; ALREADY USED; EXPIRED; INVALID; or NO WAIVER.
4. On exit, the same scan records exit time, and warns if anything is unpaid (e.g. a café tab).

**Hardware — what is and isn't needed.**
| Item | How it works | Needed for demo? |
|---|---|---|
| USB barcode/QR scanner (e.g. Honeywell, Zebra, TVS — ₹2–6k) | Behaves like a keyboard: "types" the code and presses Enter. No driver, no integration — works with any web page. | No. Phone/laptop camera scanning works in Chrome; a typed code also works. |
| Thermal wristband printer (Zebra ZD510-HC or similar, ~₹60–90k; wristband rolls) | We print an HTML/PDF sized to the wristband (e.g. 25 mm × 254 mm) through the browser's print dialog. Silent "no dialog" printing needs Zebra Browser Print or ZPL later. | No. We show a realistic print preview and a normal printer/PDF prints it. |

**Honest limitations.** Without a printer we demo print-preview; direct silent printing to a
Zebra is a post-demo integration. A waiver signed with a finger/checkbox is legally a
consent record, not an Aadhaar e-sign — the client's lawyer should approve the waiver text.

### 1.2 Birthday Party Booking Engine
**What it is.** A public web page (no login, open 24/7) where a parent books a party themselves:
date → free time slots → room → package (Silver/Gold/Platinum) → number of kids → theme
(Superhero, Princess, Jungle…) → add-ons (cake, photographer, return gifts) → details → summary
→ pay → confirmation.

**The hard part is "real-time availability".** If two parents look at Saturday 4 PM in the Party
Hall at the same moment, only one may get it. How we do it:
- When a parent clicks "Pay", the slot is **held** for 15 minutes (a database row with an
  expiry). Others see it as unavailable.
- If payment succeeds, the hold becomes a confirmed booking. If it expires, the slot frees itself.
- The hold is created inside a **database transaction with a row lock**, so two simultaneous
  clicks cannot both succeed. A unique constraint on (room, date, slot) is the final safety net.

**Payment gateway rules** = business rules like "pay 30% deposit to confirm, balance at venue",
"weekend +₹1,000", "free cancellation until 7 days before". These live in settings, not code.

**Razorpay.** The standard Indian gateway. Flow: our server creates an *order* → the Razorpay
popup takes UPI/card → Razorpay returns a signed result → our server **verifies the signature**
with the secret key (never trusts the browser) → booking confirmed. A *webhook* (Razorpay calling
our server) is the backup in case the parent closes the tab.
- **Test mode** keys are available immediately after Razorpay signup; no KYC. Test UPI/cards
  "pay" without real money. **This is what we demo.**
- **Live mode** needs the client's KYC/business documents — days to weeks. Not for Monday.
- Webhooks need a public HTTPS URL. On the VPS that works; on a laptop it needs a tunnel.
- If no keys are configured, the portal falls back to a clearly labelled **"Demo payment"**
  screen (Pay / Fail buttons) so the flow still works end to end.

### 1.3 Unified Café & Retail POS
**What it is.** A touchscreen till for the café (pizza, juice) and the shop (toys, merch), that
knows about the play zone. The key idea is **one ledger per family**:

- Staff scan the kid's wristband (or search a mobile number) → the order is linked to that
  family and that play session.
- The family can **pay now** (cash/UPI/card) or **put it on the tab** and pay everything once at
  exit. The gate exit scan shows "Café tab ₹200 unpaid".
- The family's profile shows *everything*: play ticket ₹500 + pizza ₹150 + juice ₹50 + toy ₹200
  = ₹900, with which parts are paid and how.

**No double counting.** Revenue is counted when money is *received*, not when an order is placed.
An order on the tab is "owed", and becomes revenue once, when the tab is settled.

---

## 2. Audit of the existing system

### 2.1 Stack
- **Backend:** Python 3.12, Flask 3 (app factory + one blueprint per resource), Flask-SQLAlchemy.
- **DB:** MySQL in production; SQLite for local/tests (`USE_SQLITE=true`). **No migration
  framework** — `app/__init__.py::_ensure_schema` adds nullable columns/indexes idempotently;
  `db.create_all()` creates new tables. Bigger changes ship as `scripts/migrate_*.py`.
- **Frontend:** server-rendered Jinja shells + vanilla JS calling the JSON API; Bootstrap 5 +
  Bootstrap Icons + Chart.js vendored locally (no CDN, no build step).
- **PDFs:** ReportLab (already has a built-in QR generator — no new dependency for QR).
- **Messaging:** WhatsApp Cloud API (templates, document receipts, monthly budget cap).
- **Clients:** web console, an Android staff app (offline sync API `/api/sync/*`), a kiosk tablet.
- **Tests:** pytest, 723 tests, plus JS portal tests.

### 2.2 Auth & multi-branch
- DB-backed JWT (`auth_tokens` table, revocable, sliding renewal). `role_required(...)` +
  `firm_required` on every endpoint; every operational table carries `firm_id`.
- Roles today: `super_admin` (chain-wide, picks a branch), `manager`, `staff`, `kiosk`.
- Frontend gating: `data-roles` on sidebar links + `window.__PAGE_ROLES` per page; the server
  is the real enforcement.
- **Multi-branch already exists** ("firms"/fun zones). Funkey Monkey becomes one or more firms.

### 2.3 What exists today
| Area | Exists | Notes |
|---|---|---|
| Families | `Customer` (unique phone, chain-wide) → many `Child` | Exactly the "family account" the brief asks for. Reuse. |
| Play sessions | `CheckinSession` — one per kid, bill number, payment, extension, socks, gifts, packages, cancel/refund, offline sync | Mature. Durations **hard-wired to 30/60 min** in 5 entry points. |
| Hour packages | `PackagePlan` / `PackagePurchase` (prepaid hours) | Reuse as-is. |
| Self check-in | Kiosk tablet → `CheckinRequest` → reception approves | Reuse for waiver capture. |
| Parties/events | `Event` (staff-typed booking: title, date, amount, receipt) + kids' birthday list + WhatsApp wishes | No slots, rooms, packages, add-ons, online booking or payment. |
| Inventory | `GiftOption` (return gifts) + socks stock + `StockEntry` log | Gift/socks only; no SKU, barcode, price, product catalogue. |
| Payments | cash / UPI / split (`services/payments.py`) | No card, no online gateway. |
| Receipts | PDF receipts, refund slips, package & event receipts; WhatsApp delivery | Reuse. |
| Reports | Daily summary, super-admin dashboard, monthly report, frequent customers, cancellations, CSV | Play + events + packages only. |
| Audit | `created_by_name` on rows, cancellations log manager | No general audit log. |

### 2.4 Gap report
| Requirement | Status | Plan |
|---|---|---|
| Configurable passes (1h/2h/3h/Full day/Group), price, capacity | **Missing** (only 30/60) | New `TicketType`. Tickets still create `CheckinSession` rows through a **new** service path, so they appear in Currently Playing, receipts, revenue. Existing 30/60 validators left untouched for the Android app. |
| QR/barcode ticket, unique secure id | Missing | New `GateTicket` (one per kid/session): random 128-bit token, QR via ReportLab. |
| Gate scan (USB + camera), server validation, duplicate/expiry/re-entry | Missing | New `/admin/gate` screen + `POST /api/gate/scan`; `GateScan` log of every scan. Camera via browser `BarcodeDetector` (Chrome/Android); USB = keyboard input. |
| Entry management (Not Entered / Active / Expired / Exited) | Partial (checked_in/out only) | Derived from ticket + scans; new screen with search & manual override (manager, audited). |
| Digital waiver + versions + audit | Missing | `WaiverVersion`, `WaiverSignature` (version, children, signature image/consent, IP, time). Public signing page by QR. Gate refuses entry without one (configurable). |
| Wristband print + reprint auth + history | Missing | Wristband PDF/HTML template sized to band; `Wristband` assignment rows; reprint = manager or reason, logged. |
| Online party portal (11 steps) | Missing (marketing page only) | New public `/party/book`; wire existing birthday page "Book" buttons to it. |
| Rooms, slots, hours, blackout dates, capacity | Missing | `PartyRoom`, slot templates, `BlackoutDate`, `PartyBooking` + hold with expiry, row-locked. |
| Party packages, themes, add-ons (admin CRUD) | Missing | `PartyPackage`, `PartyAddon` (type theme/service). Seed from existing Silver/Gold/Platinum copy. |
| Booking admin (filter, reschedule, cancel, refund, statuses) | Partial (`Event`) | New Party Management page. `Event` stays for school picnics/other. |
| POS (café + retail), products, categories, barcode, cart, tax, discount | Missing | `Product`, `ProductCategory`, `PosOrder`, `PosOrderLine`, `PosPayment`. Touch UI at `/admin/pos`. |
| Link sale to session / booking / family; tab vs pay-now | Missing | `PosOrder.customer_id / checkin_id / party_booking_id`; tab settled at POS or flagged at gate exit. |
| Inventory: SKU, stock, low-stock, adjustments, purchase entries | Partial (gifts/socks) | Product stock + `StockMovement` log. Existing gift/socks inventory unchanged (merge later). |
| Card / online payments | Missing | POS & party payments get their own payment rows with method `cash/upi/card/online`. Existing `cash/upi/split` untouched. |
| Unified customer profile & ledger | Partial | Customer 360 page: kids, visits, tickets, waivers, parties, POS orders, payments. Ledger computed from payment rows. |
| Central dashboard (revenue split, capacity, pending, alerts, charts) | Partial | New dashboard combining existing analytics + new modules. |
| 8 roles | 4 roles | Add `gate_operator`, `party_manager`, `cafe_staff`, `retail_staff`, `accountant`. Additive: existing endpoints name roles explicitly, so new roles get no access to old screens unless granted. "Branch Manager" = existing `manager`, "Reception" = existing `staff`. |
| Razorpay orders, signature, webhook, refunds, idempotency | Missing | `services/gateway.py` with provider interface: `razorpay` (real, test keys) and `demo` (labelled simulator). |
| Email + WhatsApp notifications | WhatsApp only | Notification abstraction with `whatsapp`, `email (SMTP)`, `log` (mock) providers; existing WhatsApp code reused. |
| Reports (hourly entry, package popularity, café/retail, methods, refunds, customer spend) + CSV | Partial | New Reports page; CSV via existing `downloadCsv`. |
| Audit log | Partial | New `AuditLog` table for overrides, reprints, refunds, price changes. |
| Demo data separated from production | — | Separate demo database (own SQLite/MySQL DB) + `scripts/seed_funkeymonkey_demo.py`; demo firm `FKM`. Never run against the live DB. |

### 2.5 Technical risks
1. **Check-in flow is load-bearing.** `services/visits.py` (1,276 lines) serves the web, the
   Android app and offline sync. We **do not modify its validators**; tickets use a separate
   path that reuses its bill numbering. Risk: screens that assume 30/60 (Currently Playing
   countdown, "extend" button, 30/60 counts in stats) — will verify and patch display only.
2. **No migration framework.** New features are almost all *new tables* (safe with
   `create_all`). New columns on existing tables go through `_ensure_schema`, nullable only.
3. **Concurrency on slot holds.** SQLite has no row locks; MySQL `SELECT … FOR UPDATE` +
   a unique index is the real guarantee. Tests on SQLite will cover logic; the demo server
   should run MySQL if we want to show a race.
4. **Razorpay** needs test keys from someone with a Razorpay account (5 minutes, no KYC).
   Webhooks need the demo hosted on a public HTTPS URL.
5. **Scope vs. 4 days.** The brief is ~6–8 weeks of work for a team. The plan below delivers
   the P0 journeys fully working and the P1 items at demo depth; section 5 lists what will be
   explicitly marked "next phase".
6. **Camera scanning**: `BarcodeDetector` is in Chrome (Android/desktop on most platforms) but
   not Safari/Firefox; USB scanner and typed code always work. We'll demo on Chrome.

---

## 3. Architecture

```
                         ┌──────────────── Flask app (existing) ────────────────┐
Public (no login)        │ pages.py  /party/book   /waiver/<token>             │
  parents' phones  ───▶  │ api: /api/public/party/*  /api/public/waiver/*      │
                         │                                                       │
Staff console            │ NEW blueprints          NEW services                  │
  /admin/ticket-counter  │  tickets.py  ─────────▶ ticketing.py ──▶ visits.next_bill_number (reuse)
  /admin/gate            │  gate.py     ─────────▶ gate.py (scan rules)          │
  /admin/entries         │  waivers.py  ─────────▶ waivers.py                     │
  /admin/parties         │  parties.py  ─────────▶ party_booking.py (holds/locks) │
  /admin/pos             │  pos.py      ─────────▶ pos.py, stock.py               │
  /admin/customer/<id>   │  ledger.py   ─────────▶ ledger.py (read model)         │
  /admin/home (central)  │  reports.py  ─────────▶ analytics.py (extended)        │
  /admin/reports         │  payments_gw.py ──────▶ gateway.py (razorpay | demo)   │
                         │                         notify.py (whatsapp|email|log)  │
                         │ EXISTING: auth, checkins, customers, packages, events…  │
                         └───────────────────────────────────────────────────────┘
                                         │ SQLAlchemy
                                    MySQL / SQLite
```

Principles: new code in new blueprints/services/tables; existing modules only gain links
(sidebar entries, a "Book online" button, a waiver badge on Register Kid). Same auth decorators,
same `firm_id` scoping, same UI kit (`admin.css`, `renderChoiceButtons`, `apiGet/apiSend`).

### 3.1 New tables (all `firm_id`-scoped unless noted)
- **Ticketing:** `ticket_types` (name, minutes, price, max kids, gst %, active) ·
  `gate_tickets` (checkin_id, token unique, status, valid_until, entered_at, exited_at,
  reentries) · `gate_scans` (token, direction, result, reason, operator, at) ·
  `wristbands` (ticket_id, band code, printed_count, last_printed_by) ·
  `waiver_versions` (version, title, body, active) · `waiver_signatures` (customer_id,
  version_id, signer name, kids, emergency contact, medical note, signature data, ip, at).
- **Parties:** `party_rooms` (name, capacity) · `party_slots` (room, start, end, weekdays) ·
  `blackout_dates` · `party_packages` (name, price, minutes, max kids, inclusions) ·
  `party_addons` (kind theme/service, name, price, active) · `party_bookings` (number, room,
  date, slot, package, kids, guests, theme, add-ons JSON snapshot, customer_id, totals, deposit,
  paid, status, hold_expires_at) — unique (room, date, slot) over non-cancelled rows.
- **POS:** `product_categories` (name, kind cafe/retail) · `products` (sku, barcode, name,
  price, gst %, stock, low-stock level, image) · `pos_orders` (number, customer_id, checkin_id,
  party_booking_id, subtotal, discount, tax, total, status open/tab/paid/void/refunded) ·
  `pos_order_lines` · `stock_movements` (product, delta, reason sale/purchase/adjust, ref).
- **Money & audit:** `payments` (source type + id, method cash/upi/card/online, amount,
  gateway order/payment id unique, status, refunded amount) · `audit_log` (actor, action,
  entity, before/after JSON, at).

Existing columns added: none required. (Optional later: `checkin_sessions.ticket_type_id`.)

---

## 4. Delivery schedule (12 → 16 Nov)

| Day | Work | Exit criteria |
|---|---|---|
| **Thu 12** | Foundations: roles, payments/audit tables, notification + gateway interfaces. Gate Ticketing backend + ticket counter + QR + wristband preview + gate scan + waiver. | Demo 1 runs end to end; tests for scan rules (valid/used/expired/invalid/no-waiver/re-entry). |
| **Fri 13** | Party engine: config CRUD, availability API, holds with locking & expiry, public 11-step portal, Razorpay test + demo provider, confirmation, admin bookings page. | Demo 2 runs; tests for double-booking, hold expiry, signature verification, idempotent webhook. |
| **Sat 14** | POS: catalogue, touch till, wristband/phone linking, tab vs pay-now, stock deduction, receipts. Customer 360 + ledger. | Demo 3 runs; tests for no double-count, stock, tab settlement. |
| **Sun 15** | Central dashboard, reports + CSV, role matrix check, demo seed data, full regression (723 + new), demo rehearsal script, docs (API + migrations). | All three journeys rehearsed on the demo server. |
| **Mon 16** | Demo. | — |

## 5. Explicitly "next phase" (stated honestly in the demo)
- Live Razorpay (needs client KYC); card-terminal (POS machine) integration — card is recorded
  as a method, not charged through a terminal.
- Silent direct printing to Zebra (ZPL / Browser Print); demo uses print dialog/preview.
- Approved WhatsApp templates for the new messages (Meta approval takes 1–2 days); demo uses the
  log/mock provider unless templates are approved in time. Email works if SMTP is provided.
- Merging the old gift/socks inventory into the new product catalogue.
- Android app support for the new modules (web console only for the demo).
- Accountant exports to Tally, GST e-invoicing.

## 6. Decisions needed from the team
1. **Razorpay test keys** — who creates the account? (Key ID + Secret, test mode.)
2. **Where the demo runs** — on the VPS under a demo subdomain (recommended: public HTTPS, webhooks
   work, client can try on their phone) or on a laptop.
3. **Branch setup for the demo** — one Funkey Monkey branch, or two to show multi-branch.
4. **Waiver text** — use our draft, or does the client have one?
5. **GST** — default 18% on play/party/merch and 5% on café food (prices inclusive or exclusive?).
