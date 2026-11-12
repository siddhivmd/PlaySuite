# Oct 2026 release — test plan before going live

Everything here is live with real families, so this release is tested on a
**copy**, never on production. Three layers, in order:

1. **Automated** (already run, re-run before release)
2. **Staging** — a copy of the live database on the VPS, used through the
   portal and a debug APK
3. **Pilot** — switch the new settings on for one zone for a day before the
   others

---

## 1. Automated

```bash
cd assets/backend/funkeymonkey/funkeymonkey
USE_SQLITE=true python -m pytest tests/ -q --ignore=tests/load      # backend: 713 pass
JAVA_HOME="C:/Program Files/Android/Android Studio/jbr" ./gradlew :app:testDebugUnitTest   # app
```

New backend suites: `test_oct_2026_registration_and_checkout.py` (alternate
mobile, optional DOB/gender, a plan per kid, socks sizes, extra gift, package
gift limit) and `test_oct_2026_scheduled_and_kiosk.py` (auto check-out, late
offline check-out, stock in, held entries, events, birthday wishes, tablet).

The portal was also driven end to end in Chrome against a throwaway database
(`tests/portal/serve_fixture.py`, 37 checks, no console errors).

## 2. Staging

On the VPS, next to production, never on top of it:

1. `mysqldump funkeymonkey > /root/fkm-$(date +%F).sql` — also your backup.
2. Create database `funkeymonkey_staging`, load the dump into it.
3. Copy `/var/www/funkeymonkey` to `/var/www/funkeymonkey-staging`, check out the
   release branch there, point its `.env` at `funkeymonkey_staging`, **blank
   `WHATSAPP_TOKEN`** (so no parent gets a message from staging), run it on
   another port (e.g. `127.0.0.1:8016`) with its own systemd unit and a
   `staging.` subdomain.
4. Build a debug APK whose base URL is the staging subdomain.

The new columns and tables are added automatically on first start (additive
only). Then work through the checklist below on **both** the portal and the
app, as Admin, Manager and Staff where it applies.

### Checklist

| # | Feature | Check | Portal | App |
|---|---|---|---|---|
| 1 | Guest entry | Not present anywhere | ☐ | ☐ |
| 2 | Alternate mobile | New family with an alternate number; search by it finds the family; add/remove it for a returning family | ☐ | ☐ |
| 3 | DOB / gender optional | Register a kid with neither; with a bad DOB it is refused | ☐ | ☐ |
| 4 | Form order + Enter | Fields one below another (Mobile, Alternate, Parent, Kid, DOB, Gender); Enter moves to the next field | ☐ | ☐ |
| 5 | S. No. | First column on every list; renumbers after a search filter; first column in CSV exports | ☐ | ☐ |
| 6 | Auto check-out | Settings on, grace 1 min on staging; a 30-min visit backdated or left 31+ min goes out with "Auto", plan price only, gift taken off stock | ☐ | ☐ |
| 7 | Auto gift / stock | Gift out of stock → auto check-out without gift; staff add today's stock → count goes up, log shows it | ☐ | ☐ |
| 8 | Plan per kid | Two kids, 30 + 60 on one bill; total = both prices; each visit times out on its own plan | ☐ | ☐ |
| 9–10 | Events | Birthday Party: counters, month tiles with counts, View All; book a Birthday Party, a School Picnic and an Other with Cash / UPI / Cash + UPI; each opens its receipt; staff cannot delete | ☐ | ☐ |
| 11 | Held entries | Hold a new family and a returning family; pick each up and check in; it leaves the list; disappears after 30 min | ☐ | ☐ |
| 12 | Extra gift | Checkout with extra gift ₹0 and ₹100 (UPI); on the receipt, Checked Out and History; cash/UPI totals right | ☐ | ☐ |
| 13 | Birthday wishes | Template approved in Meta; Send Test reaches your phone; with WhatsApp blank on staging, nothing is sent | ☐ | ☐ |
| 14–17 | Tablet | Admin → Tablets → add account; tablet signs in at /kiosk once, survives reload; submit → badge on reception; approve Cash / UPI / Cash+UPI → kids playing from approval time; reject; tablet account refused at the staff login and in the app | ☐ | ☐ |
| — | Socks sizes | Pick sizes at check-in; on the receipt | ☐ | ☐ |
| — | Package gift limit | 1-hour package: 2nd visit's checkout offers no gift Yes | ☐ | ☐ |
| — | Offline (app) | Airplane mode: register a family with an alternate number, two plans and socks sizes, check out with an extra gift; back online, all sync, no Sync problems | — | ☐ |
| — | Regression | Normal check-in, extend, add socks, cancel/refund, packages, receipts, WhatsApp receipt, Daily Summary totals unchanged | ☐ | ☐ |

## 3. Go live

1. Backup (step 2.1 above) the same day.
2. Merge, `git pull` on production, restart (see DEPLOYMENT.md).
3. Nothing to schedule: the app runs its own timed jobs (DEPLOYMENT.md → Scheduled jobs).
4. Upload app 1.6 (versionCode 22) to Play.
5. Pilot: switch **Automatic Check-out** on for one zone; check the next
   morning that the Auto check-outs look right; then the others.
6. **Birthday Messages** only after Meta approves the template and the test
   message looks right.

Rollback: the database changes are additive, so the previous code runs on
the new database; redeploy the previous commit.
