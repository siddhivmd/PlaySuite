# Funkey Monkey — API & database reference

All staff endpoints take `Authorization: Bearer <token>` from `POST /api/auth/login` and are scoped to
the signed-in branch. Errors are `{"error": "<message for the screen>"}` with a 4xx status. Bodies and
responses are JSON, camelCase. Money is in rupees, **GST-inclusive**.

Role groups (`app/services/fm_common.py`):

| Group | Roles |
|---|---|
| ADMIN | super_admin |
| MANAGERS | super_admin, manager |
| RECEPTION | MANAGERS + staff |
| GATE | RECEPTION + gate_operator |
| PARTY_VIEW | MANAGERS + staff, party_manager, accountant |
| PARTY_ADMIN | MANAGERS + party_manager |
| POS | RECEPTION + cafe_staff, retail_staff |
| STOCK | MANAGERS + cafe_staff, retail_staff |
| CATALOG_ADMIN | MANAGERS |
| FINANCE | MANAGERS + accountant |
| CUSTOMER_VIEW | RECEPTION + accountant, party_manager |

---

## Core (`app/blueprints/fm_core.py`)

| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/fm/settings` | everyone | Branch business rules (gate, party, POS) |
| PATCH | `/api/fm/settings` | MANAGERS, party_manager (party* keys only) | Change rules; validated and audited |
| GET | `/api/fm/overview?date=` | FINANCE | Central dashboard: revenue by module/method, tickets, inside now vs capacity, parties, café/retail, pending, refunds, 14-day chart, hourly entries, recent transactions, alerts |
| GET | `/api/fm/reports?from=&to=` | FINANCE | Daily revenue, passes, hourly entries, parties by status/package/theme/add-on, top products, inventory, refunds, top customers |
| GET | `/api/fm/transactions?from=&to=&module=&method=&kind=&q=` | FINANCE | Unified ledger lines + totals |
| GET / POST | `/api/fm/cash-reconciliation` | FINANCE | Expected takings per method for a day; save a drawer count (variance → audit log) |
| GET | `/api/fm/families?q=` | CUSTOMER_VIEW | Search by name, mobile, kid, ticket no., wristband code, booking no., invoice no. |
| GET / PATCH | `/api/fm/families/<id>` | CUSTOMER_VIEW / RECEPTION | Family 360°: kids, waivers, tickets, visits, parties, orders, ledger, open tab, party balance, today's combined bill |
| GET | `/api/fm/messages` | MANAGERS | Notification log (sent / simulated / failed) |
| GET | `/api/fm/audit?action=` | MANAGERS | Audit log |
| GET | `/api/fm/roles` | everyone | Role labels |

## Payments — simulated gateway (`app/blueprints/fm_payments.py`, `app/services/payment_gateway.py`)

Public (the parent paying is not signed in); everything keys off the server-issued `order_ref`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/payments/orders/<order_ref>` | What the checkout page shows |
| POST | `/api/payments/simulate/<order_ref>` | `{outcome: success\|failure, method}` → `{paymentId, signature}` (the "bank" step) |
| POST | `/api/payments/verify` | `{orderRef, paymentId, signature}` → HMAC verified, payment applied once, `{returnUrl}` |
| POST | `/api/payments/webhook` | Signed (`X-Simulated-Signature`) `payment.captured` / `payment.failed`; idempotent |
| GET | `/pay/checkout/<order_ref>` | Checkout page (test-mode banner) |

Same protocol as Razorpay (server order → client checkout → `HMAC_SHA256(order_id|payment_id)` → webhook).
Going live = a `RazorpayGateway` class with the same three methods + keys in `.env`.

## Gate ticketing (`app/blueprints/fm_gate.py`)

| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/ticket-types[?all=1]` | GATE | Passes on sale |
| POST / PATCH | `/api/ticket-types[/<id>]` | MANAGERS | Create / edit passes (audited) |
| GET | `/api/tickets/family?phone=` | RECEPTION | Family, kids, waiver status, open tickets |
| POST | `/api/tickets/quote` | RECEPTION | Price + GST breakdown |
| POST | `/api/tickets/orders` | RECEPTION | Sell: `{phone, parentName, email?, ticketTypeId, kids:[{childId}\|{name,age}], discount?:{type,value,reason}, paymentMethod: cash\|upi\|card}` |
| GET | `/api/tickets/orders`, `/api/tickets/orders/<id>` | RECEPTION / GATE | Today's sales; one sale with tickets |
| GET | `/api/tickets/<id>`, `/api/tickets/print-data` | GATE | Ticket; data for print pages |
| POST | `/api/tickets/<id>/wristband/print` | GATE | Record a (simulated) band print; reprint needs reason or manager; audited |
| POST | `/api/tickets/<id>/override` | MANAGERS | Manual entry/exit with reason (logged as manual scan + audit) |
| POST | `/api/tickets/<id>/void` | MANAGERS | Void, optional refund (refund payment row) |
| POST | `/api/gate/scan` | GATE | `{code, direction: auto\|in\|out}` → `valid \| reentry \| exit \| already_used \| expired \| no_waiver \| void \| not_inside \| invalid` — all rules server-side. `already_used` also when the ticket was closed by a Live Floor "leaving for good" check-out (status `closed`) or the kid is checked in on another visit |

Live Floor check-out (`PATCH /api/checkins/<id>`) of a kid who came in through the gate (`gateInside` on the
list) takes `leaving: final | return` — `final` closes the ticket, `return` keeps the time left for a re-entry;
absent keeps it open as before. A visit reopened by a re-entry keeps its first check-out's return-gift answer.
Checking out a kid not yet through the gate is refused (`NOT_ENTERED_YET`: void the ticket instead). A reception
check-in of a kid whose ticket still has time today is refused with `ticketTimeLeft` / `canOverride`; a manager
can send `overrideTicket: true`, which closes that ticket. Visits carry `enteredAt` (the real entry time) beside
`checkInTime` (the countdown base).
| GET | `/api/gate/stats`, `/api/gate/entries?date=&status=&q=` | GATE | Inside now / capacity; play sessions list |
| GET | `/api/public/waiver[?r=<token>]` | public | Active waiver text; with a request token, that branch's text and `prefill` (phone, parent, email, `kids` to sign for, the family's `otherKids`). Expired / unknown token → `410` |
| POST | `/api/public/waivers` | public | Sign (`signature` = PNG data URL from the pad). `children`: names or `{childId}` / `{name, confirmNew}`; `requestToken` fixes the branch and mobile number. A name very close to a kid on record → `409` with `suggestions` |
| POST | `/api/waivers/requests` | GATE | `{phone, parentName?, email?, kids:[{childId?, name}]}` → `{token, url: "/waiver?r=…"}` — the link the counter's QR / Sign at counter open (valid 24 h) |
| GET | `/api/waivers/status?phone=` | GATE | Family waiver state: `valid`, `kids` (each with `covered`), `coveredChildIds`, `coveredNames`, `needsResign` / `olderVersion` |
| GET / POST | `/api/waivers/versions`, `POST /api/waivers/versions/<id>/activate` | MANAGERS | Waiver versions |
| GET | `/api/waivers/signatures?q=` / `<id>` | GATE / MANAGERS | List (no sensitive fields) / detail with medical, emergency, signature (every view audited) |
| GET | `/t/<token>/qr.svg`, `/t/<token>/barcode.svg`, `/qr.svg?path=` | public | QR (`FMK1:<token>`) / Code128 / same-site link QR |
| GET | `/admin/print/tickets`, `/admin/print/wristbands` | page | Print previews (A4 tickets; 25 × 254 mm bands) |

## Party booking (`app/blueprints/fm_party.py`)

Public portal (no login): `GET /api/public/party/config`, `GET …/calendar?month=YYYY-MM`,
`GET …/availability?date=`, `POST …/quote`, `POST …/hold` (`acceptTerms`, `paymentOption: deposit|full`;
409 if the slot was just taken), `GET …/bookings/<token>`, `POST …/bookings/<token>/pay`,
`GET …/bookings/<token>/calendar.ics`.

| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/party/catalog`, `/board?date=`, `/calendar`, `/bookings?from&to&status&q`, `/bookings/<id>` | PARTY_VIEW | Setup data, day board (rooms × slots), list, detail |
| POST | `/api/party/quote`, `/api/party/bookings` | desk (MANAGERS, staff, party_manager) | Counter booking, optional payment |
| POST | `/api/party/bookings/<id>/payments`, `/payment-link`, `/resend` | desk | Take cash/UPI/card; send pay link; resend confirmation |
| POST / PATCH | `/api/party/bookings/<id>/reschedule`, `PATCH /<id>`, `/cancel`, `/complete`, `/resolve` | PARTY_ADMIN | Move slot (lock moves atomically), re-price, cancel + refund, complete, clear "needs attention" |
| POST / PATCH / DELETE | `/api/party/setup/{packages\|addons\|rooms\|slots}[/<id>]`, `/setup/blackouts[/<id>]` | PARTY_ADMIN | Catalogue (price changes audited) |

Double-booking guard: `party_bookings.slot_lock` (`room:date:slot`) has a **unique index** and is set
while a booking occupies its slot (pending hold, partially paid, confirmed, completed). Lapsed holds
are released on every read and by the scheduler.

## Café & retail POS (`app/blueprints/fm_pos.py`)

| Method | Path | Roles | Purpose |
|---|---|---|---|
| GET | `/api/pos/catalog`, `/products/lookup?code=`, `/resolve?code=` | POS | Till catalogue; barcode/SKU lookup; resolve any scan (product, wristband, ticket, band, booking, mobile) |
| GET | `/api/pos/customers/search?q=`, `/context/<customer_id>` | POS | Link a family; kids playing, today's parties |
| POST | `/api/pos/quote`, `/api/pos/orders` | POS | Price; sell: `{items:[{productId,quantity,discount?}], discount?, mode: pay\|tab, payments:[{method,amount}], customerId?, checkinId?, gateTicketId?, partyBookingId?}` |
| GET | `/api/pos/orders[/<id>]`, `/orders/<id>/receipt.html`, `/summary`, `/tabs` | POS + gate_operator + accountant | Orders, 80 mm receipt, day summary, open tabs |
| POST | `/api/pos/tabs/settle` | POS | Pay a family's/session's tab in one go |
| GET | `/api/pos/tabs/unpaid[?date=YYYY-MM-DD]` | POS + gate_operator + accountant | Every unpaid tab by family, grouped by age (today / 1–7 days / older), with "left without paying", the reason and the last reminder |
| POST | `/api/pos/tabs/remind` | POS | `{customerId}` — WhatsApp reminder of what the family owes (at most one per 12 hours) |
| POST | `/api/pos/orders/<id>/send-receipt` | POS | Notify the receipt |
| POST | `/api/pos/orders/<id>/void`, `/refund` | MANAGERS | Void a tab rung up by mistake (restocks); full/partial refund with restock |
| POST | `/api/pos/orders/<id>/write-off` | MANAGERS | `{reason}` — a tab the family never paid: status `written_off`, nothing restocked |
| GET | `/api/checkins/<id>/tab` | super_admin, manager, staff | The unpaid tab a kid's check-out collects (this session/ticket; the whole family's when it is the last kid playing) |
| PATCH | `/api/checkins/<id>` | super_admin, manager, staff | Check-out also takes `tab: {orderIds, action: settle\|leave, paymentMethod, upiAmount?, reason?}`; a client that omits `tab` checks out as before and the tab stays owed |

A manager's manual check-out (`POST /api/tickets/<id>/override`, `action: out`), voiding a ticket
(`POST /api/tickets/<id>/void`), cancelling a visit (`POST /api/checkins/<id>/cancel`) and completing a party
(`POST /api/party/bookings/<id>/complete`, for café orders put on the party's bill) take the same `tab` object.
Override, void and party completion refuse an unanswered tab with `409` and `openTab`; check-out and cancel
from a client that omits `tab` go through and the tab stays owed with a note saying how the kid left.

A tab can't be opened on a visit that has already closed (`409`), a family's tab isn't held open by a sibling
whose ticket hasn't been scanned in, and reminders are refused while the family has a kid playing.

Tab rules in `/api/fm/settings`: `posTabLimit` (₹ a family may owe, 0 = none), `posTabBlockOld` (no new tab
while an earlier day's is unpaid), `gateHoldUnpaidTab` (the gate answers `unpaid_tab` instead of letting the
kid out; a manager's manual exit still works).
| GET / POST / PATCH | `/api/pos/categories`, `/api/pos/products` | read STOCK+FINANCE / write CATALOG_ADMIN | Catalogue |
| POST / GET | `/api/pos/stock`, `/stock/movements`, `/low-stock`, `/inventory-report` | STOCK (+FINANCE reads) | Purchases, adjustments, history, low stock, valuation |

---

## Birthday enquiries — lead sources (`app/blueprints/enquiries.py`)

Webhooks (no sign-in). With `ENQUIRIES_ENABLED=false` every route below answers 404.

| Method | Path | Auth | Notes |
|---|---|---|---|
| POST | `/webhooks/periskope` | `x-periskope-signature` (PERISKOPE_SIGNING_KEY) | WhatsApp `message.created`. A message from an `AGENCY_NUMBERS` number → one enquiry per person / sheet row (`{"result": "agency", "enquiries": n}`) |
| GET | `/webhooks/meta` | `hub.verify_token` = META_VERIFY_TOKEN | Subscription handshake: echoes `hub.challenge`, else 403 |
| POST | `/webhooks/meta` | `X-Hub-Signature-256` (META_APP_SECRET) | `object: page` (leadgen + Messenger) and `object: instagram` (DMs). 401 bad signature; 503 without a secret unless the simulator is allowed; 200 `EVENT_RECEIVED`; 500 → Meta retries; idempotent |
| POST, OPTIONS | `/webhooks/google-leads` | `google_key` = GOOGLE_LEAD_KEY (constant-time) | Google Ads lead form. 200 `{}`; 401 `{"message": "Invalid google_key."}`; 400 not an object / no `lead_id`; CORS on this route only; `google_key` never stored |

Staff API (Super Admin and Branch Managers; visibility as for every enquiry).

| Method | Path | Who | Notes |
|---|---|---|---|
| GET | `/api/enquiries?source=` | STAFF | Source filter: `whatsapp`, `facebook_form`, `instagram_form`, `messenger`, `instagram_dm`, `google_form`, `agency`. Rows carry `source`, `sourceLabel`, `needsReview`, `agencyName`, `formName` |
| GET | `/api/enquiries/summary` | STAFF | Adds `sources: {whatsapp: n, facebook_form: n, …}`: how many enquiries this person can see came from each source (the counts in the Source dropdown) |
| GET | `/api/enquiries/<id>` | STAFF | Adds `lead: {formName, campaignName, adName, agencyName, answers:[{question, answer}]}`, `contact.channel`; messages carry `channel`, `hasFile` |
| GET | `/api/enquiries/<id>/messages/<mid>/file` | STAFF | Download a kept file (an agency's sheet) |
| POST | `/api/enquiries/simulate/<kind>` | Super Admin, simulator allowed (else 404; managers 403) | `whatsapp`, `facebook_form`, `instagram_form`, `messenger`, `instagram_dm`, `agency_text`, `agency_excel` → `{enquiryId, enquiryIds, label, name}`; `google_form` → `{mode: "browser", webhookUrl, body, leadId}` for the browser to post |
| GET | `/api/enquiries/simulate/lookup?leadId=sample-…` | as above | The enquiry a sample Google lead became |
| POST | `/api/enquiries/simulate/clear` | as above | Deletes simulated data only → `{removedEnquiries, removedMessages}` |

New nullable columns (added by `_ensure_schema` to an existing database): `birthday_enquiries.source`
(existing rows set to `whatsapp`), `external_id` (unique), `form_name`, `campaign_name`, `ad_name`,
`form_answers_json`, `agency_name`, `needs_review`; `wa_contacts.channel`, `external_id` (unique);
`wa_messages.channel`, `stored_file`.

## Database changes (migrations)

No existing table was dropped or rewritten. Everything below is **new** and is created by
`db.create_all()` on startup (`app/fm_models.py`); `app/__init__.py::_ensure_schema` remains the
place for additive nullable columns on existing tables, and none were needed.

| Table | Module |
|---|---|
| `fm_settings` | branch rules (one row per branch) |
| `ticket_types`, `ticket_orders`, `gate_tickets`, `wristbands`, `gate_scans`, `waiver_versions`, `waiver_signatures`, `waiver_requests` | gate ticketing (a signature names its kids in `child_ids_json`; the gate admits a kid only when a valid signature names them) |
| `party_rooms`, `party_slots`, `blackout_dates`, `party_packages`, `party_addons`, `party_bookings` | parties |
| `product_categories`, `products`, `pos_orders`, `pos_order_lines`, `stock_movements` | POS |
| `payments`, `gateway_orders`, `audit_log`, `notification_log` | shared |

Gate tickets create a row in the existing `checkin_sessions` per kid, so they appear on the Live
Floor and in the original play reports.

Startup seeding (`app/services/fm_seed.py`) gives each branch a default catalogue (5 passes, waiver
v1, 3 rooms, 4 slots, 3 packages, 6 themes, 8 services, 10 categories, 29 products) only where that
part is empty; edits are never overwritten.

**Production database:** run the app once against the MySQL database (or `flask --app wsgi init-db`);
the new tables are created automatically. Back up first (`mysqldump`), as before any release.

## Money rules

* Revenue comes only from `payments` (new modules) plus the original console's own visit bills,
  package sales and events, through `app/services/ledger.py`.
* A gate ticket's visit row is **not** counted again; its money is the `ticket_order` payment.
* A café order on a tab is owed, not revenue, until settled; settling writes the payment rows.
* Refunds are `kind="refund"` payment rows (or original-console cancellation refunds) and come off net.
* GST is inside every price; the tax part is `price × rate / (100 + rate)`, split equally into CGST/SGST.
