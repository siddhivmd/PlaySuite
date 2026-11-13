# Funkey Monkey — Demo Guide

The complete client demo, step by step: what to open, where to click, what to type and what to say.
Follow it from start to end and the demo tells one story — one family's visit from the gate to the
café — and closes with the owner's view of the business.

---

## 1. Before you start

### 1.1 Links

| What | Link |
|---|---|
| Public website | https://funkeymonkey.idyllictechnology.com |
| Staff login | https://funkeymonkey.idyllictechnology.com/login |
| Party booking portal (parents) | https://funkeymonkey.idyllictechnology.com/party/book |
| Safety waiver (parents) | https://funkeymonkey.idyllictechnology.com/waiver |

Running on a laptop instead? Use `http://localhost:5000` in place of the address above (see section 13).

### 1.2 Logins — password `Demo@2026` for every account

| Role | Email | Opens on | Used in |
|---|---|---|---|
| Super Admin | admin@funkeymonkey.demo | Overview | Opening, closing, back office |
| Branch Manager | manager@funkeymonkey.demo | Overview | (optional) |
| Reception | reception@funkeymonkey.demo | Ticket Counter | Demo 1 |
| Gate Operator | gate@funkeymonkey.demo | Gate Scanner | Demo 1 |
| Party Manager | parties@funkeymonkey.demo | Party Bookings | Demo 2 |
| Café Staff | cafe@funkeymonkey.demo | Point of Sale (café) | Demo 3 |
| Retail Staff | shop@funkeymonkey.demo | Point of Sale (retail) | (optional) |
| Accountant | accounts@funkeymonkey.demo | Overview | (optional) |

### 1.3 Set up 15 minutes before the meeting

1. **Reset the demo data the same morning** (section 13). All sample history is dated relative to
   the day it is reset, so "today" looks busy and realistic.
2. Use **Google Chrome**. One browser window keeps only one login at a time, so open **separate
   Chrome profiles or windows** for each person:
   * Window A — **Admin** (admin@) on **Overview**
   * Window B — **Reception** (reception@) on **Ticket Counter**
   * Window C (Incognito) — **Gate** (gate@) on **Gate Scanner**
   * Later in the same windows: Party Manager and Café Staff (log out → log in), or use more profiles.
3. Keep a **phone** ready for the parent's side: the safety waiver and the party booking portal.
4. Optional hardware: a USB barcode scanner works out of the box (it types like a keyboard). A
   wristband printer is not needed — the print preview is enough for the demo.

### 1.4 The demo family

**Rahul Sharma, mobile 98765 43210**, is deliberately **not registered** in the demo data. He is the
walk-in for the whole story: his kids **Aarav** and **Anaya** play, Aarav's birthday party is booked,
and the family eats at the café. At the end, everything appears on one family account.

The screenshots in this guide come from a real run of exactly these steps. Your amounts, codes and
times will differ slightly — that's expected.

---

## 2. The demo at a glance

| # | Part | Who is logged in | Time |
|---|---|---|---|
| 1 | Opening — website, login, Overview | Public site, then Admin | 3 min |
| 2 | Demo 1 — Fast gate ticketing: waiver, tickets, wristbands, gate scan | Reception, Gate, parent's phone | 8 min |
| 3 | Demo 2 — Birthday party booking: online 24/7 booking, payment, party desk | Parent's phone, Party Manager | 7 min |
| 4 | Demo 3 — Café & retail POS: linked to the family, pay or tab, receipt | Café Staff | 5 min |
| 5 | One family account — everything Rahul did today, one bill | Admin | 2 min |
| 6 | Closing — Overview, reports, cash count, roles, audit | Admin | 5 min |
| 7 | Questions (section 11) | — | 5 min |

Total ≈ 35 minutes. If time is short, do parts 1–4 and finish on the Overview.

**The one-line pitch:** *"Funkey Monkey runs the whole venue from one system — tickets at the gate,
birthday parties online, food and toys at the counter — and every rupee lands on one family account
and one ledger."*

---

## 3. Opening — website, login and Overview

### Step 1 · The public website

1. Open **https://funkeymonkey.idyllictechnology.com**.
2. Scroll once to show the play passes and prices, then back up.

![The public website: Book a birthday party, Sign the safety waiver](demo-guide/01-website.jpg)

> **Say:** "This is what parents see. Two things they can do from home: book a birthday party any time
> of day, and sign the safety waiver before they arrive so the counter is quick."

### Step 2 · Staff login

1. Open **/login**. Enter **admin@funkeymonkey.demo** and **Demo@2026** → click **Sign in**.

![Staff login](demo-guide/02-login.jpg)

> **Say:** "Every staff member has their own login. What they see depends on their role — reception
> sees the counter, the gate sees only the scanner, the café sees only the till."

### Step 3 · The Overview (owner's dashboard)

You land on **Overview** automatically.

![Overview: today's revenue by module, tickets, inside now, parties, café, retail, pending, refunds](demo-guide/03-overview.jpg)

Point at, left to right:

* **Revenue** — everything taken today, from all modules.
* **Tickets sold**, **Inside now** (kids on the floor vs. capacity), **Parties**.
* **Café sales** and **Retail sales**, **Pending payments** (party balances + open café tabs), **Refunds**.
* **Revenue — last 14 days** chart, coloured by module, and **Alerts** (low stock, open tab, booking
  awaiting payment).

> **Say:** "This is where the owner starts the day. We'll come back here at the end — after we've sold
> tickets, booked a party and sold food — and you'll see those sales show up here."

---

## 4. Demo 1 — Fast gate ticketing

**Goal:** a new family walks in, signs the waiver on their phone, pays once, gets wristbands, and the
gate lets each child in with one scan — and stops anyone who shouldn't get in.

### Step 4 · Find the family at the counter

**Where:** Window B — Reception (reception@funkeymonkey.demo) · opens on **Ticket Counter**

1. In **1 · Find the family**, type **9876543210** → click **Find**.
2. It's a new number, so type the parent name **Rahul Sharma**.
3. The yellow box says **Waiver needed before entry** and shows a **QR code**.

![Ticket Counter — new family, waiver needed, QR code for the parent](demo-guide/11-counter-new-family.jpg)

> **Say:** "Reception only needs the mobile number. Returning families come up instantly with their
> kids. This is a new family, so the system asks for the safety waiver first."

### Step 5 · The parent signs the waiver on their phone

**Where:** the parent's phone — scan the QR on the counter screen (or open **/waiver**)

1. **Full name**: Rahul Sharma (the mobile number is already filled in from the QR).
2. **Children**: type **Aarav** → tap **+ Add another child** → type **Anaya**.
3. **Emergency contact**: e.g. Sunita Sharma, 98765 00011.
4. Tick the **safety rules** and **terms** boxes.
5. **Sign with a finger** in the signature box → tap **Sign waiver**.

![Waiver on the phone](demo-guide/12-waiver-phone.jpg) ![Signed with a finger](demo-guide/13-waiver-signed.jpg) ![Done](demo-guide/14-waiver-done.jpg)

> **Say:** "The parent does this on their own phone while standing in the queue — or at home. We store
> the waiver version, the exact time, the signature and the device. It's valid for a year, so they sign
> once. If the parent has no phone, reception can tap **Sign at counter** instead."

### Step 6 · Choose the pass and payment

**Where:** back to Window B — Reception

1. Click **Find** again (or **Check again** in the waiver box). The box turns **green — Waiver signed**,
   and **Aarav** and **Anaya** appear ticked.
2. In **2 · Choose the pass**, click **2 Hour Play Pass**.
3. Scroll down to payment → click **UPI**.
4. Look at the **Order summary** on the right: taxable value, **CGST 9 %**, **SGST 9 %**, total ₹1,598.

![Ready to sell — waiver green, two kids, 2 Hour pass, GST split, UPI](demo-guide/15-counter-ready.jpg)

> **Say:** "Prices include GST and the bill splits CGST and SGST automatically. Reception can give a
> discount up to 10 % with a reason; anything more needs a manager, and every discount is logged."

### Step 7 · Take payment and issue tickets

1. Click the big green button **Take ₹1,598 by UPI & issue 2 tickets**.
2. One ticket per child appears, each with a **QR code**, a ticket number and a **band code** (e.g. `FM-DFFB3`).
   **Note Aarav's band code** — you'll type it at the gate.

![2 tickets issued — one QR per child, band codes underneath](demo-guide/16-tickets-issued.jpg)

> **Say:** "One payment, one ticket per child. Each child has their own QR, so the gate tracks every
> child separately — and parents can get the e-ticket on their phone."

### Step 8 · Print wristbands

1. Click **Print wristbands**. A new tab opens with the wristband preview (25 mm × 254 mm thermal band).
2. Show the **Standard** / **Compact** templates. Click **Print** to show the print dialog, then cancel.

![Wristband print preview](demo-guide/17-wristbands.jpg)

> **Say:** "These print on standard thermal wristband printers like Zebra or Honeywell. Each band has
> the child's name, play time and a scannable code. The *Send to wristband printer* button is simulated
> in this demo — direct one-click printing is the next integration step."

### Step 9 · Scan in at the gate — VALID

**Where:** Window C — Gate (gate@funkeymonkey.demo) · opens on **Gate Scanner**

1. Click in the scan box. Type Aarav's band code (e.g. `FM-DFFB3`) and press **Enter** — or scan the
   wristband or the phone QR with a barcode scanner.
2. The screen turns green: **VALID — Aarav — 2 Hour Play Pass — 2 hrs left**. **Inside now** goes up by one.

![Gate Scanner — VALID](demo-guide/18-gate-valid.jpg)

> **Say:** "One scan, one second. Big and colour-coded so the gate staff don't even need to read. Play
> time starts now, at the gate — not when the ticket was bought."

### Step 10 · Try to cheat — ALREADY USED and INVALID

1. **Wait 3 seconds**, then scan the **same code** again → amber **ALREADY USED — already inside since …**.
2. Type `FMK1:fake` and press **Enter** → red **INVALID — ticket not recognised**.

![Same wristband again — ALREADY USED](demo-guide/19-gate-duplicate.jpg) ![A made-up code — INVALID](demo-guide/20-gate-invalid.jpg)

> **Say:** "A wristband can't be passed to a sibling or a friend: the server checks every scan. A
> photocopied or made-up code is rejected."
>
> *Why wait 3 seconds?* The page ignores the same code read twice within 2.5 seconds — handheld
> scanners often double-read.

### Step 11 · Exit and re-entry

1. Under **Direction**, click **Exit**. Scan Aarav's code → blue **EXIT — Goodbye Aarav!**
2. Click **Entry**. Wait 3 seconds, scan again → **RE-ENTRY** with the time left.
3. Click **Auto** to go back to normal (Auto works out entry or exit by itself).

![Exit](demo-guide/21-gate-exit.jpg) ![Re-entry — time keeps counting](demo-guide/22-gate-reentry.jpg)

> **Say:** "Kids can step out to the café or the washroom and come back. Re-entries are limited, and
> the play time keeps counting. If the family has an unpaid café tab, the exit scan warns the staff."

### Step 12 · Play Sessions

1. Click **Play Sessions** in the left menu (or the **Play sessions** button on the gate page).

![Play Sessions — every ticket, status, entry time, time left](demo-guide/23-play-sessions.jpg)

> **Say:** "Every child on the floor: when they came in, when their time ends, who's overstayed.
> Managers can extend, void or refund a ticket from here — always with a reason, which goes into the
> audit log."

---

## 5. Demo 2 — Birthday party booking

**Goal:** a parent books and pays for a party from their phone at any hour, without calling — and the
party desk sees it instantly.

### Step 13 · The parent books online (9 short steps)

**Where:** the parent's phone — open **/party/book** (or tap **Book a party** on the website). Tap **Continue** after each step.

1. **Pick your party date** — green days have free slots. Tap a green date.
2. **Choose a time** — tap a free slot (e.g. 11:00 AM – 1:30 PM).

![Pick a date](demo-guide/30-party-date.jpg) ![Choose a time](demo-guide/31-party-slot.jpg) ![Choose a room](demo-guide/32-party-room.jpg)

3. **Choose your party room** — Jungle Hall, Treehouse Room or Banana Lounge (rooms already taken for
   that slot can't be picked).
4. **Choose a package** — tap **Premium** (Basic, Premium, Deluxe; prices include GST).
5. **How many guests?** — use **+ / −** for kids and adults. The price updates live at the bottom.

![Choose a package](demo-guide/33-party-package.jpg) ![Guests](demo-guide/34-party-guests.jpg) ![Pick a theme](demo-guide/35-party-theme.jpg)

6. **Pick a theme** — e.g. **Jungle Safari**.
7. **Make it extra special** — tick **Birthday cake** and **Return gifts** (optional add-ons).
8. **Your details** — Rahul Sharma, 9876543210, an email, birthday child **Aarav**, turning **6**.

![Extras](demo-guide/36-party-extras.jpg) ![Your details](demo-guide/37-party-details.jpg) ![Review & pay](demo-guide/38-party-review.jpg)

9. **Review & pay** — every choice can be changed with **Change**. Below it: the price with GST, the
   choice to pay a **deposit** (30 %) or the **full amount**, and the cancellation rule. Tick the
   **terms** box → tap **Pay ₹…**.

> **Say:** "Parents book at 11 at night if they want. The calendar only shows what's really free. While
> they pay, the slot is held for 15 minutes so nobody else can grab it; if they walk away, it's released
> automatically. And two parents can never book the same room and time — the database itself blocks it."

### Step 14 · Pay (test mode)

1. The **test-mode checkout** opens — a yellow banner says *no real money is charged*.
2. Optional: tap **Simulate a failed payment** first to show that nothing is booked and the parent can
   try again.
3. Tap **Pay ₹…** → the confirmation page opens: **Your party is booked!**, the booking number,
   **Confirmed · deposit paid**, **Pay balance … online**, and **Add to calendar**.

![Test-mode checkout](demo-guide/39-party-checkout.jpg) ![Confirmation](demo-guide/40-party-confirmed.jpg)

> **Say:** "This works exactly like the real payment gateway — Razorpay — but in test mode. Going live
> only needs Funkey Monkey's own Razorpay account. The parent gets a confirmation on WhatsApp and email
> (in the demo these are logged on the **Messages** page)."

### Step 15 · The party desk sees it

**Where:** log in as **parties@funkeymonkey.demo** (Party Manager) · opens on **Party Bookings**

1. **Day board** — rooms down the side, time slots across. Use **< >** or the date box to go to the
   party date. Each booking shows the child, package, kids and amount due. **+ Book** cells are free.

![Party Bookings — Day board](demo-guide/41-party-board.jpg)

2. Click **All bookings**. Type the booking number in **Search** to find the new booking → click it.
3. The booking opens on the right: date, room, package, guests, theme, add-ons, the parent, and
   **Total / Paid / Balance** with the GST split.

![The booking — details, money, actions](demo-guide/43-party-drawer.jpg)

> **Say:** "The party team sees everything in one place, and the buttons along the bottom cover the
> whole life of a booking: take the balance, reschedule, change the package, mark it done, resend the
> confirmation, or cancel with a refund."

### Step 16 · Collect the balance on the day

1. Click **Record payment**. The balance is filled in. Choose **Cash**, **UPI** or **Card** →
   click **Record payment**.
2. The status changes from **Partially paid** to **Confirmed / Paid**, and the balance becomes ₹0.

![Record the balance at the counter](demo-guide/44-party-record-balance.jpg)

### Step 17 · Party Setup (show briefly)

**Where:** left menu → **Party Setup**

![Party Setup — rooms, slots, packages, themes, add-ons, rules](demo-guide/46-party-setup.jpg)

> **Say:** "The manager controls everything here without a developer: rooms and capacity, time slots,
> packages and prices, themes, add-ons, blackout dates, opening hours and the deposit percentage."

---

## 6. Demo 3 — Café & retail POS

**Goal:** food and toys are sold in seconds, linked to the family, paid now or put on a tab — on the
same bill as the play tickets.

### Step 18 · Link the family

**Where:** log in as **cafe@funkeymonkey.demo** (Café Staff) · opens on **Point of Sale**

1. In the search box at the top, type **9876543210** and press **Enter** — or scan Aarav's wristband.
2. Rahul Sharma's family is linked on the right, with the kids and **"playing"** status.

![Point of Sale](demo-guide/50-pos.jpg)

> **Say:** "The café scans the child's wristband and knows the family. No name to spell, no phone
> number to ask for."

### Step 19 · Build the order

1. Under **Café**, tap **Margherita Pizza** and **Fresh Orange Juice**.
2. Click **Retail** at the top, tap **Monkey Plush Toy**.
3. The bill on the right shows each item with **+ / −**, a per-item **Discount**, a **Bill discount**,
   the GST and the **Total**. Food is 5 % GST; toys 12 % or 18 %.

![Order — café and retail items on one bill, family linked](demo-guide/52-pos-cart.jpg)

### Step 20 · Pay

1. Click **Pay ₹…** → choose **UPI** (or **Cash** — it works out the change — or **Card**, or tick
   **Split across payment methods**).
2. Click **Confirm payment** → **Receipt** opens the printable 80 mm receipt with the GST table.

![Take payment](demo-guide/53-pos-pay.jpg) ![80 mm receipt with GST table](demo-guide/55-pos-receipt.jpg)

### Step 21 · Or: put it on a tab

1. Click **New sale**, link the family again, tap a **Chocolate Brownie** → click **Add to tab**.
2. Click **Open tabs** at the top: the family's tab is listed and can be settled with one click when
   they leave.

![Open tabs](demo-guide/56-pos-tabs.jpg)

> **Say:** "Parents don't want to pay five times. Put it on the tab and settle once on the way out —
> and if they try to leave with an unpaid tab, the gate warns the staff at the exit scan."

---

## 7. One family account

**Where:** Window A — Admin · left menu → **Families** → search **Rahul** → click **Rahul Sharma**

![Family profile — family ledger and today's combined bill](demo-guide/61-family.jpg)

Point at:

* **Lifetime spend**, **Open café tab**, **Party balance due**, **Visits**, and **Waiver on file**.
* **Family ledger** — the play tickets, the party deposit and balance, and the café/retail order.
* **Today's combined bill** — play ₹1,598 + pizza + juice + plush toy (+ the brownie marked **tab**),
  and what is **still owed on tab**.

> **Say:** "This is the point of one system: one family, one account. Tickets, the party and the café
> all land here — nothing is counted twice, and a tab counts as *owed* until it's paid."

---

## 8. Closing — the owner's view

### Step 22 · Back to the Overview

**Where:** left menu → **Overview** (click the refresh button, top right, if the numbers haven't updated)

> **Say:** "Everything we just did is already here — the two tickets, the party deposit, the café and
> the retail sale, Rahul's open tab under *Pending payments*."

Scroll down to show **Gate entries by hour** and **Upcoming parties**.

![Overview — entries by hour and upcoming parties](demo-guide/70-overview-lower.jpg)

### Step 23 · Reports

**Where:** left menu → **Reports**

Choose **Today**, **7 days**, **30 days** or **This month**, or pick dates.
Show the tabs: **Revenue**, **Tickets & entries**, **Parties**, **Café & retail**, **Inventory**,
**Payments & refunds**, **Customers**. Every table downloads as **CSV** for the accountant.

![Reports](demo-guide/71-reports.jpg)

### Step 24 · Transactions and the daily cash count

1. Left menu → **Transactions**. The **Ledger** lists every payment and refund from every module,
   with filters by date, module, method and type.
2. Click the **Daily cash reconciliation** tab. **Expected** amounts per method come from the system;
   type what was actually **Counted** → the **Variance** shows instantly → **Save count**.
   (Yesterday's count in the demo data is ₹50 short — pick yesterday's date to show it.)

![Transactions — one ledger](demo-guide/72-transactions.jpg) ![Daily cash reconciliation](demo-guide/73-cash-recon.jpg)

> **Say:** "At closing, the cashier counts the drawer and the system shows any difference straight
> away — no spreadsheets."

### Step 25 · Team & Roles

**Where:** left menu → **Team & Roles**

Show the 8 staff accounts and scroll to **What each role can do**.
**Add team member** creates a login and picks a role.

![Team & Roles — staff and the permission matrix](demo-guide/74-team.jpg)

### Step 26 · Messages and Audit Log

1. Left menu → **Messages**: every confirmation, receipt and reminder the system sent (simulated in the
   demo: WhatsApp needs approved templates, email works once mail details are entered).
2. Left menu → **Audit Log**: who did what and when — discounts, refunds, voids, settings changes,
   viewing medical notes.

![Messages](demo-guide/75-messages.jpg) ![Audit Log](demo-guide/76-audit.jpg)

> **Closing line:** "Gate, parties, café and shop — one system, one family account, one ledger, and
> the owner sees all of it live from anywhere."

---

## 9. Other screens to show if asked

| Screen | Menu | What to show |
|---|---|---|
| Products & Stock | Products & Stock | Products with GST rate and stock; low-stock items (Rainbow Cupcake, Glow Ball); add stock. |
| Passes & Waivers | Passes & Waivers | The 5 play passes and prices; the waiver text and version. |
| Live Floor | Live Floor | Kids currently playing, with time left. |
| Quick Check-in | Quick Check-in | The older quick check-in flow (still available). |
| Events & Birthdays | Events & Birthdays | Event bookings outside the party engine. |

![Products & Stock](demo-guide/77-products.jpg) ![Passes & Waivers](demo-guide/78-passes-waivers.jpg)

---

## 10. Who does what — the 8 roles

| Role | Can use | Cannot |
|---|---|---|
| Super Admin | Everything, including settings and all reports | — |
| Branch Manager | Everything for the branch, team, overrides, refunds | Global settings |
| Reception | Ticket Counter, Gate, Play Sessions, Parties (view), POS, Families | Reports, team, setup |
| Gate Operator | Gate Scanner, Play Sessions | Selling, money, reports |
| Party Manager | Party Bookings, Party Setup, Families | Tickets, POS, reports |
| Café Staff | Point of Sale (café), Products & Stock | Tickets, parties, reports |
| Retail Staff | Point of Sale (retail), Products & Stock | Tickets, parties, reports |
| Accountant | Overview, Reports, Transactions, cash count, Families (view) | Selling, refunds, setup |

Log in as each role to show that the menu changes — e.g. **gate@** sees only the scanner.

---

## 11. Questions the client may ask

| Question | Answer |
|---|---|
| Is the payment real? | Not in the demo. It's a test-mode gateway that works the same way as Razorpay. Going live needs Funkey Monkey's Razorpay account (business KYC) and a short integration step. |
| Do WhatsApp / email messages go out? | Every message is created and logged (Messages page). WhatsApp needs Meta-approved templates and a WhatsApp Business number; email works as soon as mail details are entered. |
| Which scanners and printers? | Any USB or Bluetooth barcode scanner works immediately. Wristbands: Zebra ZD510-HC / HC100 or Honeywell PC42 with 25 mm media via the print dialog; silent one-click printing is the next step. The gate can also use a webcam or tablet camera. |
| Card machine? | Card is recorded as a payment method. Linking the card terminal itself is not included. |
| More than one branch? | The system is built for multiple branches; the demo is set up as one. |
| Phone app? | Every screen works on tablets and phones (POS on a tablet, waiver and party booking on the parent's phone). A separate app-store app is not part of this demo. |
| Is the data safe? | Each staff member has their own login and role; sensitive actions need a reason and are logged; medical notes are visible to managers only, and every view is logged. |
| GST rates? | Play 18 %, café 5 %, retail 12 % / 18 % — set per product and changeable at any time. |
| Can we change prices, packages, rooms? | Yes — Passes & Waivers, Party Setup and Products & Stock, no developer needed. |

---

## 12. If something goes wrong

| Problem | Fix |
|---|---|
| Logged out / blank page | Reload and log in again. |
| "Select a branch" page | Reload once — it selects the branch automatically. |
| A second login in the same window logged out the first | One window = one login. Use another Chrome profile or an Incognito window. |
| Gate says ALREADY USED on the first scan | That band was already scanned in. Use the other child's band, or scan **Exit** first. |
| Second scan of the same code does nothing | Wait 3 seconds — the scanner ignores double-reads. |
| No green dates in the party calendar | Move to the next month with the arrow. |
| Demo data looks messy after rehearsals | Reset the data (section 13). |

---

## 13. Resetting the demo data

Run this the morning of the demo, and after rehearsals. It rebuilds two weeks of sample history dated
today and removes everything entered during rehearsals (including Rahul Sharma).

**Hosted server** (needs server access):

```
cd /var/www/funkeymonkey
sudo systemctl stop funkeymonkey
sudo -u funkeymonkey env HOME=/tmp venv/bin/python scripts/seed_funkeymonkey_demo.py
sudo systemctl start funkeymonkey
```

**On a laptop** (Windows PowerShell, in the project folder):

```
.venv\Scripts\python scripts\seed_funkeymonkey_demo.py
$env:DEMO='1'; .venv\Scripts\flask --app wsgi run --host 0.0.0.0 --port 5000
```

Then open `http://localhost:5000`. For the phone, connect it to the same Wi-Fi and open
`http://<laptop IP>:5000`.

### What's in the demo data

Two weeks of trading, 21 registered families with signed waivers, about 14 kids on the floor, an open
café tab (Divya Reddy), 14 party bookings (past, upcoming, deposit paid, fully paid, one awaiting
payment, one cancelled with refund, one party tonight), two products low on stock, and yesterday's cash
count ₹50 short. **Rahul Sharma (98765 43210) is not registered** — he is the walk-in for the demo.
