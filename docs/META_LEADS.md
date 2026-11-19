# Leads from Meta lead-form ads

Leads from Facebook and Instagram **lead-form ads** (Instant Forms) appear live on
**Parties › Leads** (`/admin/leads`) the moment someone submits the form: name, mobile, email, city,
every answer, and the campaign, ad and form they came from. Staff call or WhatsApp them from their own
phone, move the lead through **New → Contacted → Quoted → Booked / Lost**, and a Super Admin sends it
to a branch manager (who sees it on their own Leads page, with a pop-up).

## How it works

```
Form submitted on Facebook / Instagram
   │  Meta → POST /webhooks/meta-leads   (signature checked, answered 200 at once)
   ▼
lead.received ──► fetch the answers from Meta (Graph API) ──► store once (by Meta's lead id)
   ▼
lead.created ──► Socket.IO /leads ──► new card + pop-up on the Leads page

Every 10 minutes: a safety check asks Meta for any lead the webhook missed.
```

| Event | Handler does |
|---|---|
| `lead.received` | Fetches the lead from Meta and stores it (a failure is retried by the safety check) |
| `lead.created` | New card and pop-up for Super Admins |
| `lead.assigned` | The branch's managers see it; the chosen manager gets a pop-up |
| `lead.status_changed` | Writes the status history, moves the card |
| `lead.updated` | Details edited or the lead opened: every open page catches up |

Code: `app/services/leads/` (bus, events, one handler per event, `meta.py` for Graph API),
`app/blueprints/leads.py` (API and webhook), `app/lead_models.py`, tests in `tests/test_leads.py`.

## Try it without Meta

`MOCK_META_LEADS=true` is the default: Meta is never called, and the page has **Add test lead**.

```powershell
$env:DEMO='1'; $env:APP_ENV='development'
.venv\Scripts\flask.exe --app wsgi seed-leads        # 5 sample leads, one per status
.venv\Scripts\flask.exe --app wsgi run --debug
```

Open http://127.0.0.1:5000/admin/leads as the Super Admin and press **Add test lead**, or run
`flask --app wsgi add-test-lead --name "Asha Rao" --phone 9811122233`.

## Connecting the real Meta account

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
   pick the Page and form, **Create lead**; it appears on the Leads page within seconds.
7. **Old leads.** `flask --app wsgi import-meta-leads --days 90` imports the last 90 days once
   (Meta keeps leads for 90 days; ones already stored are skipped).

Before App Review the app only receives leads created by people with a role on the app (and the
testing tool). For real public leads, Meta needs **Business verification** and **App Review** for
`leads_retrieval` and `pages_manage_metadata`.

Testing on a laptop instead of the server: run `ngrok http 5000` and use its `https://` address in
step 4.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `MOCK_META_LEADS` | `true` | Never call Meta; enables **Add test lead** |
| `META_PAGE_ID` | — | The Facebook Page that runs the ads |
| `META_PAGE_ACCESS_TOKEN` | — | Long-lived Page token with `leads_retrieval` |
| `META_APP_SECRET` | — | Meta signs every webhook with it; required once connected |
| `META_LEADS_VERIFY_TOKEN` | — | Shared with Meta for the webhook verification |
| `META_GRAPH_VERSION` | `v20.0` | Graph API version |
| `META_LEADS_SYNC_MINUTES` | `10` | Minutes between safety checks |

Live updates on the server need one nginx block and more Gunicorn threads: see `DEPLOYMENT.md`
("Leads: live updates").
