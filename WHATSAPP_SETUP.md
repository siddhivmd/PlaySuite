# WhatsApp setup — Kids Funkey Monkey

Meta Cloud API, direct (no reseller). Two things the app sends:

| What | Template | When |
|---|---|---|
| Cancellation / refund notice | `session_cancelled` | Automatically, whenever a bill is cancelled |
| Visit receipt (PDF) | `visit_receipt` | On demand from Today's Checked Out, and automatically at check-out **if** that branch has the setting switched on |

Until the four values in step 6 are filled in, **every send is skipped and
logged**. Nothing breaks — a cancellation still records `notified = false`, and
a checkout still completes and bills normally.

---

## 1. Meta Business Account
business.facebook.com

## 2. Developer app with the WhatsApp product
developers.facebook.com

## 3. A phone number
- **Test:** free auto-assigned number, capped at 5 recipients. Fine for proving
  the pipe works, useless for production.
- **Production:** your own business number plus Meta Business Verification
  (documents required, a few days to two weeks).

## 4. A permanent access token
Business Settings → System Users → Add → generate token.

**Not** the token on the API Setup page — that one expires in 24 hours and will
strand you the next day.

## 5. Phone Number ID
App → WhatsApp → API Setup.

## 6. Fill in `.env` on the VPS and restart

```bash
WHATSAPP_TOKEN=<permanent token from step 4>
WHATSAPP_PHONE_NUMBER_ID=<id from step 5>
WHATSAPP_API_VERSION=v20.0
WHATSAPP_VERIFY_TOKEN=<any string you invent>
```

```bash
systemctl restart funkeymonkey
```

## 7. Webhook

App → WhatsApp → Configuration.

- **Callback URL:** `https://funkeymonkey.example/webhooks/whatsapp`
- **Verify Token:** the same string you put in `WHATSAPP_VERIFY_TOKEN`
- Subscribe to the **`messages`** field.

This is what turns "we sent it" into "WhatsApp delivered it" — without it,
a cancellation shows as *Failed* on the Daily Summary even when it arrived, and
a receipt stays marked unsent.

## 8. Two templates, both **Utility** category

### `session_cancelled`
Body, three variables in this order:

1. child name
2. reason
3. refund amount

> Hi, {{1}}'s session at Kids Funkey Monkey has been cancelled. Reason: {{2}}. A refund of Rs. {{3}} has been processed.

### `visit_receipt`
- **Header: DOCUMENT** — this is what carries the PDF. A text header will not work.
- Body, three variables in this order:
  1. child name
  2. bill number
  3. amount

> Thank you for visiting Kids Funkey Monkey. Here is the receipt for {{1}}'s visit. Bill no. {{2}}, amount Rs. {{3}}.

Approval usually takes minutes to a few hours. **Editing an approved template
sends it back for re-approval**, so get the wording right first.

## 9. Turn receipts on, per branch

Settings → **WhatsApp Receipts** (Admin only). Off by default in all three
zones, deliberately: switching it on starts messaging real customers and
spending real money, so it is never something a deployment does on its own.

Reception can send a receipt by hand from Today's Checked Out whether this is
on or off.

---

## How the receipt actually travels

The PDF is **uploaded to Meta** and sent as a media id. It is never published
at a URL.

That is not incidental. A receipt URL Meta could fetch is a URL anyone could
fetch — every customer's name, phone number, child and billing total, guessable
by bill number. The receipt endpoints sit behind a bearer token for exactly
that reason, and the send path must not quietly undo it.

## What happens when something goes wrong

Sending is always best-effort, and always *after* the money is settled:

- **Check-out** is committed and invoiced before any send is attempted. A
  missing phone number, an unconfigured account, or an outage at Meta leaves
  the sale intact and simply records the receipt as not sent.
- **No number on file** shows a disabled "No number" button rather than a live
  one that fails at the counter.
- **A failed send** can be retried from Today's Checked Out. Re-sending is
  allowed on purpose — the usual reason anyone presses it twice is that the
  first one did not arrive.

## Cost

Utility messages are charged per send, and a receipt is one message per
check-out. At the time of writing that is roughly ₹0.15 in India, so ~₹150 per
1,000 checkouts, but **confirm the current rate in WhatsApp Manager** — the
figures circulating on third-party blogs are not Meta's own price list, and
they change.

This is the reason auto-send is per zone and off by default: a chain doing
several hundred checkouts a day should decide that cost deliberately.

## Testing it without messaging a customer

On the test number, add your own phone as one of the 5 allowed recipients, then
check a kid out and press **Send on WhatsApp**. Confirm the PDF opens on the
phone and the bill number in the filename matches the one on screen.
