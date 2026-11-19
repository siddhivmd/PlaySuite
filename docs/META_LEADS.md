# Meta AI Ads: leads from Meta lead forms and WhatsApp

The **Meta AI Ads** page (`/admin/leads`, sidebar link for the Admin and Centre Managers) shows leads
from two places, live:

- **Meta form**: someone fills in a lead form (Instant Form) on a Facebook or Instagram ad.
- **WhatsApp**: someone messages the business WhatsApp number, usually from a click-to-WhatsApp ad.

**Who sees what.** The Admin (`super_admin`) sees every lead from every centre and **sends a lead to a
centre**. Its Centre Manager is picked for you, or you can choose one. A Centre Manager (`manager`) sees only the
leads sent to their centre. The server checks this on every request, live update and CSV export.

**Replying.** Each lead has **Call**, **WhatsApp** (opens `wa.me` with a short polite message ready) and
**Email** (only if there is an email) buttons. They open your own phone, WhatsApp or email app. Nothing
is sent from the server. After replying, press **Mark as replied**. You can add a note and an outcome.

| | Values |
|---|---|
| Reply status | **Not replied** (every new lead) / **Replied**. Who replied and when are saved. It can be changed back. |
| Outcome (optional) | **Booked** / **Not interested** / none |

Every change, and every note, is kept in the lead's **History**. The summary tiles show Not replied, Replied,
Booked, This week, and leads by source. They are also quick filters. The sidebar link shows a count of leads
nobody has replied to yet.

When a lead is sent to a centre, its Centre Manager gets a pop-up on the page (in the app only, never
WhatsApp), and the sidebar count goes up until someone replies.

## How it works

```
Form submitted on Facebook / Instagram
   │  Meta → POST /webhooks/meta-leads   (signature checked, answered 200 at once)
   ▼
lead.received ──► fetch the answers from Meta (Graph API) ──► store once (by Meta's lead id)
   ▼
lead.created ──► Socket.IO /leads ──► new row + pop-up on the Meta AI Ads page

Message sent to the business WhatsApp number
   │  Meta → POST /webhooks/whatsapp   (same webhook as the receipt delivery statuses; signature checked)
   ▼
new number (or none in 30 days) ──► new lead (source "whatsapp", id "wa:<message id>") ──► lead.created
same number within 30 days      ──► message added to that lead                         ──► lead.updated

Every 10 minutes: a safety check asks Meta for any form lead the webhook missed.
```

A WhatsApp lead takes its name from the WhatsApp profile and its mobile from the sender's number. The
message is shown in **Their messages**. If the person came from a click-to-WhatsApp ad, the ad's id,
headline and link are saved too. An email address in the text, or a line like `City: Pune`, fills the
email or city.

| Event | Handler does |
|---|---|
| `lead.received` | Fetches the form lead from Meta and stores it (a failure is retried by the safety check) |
| `lead.created` | New row and pop-up for the Admin |
| `lead.assigned` | The centre's managers see it; they get a pop-up |
| `lead.status_changed` | Writes the history (reply status, outcome, note) and updates every open page |
| `lead.updated` | Details edited, a new WhatsApp message, or the lead opened: every open page catches up |

Code: `app/services/leads/` (bus, events, one handler per event, `meta.py` for the Graph API,
`whatsapp.py` for incoming messages, `csv_import.py` for CSV import and export, `demo.py` for sample
leads), `app/blueprints/leads.py` (API and lead-form webhook), `app/blueprints/webhooks.py` (WhatsApp
webhook), `app/lead_models.py`. Tests: `tests/test_leads.py`, `tests/test_leads_crm.py`.

## Try it without Meta (mock mode)

`MOCK_META_LEADS=true` is the default. Meta is never called, and the Admin sees a yellow **Trying it out** bar
on the page with these buttons:

- **Generate sample leads**: about 25 realistic sample leads (≈70% Meta form, ≈30% WhatsApp) from the last
  14 days. They are spread across the centres, some are replied with an outcome, and each is tagged
  **Sample**.
- **Simulate WhatsApp message**: enter a name, mobile and message. It goes through the WhatsApp webhook's
  own code (only the signature check is skipped). Send a second message from the same mobile to see it
  added to the same lead.
- **Add test lead (Meta form)**: a pretend form submission.
- **Remove sample leads**: deletes every sample or test lead and its history. Real leads are never touched.

From the command line (any database the app points at, for example the demo database):

```powershell
$env:DEMO='1'; $env:APP_ENV='development'
.venv\Scripts\flask.exe --app wsgi leads-demo --reset     # remove old samples, add 25 new ones
.venv\Scripts\flask.exe --app wsgi leads-demo --count 40  # add 40 more
.venv\Scripts\flask.exe --app wsgi seed-leads             # the 5 fixed sample leads (older command)
.venv\Scripts\flask.exe --app wsgi run --debug
```

## Import a CSV from Meta (Admin)

If leads were missed, or before the webhook was connected: in Meta Business Suite open **Leads Center**
(or the form's **Download leads**), download the CSV, and use **Import CSV** on the page (up to 2 MB). Meta's
UTF-16/tab file and a re-saved UTF-8/comma file both work. Columns such as `full_name`, `phone_number`,
`email`, `city`, `created_time`, `ad_name`, `campaign_name`, `form_name`, `platform` and `id` are read.
Any other column (your form's questions) is kept as an answer. Leads already on the page are skipped:
by Meta's `id`, or, without one, by the same mobile on the same day. The page says how many were added and
skipped.

**Export CSV** downloads the leads that match the current filters. Cells that a spreadsheet would read as
a formula are made safe.

## Connecting the real Meta lead forms

1. **Meta app.** At [developers.facebook.com](https://developers.facebook.com/) create a **Business**
   app, owned by the business portfolio that owns the Facebook Page running the ads.
2. **Page token.** Use Graph API Explorer (or a System User in Business settings) to get a
   **long-lived Page access token** for that Page with the permissions `leads_retrieval`,
   `pages_manage_metadata`, `pages_show_list` and `pages_read_engagement`.
3. **`.env` on the server:**
   ```
   MOCK_META_LEADS=false
   META_PAGE_ID=<the Page's id>
   META_PAGE_ACCESS_TOKEN=<the long-lived Page token>
   META_APP_SECRET=<App settings › Basic › App secret>
   META_LEADS_VERIFY_TOKEN=<any long random text>
   ```
   Restart the app.
4. **Webhook.** In the app: **Webhooks** › choose **Page** › Callback URL
   `https://<your domain>/webhooks/meta-leads`, the same verify token › **Verify and save**, then
   subscribe to the **leadgen** field. Then subscribe the Page to the app (Graph API Explorer:
   `POST /<page-id>/subscribed_apps?subscribed_fields=leadgen` with the Page token).
5. **CRM access in the Page.** Meta Business Suite › Settings › Integrations › **Leads access**:
   allow the app (and the people) to receive the leads.
6. **Test** with Meta's **Lead Ads Testing Tool** (developers.facebook.com/tools/lead-ads-testing):
   pick the Page and form, **Create lead**; it appears on the page within seconds.
7. **Old leads.** `flask --app wsgi import-meta-leads --days 90` imports the last 90 days once
   (Meta keeps leads for 90 days; ones already stored are skipped). You can also use **Import CSV**.

Before App Review the app only receives leads created by people with a role on the app (and the
testing tool). For real public leads, Meta needs **Business verification** and **App Review** for
`leads_retrieval` and `pages_manage_metadata`.

## Connecting WhatsApp messages (leads from click-to-WhatsApp ads)

This uses the same WhatsApp Cloud API webhook as the receipt delivery statuses
(`https://<your domain>/webhooks/whatsapp`).

1. The business number must be on the **WhatsApp Cloud API** (WhatsApp Business Platform), in the same
   Meta app. A number used in the WhatsApp Business *app* on a phone does not send webhooks.
2. **`.env` on the server:**
   ```
   MOCK_META_LEADS=false
   WHATSAPP_VERIFY_TOKEN=<any long random text>
   WHATSAPP_APP_SECRET=<App settings › Basic › App secret>
   ```
   **`WHATSAPP_APP_SECRET` is required for WhatsApp leads.** Without it the server still accepts delivery
   statuses, as before, but it never creates a lead from an unsigned message.
3. In the Meta app: **WhatsApp › Configuration › Webhook**: Callback URL `https://<your domain>/webhooks/whatsapp`,
   the same verify token, **Verify and save**, then **subscribe to the `messages` field**. Delivery statuses
   and incoming messages both arrive on this field.
4. In Ads Manager, make the ads **Click to WhatsApp** ads (destination: WhatsApp, this number). Their
   messages carry the ad's id and headline, which the page shows under **Where it came from**.
5. Test: message the business number from your phone. A WhatsApp lead appears on the page within seconds.
   A second message within 30 days is added to the same lead.

Nothing is ever sent to the customer from the server. Replies go from the staff member's own WhatsApp
through the **WhatsApp** button.

Testing on a laptop instead of the server: run `ngrok http 5000` and use its `https://` address for the
webhooks.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `MOCK_META_LEADS` | `true` | Never call Meta; turns on the sample-lead tools |
| `META_PAGE_ID` | — | The Facebook Page that runs the ads |
| `META_PAGE_ACCESS_TOKEN` | — | Long-lived Page token with `leads_retrieval` |
| `META_APP_SECRET` | — | Meta signs every lead-form webhook with it; required once connected |
| `META_LEADS_VERIFY_TOKEN` | — | Shared with Meta for the lead-form webhook verification |
| `WHATSAPP_APP_SECRET` | — | Meta signs every WhatsApp webhook with it; required for WhatsApp leads |
| `WHATSAPP_VERIFY_TOKEN` | — | Shared with Meta for the WhatsApp webhook verification |
| `META_GRAPH_VERSION` | `v20.0` | Graph API version |
| `META_LEADS_SYNC_MINUTES` | `10` | Minutes between safety checks |

## Upgrading from the old statuses

Before this change, leads had five statuses. On the first start, the app adds the new columns and converts
any stored leads, and their history, once:

| Old status | New |
|---|---|
| NEW | Not replied |
| CONTACTED, QUOTED | Replied |
| BOOKED | Replied + Booked |
| LOST | Replied + Not interested |

Live updates on the server need one nginx block and more Gunicorn threads: see `DEPLOYMENT.md`
("Leads: live updates").
