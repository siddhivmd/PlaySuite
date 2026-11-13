# Funkey Monkey — Test Plan

Version 1.0 · 12 November 2026 · Build for the client demo on 16 November 2026

This document lists everything to test before the demo and before any deployment: the three new
modules (gate ticketing, party booking, café & retail POS), the central administration screens,
roles and security, and a regression pass over the original play-zone console.

**How to use it**

* Work through the sections in order the first time; later rounds can focus on what changed.
* Each test has an **ID**, **priority** (P0 = must pass for the demo, P1 = should pass, P2 = nice to have),
  the **role** to sign in as, the **steps** and the **expected result**.
* Record the result in the **Result** column: ✅ pass, ❌ fail, ⚠️ pass with remarks, ⏭️ not run.
  For every ❌, raise a bug using the template in section 14.
* Unless stated otherwise, money is in rupees and every price **includes GST**.

---

## 1. Test environment

### 1.1 Where to test

Test on the hosted demo — nothing to install:

| What | Link |
|---|---|
| Public website | https://funkeymonkey.idyllictechnology.com |
| Party booking portal | https://funkeymonkey.idyllictechnology.com/party/book |
| Safety waiver | https://funkeymonkey.idyllictechnology.com/waiver |
| Staff login | https://funkeymonkey.idyllictechnology.com/login |

The demo data on the hosted site is reset by the developers before each test round and before the
client demo. Everything you create there is test data.

Developers who want their own copy (e.g. to fix a bug, section 16) can run it locally:

```powershell
cd funkeymonkey
python -m venv .venv ; .venv\Scripts\activate
pip install -r requirements.txt
python scripts\seed_funkeymonkey_demo.py          # builds demo\funkeymonkey_demo.db, dated today
$env:DEMO='1'; flask --app wsgi run --host 0.0.0.0 --port 5000
```

* Local staff console: `http://localhost:5000/login` · public site: `http://localhost:5000/`
* Reset local data at any time: stop the server, run the seed script again, start the server.
* Run the seed again **on each test day** — sample data is placed relative to the current date.

### 1.2 Accounts (password `Demo@2026`)

| Role | Email | Home page after login |
|---|---|---|
| Super Admin | admin@funkeymonkey.demo | Overview |
| Branch Manager | manager@funkeymonkey.demo | Overview |
| Reception | reception@funkeymonkey.demo | Ticket Counter |
| Gate Operator | gate@funkeymonkey.demo | Gate Scanner |
| Party Manager | parties@funkeymonkey.demo | Party Bookings |
| Café Staff | cafe@funkeymonkey.demo | Point of Sale (Café) |
| Retail Staff | shop@funkeymonkey.demo | Point of Sale (Retail) |
| Accountant | accounts@funkeymonkey.demo | Overview |

Tip: use one Chrome profile (or incognito window) per role so several roles can be open at once.

### 1.3 Sample data the seed creates

| Data | Detail |
|---|---|
| Families | 22 families; 21 have signed waivers. **Rahul Sharma 9876543210 is NOT registered** (walk-in for tests). |
| History | ~13 days of ticket sales, gate entries/exits and café/retail orders |
| Today | ~14 kids inside, 2 families already exited, 3 paid café orders, **1 open café tab** (Divya Reddy 9890011223) |
| Parties | 14 bookings: 5 completed (past), upcoming deposit-paid and fully-paid, 1 **awaiting payment**, 1 **cancelled with refund**, 1 party **tonight** (Aditi, Jungle Hall, Evening) |
| Stock | Rainbow Cupcake and Glow Ball deliberately **low** |
| Cash count | Yesterday's drawer count saved with a ₹50 shortfall |

Useful values: band codes and ticket numbers appear on the **Play Sessions** page; booking numbers on
**Party Bookings**; product barcodes on **Products & Stock**.

### 1.4 Devices and browsers

| Device | Browser | Used for |
|---|---|---|
| Laptop/desktop 1366×768 or larger | Chrome (latest) — primary | All staff screens |
| Tablet 1024×768 (or Chrome device toolbar) | Chrome | POS, Gate |
| Phone ~390×844 | Chrome Android / Safari iOS | Party portal, waiver, checkout |
| Laptop | Edge, Firefox | Compatibility pass (section 12) |
| Optional | USB barcode scanner (keyboard mode) | Gate and POS scanning |

---

## 2. Smoke test (run first, ~10 minutes) — all P0

| ID | Role | Steps | Expected | Result |
|---|---|---|---|---|
| SM-01 | — | Open `/` | Funkey Monkey landing page, 5 passes and 3 party packages listed, no errors | |
| SM-02 | — | Open `/party/book`, `/waiver`, `/privacy` | Each page loads with Funkey Monkey branding | |
| SM-03 | each role | Sign in with each of the 8 accounts | Lands on the home page in 1.2; sidebar shows only that role's links | |
| SM-04 | Super Admin | Click every sidebar link | Every page loads; no blank page, no "Something went wrong" | |
| SM-05 | — | Open `/about`, `/birthday`, `/does-not-exist` | `/about` → home; `/birthday` → party portal; unknown → Funkey Monkey 404 page | |
| SM-06 | — | Check every public page, receipt and PDF for old branding or another business's name, address or phone | Only Funkey Monkey details appear anywhere | |

---

## 3. Gate ticketing

### 3.1 Ticket counter — selling passes

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| TC-01 | P0 | Reception | Ticket Counter → enter `9876543210` → Find | "New family"; parent name field empty; waiver panel says **Waiver needed** with a QR code | |
| TC-02 | P0 | Reception | Enter an existing family's number (e.g. 9823011122) | Parent name filled, kids listed as checkboxes, waiver panel green with validity date | |
| TC-03 | P1 | Reception | Enter `12345` or `5123456789` → Find | Error: valid 10-digit mobile starting 6–9 | |
| TC-04 | P0 | Reception | For a new family, type a kid name → **Add kid** (twice) | Both kids appear ticked | |
| TC-05 | P0 | Reception | Select **2 Hour Play Pass**, 2 kids | Summary: 2 × ₹799 = ₹1,598; Taxable ₹1,354.24; CGST 9% ₹121.88; SGST 9% ₹121.88 | |
| TC-06 | P1 | Reception | Select **Group Pass (8+ kids)** with 2 kids | Sale refused / button disabled with "needs 8+ kids" | |
| TC-07 | P0 | Reception | Payment **Cash** → Take payment & issue tickets | Tickets screen with one ticket per kid, each with QR + barcode + ticket number | |
| TC-08 | P0 | Reception | Repeat a sale with **UPI**, then with **Card** | Both succeed; method shown on the tickets screen | |
| TC-09 | P0 | Reception | Discount 10 % with reason "Member offer" | Total reduced by 10 %; sale succeeds | |
| TC-10 | P0 | Reception | Discount 25 % | Refused — reception is capped at the staff discount limit (default 10 %) | |
| TC-11 | P1 | Manager | Discount 25 % with a reason | Allowed for a manager | |
| TC-12 | P1 | Reception | Discount without a reason | Refused, asks for a reason | |
| TC-13 | P1 | Manager | Audit Log → filter "discount" | Each discounted sale is listed with who, amount and reason | |
| TC-14 | P0 | Reception | Try to sell again for a kid who already has an unused/active ticket today | Kid's checkbox disabled / sale refused (no double ticket) | |
| TC-15 | P1 | Reception | Family profile → **Sell tickets** button | Ticket Counter opens with the family already looked up | |
| TC-16 | P1 | Reception | Ticket Counter → today's sales list | New sale listed with time, pass, kids, amount, method | |
| TC-17 | P0 | Reception | After a sale, open **Live Floor** | Each ticketed kid appears as playing, with remaining time matching the pass | |

### 3.2 Digital waiver

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| WV-01 | P0 | — (phone) | Scan the waiver QR from the counter (or open `/waiver?phone=9876543210`) | Mobile form opens with phone pre-filled and the full waiver text | |
| WV-02 | P0 | — | Fill parent name, 2 kids, emergency contact, tick both boxes, sign with finger, submit | Success screen with "valid until" date | |
| WV-03 | P0 | — | Submit without signing | Error: please sign | |
| WV-04 | P0 | — | Submit without ticking the consent boxes | Error, not saved | |
| WV-05 | P1 | — | Submit with no children | Error: add at least one child | |
| WV-06 | P1 | — | **Clear** the signature pad, then submit | Error: please sign | |
| WV-07 | P0 | Reception | Back at the counter press Find again | Waiver panel turns green; kids from the waiver are listed | |
| WV-08 | P1 | Reception | Click **Sign at counter** | Waiver opens in a new tab marked as counter signing | |
| WV-09 | P1 | Manager | Passes & Waivers → **Signed waivers** → search the phone → open | Shows signature image, emergency contact, medical notes | |
| WV-10 | P1 | Reception | Open the same signature detail | Medical/emergency/signature **not** visible to reception | |
| WV-11 | P1 | Manager | Audit Log | The waiver view by the manager is recorded | |
| WV-12 | P1 | Manager | Waiver versions → create v2 with new text → activate | v2 active; v1 kept in the list; public `/waiver` now shows v2 | |
| WV-13 | P1 | Gate | Scan a ticket of a family whose only waiver is v1 (after v2 activation) | **NO WAIVER** — only the active version counts, so the family must sign v2 | |
| WV-14 | P2 | — | Medical notes: enter "Peanut allergy" | Saved; visible to managers only | |

### 3.3 QR codes, barcodes and wristbands

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| WB-01 | P0 | Reception | After a sale → **Print tickets** | A4 print preview, one ticket per kid with QR, barcode, ticket no., pass, valid-until | |
| WB-02 | P0 | Reception | **Print wristbands** | Band preview sized 25 × 254 mm; child name, band code (FM-xxxxx), QR, pass, valid-until, masked parent phone | |
| WB-03 | P1 | Reception | Switch template Standard ↔ Compact | Layout changes; both printable | |
| WB-04 | P1 | Reception | **Print** | Browser print dialog opens (choose "Save as PDF" if no printer) | |
| WB-05 | P1 | Reception | **Send to wristband printer** | Marked "simulated"; print count increases to 1 | |
| WB-06 | P0 | Reception | Send again (reprint) without a reason | Asked for a reason; refused without it | |
| WB-07 | P1 | Reception | Reprint with reason "Band torn" | Allowed; count 2; Audit Log shows the reprint and reason | |
| WB-08 | P1 | Manager | Reprint without a reason | Allowed for a manager (audited) | |
| WB-09 | P1 | any | Scan the printed QR with a phone camera app | Reads `FMK1:` followed by a long random code (no personal data in the QR) | |
| WB-10 | P2 | — | Scan the ticket barcode with a USB scanner into Notepad | Types the ticket number | |

### 3.4 Gate scanner

Codes accepted: wristband QR (`FMK1:…`), band code (`FM-xxxxx`), or ticket number (`TKT-FKM-…`).
Note: the page ignores the **same code within 2.5 seconds** (protects against scanner double-reads) —
wait 3 seconds before a deliberate repeat scan.

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| GT-01 | P0 | Gate | Gate Scanner → type a new ticket's band code → Enter (direction **Auto**) | Green **VALID**, child name, pass, time left; "Inside now" +1; beep | |
| GT-02 | P0 | Gate | Wait 3 s, scan the same code again (Auto) | **ALREADY USED** / duplicate scan, entry time shown | |
| GT-03 | P0 | Gate | Scan `FMK1:fake123` | **INVALID** | |
| GT-04 | P0 | Gate | Direction **Exit** → scan an active kid | **EXIT**; inside count −1; kid leaves **Live Floor** and appears on **Checked Out Today** | |
| GT-05 | P0 | Gate | Direction **Entry** → scan the same kid | **RE-ENTRY 1 of 2 · <time> left** — the play clock was paused while outside, so the time left is what remained at the exit; kid is back on **Live Floor** counting down that time and off **Checked Out Today** | |
| GT-06 | P1 | Gate | Exit and re-enter until the limit (default 2 re-entries) | Third re-entry refused | |
| GT-07 | P1 | Gate | Direction Exit → scan a kid who has not entered | **NOT INSIDE** | |
| GT-08 | P0 | Gate | Sell a ticket to a family **without** a waiver, scan it | **NO WAIVER** — entry refused | |
| GT-09 | P1 | Manager | Gate rules → turn off "waiver required" → repeat GT-08 | VALID; turn the rule back on afterwards | |
| GT-10 | P1 | Gate | Scan a voided ticket (see EN-07) | **VOID** | |
| GT-11 | P1 | Gate | Scan a ticket whose play time has run out / validity passed (yesterday's ticket number from Play Sessions with yesterday's date) | **EXPIRED** | |
| GT-12 | P0 | Gate | Exit-scan a kid of **Divya Reddy** (9890011223, open café tab) | EXIT plus a warning showing the unpaid tab amount | |
| GT-13 | P1 | Gate | Plug in a USB barcode scanner, scan a printed band | Code enters the box and submits automatically | |
| GT-14 | P2 | Gate | **Use camera** in Chrome, hold a ticket QR to the webcam | Scans and shows the result; on unsupported browsers a clear message appears | |
| GT-15 | P1 | Gate | **Gate mode** (full screen) | Large result display; exit button works | |
| GT-16 | P1 | Gate | Recent scans list | Every scan listed with result and time, including refusals | |
| GT-17 | P1 | Gate | Entries today / Refused today counters | Increase correctly after GT-01…GT-08 | |
| GT-18 | P0 | Reception, Gate | Kid inside → **Live Floor → Checkout** (not at the gate); then open Play Sessions and Gate; later scan the band with direction **Entry** | Play Sessions shows **Exited** and Inside now −1; Recent scans shows a manual exit "Checked out on the Live Floor"; an Exit scan says NOT INSIDE. Re-entry shows **RE-ENTRY · <time> left** with the time that was left at the check-out, and the kid is back on the Live Floor | |

### 3.5 Play sessions (entry management)

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| EN-01 | P0 | Gate | Play Sessions | Today's tickets: child, parent, ticket no., pass, entry, expected exit, remaining time (live countdown), status | |
| EN-02 | P0 | Gate | Filter by status Not entered / Active / Exited / Expired | Lists filter correctly | |
| EN-03 | P1 | Gate | Search by child name, phone, ticket number | Matches found | |
| EN-04 | P1 | Gate | Change date to yesterday | Yesterday's tickets shown | |
| EN-05 | P0 | Manager | Manual check-in on a Not entered ticket with reason | Becomes Active; Audit Log + recent scans show a **manual** entry | |
| EN-06 | P1 | Gate | Try manual check-in as gate operator | Not available / refused | |
| EN-07 | P1 | Manager | **Void** a ticket with refund ₹ amount | Status Void; refund appears in Transactions as a refund line | |
| EN-08 | P1 | Manager | Reprint wristband from Play Sessions | Works as WB-07/08 | |

### 3.6 Passes & gate rules setup

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| PS-01 | P1 | Manager | Passes & Waivers → **Add pass** "Toddler 45 min", ₹349, GST 18 % | Appears on the Ticket Counter and landing page | |
| PS-02 | P1 | Manager | Edit price of 1 Hour pass to ₹549 | New sales use ₹549; Audit Log shows the change | |
| PS-03 | P1 | Manager | Deactivate a pass | Disappears from counter and landing page; old tickets unaffected | |
| PS-04 | P1 | Manager | Gate rules: capacity 20, max re-entries 1, staff discount 5 % | Saved; Gate capacity meter and counter discount limit follow the new values | |
| PS-05 | P1 | Manager | Enter invalid values (capacity 0, discount 150) | Refused with a clear message | |

---

## 4. Birthday party booking

### 4.1 Public booking portal (test on a phone)

| ID | Pri | Steps | Expected | Result |
|---|---|---|---|---|
| PB-01 | P0 | Open `/party/book` | Step 1: month calendar; past days greyed; green days show free-slot counts | |
| PB-02 | P1 | Move to next month and back | Calendar updates | |
| PB-03 | P0 | Pick a green date | Step 2 lists slots with availability; taken slots disabled | |
| PB-04 | P1 | Pick a date that is fully booked / closed / too soon (today, min 1 day ahead) | Not selectable or marked unavailable | |
| PB-05 | P0 | Choose slot → room | Room cards show capacity; rooms already booked for that slot disabled | |
| PB-06 | P0 | Choose **Premium** package | Shows weekday or weekend price as applicable, inclusions, "most booked" | |
| PB-07 | P0 | Kids/adults steppers | Cannot exceed package max kids or room capacity; extra kids beyond included are charged | |
| PB-08 | P0 | Pick a theme | One theme only; price added | |
| PB-09 | P0 | Pick extras: Birthday cake + Return gifts | Return gifts priced per kid (changes when kid count changes) | |
| PB-10 | P0 | Details: parent, mobile, email, child name, age | Invalid mobile/email refused with a message | |
| PB-11 | P0 | Review | Every choice listed with **Change** links; total, GST, deposit (30 %) vs full payment option; cancellation rule | |
| PB-12 | P1 | Use a **Change** link, alter the package, return to review | Price recalculated | |
| PB-13 | P0 | Choose deposit → **Pay** | Test-mode checkout with banner "NO REAL MONEY"; amount = deposit | |
| PB-14 | P0 | **Simulate a failed payment** | Error "no money was taken"; can retry | |
| PB-15 | P0 | **Pay** | "Payment successful" → confirmation page: booking number, "Confirmed · deposit paid", balance due | |
| PB-16 | P1 | **Add to calendar** | Downloads an .ics file with date/time/venue | |
| PB-17 | P1 | **Pay balance online** on the confirmation page | Checkout for the remaining amount; after paying status becomes Confirmed (fully paid), balance ₹0 | |
| PB-18 | P1 | Book again choosing **Full payment** | Status Confirmed immediately after payment | |
| PB-19 | P0 | **Double-booking:** two browsers, same date/slot/room, both reach Review, press Pay one after the other | First gets checkout; second gets "just booked by someone else" and is sent back to choose a slot | |
| PB-20 | P1 | Reach checkout but don't pay; open the same slot in another browser | Slot shown as held | |
| PB-21 | P1 | After the hold time (default 15 min; set to 2 min in Party Setup → Rules to test quickly) | Slot becomes available again; unpaid booking shows as expired | |
| PB-22 | P1 | Open the confirmation link `/party/booking/<token>` on another device | Same booking shown (link works without login) | |
| PB-23 | P1 | Change one character of the token in the URL | "Booking not found" | |

### 4.2 Party management (staff)

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| PM-01 | P0 | Party Mgr | Party Bookings → **Day board** for the booking date from PB-15 | Booking chip in the right room/slot, coloured by status | |
| PM-02 | P0 | Party Mgr | Open it | Detail: party, guests, add-ons, payments list, GST, balance | |
| PM-03 | P0 | Party Mgr | **Record payment** of the balance (cash/UPI/card) | Status → Confirmed; payment listed; appears in Transactions | |
| PM-04 | P1 | Party Mgr | Today's board | Tonight's party (Aditi, Jungle Hall, Evening) shown with balance due | |
| PM-05 | P0 | Party Mgr | **New booking** at the counter (or click a free cell), take a part payment | Booking created; status Partially paid | |
| PM-06 | P1 | Party Mgr | Counter booking with no payment | Held as Pending for 24 hours | |
| PM-07 | P1 | Party Mgr | **Reschedule** to another free slot | Moves; old slot free; new slot taken; audit entry | |
| PM-08 | P1 | Party Mgr | Reschedule to a slot that is taken | Refused | |
| PM-09 | P1 | Party Mgr | **Modify** kids count / add an extra | Total re-priced; balance updates | |
| PM-10 | P0 | Manager | **Cancel** with reason and refund amount | Status Cancelled/Refunded; refund line in Transactions; slot freed | |
| PM-11 | P1 | Manager | Cancel inside the free-cancellation window vs outside | Guidance text reflects the policy | |
| PM-12 | P1 | Party Mgr | **Mark completed** on a past confirmed party | Status Completed | |
| PM-13 | P1 | Party Mgr | **All bookings** list: filter by date range, status; search by name/phone/booking no. | Correct results | |
| PM-14 | P1 | Party Mgr | **CSV** export | Opens in Excel with all visible bookings | |
| PM-15 | P1 | Party Mgr | **Needs attention** tab | Shows pending/flagged bookings | |
| PM-16 | P1 | Party Mgr | **Resend confirmation** | Message appears in Administration → Messages | |
| PM-17 | P1 | Reception | Open Party Bookings | Can view and take payments; cannot cancel/reschedule | |

### 4.3 Party setup

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| PST-01 | P1 | Party Mgr | Party Setup → Packages → edit Premium price | New price on portal; Audit Log shows price change | |
| PST-02 | P1 | Party Mgr | Add a new theme with emoji and price; deactivate another | Portal shows the new one, hides the deactivated one | |
| PST-03 | P1 | Party Mgr | Add an extra service priced **per kid** | Portal multiplies by kid count | |
| PST-04 | P1 | Party Mgr | Rooms: change capacity; add a room | Portal and board reflect it | |
| PST-05 | P1 | Party Mgr | Slots: remove Monday from a slot | That slot not offered on Mondays | |
| PST-06 | P0 | Party Mgr | **Closed dates**: close next Sunday "Maintenance" | Portal shows the day closed; booking refused | |
| PST-07 | P1 | Party Mgr | Rules: deposit 50 %, hold 2 min, min days ahead 2 | Portal uses the new values | |
| PST-08 | P1 | Party Mgr | Rules: try to change a non-party rule via another screen | Party manager can only change party rules | |

---

## 5. Café & retail POS

### 5.1 Selling

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| POS-01 | P0 | Café | Point of Sale | Opens in **Café** mode; category chips; product tiles with price and stock badges | |
| POS-02 | P0 | Retail | Point of Sale | Opens in **Retail** mode | |
| POS-03 | P1 | Café | Switch Café / Retail / All; tap categories; search "pizza" | Grid filters instantly | |
| POS-04 | P0 | Café | Tap Margherita Pizza ×2, Orange Juice ×1 | Cart lines, quantities, subtotal, GST, total update instantly | |
| POS-05 | P1 | Café | Use +/− and remove on a line | Cart updates; empty cart disables Pay | |
| POS-06 | P0 | Café | **Pay → Cash**, tender ₹1,000 | Change due shown; receipt opens; order in Today's sales | |
| POS-07 | P0 | Café | Pay by **UPI**, by **Card** | Success | |
| POS-08 | P0 | Café | **Split**: part cash + part UPI | Allowed only when parts add up to the total | |
| POS-09 | P1 | Café | Bill discount 10 % with reason | Applied; over the staff limit refused; manager can exceed | |
| POS-10 | P0 | Café | Receipt | 80 mm layout: Funkey Monkey, GSTIN, items, CGST/SGST table, payment, footer; **Print** works | |
| POS-11 | P1 | Café | Sell more than the stock of Rainbow Cupcake (low stock) | Refused with "only N left" | |
| POS-12 | P1 | Café | Type a product barcode (from Products & Stock) in the search box + Enter (or scan) | Product added to cart | |
| POS-13 | P1 | Café | **Today's sales** drawer → reprint a receipt | Receipt opens | |

### 5.2 Linking to families, play sessions and parties

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| LK-01 | P0 | Café | In the search/scan box type `9876543210` (after TC sale for Rahul) | Family linked: name, kids, "2 playing" | |
| LK-02 | P0 | Café | Scan/type a kid's **band code** or wristband QR | Family + that kid's active session linked | |
| LK-03 | P1 | Café | Type a **ticket number** | Same as LK-02 | |
| LK-04 | P1 | Café | Type tonight's **party booking number** | Party linked to the order | |
| LK-05 | P1 | Café | Family profile → **Open POS** | POS opens with the family linked | |
| LK-06 | P0 | Café | With Rahul linked, add pizza + juice (café) and Monkey Plush Toy (switch to Retail) → **Pay** | Order is mixed café + retail; linked to the family | |
| LK-07 | P0 | Café | **Add to tab** with a family linked | Order saved as "On tab"; no payment recorded; Open tabs count +1 | |
| LK-08 | P0 | Café | Add to tab with **no** family linked | Refused: link a family or playing kid first | |
| LK-09 | P0 | Café | **Open tabs** → settle Rahul's tab by cash | Tab paid; payment lines appear in Transactions; tab count −1 | |
| LK-10 | P1 | Café | Try settling the same tab twice (two browsers) | Second attempt refused | |
| LK-11 | P0 | Admin | Families → Rahul Sharma → **Today's combined bill** | Play tickets + pizza + juice + toy listed with one total; items on an unpaid tab marked "tab" | |
| LK-12 | P0 | Admin | Family ledger on the same page | Each payment once (tickets, café/retail split by module), refunds negative | |

### 5.3 Void and refund

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| RF-01 | P1 | Manager | Void an unpaid tab order | Status Void; stock returned; not in revenue | |
| RF-02 | P0 | Manager | Full refund of a paid order (restock on) | Status Refunded; refund line in Transactions; stock returned | |
| RF-03 | P1 | Manager | Partial refund ₹100 | Status Part refunded; net revenue reduced by ₹100 | |
| RF-04 | P1 | Café | Try to refund | Not allowed for café staff | |

### 5.4 Products & stock

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| PR-01 | P1 | Manager | Products & Stock → **Add product** (name, category, SKU, barcode, price, cost, GST, emoji, stock) | Appears on POS immediately | |
| PR-02 | P1 | Manager | Duplicate SKU or barcode | Refused | |
| PR-03 | P1 | Manager | Edit price | POS uses the new price; Audit Log records it | |
| PR-04 | P1 | Manager | Deactivate a product | Hidden from POS | |
| PR-05 | P0 | Café | **Stock in** (purchase entry) 24 × Glow Ball at cost | Stock increases; movement listed with reference | |
| PR-06 | P1 | Café | Adjustment −2 "damaged" | Stock decreases; reason recorded | |
| PR-07 | P1 | Café | Try to edit a product price | Not allowed for café staff | |
| PR-08 | P1 | Manager | **Low stock** tab | Rainbow Cupcake and Glow Ball listed (until topped up) | |
| PR-09 | P1 | Manager | **Inventory report** + CSV | Quantities, cost value and selling value per product | |
| PR-10 | P2 | Manager | Categories: add "Combos" (café) | Appears as a chip on POS | |

---

## 6. Central administration

### 6.1 Overview dashboard

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| OV-01 | P0 | Admin | Overview | 8 tiles: Revenue, Tickets sold, Inside now (with capacity meter), Parties, Café sales, Retail sales, Pending payments, Refunds | |
| OV-02 | P0 | Admin | Sell a ticket, then refresh | Revenue and Tickets sold increase by exactly the sale amount / count | |
| OV-03 | P0 | Admin | Gate entry/exit, then refresh | Inside now changes accordingly | |
| OV-04 | P0 | Admin | Put an order on a tab | Pending payments increase; **Revenue does not** (owed, not received) | |
| OV-05 | P0 | Admin | Settle the tab | Revenue increases; pending decreases — no double counting | |
| OV-06 | P1 | Admin | 14-day revenue chart, Today by module chart, Gate entries by hour | Charts render with tooltips | |
| OV-07 | P1 | Admin | Alerts | Low stock, open tab, booking awaiting payment shown with links | |
| OV-08 | P1 | Admin | Change the date to yesterday | All tiles and lists show yesterday | |
| OV-09 | P1 | Admin | Upcoming parties & Recent transactions tables | Correct and linked to families | |
| OV-10 | P2 | Admin | Leave the page open 1 minute after a new sale elsewhere | Updates by itself (every 30 s) | |

### 6.2 Transactions & cash reconciliation

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| TX-01 | P0 | Accountant | Transactions (today) | All payments and refunds from tickets, parties, café, retail in one list; totals by method | |
| TX-02 | P1 | Accountant | Filter by module, method, type; search by name / reference | Correct subsets and totals | |
| TX-03 | P1 | Accountant | Date range of 7 days; **CSV** | Download contains every line with cash/UPI/card/online columns | |
| TX-04 | P0 | Accountant | **Cross-check:** today's net on Transactions = Overview revenue = Reports net for today | All three equal | |
| TX-05 | P0 | Accountant | Daily cash reconciliation for today: enter counted amounts | Variance per method shown live (green when zero, red otherwise) | |
| TX-06 | P1 | Accountant | **Save count** | Saved with name and time; listed for the day; recorded in Audit Log | |
| TX-07 | P1 | Accountant | Yesterday | Seeded count with ₹50 shortfall visible | |

### 6.3 Reports

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| RP-01 | P0 | Accountant | Reports → 7 days | Net revenue and module tiles; Revenue tab chart and daily table | |
| RP-02 | P1 | Accountant | Presets Today / 7 days / 30 days / This month and custom dates | All refresh correctly; From after To refused | |
| RP-03 | P1 | Accountant | Tabs: Tickets & entries, Parties, Café & retail, Inventory, Payments & refunds, Customers | Each shows data and a working **CSV** button | |
| RP-04 | P1 | Accountant | Tickets & entries | Pass popularity, entries by hour, active sessions now | |
| RP-05 | P1 | Accountant | Parties | Counts by status, by package, popular themes and add-ons | |
| RP-06 | P1 | Accountant | Customers | Top-spending families, linked to their profiles | |

### 6.4 Families

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| FM-01 | P0 | Reception | Families → search by name, mobile, kid's name | Matches | |
| FM-02 | P1 | Reception | Search by ticket number, band code, booking number, invoice number | Finds the family | |
| FM-03 | P0 | Reception | Open a family | Lifetime spend, open tab, party balance, visits, ledger, today's bill, tabs: tickets & visits, parties, café & retail, waivers | |
| FM-04 | P1 | Reception | Ledger **CSV** | Downloads | |
| FM-05 | P1 | — | Same mobile used at counter, waiver and party portal | Only **one** family record exists | |

### 6.5 Team, messages, audit

| ID | Pri | Role | Steps | Expected | Result |
|---|---|---|---|---|---|
| TM-01 | P0 | Admin | Team & Roles → Add a Café Staff member | Created; can sign in and lands on POS | |
| TM-02 | P1 | Admin | Edit name, reset password, change role | Saved; new password works | |
| TM-03 | P1 | Admin | Disable the user | Cannot sign in | |
| TM-04 | P1 | Manager | Add team member | Role list excludes Branch Manager / Super Admin | |
| TM-05 | P1 | Admin | Permission matrix | Matches section 8 | |
| MS-01 | P1 | Manager | Messages after a ticket sale, waiver, party booking, refund | One message per event, status **Simulated**, readable text | |
| AU-01 | P1 | Manager | Audit Log; filter | Discounts, overrides, reprints, refunds, price changes, settings changes, waiver views listed with who/when/details | |

---

## 7. Payments (simulated gateway)

| ID | Pri | Steps | Expected | Result |
|---|---|---|---|---|
| PY-01 | P0 | Checkout page | Banner "TEST MODE · SIMULATED PAYMENT GATEWAY · NO REAL MONEY"; UPI/Card/Netbanking | |
| PY-02 | P0 | Pay | Verified and confirmed; one payment recorded | |
| PY-03 | P0 | Press browser **Back** after paying and open the checkout again | "Already paid"; no second payment | |
| PY-04 | P1 | Failed payment then success | Only the successful one recorded | |
| PY-05 | P1 | Open `/pay/checkout/order_SIMfake` | "Payment not found" | |
| PY-06 | P2 | (Tester with API tools) POST `/api/payments/verify` with a wrong signature | 400 "Payment verification failed" | |

---

## 8. Roles and permissions

Sign in as each role and check access. ✓ = can open/use; — = link hidden **and** direct URL redirects away.

| Screen | Super Admin | Manager | Reception | Gate | Party Mgr | Café | Retail | Accountant |
|---|---|---|---|---|---|---|---|---|
| Overview / Reports / Transactions | ✓ | ✓ | — | — | — | — | — | ✓ |
| Ticket Counter | ✓ | ✓ | ✓ | — | — | — | — | — |
| Gate Scanner / Play Sessions | ✓ | ✓ | ✓ | ✓ | — | — | — | — |
| Party Bookings | ✓ | ✓ | ✓ (view, take payments) | — | ✓ | — | — | — |
| Party Setup | ✓ | ✓ | — | — | ✓ | — | — | — |
| Point of Sale | ✓ | ✓ | ✓ | — | — | ✓ | ✓ | — |
| Products & Stock | ✓ | ✓ | — | — | — | ✓ (stock only) | ✓ (stock only) | — |
| Families | ✓ | ✓ | ✓ | — | ✓ | — | — | ✓ |
| Team & Roles, Messages, Audit, Passes & Waivers | ✓ | ✓ | — | — | — | — | — | — |
| Settings (original console) | ✓ | — | — | — | — | — | — | — |

| ID | Pri | Steps | Expected | Result |
|---|---|---|---|---|
| RL-01 | P0 | For each role, check every row of the matrix via the sidebar | Matches | |
| RL-02 | P0 | For each role, paste the URL of a screen marked — | Redirected to the role's home page | |
| RL-03 | P1 | Sign out, press browser Back | Returns to login, no data shown | |
| RL-04 | P1 | Sign in as reception, change the role in browser storage to super_admin, reload Overview | Server still refuses data (role comes from the server) | |

---

## 9. Security checks

| ID | Pri | Steps | Expected | Result |
|---|---|---|---|---|
| SC-01 | P0 | Enter `<b>Hi</b><img src=x onerror=alert(1)>` as parent name, kid name, booking notes, product name | Shown as plain text or refused; **no alert pops up** anywhere (counter, families, parties, POS, receipts) | |
| SC-02 | P1 | Open any `/api/...` URL in a new browser without signing in | 401 "Authentication required" | |
| SC-03 | P1 | Ticket QR content | Contains only a random token, no name/phone | |
| SC-04 | P1 | Public waiver/party pages | Never show another family's data | |
| SC-05 | P1 | Wrong password 5 times | Error each time; no account details revealed | |
| SC-06 | P2 | View page source of public pages | No secrets/keys in HTML or JS | |

---

## 10. Regression — original play-zone console

These screens existed before and must still work. Use Super Admin / Manager / Reception.

| ID | Pri | Steps | Expected | Result |
|---|---|---|---|---|
| RG-01 | P0 | **Quick Check-in**: register a kid for 30/60 min, take payment | Bill created; kid on Live Floor; receipt PDF opens | |
| RG-02 | P0 | **Live Floor**: extend, add socks, checkout with return gift | Works as before; receipt shows items | |
| RG-03 | P1 | Live Floor: Cancel/Refund a session (manager) | Refund slip; refund appears in Transactions as a refund | |
| RG-04 | P1 | **Checked Out Today**, **Visit History**, **Cancelled Bills**, **My Bills** | Load and list data | |
| RG-05 | P1 | **Hour Packages**: sell a package | Receipt; appears in Transactions (module Hour packages) | |
| RG-06 | P1 | **Events & Birthdays**: add an event booking | Receipt; appears in Transactions (module Events) | |
| RG-07 | P1 | **Gifts & Socks** inventory: add stock | Saved | |
| RG-08 | P1 | **Daily Play Summary**, **Monthly Play Report**, **Frequent Visitors** | Load | |
| RG-09 | P1 | **Kiosk Tablets** and `/kiosk` self check-in → **Kiosk Requests** approve | Works | |
| RG-10 | P1 | **Settings** (Super Admin): prices, WhatsApp switches | Save | |
| RG-11 | P1 | Receipts (visit, package, event PDFs) | Funkey Monkey logo and name; no old branding | |
| RG-12 | P1 | **User Manual** link | Opens the Funkey Monkey PDF | |

---

## 11. Data accuracy (money) — P0

Do these on a freshly seeded system and write down the numbers.

| ID | Steps | Expected | Result |
|---|---|---|---|
| MA-01 | Note Overview revenue R. Sell 1 × 1 Hour pass (₹499) by cash | Revenue = R + 499; Transactions has one ₹499 cash line | |
| MA-02 | Café order ₹250 on a **tab** | Revenue unchanged; Pending +250 | |
| MA-03 | Settle the tab by UPI | Revenue +250; UPI total +250; family ledger shows ₹250 once | |
| MA-04 | Mixed order: pizza ₹249 + toy ₹699 paid by card | Café +249, Retail +699, Card +948 | |
| MA-05 | Refund the toy (₹699) | Retail −699 in net; refunds +699 | |
| MA-06 | Party deposit online ₹X | Parties +X, Online +X; booking balance = total − X | |
| MA-07 | Cancel that party with full refund | Net back to before MA-06; refunds +X | |
| MA-08 | GST: 1 × ₹499 pass | Taxable ₹422.88, CGST ₹38.06, SGST ₹38.06 | |
| MA-09 | GST: 1 × ₹249 pizza (5 %) | Taxable ₹237.14, tax ₹11.86 | |
| MA-10 | Overview revenue = Transactions net = Reports net (same day) | Equal | |

---

## 12. Responsive, browser and usability

| ID | Pri | Steps | Expected | Result |
|---|---|---|---|---|
| UX-01 | P0 | Party portal and waiver on a phone (portrait) | No sideways scrolling; buttons easy to tap; sticky price bar visible | |
| UX-02 | P0 | POS and Gate at 1024×768 | Usable without zoom; big touch targets | |
| UX-03 | P1 | Staff console on a phone | Sidebar collapses to a menu | |
| UX-04 | P1 | Repeat the smoke test in Edge and Firefox | Works (camera scanning may not be available in Firefox) | |
| UX-05 | P1 | Keyboard only on the waiver form | All fields reachable with Tab; focus visible | |
| UX-06 | P2 | Slow network (Chrome DevTools "Slow 3G") on the portal | Loading states shown; no double submissions | |

---

## 13. Known limitations (do not log as bugs)

* Payments are **simulated** (test mode). No real money moves; no Razorpay keys are configured.
* WhatsApp messages are **simulated** and only visible under Messages; email sends only if SMTP is configured.
* Wristband printing uses the browser print dialog; "Send to wristband printer" is simulated.
* Card payments are recorded as a method; there is no card-machine integration.
* Re-entry is allowed only on the day of the first entry, and only while play time is left.
* A waiver covers the whole family (matched by mobile); the gate does not check each child's name.
* A café line refunded in two separate partial refunds can be restocked twice.
* Single branch only (the engine supports more; not configured).
* Two pre-existing automated browser tests from the original codebase fail identically on the original code.

---

## 14. Bug report template

```
ID / Title:
Test case ID:
Role & account:
Device / browser:
Steps to reproduce:
1.
2.
Expected:
Actual:
Screenshot / screen recording:
Severity: Blocker / Major / Minor / Cosmetic
```

---

## 15. Automated tests (for developers)

```powershell
pip install -r requirements-dev.txt
python -m pytest tests --ignore=tests/load -q        # 789 tests, ~18 min
python -m pytest tests/test_fm_core.py tests/test_fm_gate.py tests/test_fm_party.py tests/test_fm_pos.py -q   # new modules only
```

Last run: **789 passed** (12 Nov 2026).

---

## 16. Fixing bugs — code access and pull requests

You have access to the code: **https://github.com/idyllic2016/funkey-monkey**. If you find a bug
you can fix, fix it and raise a pull request (PR). Never push directly to `main` — the live demo
site is deployed from `main`.

1. Clone once: `git clone git@github.com:idyllic2016/funkey-monkey.git` and set it up as in section 1.1.
2. Start from the latest `main`: `git checkout main` then `git pull`.
3. Create a branch named after the test case: `git checkout -b fix/GT-02-duplicate-scan`.
4. Make the change and test it locally (the failing test case + the smoke test).
5. Run the automated tests (section 15) — at least the module you touched.
6. Commit with a clear message, e.g. `Fix GT-02: duplicate scan shown as valid`.
7. Push the branch: `git push -u origin fix/GT-02-duplicate-scan`.
8. Open a PR to `main` on GitHub. In the description write: the test case ID, what was wrong,
   what you changed, how you tested it, and screenshots for anything visual.
9. Ask for a review. After it is merged, the change is deployed to the demo site (see `DEPLOYMENT.md`).

Rules: one bug per PR; keep PRs small; don't change other modules' behaviour without mentioning it;
never commit `.env`, passwords or database files.

---

## 17. Sign-off

| Area | Tester | Date | P0 pass | P1 pass | Open bugs | Signed |
|---|---|---|---|---|---|---|
| Smoke | | | | | | |
| Gate ticketing | | | | | | |
| Party booking | | | | | | |
| POS | | | | | | |
| Administration | | | | | | |
| Roles & security | | | | | | |
| Regression | | | | | | |
| Money accuracy | | | | | | |
| **Ready for demo** | | | | | | |
