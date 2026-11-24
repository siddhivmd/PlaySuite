# Funkey Monkey — client demo runbook (Monday 16 November 2026)

## 1. Before the meeting (10 minutes)

```powershell
cd D:\projects\funkeymonkey\funkeymonkey
.venv\Scripts\python scripts\seed_funkeymonkey_demo.py        # fresh demo data, dated today
$env:DEMO='1'; .venv\Scripts\flask --app wsgi run --port 5000   # http://localhost:5000
```

* Run the seed **on the morning of the demo**: all history is placed relative to today.
  To start over between rehearsals: stop the server, run the seed again, start the server again.
* The demo uses its own database file (`demo/funkeymonkey_demo.db`). It never touches real data.
* Use **Chrome** (camera scanning uses Chrome's barcode reader). Open these tabs in advance:
  1. `http://localhost:5000/` (public site)
  2. Login as **reception** → Ticket Counter
  3. Login as **gate** in a second Chrome profile/incognito → Gate Scanner
  4. Login as **admin** in a third profile → Overview
* Phone for the waiver/party portal: same Wi-Fi, open `http://<laptop-ip>:5000` — start the server
  with `--host 0.0.0.0` for that.

### Logins (password `Demo@2026` for all)

| Role | Email | Lands on |
|---|---|---|
| Super Admin | admin@funkeymonkey.demo | Overview |
| Branch Manager | manager@funkeymonkey.demo | Overview |
| Reception | reception@funkeymonkey.demo | Ticket Counter |
| Gate Operator | gate@funkeymonkey.demo | Gate Scanner |
| Party Manager | parties@funkeymonkey.demo | Party Bookings |
| Café Staff | cafe@funkeymonkey.demo | POS (café) |
| Retail Staff | shop@funkeymonkey.demo | POS (retail) |
| Accountant | accounts@funkeymonkey.demo | Overview |

### What's in the demo data

Two weeks of trading (≈106 play tickets, ≈66 café/retail orders), 21 families with signed waivers,
~14 kids on the floor right now, an open café tab, 14 party bookings (completed, upcoming,
deposit-paid, fully paid, one awaiting payment, one cancelled with refund, one party **tonight**),
two products deliberately low on stock, and yesterday's cash count with a ₹50 variance.

**Rahul Sharma — 98765 43210** is deliberately *not* registered: he is the walk-in for Demo 1.

---

## 2. Demo 1 — Gate ticketing (≈6 min)

1. **Ticket Counter** (reception): type `9876543210` → **Find**. New family: enter *Rahul Sharma*.
2. Waiver panel says **Waiver needed** and shows a QR. On the phone, scan it (or open `/waiver`):
   fill the kids **Aarav** and **Anaya**, emergency contact, tick both boxes, **sign with a finger**,
   submit. *Talking point: versioned consent, timestamp, IP, signature stored; medical notes only
   visible to managers, every view audited.*
3. Back at the counter press **Find** again → waiver turns green, Aarav & Anaya appear ticked.
4. Choose **2 Hour Play Pass**, payment **UPI**. Point at the GST split (taxable + CGST + SGST).
   Optionally add a 10 % discount with a reason (reception is capped at 10 %; audited).
5. **Take ₹1,598 by UPI & issue 2 tickets** → tickets with QR + barcode.
6. **Print wristbands** → 25 × 254 mm band preview, two templates. *Talking point: works with
   Zebra ZD510-HC / Honeywell PC42 via the print dialog today; silent one-click printing is the next
   step.* "Send to wristband printer" is labelled simulated.
7. **Gate Scanner** (gate): click into the box and type/scan the band code (e.g. `FM-K7P3Q`, shown
   under each band) → big green **VALID**, time left, inside-now counter goes up.
8. **Wait 3 seconds**, scan the same band again → **ALREADY USED** (duplicate prevention; the 3-second
   wait is because the page ignores accidental double-reads from a handheld scanner).
9. Scan rubbish (`FMK1:fake`) → **INVALID**. Switch direction to **Exit** and scan → **EXIT**; back to
   **Entry** → **RE-ENTRY 1 of 2**.
10. **Play Sessions**: status, entry time, expected exit, live countdown; manager override & void.

Optional: **Use camera** on the gate page and hold the phone's ticket QR up to the laptop webcam.

## 3. Demo 2 — Birthday booking (≈6 min)

1. On the phone (or a narrow window) open **/party/book**.
2. Pick a green date → slot → room → **Premium** package → kids/adults steppers → theme → extras
   (cake, return gifts) → details → **Review** (GST, deposit vs full, cancellation rule).
3. **Pay** → test-mode checkout → **Pay** (or first show **Simulate a failed payment** → nothing is
   charged, slot still held, try again).
4. Confirmation page: booking number, balance, add-to-calendar.
5. Admin (**parties@** or admin) → **Party Bookings** → the booking is on the **Day board** with status
   *Partially paid*. Open it: payments, GST, record balance at the counter, reschedule, cancel/refund.
6. *Talking points:* slot is held for 15 minutes during payment and released automatically; a unique
   database lock makes double-booking impossible even if two parents click at the same second;
   blackout dates, operating hours, capacity per room, deposit % are all in **Party Setup → Rules**.

## 4. Demo 3 — Café & retail POS (≈5 min)

1. **Point of Sale** (cafe@ or admin). In the scan/search box type `9876543210` (or scan Aarav's
   wristband) → Rahul's family is linked, "2 playing".
2. Add **Margherita Pizza** and **Fresh Orange Juice** (Café), switch to **Retail**, add
   **Monkey Plush Toy**.
3. Either **Pay** (UPI / cash with change / card / split) or **Add to tab** — show the tab, then at
   the gate an **exit scan** warns about the unpaid tab; settle it from **Open tabs**.
4. Receipt opens (80 mm thermal layout with GST table).
5. **Families → Rahul Sharma**: the family ledger and **Today's combined bill**
   (play ₹1,598 + pizza + juice + toy). *Talking point: one family account, every module, no double
   counting — tabs are owed until paid.*

## 5. Close with the Overview (≈3 min)

**Overview**: today's revenue split by module, tickets sold, inside-now vs capacity, parties, café vs
retail, pending payments (party balances + tabs), refunds, 14-day chart, hourly entries, alerts (low
stock, open tab, booking awaiting payment). Then **Reports** (CSV on every table), **Transactions →
Daily cash reconciliation**, **Team & Roles** (8 roles + permission matrix), **Audit log**.

## 5b. Lead sources & simulation — Birthday Enquiries (≈4 min)

Sign in as **admin** → **Birthday Enquiries**. Every birthday-party lead lands here, whatever its source. The
page opens on **All**, with every enquiry in one table, one line per row (S. No., Name, Mobile, Source, Status,
Enquiry, Party, Received, Assigned to), with coloured Source and Status labels. The **Source** dropdown next to
Search shows one source at a time, with each source's count in its option; **Filters** holds branch, manager and
dates. A row opens the
enquiry in a panel on the right. The demo seed already contains about 20 enquiries from every source. To add
them to an older demo database, run `.venv\Scripts\python scripts\seed_demo_enquiries.py`.

1. **Simulate a lead** (top right; a test tool, shown only on the demo) → **Facebook lead form**. A new lead
   appears and opens, with its form ("Birthday Party Enquiry" or "Weekend Play Pass"), campaign, ad and every
   answer under **Lead details**. The party date and number of children are already filled in.
2. **Messenger chat** → a chat with no phone number: the enquiry says "Messenger contact (no phone number)".
3. **Google Ads lead form** → the browser posts the lead to the real Google webhook, as Google Ads does.
4. **Agency message** → one WhatsApp text from "PartyWala Agency" listing two families gives **two** enquiries.
   **Agency Excel file** → a real `.xlsx` with 2–4 rows gives one enquiry per row, and the sheet can be downloaded
   from the conversation.
5. Assign one to a branch manager as usual. **Settings** lists the webhook addresses for Meta and Google Ads.
6. Before going live: **Simulate a lead → Clear simulated…** removes only the simulated leads.

| Menu item | Creates |
|---|---|
| WhatsApp message | A customer message through the Periskope webhook path |
| Facebook / Instagram lead form | A Meta lead form webhook; answers come from the simulator instead of Meta |
| Messenger chat / Instagram DM | A Meta chat message from a sender with no phone number |
| Google Ads lead form | A Google-format sample lead, posted by the browser to `/webhooks/google-leads` |
| Agency message / Agency Excel file | An agency's WhatsApp list → one enquiry per person / row |
| Clear simulated… | Deletes simulated leads only (ids starting `sim-` / `sample-`); real enquiries stay |

**Switching to real data** (configuration only. The full steps are in the README under "Lead sources & simulation"):
1. Press **Clear simulated…** first.
2. Set `META_APP_SECRET`, `META_VERIFY_TOKEN` and `META_PAGE_ACCESS_TOKEN`, and give Meta the callback
   `https://<server>/webhooks/meta`.
3. Set `GOOGLE_LEAD_KEY` and give Google Ads the webhook `https://<server>/webhooks/google-leads` with the same key.
4. Set `AGENCY_NUMBERS`, for example `919900000001=PartyWala Agency`.
5. Turn the simulator off: no `DEMO=1`, `APP_ENV=production`, and `ENQUIRY_SIMULATOR_ALLOWED` unset. Then restart.

---

## 6. Honest answers to likely questions

| Question | Answer |
|---|---|
| Is the payment real? | No — a simulated gateway with the same protocol as Razorpay (server order, signed callback, webhook, idempotent capture). Going live needs the client's Razorpay account/KYC and a small adapter. |
| Do messages go out? | Every confirmation/receipt is generated and logged (**Messages**). WhatsApp needs Meta-approved templates; email works as soon as SMTP details are entered. |
| Are the Facebook / Google leads real? | Not yet — they are simulated in the platforms' exact webhook formats and go through the same code real ones will. Connecting the real Meta and Google Ads accounts is configuration only (keys and webhook URLs), no code change. |
| Which hardware? | USB/Bluetooth barcode scanners (keyboard mode) work with no setup. Wristbands: Zebra ZD510-HC / HC100 or Honeywell PC42 with 25 mm media, via the print dialog; silent printing is the next step. Card machine integration is not included — card is recorded as a payment method. |
| Multiple branches? | The engine is multi-branch underneath; the demo is configured as one branch. |
| Mobile app? | The console is responsive (tablet POS, phone portal/waiver). A native app is not part of this demo. |

## 7. If something goes wrong

* Blank page / logged out → reload, sign in again (sessions survive restarts).
* Data looks odd after rehearsals → stop server, rerun the seed, restart.
* "Select a branch" → you're signed in as admin in a fresh browser; it auto-selects — reload once.
