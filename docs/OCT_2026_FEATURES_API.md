# Oct 2026 feature batch — API contract

The server side of the October 2026 MoM. The web portal and the Android app
both build against this. Every addition is optional for an older client: a
request that leaves a new field out behaves exactly as before.

All routes need the usual `Authorization: Bearer …` and (for a super admin)
`X-Firm-Id`. "Staff+" means super_admin, manager and staff.

---

## 1. Customers — alternate mobile

`Customer` JSON gains `altPhone` (string or `null`). Visit JSON and Platform
History invoice rows also carry the family's `altPhone` (read live from the
family), for "Alt:" under the mobile number on every list.

| Call | Change |
| --- | --- |
| `POST /api/customers` | optional `altPhone`. Must be a valid mobile (6–9, 10 digits) and differ from `phone`. |
| `PATCH /api/customers/<id>` **new** (staff+) | `{"altPhone": "98…"}` adds/changes it, `""` removes it; `{"name": "…"}` sets the parent name. `phone` is never changed. |
| `GET /api/customers/search?q=` | also matches an `altPhone` prefix. |
| `GET /api/customers?phone=` | finds by main number first, else by alternate number. |
| `GET /api/sync/bootstrap` | each family gains `altPhone`. |
| `POST /api/sync/action` `register_and_checkin` | `customer.altPhone` optional on a new family. |

Errors (400): `"Enter a valid 10-digit alternate mobile number starting with 6, 7, 8 or 9"`,
`"The alternate mobile number must be different from the mobile number"`.

## 2. Kids — DOB and gender optional

`POST /api/children` and sync `newKids[]`: `dob` and `gender` may be blank or
absent. Anything typed is still validated (DD/MM/YYYY, not future, year ≥ 2000;
gender `Male`/`Female`). `Child.gender` is returned as `""` (never null) when
skipped; `dob` is `null`.

## 3. A plan per kid (one combined bill)

`POST /api/checkins`: optional `plannedDurations: [30|60, …]`, same length and
order as `childIds`. `plannedDuration` is still required (it is the default).
Each kid is priced on their own plan; `expectedAmount` is the sum.

Sync: each `kids[]` / `existingKids[]` / `newKids[]` entry may carry its own
`plannedDuration`; offline `collected.perKid[].packageMinutes` is checked
against that kid's own plan.

## 4. Socks sizes (optional)

`POST /api/checkins` and sync check-ins: optional
`socksSizes: ["1-3" | "3-7" | "7-13" | "L" | "G", …]`, at most `socksQuantity`
entries. Visit JSON gains `socksSizes: [...]` (empty list when none). Printed
on the receipt.

## 5. Extra gift at check-out

`PATCH /api/checkins/<id>` (check-out) and sync `checkout` payload: optional

```json
"extraGift": {"name": "Teddy", "price": 120, "paymentMethod": "cash|upi|split", "upiAmount": 20}
```

`name` and `price` are required once `extraGift` is sent; price may be `0`.
`paymentMethod` defaults to `cash`; `upiAmount` is needed for `split`. The
price is added to `paidAmount`, `totalAmount` and the invoice, is paid by its
own method (`cashAmount`/`upiAmount` reflect it), is not refundable, and
takes one off Inventory when the name matches a gift there.

Visit JSON gains `extraGiftName`, `extraGiftPrice`, `extraGiftPaymentMethod`,
`extraGiftUpiAmount`.

## 6. Package gift limit

One return gift per package hour. Visit JSON gains `packageGiftsLeft` (null
when no package paid for the visit). A check-out or gift correction that would
go over it is refused 409, error `"This kid's package has already had all its
return gifts (one per hour)."` (sync code `PACKAGE_GIFT_LIMIT`). Package
purchase JSON and package balances gain `giftLimit` and `giftsGiven`.
Clients should hide/disable the return-gift Yes when `packageGiftsLeft == 0`.

## 7. Automatic check-out

Settings (`GET/POST /api/system-config`, POST super admin only):
`autoCheckout` (bool, default false), `autoCheckoutGraceMinutes` (default 60).

The server (its own scheduler, every minute — services.scheduler; no cron needed) checks out a kid still
playing `planned + 30 if extended + grace` minutes after check-in: plan price
only, the zone's in-stock gift if any (and the package allows it), check-out
time = that deadline. Visit JSON gains `autoCheckedOut` (bool) — show an
"Auto" badge on Checked Out / History.

A sync `checkout` for a visit that was auto-checked-out is accepted (200):
reception's gift, socks answer, extra gift and earlier time replace the
automatic ones.

## 8. Daily stock in (staff+, new-features zones)

| Call | Body | Returns |
| --- | --- | --- |
| `POST /api/inventory/gifts/<id>/add-stock` | `{"quantity": 10}` (1–10000) | the gift |
| `POST /api/inventory/socks/add-stock` | `{"quantity": 10}` | system config |
| `GET /api/inventory/stock-entries?date=YYYY-MM-DD` | (today IST by default) | `{"date", "entries": [{itemType, itemName, quantity, stockAfter, addedByName, createdAt}]}` |

## 9. Held entries (staff+)

| Call | |
| --- | --- |
| `GET /api/held-entries` | unexpired entries, newest first |
| `POST /api/held-entries` | `{"form": {...}, "replaceId": 12?}` → 201 entry. The same phone + the same kid names already held → 409 `{error, heldEntryId}`. `replaceId` re-holds a picked-up entry in place |
| `DELETE /api/held-entries/<id>` | release (after check-in, or discard) |

Entry: `{id, phone, parentName, kidNames, form, createdByName, createdAt, expiresAt}`.
Held for 30 minutes. `form` is the client's Register Kid state, shared shape:

```json
{"phone": "98…", "altPhone": "", "parentName": "", "customerId": 12,
 "kids": [{"childId": 5, "name": "Aarav", "dob": "12/04/2019", "gender": "Male", "plannedDuration": 30}],
 "socksQuantity": 1, "socksSizes": ["3-7"], "notes": ""}
```

## 10. Events (staff+; delete manager+)

Three kinds of booking, `category`: `birthday_party`, `school_picnic`,
`other`. Each asks the amount and how it was paid, and has a receipt.

| Call | |
| --- | --- |
| `GET /api/events/birthdays?month=1..12` | kids born that month (omit `month` = View All). Rows: `{childId, childName, dob, gender, turns, nextBirthday, daysToGo, parentName, phone, altPhone}` sorted by day of year |
| `GET /api/events?category=birthday_party\|school_picnic\|other` | bookings |
| `POST /api/events` | `{category, title, date: "YYYY-MM-DD", contactName, contactPhone, amount, paymentMethod, upiAmount?, notes}` — amount and paymentMethod required; returns `receiptNumber`, `cashAmount`, `upiAmount` |
| `GET /api/events/<id>/receipt.pdf` | the booking's receipt (EVT-<zone>-…), with the zone's GSTIN in its header |
| `POST /api/events/<id>/send-receipt` | sends it on WhatsApp to `contactPhone` (409 with a message when there is none) |

A new booking's receipt goes on WhatsApp automatically where the zone has
WhatsApp receipts on and a contact number was given (`receiptQueued: true` on
the answer; `receiptSent` once Meta accepts it). Meta template
`event_receipt` (Utility, English, **Document** header), body variables:
`{{1}}` what was booked, `{{2}}` receipt number, `{{3}}` amount.
| `PATCH /api/events/<id>` / `DELETE /api/events/<id>` | |
| `GET /api/events/birthday-notices` (manager+) | wishes sent: `{childName, phone, birthday, sent, createdAt}` |

## 11. Birthday WhatsApp wishes

Settings (super admin): `birthdayMessages` (bool, default false),
`birthdayTemplate` (Meta template name, default `birthday_wish`),
`birthdayContact` (default `9000012345`, the client's party-enquiry number), `birthdayWebsite`
(the address, one line; default the branch address), `birthdayDaysAhead` (default 15, 0–60).
`POST /api/system-config/birthday-test` `{"phone": "98…"}` sends a sample.

Template (Marketing, language `en`), body variables:
`{{1}}` kid's name, `{{2}}` contact number, `{{3}}` the address.
Sent once a day from 10:00 IST, once per kid per birthday.

## 12. Tablet self check-in

Account role **`kiosk`** (created by super admin via `POST /api/auth/users`
with `role: "kiosk"` and the zone's `firmId`). Its session never lapses; sign
it out by deactivating the account. It can reach only:

| Call | |
| --- | --- |
| `GET /api/kiosk/config` | `{firmName, plan30Price, plan60Price}` |
| `POST /api/kiosk/requests` | `{parentName, phone, altPhone, kids: [{name, dob, gender, plannedDuration}]}` → `{id, status, duplicate}` |

Reception (staff+):

| Call | |
| --- | --- |
| `GET /api/checkin-requests?status=pending\|approved\|rejected\|all` | requests |
| `GET /api/checkin-requests/count` | `{"pending": n}` — poll for the badge |
| `POST /api/checkin-requests/<id>/approve` | `{paymentMethod, upiAmount, expectedAmount}` → `{request, checkins}`; the check-in happens now |
| `POST /api/checkin-requests/<id>/reject` | `{reason}` |

Request: `{id, status, parentName, phone, altPhone, kids, submittedAt, decidedAt, decidedByName, rejectReason, checkinIds}`.
Pending requests older than 3 hours are closed automatically.

## Server setup

Nothing to set up: each app process runs the timed jobs every minute
(services.scheduler; `SCHEDULER_ENABLED=false` turns it off). `flask
run-scheduled` runs one round by hand.
