# Kids Funkey Monkey --- Deployment Guide

This document describes the current **production deployment on the
Hostinger VPS** and the simple steps to update it in the future.

## 1. Quick Update (Use This First)

After pushing your code changes to the GitHub `main` branch, connect to
the Hostinger VPS over SSH and run:

``` bash
cd /var/www/funkeymonkey
git pull origin main
sudo systemctl restart funkeymonkey
```

Check the service if needed:

``` bash
sudo systemctl status funkeymonkey
```

Then open https://funkeymonkey.example and confirm the site works.

**If `requirements.txt` has changed**, install the updated Python
dependencies before restarting:

``` bash
cd /var/www/funkeymonkey
source venv/bin/activate
pip install -r requirements.txt
deactivate
sudo systemctl restart funkeymonkey
```

If `requirements.txt` has not changed, you can skip the
dependency-installation commands.

> Run `git pull origin main` from the project directory. If Git reports
> a local-change or permission error, stop and inspect the error rather
> than deleting files or changing permissions blindly.

### Scheduled jobs (Oct 2026 release)

Automatic check-out, expiring held entries and tablet requests, and the
daily birthday WhatsApp wishes run **inside the app** every minute
(`app/services/scheduler.py`) -- no cron line is needed. Every job is safe
to run from several gunicorn workers at once. To check one round by hand:

``` bash
cd /var/www/funkeymonkey && FLASK_APP=wsgi:app venv/bin/flask run-scheduled
```

Nothing happens until an Admin switches **Automatic Check-out** or
**Birthday Messages** on in Settings for a zone. The birthday template must
be approved in Meta's WhatsApp Manager first (docs/OCT_2026_FEATURES_API.md,
section 11). `SCHEDULER_ENABLED=false` in `.env` turns the scheduler off.

------------------------------------------------------------------------

## 2. Production Details

  Setting                      Value
  ---------------------------- ----------------------------------------------
  Application                  Kids Funkey Monkey
  Production domain            https://funkeymonkey.example
  WWW domain                   https://www.funkeymonkey.example
  VPS                          Hostinger
  VPS public IP                `82.112.238.8`
  Operating system             Ubuntu 24.04.5 LTS
  Project directory            `/var/www/funkeymonkey`
  Git repository               `git@github.com:idyllic2016/funkeymonkey.git`
  Branch                       `main`
  Python virtual environment   `/var/www/funkeymonkey/venv`
  WSGI application             `wsgi:app`
  systemd service              `funkeymonkey.service`
  Gunicorn bind address        `127.0.0.1:8006`
  Nginx site config            `/etc/nginx/sites-available/funkeymonkey`
  Nginx enabled config         `/etc/nginx/sites-enabled/funkeymonkey`
  Static files                 `/var/www/funkeymonkey/app/static/`
  Environment file             `/var/www/funkeymonkey/.env`
  MySQL database               `funkeymonkey`
  MySQL database user          `ispl_local`

**Security:** Do not add database passwords, API tokens, or other
secrets to this document or commit the `.env` file to Git.

------------------------------------------------------------------------

## 3. Application Architecture

The production request flow is:

1.  Visitors open the site over HTTPS.
2.  Nginx handles HTTPS and serves static files.
3.  Nginx forwards application requests to Gunicorn at `127.0.0.1:8006`.
4.  Gunicorn runs the Flask application through `wsgi:app`.
5.  The application connects to the local MySQL database.

The application is managed by `systemd`, so it can start automatically
after a server reboot and restart after a failure according to its
service configuration.

------------------------------------------------------------------------

## 4. Useful Commands

### Check application status

``` bash
sudo systemctl status funkeymonkey
```

### Restart the application

``` bash
sudo systemctl restart funkeymonkey
```

### View recent application logs

``` bash
sudo journalctl -u funkeymonkey -n 100 --no-pager
```

### Follow application logs live

``` bash
sudo journalctl -u funkeymonkey -f
```

### Check Nginx configuration

``` bash
sudo nginx -t
```

### Reload Nginx after an Nginx configuration change

Only do this if you changed an Nginx configuration:

``` bash
sudo nginx -t && sudo systemctl reload nginx
```

### Check Nginx status

``` bash
sudo systemctl status nginx
```

------------------------------------------------------------------------

## 5. Deployment Steps in Detail

For normal code updates, use the **Quick Update** commands in Section 1.
The steps below are for reference when a more detailed deployment is
needed.

1.  Push the intended changes to the repository's `main` branch.
2.  SSH into the Hostinger VPS.
3.  Go to `/var/www/funkeymonkey`.
4.  Run `git pull origin main`.
5.  If Python dependencies changed, activate `venv` and run
    `pip install -r requirements.txt`.
6.  Restart the application with `sudo systemctl restart funkeymonkey`.
7.  Check `sudo systemctl status funkeymonkey` and review logs if the
    service does not start.
8.  Open both production URLs and test the important functionality.

Do not delete the project directory, recreate the database, or re-import
a backup for an ordinary code update.

------------------------------------------------------------------------

## 6. Environment Configuration

The production environment file is:

``` text
/var/www/funkeymonkey/.env
```

It contains environment-specific configuration, including sensitive
values. Keep it private and do not paste its contents into chat, logs,
GitHub, or this document.

If the application needs a new environment variable, update the
production `.env` file carefully and restart the service afterward. Do
not overwrite the entire production `.env` with an example file from the
repository.

------------------------------------------------------------------------

## 7. Database

The production MySQL database is named `funkeymonkey` and is hosted on
the Hostinger VPS. The application uses the MySQL user `ispl_local`.

For routine code deployments, **do not drop, recreate, or re-import the
database**.

Before any database migration or destructive database operation:

-   Confirm the target server and database name.
-   Take a fresh database backup.
-   Review the migration and its impact.
-   Verify the backup exists and is usable before proceeding.

Database credentials must remain in the private `.env` file and must not
be recorded here.

------------------------------------------------------------------------

## 8. Nginx and HTTPS

-   Nginx site configuration: `/etc/nginx/sites-available/funkeymonkey`
-   Enabled site configuration: `/etc/nginx/sites-enabled/funkeymonkey`
-   Application upstream: `http://127.0.0.1:8006`
-   HTTPS domains: `funkeymonkey.example` and
    `www.funkeymonkey.example`

HTTPS certificates were installed with Certbot for both domains, and
HTTP redirects to HTTPS.

If changing Nginx configuration, test it first:

``` bash
sudo nginx -t
```

Only if the test passes, reload Nginx:

``` bash
sudo systemctl reload nginx
```

Avoid changing Nginx configuration for other applications on the VPS.

------------------------------------------------------------------------

## 9. Troubleshooting

### Site is unavailable

Check the application and web server:

``` bash
sudo systemctl status funkeymonkey
sudo systemctl status nginx
sudo journalctl -u funkeymonkey -n 100 --no-pager
```

### Application service fails after an update

Review the error logs:

``` bash
sudo journalctl -u funkeymonkey -n 100 --no-pager
```

Common things to check include Python errors, missing dependencies,
invalid environment configuration, and database connectivity.

### Code update fails

Confirm the current directory and Git status:

``` bash
cd /var/www/funkeymonkey
git status
```

If Git reports local changes, inspect them before deciding how to
proceed. Do not use destructive commands such as `git reset --hard`
unless you intentionally want to discard local changes and have
confirmed what will be lost.

### Nginx configuration test fails

Do not reload Nginx until the configuration test passes. Review the
reported file and line, correct the issue, and run `sudo nginx -t`
again.

------------------------------------------------------------------------

## 10. Migration and Server Notes

-   **Current production host:** Hostinger VPS (`82.112.238.8`).
-   **Current production project path:** `/var/www/funkeymonkey`.
-   **Current application port:** `8006`.
-   The old Kids Funkey Monkey application deployment was removed from the AWS
    EC2 instance after migration.
-   The AWS EC2 instance itself was **not terminated** because it hosts
    other applications. Do not stop or terminate that instance as part
    of a Kids Funkey Monkey deployment.
-   Other applications are running on the Hostinger VPS. Do not change
    their services, ports, Nginx configurations, or databases when
    updating Kids Funkey Monkey.

------------------------------------------------------------------------

## 11. Deployment Checklist

For a normal code update:

-   [ ] Changes are pushed to GitHub `main`.
-   [ ] Run `cd /var/www/funkeymonkey`.
-   [ ] Run `git pull origin main`.
-   [ ] Install dependencies only if `requirements.txt` changed.
-   [ ] Run `sudo systemctl restart funkeymonkey`.
-   [ ] Check `sudo systemctl status funkeymonkey`.
-   [ ] Test `https://funkeymonkey.example`.
-   [ ] Check application logs if anything fails.

**Normal update command sequence:**

``` bash
cd /var/www/funkeymonkey
git pull origin main
sudo systemctl restart funkeymonkey
```
