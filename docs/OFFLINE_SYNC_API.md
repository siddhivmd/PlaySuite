# Offline sync API

The server side of offline mode for the Android app (see `OFFLINE-MODE-PLAN.md`).
This document is the contract: the app is coded against it alone.

Three things are new:

| What | Where |
| --- | --- |
| Send one recorded action (check-in, new family + check-in, add socks, extend, check-out, change gift) | `POST /api/sync/action` |
| Download everything the app keeps on the phone | `GET /api/sync/bootstrap` |
| Fresh login token before the old one runs out | `X-Renewed-Token` response header, on **every** authenticated endpoint |

`/api/sync/*` works only for a zone with the new features switched on
(`system_config.new_features`, today Funkey Monkey only). Everywhere else
it answers `403 NOT_ENABLED`, and the app must keep using the ordinary endpoints
exactly as today. The ordinary endpoints (`/api/checkins/...`, `/api/customers`,
`/api/children`, ...) are unchanged; the only difference is five extra fields
on every visit (see [Visit object](#visit-object)).

---

## Conventions

### Request headers

| Header | Required | Meaning |
| --- | --- | --- |
| `Authorization: Bearer <token>` | yes | The login token, as for every other endpoint |
| `Content-Type: application/json` | yes (POST) | |
| `X-Device-Id` | no | The phone's own stable id, at most 64 characters. Stored on the visits the action creates (`device_id`) so the portal can tell which phone recorded it. Longer is `400 INVALID_REQUEST`. |
| `X-Firm-Id` | super admin only | As for every endpoint: a super admin's zone. Managers and staff are pinned to their own zone and the header is ignored. |

### Times

* Every time the app **sends** is ISO-8601 in UTC: `2026-10-09T06:41:14Z`.
  Fractional seconds (`2026-10-09T06:41:14.250Z`) and an explicit offset
  (`2026-10-09T12:11:14+05:30`, converted to UTC) are accepted. A time without
  `Z` or an offset is read as UTC.
* Every time the server **returns** is UTC with a trailing `Z`
  (`"2026-10-09T06:41:14Z"`, `"2026-10-09T07:31:14.763425Z"`).
* `happenedAt` is when reception did the thing, from the phone's corrected
  clock (uptime anchored to the last `serverTime`). It is not the time the
  action was sent.

### Ids

* `clientId` — a new random UUID (v4, canonical text form) for **every action**.
  It is the action's identity forever: sending it again must use the same
  `clientId` and the same body. The server lower-cases and normalises it.
* `visitClientId` — a new UUID for **every visit** (one per kid checked in),
  made by the phone at check-in. Later actions on that visit refer to it. It is
  stored on the visit as `clientId` and is unique: two visits can never share
  one.
* `checkinId` — the server's visit id. Later actions may use it instead of
  `visitClientId` for visits the phone learned from the server (bootstrap,
  `/api/checkins`). If both are given, `visitClientId` wins.

### Money

Numbers are rupees (JSON numbers, may be whole or decimal). The server prints
them in notes as `₹300` or `₹12.50`.

---

## POST /api/sync/action

Roles: Admin (`super_admin`), Manager, Staff. One action per request.

### Envelope

```json
{
  "clientId": "ccdf123f-59bf-4d3b-88ee-87dfb715d91e",
  "type": "checkin",
  "happenedAt": "2026-10-09T06:41:14Z",
  "offline": true,
  "payload": { }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `clientId` | UUID string | yes | The action's id (see [Idempotency](#idempotency)). |
| `type` | string | yes | `checkin`, `register_and_checkin`, `add_socks`, `extend`, `checkout`, `change_gift` |
| `happenedAt` | ISO-8601 UTC | yes | When it happened. |
| `offline` | bool | no, default `false` | `true`: it was recorded without the server, and `collected` is what reception actually took — the server records it. `false`: the phone is online and the action is going straight through — the server prices it and refuses (`409 AMOUNT_CHANGED`) if its figure differs from `collected`. |
| `payload` | object | yes | Depends on `type`, below. |

### What the server does with `happenedAt`

| Rule | Result |
| --- | --- |
| More than **2 minutes** in the future (server clock) | `400 HAPPENED_IN_FUTURE`, body includes `serverTime` |
| More than **7 days** ago (offline login lasts at most 7 days, so nothing genuine is older) | `400 TOO_OLD`, body includes `serverTime` |
| `offline: false` and more than **10 minutes** ago | `400 NOT_LIVE`, body includes `serverTime`. An online send is reception at the counter right now; it may not be backdated past the extension cutoff or into a closed day. An action first sent online that has **not been accepted** within 10 minutes (it timed out and never landed) must be resent with `offline: true` — same `clientId`, with `collected` filled in. (If it did land, the resend is answered from the stored result before this check, whatever `offline` says.) |
| Add socks / extend / check-out / change gift **before the visit's check-in time** by more than 2 minutes | `400 HAPPENED_BEFORE_CHECKIN`, body includes `checkInTime`. Within 2 minutes it is treated as happening at check-in. |
| More than **24 hours** ago (offline) | Accepted; a note `"<Action> synced N h after it happened"` is added to the visit's `syncNote` and to `flags` |
| Otherwise | Used as: the check-in time (`checkInTime`), the check-out time (`checkOutTime`, and `actualDuration` = check-out − check-in in whole minutes, minimum 1), the moment package expiry is judged at, and the moment the extension cutoff is judged at |

Bill numbers (`billNumber`) and invoice numbers are minted at sync time, as
"now" — they only have to be unique. The invoice is dated with the check-out's
`happenedAt`.

### Successful response

Status `201` for `checkin` / `register_and_checkin`, `200` for the others.

```json
{
  "replayed": false,
  "clientId": "ccdf123f-59bf-4d3b-88ee-87dfb715d91e",
  "type": "checkin",
  "...type-specific fields...": "...",
  "flags": ["Price differed for Aarav: server ₹280, collected ₹250"]
}
```

| Field | Meaning |
| --- | --- |
| `replayed` | `false` the first time; `true` when this is the stored answer to an earlier copy of the same `clientId` (nothing was done this time). |
| `clientId`, `type` | Echoed. |
| `flags` | Human-readable notes the server attached to the visit while applying this action (price differences, package shortfall, late sync). Empty list when nothing was flagged. **An action with flags was accepted** — show them on the Sync problems list for a Manager to look at, but the action is done and must be removed from the outbox. The same text is appended to the visit's `syncNote`. |

Type-specific fields: check-ins return `checkins` + `visits` (+ family fields
for `register_and_checkin`); the other four return `checkin` (one
[Visit object](#visit-object), as it is after the action).

### Error response

```json
{
  "error": "Aarav is already inside the play zone",
  "code": "KID_ALREADY_INSIDE",
  "retryable": false,
  "checkinId": 41
}
```

`error` is a sentence for a person; `code` is what the app branches on;
`retryable` is the server's advice (see [Error codes](#error-codes)). Some codes
add fields (listed with the code). **A refused action changed nothing on the
server.**

---

### type `checkin`

A family already known to the server (it has a `customerId` and the kids have
`childId`s).

```json
{
  "clientId": "ccdf123f-59bf-4d3b-88ee-87dfb715d91e",
  "type": "checkin",
  "happenedAt": "2026-10-09T06:41:14Z",
  "offline": true,
  "payload": {
    "customerId": 1,
    "kids": [
      { "childId": 1, "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803" }
    ],
    "plannedDuration": 30,
    "paymentMethod": "cash",
    "notes": "",
    "socksQuantity": 1,
    "usePackage": false,
    "collected": {
      "total": 280,
      "perKid": [
        { "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803", "fee": 250, "packageMinutes": 0 }
      ],
      "socksAmount": 30
    }
  }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `customerId` | int | yes | The family. |
| `kids` | list | yes, ≥ 1 | One entry per kid checked in. Each kid at most once. |
| `kids[].childId` | int | yes | Must belong to `customerId`. |
| `kids[].visitClientId` | UUID | yes | The new visit's id; unique within the list and never used before. |
| `plannedDuration` | int | yes | `30` or `60`. |
| `paymentMethod` | string | no, default `"cash"` | `"cash"` or `"upi"`. |
| `notes` | string | no | Up to 500 characters. |
| `socksQuantity` | int | no, default 0 | 0–50 pairs for the whole booking. Billed on the **first** kid's visit only. |
| `usePackage` | bool | no, default false | Whether the kids' packages pay. Online: the server spends each kid's usable package exactly as `POST /api/checkins` does. Offline: only used to work out the server's own price for comparison — what is actually spent is `collected.perKid[].packageMinutes`. |
| `collected` | object | **required when `offline: true`**, optional otherwise | What reception collected. |
| `collected.total` | number | yes (if `collected` given) | Everything taken for this booking: all kids' fees + socks. |
| `collected.perKid` | list | required when offline | One entry per kid in `kids`, matched by `visitClientId` (every kid exactly once). Ignored online. |
| `collected.perKid[].fee` | number ≥ 0 | yes | Play money collected for that kid (0 when the package covered it all; the extension fee when the package covered 30 of 60 minutes). |
| `collected.perKid[].packageMinutes` | int | no, default 0 | Package minutes the phone counted on for that kid: `0`, `30` or `60`, never more than `plannedDuration`. |
| `collected.socksAmount` | number ≥ 0 | no, default 0 | Money for the socks. Must be 0 when `socksQuantity` is 0. |

Offline, `collected.total` must equal the sum of `perKid[].fee` plus
`socksAmount` (`400 INVALID_REQUEST` otherwise).

**Online (`offline: false`).** The server prices the visit exactly like
`POST /api/checkins` with `expectedAmount: collected.total`. If its total
differs: `409 AMOUNT_CHANGED` with `chargedAmount` (the server's total) and
nothing written — re-quote and send a **new** action (new `clientId`). If the
package balance moves while the server is spending it: `409
PACKAGE_BALANCE_CHANGED`, same handling. Without `collected` there is no check.

**Offline (`offline: true`).** For each kid:

* The bill is what was collected: `baseAmount = fee`, `paidAmount = fee`
  (+ `socksAmount` on the first kid), `socksAmount = collected.socksAmount`.
* Package: the server spends up to `packageMinutes` from the kid's usable
  package **at `happenedAt`** (a package that expired after `happenedAt` still
  counts; one sold after `happenedAt` does not), in 30-minute blocks. If it no longer has them (spent on another
  phone), it spends what is left and records the rest as
  `packageShortfallMinutes`; the visit is kept as collected and flagged
  `"Package shortfall: 0.5 h for Aarav (collected ₹0 as if covered)"`.
  `packageMinutes` on the visit is only what was really spent, so a later
  cancellation gives back exactly that.
* Otherwise, if the server's own price (its current price list, its view of
  the package when `usePackage` is true) differs from `fee`, the visit is
  flagged `"Price differed for Aarav: server ₹280, collected ₹250"`.
* Socks priced differently: `"Socks price differed: server ₹60, collected ₹50"`.
* The visit gets `offline: true`, `syncedAt` = now, `deviceId` = `X-Device-Id`.

Socks stock goes down by `socksQuantity`, as for an ordinary check-in.

Response `201`:

```json
{
  "replayed": false,
  "clientId": "ccdf123f-59bf-4d3b-88ee-87dfb715d91e",
  "type": "checkin",
  "checkins": [ { "id": 1, "clientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803", "...": "Visit object" } ],
  "visits": [
    { "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803", "checkinId": 1, "childId": 1 }
  ],
  "flags": ["Price differed for Aarav: server ₹280, collected ₹250"]
}
```

`checkins` are full [Visit objects](#visit-object), one per kid, in the order of
`kids`. `visits` is the local → server id map.

Refusals specific to `checkin`: `CUSTOMER_NOT_FOUND`, `KID_NOT_FOUND`,
`KID_ALREADY_INSIDE`, `VISIT_CLIENT_ID_REUSED`, and online only
`AMOUNT_CHANGED`, `PACKAGE_BALANCE_CHANGED`.

---

### type `register_and_checkin`

A family and/or kids the server does not know yet (registered on the phone
offline), checked in in one go. Everything happens in one transaction: if the
check-in is refused, no customer or kid is created either.

```json
{
  "clientId": "93a8f770-724d-44b8-a988-e0202317da12",
  "type": "register_and_checkin",
  "happenedAt": "2026-10-09T06:41:15Z",
  "offline": true,
  "payload": {
    "customer": { "name": "Riya Shah", "phone": "9811111111" },
    "newKids": [
      {
        "localId": "kid-local-1",
        "name": "Ira",
        "dob": "12/04/2019",
        "gender": "Female",
        "visitClientId": "7a588c72-4418-4093-be59-225d1d5ddce3"
      }
    ],
    "existingKids": [],
    "plannedDuration": 60,
    "paymentMethod": "upi",
    "socksQuantity": 0,
    "usePackage": false,
    "collected": {
      "total": 300,
      "perKid": [
        { "visitClientId": "7a588c72-4418-4093-be59-225d1d5ddce3", "fee": 300, "packageMinutes": 0 }
      ],
      "socksAmount": 0
    }
  }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `customer` | object | yes | Either `{"existingId": 12}` (a family the server knows; `name`/`phone` ignored) or `{"name": "...", "phone": "..."}`. |
| `customer.existingId` | int | — | Must exist (`400 CUSTOMER_NOT_FOUND`). |
| `customer.phone` | string | when no `existingId` | Required and never blank: 10 digits (otherwise `400 INVALID_REQUEST`). If a customer with this phone already exists **it is reused** (the family was registered meanwhile, on another phone or the portal); its name is not changed. Otherwise it must be a valid new mobile number: 10 digits starting 6–9. |
| `customer.name` | string | no | Parent's name, optional. If given for a new customer, every word must start with a letter. |
| `newKids` | list | no | Kids to register. |
| `newKids[].name` | string | yes | Every word starts with a letter. |
| `newKids[].dob` | string | yes | `DD/MM/YYYY` or `YYYY-MM-DD`; not in the future; year 2000 or later. |
| `newKids[].gender` | string | yes | `"Male"` or `"Female"`. |
| `newKids[].visitClientId` | UUID | no | Present: the kid is also checked in, with this visit id. Absent: only registered. |
| `newKids[].localId` | string ≤ 64 | no | The phone's own key for the kid; echoed back so the app can map it to `childId`. |
| `existingKids` | list | no | Kids of this family already on the server, checked in too: `{"childId": 5, "visitClientId": "<uuid>"}`. |
| `plannedDuration`, `paymentMethod`, `notes`, `socksQuantity`, `usePackage`, `collected` | | | Exactly as for `checkin`. `collected.perKid` lists every kid being checked in (new kids with a `visitClientId`, plus `existingKids`). |

At least one kid must be checked in. Two new kids may not have the same name.

Kids are matched the way `POST /api/children` would, with one difference: a
new kid with the **same name (any case), date of birth and gender** as a kid
already under this phone number is that kid, reused (`created: false`) — this
is what happens when the same family was registered on two phones. A kid with
the same name but a different DOB or gender, in a family that has already
visited this zone, is refused `409 KID_NAME_CLASH` (as `POST /api/children`
would refuse it), for a Manager to sort out.

Order of the check-ins (and of `checkins` / `visits` in the response): new kids
that have a `visitClientId`, in the given order, then `existingKids`.

Response `201`: everything `checkin` returns, plus

```json
{
  "replayed": false,
  "clientId": "93a8f770-724d-44b8-a988-e0202317da12",
  "type": "register_and_checkin",
  "customerId": 2,
  "customer": {
    "id": 2,
    "name": "Riya Shah",
    "phone": "9811111111",
    "email": "",
    "address": "",
    "created": "2026-10-09"
  },
  "customerCreated": true,
  "newKids": [
    {
      "localId": "kid-local-1",
      "visitClientId": "7a588c72-4418-4093-be59-225d1d5ddce3",
      "childId": 2,
      "name": "Ira",
      "created": true
    }
  ],
  "checkins": [ { "...": "Visit object" } ],
  "visits": [
    { "visitClientId": "7a588c72-4418-4093-be59-225d1d5ddce3", "checkinId": 2, "childId": 2 }
  ],
  "flags": []
}
```

`newKids` is in the same order as the request's `newKids` (including kids that
were only registered, with `visitClientId: null`). `customer.name` is `"—"`
when the family has no name on file.

Validation messages are the registration screens' own, e.g.
`"Enter a valid 10-digit mobile number starting with 6, 7, 8 or 9"`,
`"Date of birth must be DD/MM/YYYY"`, `"Please select the kid's gender"` (all
`400 INVALID_REQUEST`).

---

### type `add_socks`

```json
{
  "clientId": "a455821b-be31-4a66-b25d-bd4c6e1d0720",
  "type": "add_socks",
  "happenedAt": "2026-10-09T06:51:14Z",
  "offline": true,
  "payload": {
    "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803",
    "quantity": 1,
    "collected": { "amount": 30 }
  }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `visitClientId` or `checkinId` | UUID / int | one of them | The visit. |
| `quantity` | int | yes | 1–50 pairs. |
| `collected.amount` | number ≥ 0 | required when offline; optional online | Money taken for these socks. |

The visit must still be playing (`409 VISIT_NOT_ACTIVE`, or `VISIT_CANCELLED`).
Offline, `collected.amount` is added to `socksAmount` and `paidAmount`; if the
server's price (`socksPrice × quantity`) differs, flagged
`"Socks price differed for Aarav: server ₹60, collected ₹50"`. Online, a
`collected.amount` different from the server's price is `409 AMOUNT_CHANGED`
with `chargedAmount`. Socks stock goes down by `quantity`.

Response `200`: `{"replayed", "clientId", "type", "checkin": <Visit object>, "flags"}`.

---

### type `extend`

30 → 60 minutes, once, for a 30-minute visit.

```json
{
  "clientId": "4b0f1d0e-2a8b-4f43-9a55-a6d8f2a9b0c1",
  "type": "extend",
  "happenedAt": "2026-10-09T07:01:14Z",
  "offline": true,
  "payload": {
    "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803",
    "paymentMethod": "upi",
    "usePackage": false,
    "collected": { "amount": 50 }
  }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `visitClientId` or `checkinId` | | one of them | The visit. |
| `usePackage` | bool | no | `true`: the extra 30 minutes come from the visit's own package. |
| `paymentMethod` | string | when the fee is paid | `"cash"` / `"upi"`. |
| `collected.amount` | number ≥ 0 | required when offline; optional online | The fee taken (0 when the package paid). |

Checks, in order: the visit is playing (`409 VISIT_NOT_ACTIVE` /
`VISIT_CANCELLED`); it is a 30-minute visit not yet extended (`400
NOT_ELIGIBLE`). There is no overtime cutoff where the new features are on (the only
zones this endpoint serves): the extra 30 minutes run from the planned end, so
overtime already played comes out of them. `TOO_FAR_OVERTIME` is only ever sent
by the ordinary `PATCH /api/checkins/<id>/extend` in zones without them.

**Online** — the same as `PATCH /api/checkins/<id>/extend`: the package pays
when `usePackage` is true **or** no `paymentMethod` is sent, and the visit's
package is unexpired with at least 30 minutes left at `happenedAt`; otherwise
the fee, and `paymentMethod` is required (`400 INVALID_REQUEST`). The server's
figure is 0 (package) or the zone's `extensionPrice`; a different
`collected.amount` is `409 AMOUNT_CHANGED` with `chargedAmount`.

**Offline** — `usePackage: true` means the package; anything else means the
fee, and `paymentMethod` is required. `extensionAmount` = `collected.amount`
and it is added to `paidAmount`. From the package: 30 minutes are spent from
the visit's own package if, at `happenedAt`, it was already sold, is unexpired
and has 30 minutes left (`packageMinutes` +30); otherwise `packageShortfallMinutes` +30 and
flagged `"Package shortfall: 0.5 h on the extension for Aarav (collected ₹0 as
if covered)"`. A fee different from the server's figure is flagged
`"Extension price differed for Aarav: server ₹70, collected ₹50"`.

Response `200`: `{"replayed", "clientId", "type", "checkin", "flags"}`.

---

### type `checkout`

```json
{
  "clientId": "0e2c2b44-7c1e-4c5c-a1e8-3f9b6f9d2e10",
  "type": "checkout",
  "happenedAt": "2026-10-09T07:26:15Z",
  "offline": true,
  "payload": {
    "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803",
    "returnGift": true,
    "returnGiftName": "Balloon"
  }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `visitClientId` or `checkinId` | | one of them | The visit. |
| `returnGift` | bool | no | Was a return gift given. Absent = not asked (stored as null). |
| `returnGiftName` | string ≤ 120 | when `returnGift` is true and the key is sent | What was given. Blank with `returnGift: true` is `400`. Ignored when `returnGift` is not true. With `offline: false` it must be an active Inventory gift with stock left (`400 GIFT_NOT_IN_INVENTORY` / `GIFT_OUT_OF_STOCK`); an offline send is recorded as given. |
| `socksTaken` | bool | no | Optional, as on the ordinary check-out. |

Refused: already checked out (`409 ALREADY_CHECKED_OUT` — e.g. checked out on
another phone or the portal), cancelled meanwhile (`409 VISIT_CANCELLED` — the
cancel stands).

The visit becomes `checked_out` with `checkOutTime` = `happenedAt`,
`actualDuration` from check-in to `happenedAt`, `totalAmount` = play fee +
extension + socks as recorded. One invoice is written (number minted now,
dated `happenedAt`). Gift stock goes down by one if the name matches a gift in
this zone's list (any case); a name not in the list is saved as typed and
moves no stock. If the zone sends WhatsApp receipts, the receipt is sent now.

Response `200`: `{"replayed", "clientId", "type", "checkin", "flags"}`. The
stored answer (for replays) includes the receipt result (`receiptSent`).

---

### type `change_gift`

Correcting the return gift after check-out.

```json
{
  "clientId": "6f1f0d55-3a1e-4c63-8f1a-0f3e5d0b7a22",
  "type": "change_gift",
  "happenedAt": "2026-10-09T07:29:15Z",
  "offline": true,
  "payload": {
    "visitClientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803",
    "returnGift": true,
    "returnGiftName": "Car"
  }
}
```

| Field | Type | Required | Meaning |
| --- | --- | --- | --- |
| `visitClientId` or `checkinId` | | one of them | The visit. |
| `returnGift` | bool | at least one of the two | New answer. |
| `returnGiftName` | string ≤ 120 | at least one of the two | New name. |

Same rules as `PATCH /api/checkins/<id>/return-gift`: the visit must be checked
out (`409 NOT_CHECKED_OUT`, or `VISIT_CANCELLED`); a gift with no name is `400`;
`returnGift: false` clears the name. Stock: the old gift goes back on the shelf
and the new one comes off (only for names in the gift list; no change when the
name is the same).

Response `200`: `{"replayed", "clientId", "type", "checkin", "flags"}`.

---

## Idempotency

* The server stores the answer to every **accepted** action (status + body)
  under its `clientId`, in the same database transaction as the action itself:
  either both exist or neither does.
* Sending the same `clientId` again returns that stored answer with
  `"replayed": true` and the original status (`201` / `200`), and does nothing.
  Safe after a timeout, a dropped connection, an app kill — always resend with
  the same `clientId`.
* Two copies arriving at the same moment (two workers) are settled by the
  database: one applies, the other answers with the first one's result
  (`replayed: true`). Very rarely the second cannot read the first's result yet
  and gets `409 IN_PROGRESS` — send it again a few seconds later.
* **Refusals are not stored.** A refused action changed nothing, so sending it
  again is judged again (and normally refused again, for the same reason).
* A `clientId` already used for a different `type` or zone: `409
  CLIENT_ID_REUSED`.
* Stored answers are kept for **60 days**, then deleted (a few hundred at a
  time, whenever a phone calls bootstrap). Actions are never resent that late:
  anything older than 7 days is refused as `TOO_OLD` anyway.
* After an action is accepted, the outbox entry is removed — whether the
  answer was `replayed` or not, and whether or not `flags` is empty.

## Ordering

The server does not reorder anything. The app must send:

* a visit's check-in before its add socks / extend / check-out, and its
  check-out before a change gift — per visit, in the order they happened;
* `register_and_checkin` before anything on its visits.

If the check-in itself was refused, the actions on its visit come back `409
DEPENDENCY_NOT_ACCEPTED` ("the visit is not on the server"): put them on the
Sync problems list with it.

## Error codes

`retryable: true` means send the **same** action again later (keep it in the
outbox). `retryable: false` means the server will give the same answer again:
move it to **Sync problems** for a Manager (it is still kept, never deleted).

| HTTP | `code` | Retryable | Meaning / app action | Extra fields |
| --- | --- | --- | --- | --- |
| 400 | `INVALID_REQUEST` | no | Malformed or invalid body (message says which field). An app bug or a bad entry. | |
| 400 | `HAPPENED_IN_FUTURE` | no | `happenedAt` more than 2 min ahead of the server. Re-anchor the clock to `serverTime`. | `serverTime` |
| 400 | `TOO_OLD` | no | `happenedAt` more than 7 days ago. Sync problems; a Manager re-enters it if it really happened. | `serverTime` |
| 400 | `NOT_LIVE` | no | `offline: false` with `happenedAt` more than 10 min ago. Resend the same action with `offline: true` and `collected` (see [happenedAt](#what-the-server-does-with-happenedat)); only if that is not possible, Sync problems. | `serverTime` |
| 400 | `HAPPENED_BEFORE_CHECKIN` | no | A later action timed before its visit's check-in. | `checkInTime` |
| 400 | `NOT_ELIGIBLE` | no | Extend: not a 30-minute visit, or already extended. | |
| 400 | `GIFT_NOT_IN_INVENTORY` | no | Checkout / change_gift with `offline: false`: the gift isn't in this zone's Inventory (or is retired). Never sent for `offline: true`. | |
| 400 | `GIFT_OUT_OF_STOCK` | no | As above, but the gift has no stock left. | |
| 400 | `SOCKS_OUT_OF_STOCK` | no | Checkin / register_and_checkin / add_socks with `offline: false`: more pairs than this zone's Inventory holds. Never sent for `offline: true`. | `socksStock` (when some are left) |
| 400 | `CUSTOMER_NOT_FOUND` | no | `customerId` / `customer.existingId` unknown. | |
| 400 | `KID_NOT_FOUND` | no | A `childId` unknown or not in this family. | |
| 400 | `NO_FIRM_SELECTED` | yes | Super admin without a zone: choose one, then resend. | |
| 403 | `NOT_ENABLED` | yes | Offline mode is not on for this zone (switched off meanwhile). Turn offline mode off in the app and keep the outbox; resend when it is on again, or have a Manager re-enter the actions online. | |
| 404 | `VISIT_NOT_FOUND` | no | `checkinId` not found in this zone. | |
| 404 | `FIRM_NOT_FOUND` | no | The zone no longer exists. | |
| 409 | `KID_ALREADY_INSIDE` | no | The kid has an open visit (another phone, the portal, or another zone — the message names it). | `checkinId` of the open visit |
| 409 | `KID_NAME_CLASH` | no | `register_and_checkin`: a different kid of that name is already registered in this family. | |
| 409 | `VISIT_CANCELLED` | no | The visit was cancelled meanwhile; the cancel stands. | |
| 409 | `ALREADY_CHECKED_OUT` | no | Checked out meanwhile (another phone / portal). | |
| 409 | `VISIT_NOT_ACTIVE` | no | Add socks / extend on a visit that is no longer playing. | |
| 409 | `NOT_CHECKED_OUT` | no | Change gift before the visit was checked out (send the check-out first). | |
| 409 | `DEPENDENCY_NOT_ACCEPTED` | no | `visitClientId` unknown on the server: its check-in was refused or never sent. | |
| 409 | `AMOUNT_CHANGED` | no | Online only: the server's price differs from `collected`. Show the new amount, collect it, send a **new** action. | `chargedAmount` |
| 409 | `PACKAGE_BALANCE_CHANGED` | no | Online only: the package moved while spending. Re-read the balance; new action. | |
| 409 | `CLIENT_ID_REUSED` | no | This `clientId` belongs to another action. App bug. | |
| 409 | `VISIT_CLIENT_ID_REUSED` | no | A `visitClientId` already belongs to another visit. App bug. | `checkinId` (or null if another zone's) |
| 409 | `IN_PROGRESS` | yes | The same action is being applied right now. Resend in a few seconds. | |
| 401 | *(no code)* `{"error": "Authentication required"}` | yes | Token missing, revoked, expired or the account disabled. Keep the outbox; send after the next login. Never discard actions on 401. | |
| 5xx / no response | — | yes | Server down or deploying. Retry with growing waits (30 s … 15 min). | |

Bodies without a `code` come from the shared authentication layer (401, and
`{"error": "Forbidden"}` 403 for a role that may not sync, which cannot
happen for Admin/Manager/Staff).

---

## GET /api/sync/bootstrap

Roles: Admin, Manager, Staff. Same gating (`403 NOT_ENABLED`, `400
NO_FIRM_SELECTED`). Call it on every online start and whenever the app wants
to refresh its cache; replace the whole cache with the answer.

```json
{
  "serverTime": "2026-10-09T07:31:15.169162Z",
  "firm": { "id": 1, "code": "FKM", "name": "Funkey Monkey" },
  "systemConfig": {
    "plan30Price": 250,
    "plan60Price": 300,
    "extensionPrice": 50,
    "socksPrice": 30,
    "socksStock": 120,
    "whatsappReceipts": false,
    "newFeatures": true
  },
  "gifts": [
    { "id": 1, "name": "Balloon", "stockQuantity": 20 }
  ],
  "familyWindowDays": 90,
  "families": [
    {
      "id": 1,
      "name": "Parent",
      "phone": "9876543210",
      "kids": [
        { "id": 1, "name": "Aarav", "dob": "2019-04-12", "gender": "Male" }
      ]
    }
  ],
  "visits": [ { "...": "Visit object" } ],
  "packageBalances": [
    {
      "childId": 3,
      "purchaseId": 7,
      "purchaseNumber": "PKG-FKM-1791500000000",
      "planName": "10 Hours Pass",
      "minutesTotal": 600,
      "minutesLeft": 510,
      "expiresAt": "2026-11-08T10:00:00Z"
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `serverTime` | The server's clock (UTC). Anchor the uptime clock to it. |
| `firm` | The zone this cache is for. Wipe the cache if it differs from the last one. |
| `systemConfig` | The zone's price list — the same object `GET /api/system-config` returns. |
| `gifts` | The zone's **active** return gifts, for the check-out suggestions. |
| `families` | Every family that checked in at this zone in the last `familyWindowDays` (90) days, plus every family with a usable package here; each with **all** its kids. `name` is `"—"` when the family has no name on file. `dob` is `YYYY-MM-DD` or null (older records). |
| `visits` | This zone's visits that are still playing (any day), or that checked in or checked out today (IST day), newest check-in first. [Visit objects](#visit-object). |
| `packageBalances` | For every kid with a usable package at this zone (sold, unexpired, not used up): the package their next visit would spend — exactly the shape and choice of `GET /api/packages/balances?childIds=...` (the package expiring first). A kid with no usable package is absent. |

## Visit object

The same object every `/api/checkins` endpoint returns, with five fields added
for offline mode (they are also present, with the values shown for an ordinary
visit, on every other endpoint):

| Field | Ordinary visit | Meaning |
| --- | --- | --- |
| `clientId` | `null` | The `visitClientId` it was created with through sync. |
| `offline` | `false` | `true` if any part of the visit was recorded offline. |
| `syncedAt` | `null` | When the last offline part reached the server (UTC). |
| `syncNote` | `null` | Everything the server flagged on the visit, joined with `"; "` (max 500 characters). |
| `packageShortfallMinutes` | `0` | Package minutes counted on offline that the package no longer had. |

(The device id is stored but not returned.)

The same badges reach two other read endpoints, additively:

* `GET /api/invoices` (Platform History): each invoice also has `offline`,
  `syncedAt` and `syncNote` from its visit.
* `GET /api/dashboard/manager-summary` (Daily Summary): `offlineVisits` and
  `flaggedVisits` — of the day's (non-cancelled) visits, how many were recorded
  offline and how many carry a `syncNote`.

Full example (after an offline check-in that was flagged):

```json
{
  "id": 1,
  "firmId": 1,
  "customerId": 1,
  "childId": 1,
  "childName": "Aarav",
  "parentName": "Parent",
  "phone": "9876543210",
  "billNumber": "RCPT-FKM-1791511274763",
  "createdByName": "Desk",
  "checkInTime": "2026-10-09T06:41:14Z",
  "plannedDuration": 30,
  "baseAmount": 250.0,
  "paidAmount": 280.0,
  "paymentMethod": "cash",
  "notes": null,
  "status": "checked_in",
  "checkOutTime": null,
  "actualDuration": null,
  "totalAmount": null,
  "extended": false,
  "extensionAmount": 0.0,
  "extensionPaymentMethod": null,
  "socksQuantity": 1,
  "socksAmount": 30.0,
  "socksAddedAfterCheckin": 0,
  "socksCheckedInQuantity": 1,
  "refundableAmount": 250.0,
  "receiptSent": false,
  "receiptSentAt": null,
  "returnGift": null,
  "returnGiftName": null,
  "socksTaken": null,
  "packagePurchaseId": null,
  "packageMinutes": 0,
  "packageName": null,
  "packageNumber": null,
  "packageShortfallMinutes": 0,
  "clientId": "e97d68e9-d0cb-46ec-8a37-0ee88a0e4803",
  "offline": true,
  "syncedAt": "2026-10-09T07:31:14.763425Z",
  "syncNote": "Price differed for Aarav: server ₹280, collected ₹250"
}
```

`status` is `"checked_in"`, `"checked_out"` or `"cancelled"`.

## Flag texts

The exact sentences the server writes into `flags` / `syncNote` (`<kid>` is the
kid's name, amounts as `₹300` / `₹12.50`, hours as `0.5 h`, `1 h`, `1.5 h`):

| When | Text |
| --- | --- |
| Offline check-in fee differs | `Price differed for <kid>: server ₹X, collected ₹Y` |
| Offline socks at check-in differ | `Socks price differed: server ₹X, collected ₹Y` |
| Offline package short at check-in | `Package shortfall: N h for <kid> (collected ₹Y as if covered)` |
| Offline add-socks amount differs | `Socks price differed for <kid>: server ₹X, collected ₹Y` |
| Offline extension fee differs | `Extension price differed for <kid>: server ₹X, collected ₹Y` |
| Offline package short on extension | `Package shortfall: 0.5 h on the extension for <kid> (collected ₹Y as if covered)` |
| Any action over 24 h old | `<Check-in / Add socks / Extension / Check-out / Gift change> synced N h after it happened` |

## Session renewal (`X-Renewed-Token`)

Login tokens carry an absolute expiry 365 days after login. When an
authenticated request (any endpoint, not only sync) arrives with a token that
expires within **30 days**, the response (any status below 400) carries a fresh
token for the **same login** in the `X-Renewed-Token` header:

```
X-Renewed-Token: eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...
```

* Save it in place of the old token and use it from then on. Several responses
  in a row may each carry one; any of them is fine — keep the latest.
* It is the same session: logging out (with either token) or an Admin
  disabling the account ends both. The 60-day idle rule still applies.
* The old token keeps working until its own expiry, so a lost header costs
  nothing; the next request near the limit gets another one.
* Clients that ignore the header (the Play build, the portal) behave as before.
