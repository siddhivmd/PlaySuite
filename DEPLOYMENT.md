# Funkey Monkey — Deployment Guide

Demo & testing deployment, set up 12 November 2026.

## 1. Details

| Setting | Value |
|---|---|
| Domain | `funkeymonkey.idyllictechnology.com` (DNS **A** record → `201.18.207.114`) |
| Server | VPS `201.18.207.114` (hostname `srv2119129`), Ubuntu 24.04 |
| Project directory | `/var/www/funkeymonkey` |
| Git repository | `git@github.com:idyllic2016/funkey-monkey.git`, branch `main` |
| Python virtualenv | `/var/www/funkeymonkey/venv` |
| WSGI app | `wsgi:app` (Gunicorn, 1 worker × 8 threads) |
| systemd service | `funkeymonkey.service` (runs as system user `funkeymonkey`) |
| Gunicorn bind | `127.0.0.1:8003` |
| Nginx site | `/etc/nginx/sites-available/funkeymonkey` (symlinked in `sites-enabled`) |
| Static files | served by nginx from `/var/www/funkeymonkey/app/static/` |
| Environment file | `/var/www/funkeymonkey/.env` (root:funkeymonkey, mode 640 — never commit) |
| Database | SQLite demo database `/var/www/funkeymonkey/demo/funkeymonkey_demo.db` (`DEMO=1`) |

The server also hosts other applications (`atsbackend` :8001, `jobsbackend` :8002, docker :5001,
MySQL, MongoDB, Qdrant). **Do not change their services, ports, nginx files or databases.**
Funkey Monkey does not use the server's MySQL.

Request flow: browser → nginx (80/443) → Gunicorn `127.0.0.1:8003` → Flask → SQLite.

## 2. Update after pushing to `main`

```bash
cd /var/www/funkeymonkey
git pull origin main
venv/bin/pip install -r requirements.txt      # only if requirements.txt changed
sudo systemctl restart funkeymonkey
sudo systemctl status funkeymonkey --no-pager
```

If `git pull` reports local changes, stop and inspect them; don't `reset --hard` blindly.

## 3. Reset the demo data

Rebuilds two weeks of sample data dated **today** (run it on the morning of a demo or a test round):

```bash
cd /var/www/funkeymonkey
sudo systemctl stop funkeymonkey
sudo -u funkeymonkey env HOME=/tmp venv/bin/python scripts/seed_funkeymonkey_demo.py
sudo systemctl start funkeymonkey
```

Logins after a reset: see `docs/FUNKEY_MONKEY_DEMO.md` (password `Demo@2026`).

## 4. HTTPS

**Enabled 12 Nov 2026** — Let's Encrypt certificate for `funkeymonkey.idyllictechnology.com`
(HTTP redirects to HTTPS), renewed automatically by `certbot.timer`. Check with
`sudo certbot certificates -d funkeymonkey.idyllictechnology.com`.

To issue it again (e.g. on a rebuild), once the DNS record resolves to `201.18.207.114`:

```bash
sudo certbot --nginx -d funkeymonkey.idyllictechnology.com --redirect
sudo nginx -t && sudo systemctl reload nginx
```

Certbot only edits the Funkey Monkey site file and renews automatically.

## 5. Useful commands

```bash
sudo systemctl status funkeymonkey --no-pager
sudo journalctl -u funkeymonkey -n 100 --no-pager      # recent logs
sudo journalctl -u funkeymonkey -f                     # follow logs
curl -I -H "Host: funkeymonkey.idyllictechnology.com" http://127.0.0.1/login
sudo nginx -t                                          # always before reloading nginx
```

Only reload nginx (`systemctl reload nginx`) after `nginx -t` succeeds — a reload is graceful and
does not interrupt the other sites.

## 6. How it was installed (for a rebuild)

1. `useradd --system --no-create-home --shell /usr/sbin/nologin funkeymonkey`
2. `git clone git@github.com:idyllic2016/funkey-monkey.git /var/www/funkeymonkey`
3. `python3 -m venv venv && venv/bin/pip install -r requirements.txt`
4. `.env` with `APP_ENV=production`, `DEMO=1`, random `FLASK_SECRET_KEY`, `JWT_SECRET_KEY`,
   `PAYMENT_SIM_SECRET`, `PAYMENT_SIM_WEBHOOK_SECRET`, `SCHEDULER_ENABLED=true`
   (see `.env.example`); `chown root:funkeymonkey .env && chmod 640 .env`.
   With `APP_ENV=production` the app **refuses to start** if `FLASK_SECRET_KEY` or `JWT_SECRET_KEY`
   is missing, `CHANGE_ME` or shorter than 16 characters (the error is in
   `journalctl -u funkeymonkey`). Generate each with
   `python3 -c "import secrets; print(secrets.token_hex(32))"`. Changing `JWT_SECRET_KEY` signs
   everyone out once. When a real WhatsApp account is connected, also set `WHATSAPP_APP_SECRET`
   (Meta's App Secret) so the status webhook only accepts signed calls.
5. `mkdir demo && chown funkeymonkey:funkeymonkey demo`, then the reset command in section 3
6. systemd unit:

```ini
[Unit]
Description=Funkey Monkey (Flask / Gunicorn) - demo & testing
After=network.target

[Service]
User=funkeymonkey
Group=funkeymonkey
WorkingDirectory=/var/www/funkeymonkey
Environment=PYTHONDONTWRITEBYTECODE=1
RuntimeDirectory=funkeymonkey
Environment=HOME=/run/funkeymonkey
ExecStart=/var/www/funkeymonkey/venv/bin/gunicorn --workers 1 --threads 8 --timeout 60 --bind 127.0.0.1:8003 --access-logfile - wsgi:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

One worker on purpose: the demo database is SQLite and the app runs its own scheduler.

7. nginx site: `listen 80`, `server_name funkeymonkey.idyllictechnology.com`, `/static/` aliased to
   `app/static/`, everything else `proxy_pass http://127.0.0.1:8003` with `Host`, `X-Real-IP`,
   `X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`; `client_max_body_size 5m`.
8. `nginx -t && systemctl reload nginx`, then HTTPS (section 4).

### Security headers and nginx

The app itself sets the browser security headers on every response: `X-Content-Type-Options`,
`X-Frame-Options: SAMEORIGIN` (plus CSP `frame-ancestors 'self'`), `Referrer-Policy`,
`Permissions-Policy` (camera allowed for the site itself, for the Gate Scanner) and, over HTTPS,
`Strict-Transport-Security`. Don't add them again in nginx (duplicates confuse browsers).
In the Funkey Monkey server block, hide the nginx version:

```nginx
server_tokens off;
```

then `sudo nginx -t && sudo systemctl reload nginx`. Note that nginx serves `/static/` itself, so
static files don't get the app's headers; that is fine for images, CSS and JS.

Sign-in throttling (10 wrong passwords per email and address in 15 minutes) is kept in the app's
memory. That is correct with the single Gunicorn worker used here; with more workers each one
counts separately, so move it to a shared store first (see `LoginThrottle` in
`app/blueprints/auth.py`).

### Leads: live updates (Socket.IO)

The Leads page keeps an open connection at `/socket.io/` for live updates. It works through the
existing `proxy_pass` as long-polling. For a real websocket, add this block to the nginx site
**above** the catch-all `location /`, then `sudo nginx -t && sudo systemctl reload nginx`:

```nginx
location /socket.io/ {
    proxy_pass http://127.0.0.1:8003;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 3600s;
}
```

Each open Leads page holds one Gunicorn thread, so raise `--threads 8` to `--threads 32` in the
service file (`sudo systemctl daemon-reload && sudo systemctl restart funkeymonkey`). Keep
`--workers 1`: the live-update rooms live in that one process. Connecting Meta: `docs/META_LEADS.md`.

## 7. Moving to production later

For real trading, switch from the demo SQLite file to MySQL: create a dedicated database and user,
set `DEMO` unset and `DB_*` in `.env`, run `flask --app wsgi init-db`, and raise Gunicorn workers.
Take a backup before any database change.
