"""HTML page routes.

The public marketing site (home, about, services, birthday, membership,
gallery, contact) is served from Jinja templates that extend ``base.html``.
It's purely informational — the birthday/membership "book now" forms just
show a confirmation message client-side, they don't write to the database.

The staff billing/check-in console lives under ``/admin`` and is a separate
shell (``admin/base.html``) with its own CSS/JS. Its data comes from the
JSON API via JavaScript. Role access is enforced twice: the sidebar only
shows links a role is allowed to use, and each template's ``page_roles``
block tells ``admin-auth-guard.js`` to redirect away anyone who reaches a
URL their role isn't permitted to see.
"""
import os

from flask import Blueprint, Response, current_app, redirect, render_template, send_from_directory, url_for

pages_bp = Blueprint("pages", __name__)

MANUAL_FILENAME = "funkey-monkey-user-manual.pdf"


# ---------- Public site ----------
# Funkey Monkey's public pages: a landing page that lists the live play passes
# and party packages, the self-service waiver and the party booking portal.
# The module pages themselves (waiver, booking portal) are built by their
# blueprints' templates; these routes only render them.

@pages_bp.route("/")
def index():
    from ..fm_models import PartyPackage, TicketType
    from ..services.fm_common import default_firm

    firm = default_firm()
    passes = packages = []
    if firm:
        passes = (TicketType.query.filter_by(firm_id=firm.id, active=True)
                  .order_by(TicketType.sort_order, TicketType.price).all())
        packages = (PartyPackage.query.filter_by(firm_id=firm.id, active=True)
                    .order_by(PartyPackage.sort_order, PartyPackage.price).all())
    return render_template("public/index.html", active_page="home", firm=firm,
                           passes=passes, packages=packages)


# The old marketing pages are gone; their addresses still land somewhere useful.
for _old, _target in (("/about", "/"), ("/services", "/"), ("/membership", "/"),
                      ("/gallery", "/"), ("/contact", "/"), ("/birthday", "/party/book")):
    pages_bp.add_url_rule(_old, endpoint="old_" + _old.strip("/"),
                          view_func=(lambda target=_target: redirect(target)))


@pages_bp.route("/waiver")
def waiver():
    """Self-service safety waiver (gate ticketing module)."""
    return render_template("public/waiver.html", active_page="waiver")


@pages_bp.route("/party/book")
def party_book():
    """The 24/7 birthday party booking portal (party module)."""
    return render_template("public/party_book.html", active_page="party")


@pages_bp.route("/party/booking/<token>")
def party_booking(token):
    """A booking's confirmation / status page, by its unguessable token."""
    return render_template("public/party_booking.html", active_page="party", token=token)


@pages_bp.route("/pay/checkout/<order_ref>")
def pay_checkout(order_ref):
    """The simulated payment gateway's checkout screen (test mode)."""
    return render_template("public/checkout.html", order_ref=order_ref)


@pages_bp.route("/privacy")
def privacy():
    """Public privacy policy. Google Play requires this to be reachable without
    signing in -- it is linked from the Play Store listing for the staff app."""
    return render_template("public/privacy.html", active_page="privacy")


@pages_bp.route("/manual")
def manual():
    """The staff & admin user manual, as a PDF.

    Given a short, stable URL of its own rather than being linked as a raw
    /static path: it is written on the counter notice board, sent to new joiners
    over WhatsApp, and linked from the public footer, the login page and the
    admin sidebar -- none of which should have to change if the file is ever
    renamed. The PDF itself is built by scripts/build_user_manual.py."""
    return send_from_directory(
        os.path.join(current_app.static_folder, "docs"),
        MANUAL_FILENAME,
        mimetype="application/pdf",
    )


@pages_bp.route("/login")
def login():
    return render_template("login.html")


# Crawlers and browsers ask for these at the site root whatever the pages
# link to; both used to be 404s. The staff console, the API and the private
# per-family pages (pay links, booking pages, ticket QR pages) are kept out of
# search engines; the public pages stay crawlable.
ROBOTS_TXT = """User-agent: *
Disallow: /admin
Disallow: /api
Disallow: /login
Disallow: /kiosk
Disallow: /pay/
Disallow: /party/booking/
Disallow: /t/
"""


@pages_bp.route("/robots.txt")
def robots_txt():
    return Response(ROBOTS_TXT, mimetype="text/plain")


@pages_bp.route("/favicon.ico")
def favicon():
    """The site's existing icon (an SVG, which every current browser accepts
    here) rather than a separate .ico to keep in step with it."""
    response = send_from_directory(
        os.path.join(current_app.static_folder, "images"), "favicon.svg", mimetype="image/svg+xml"
    )
    response.cache_control.max_age = 86400
    response.cache_control.public = True
    return response


# ---------- Staff & Manager (also reachable by Super Admin) ----------

@pages_bp.route("/admin/register-kid")
def admin_register_kid():
    return render_template("admin/register-kid.html", active_page="register-kid")


@pages_bp.route("/admin/playing")
def admin_playing():
    return render_template("admin/playing.html", active_page="playing")


@pages_bp.route("/admin/checked-out")
def admin_checked_out():
    return render_template("admin/checked-out.html", active_page="checked-out")


@pages_bp.route("/admin/my-history")
def admin_my_history():
    return render_template("admin/my-history.html", active_page="my-history")


# ---------- Manager & Super Admin ----------

@pages_bp.route("/admin/today-checkins")
def admin_today_checkins():
    return render_template("admin/today-checkins.html", active_page="today-checkins")


@pages_bp.route("/admin/daily-summary")
def admin_manager_dashboard():
    return render_template("admin/manager-dashboard.html", active_page="daily-summary")


@pages_bp.route("/admin/cancellations")
def admin_cancellations():
    """Today's cancelled/refunded bills — Manager sees only their own,
    Super Admin sees the full day (scoped server-side by the API)."""
    return render_template("admin/cancellations.html", active_page="cancellations")


@pages_bp.route("/admin/inventory")
def admin_inventory():
    """The old Gifts & Socks page is gone: socks and gifts are products in the
    till's Retail category "Merchandise & gifts", with their stock on
    Products & Stock."""
    return redirect("/admin/products")


@pages_bp.route("/admin/packages")
def admin_packages():
    """Hour packages were removed (Memberships replace them): the old address
    goes to the Memberships page. Hours a family already bought are still
    spent at check-in (services.packages).
    editing plans and the revenue figures are the Admin's and Manager's."""
    return redirect("/admin/memberships")


# ---------- Super Admin only ----------

@pages_bp.route("/admin/dashboard")
def admin_dashboard():
    return render_template("admin/dashboard.html", active_page="dashboard")


@pages_bp.route("/admin/frequent-customers")
def admin_frequent_customers():
    return render_template("admin/frequent-customers.html", active_page="frequent-customers")


@pages_bp.route("/admin/monthly-report")
def admin_monthly_report():
    return render_template("admin/monthly-report.html", active_page="monthly-report")


@pages_bp.route("/admin/staff")
def admin_staff():
    return render_template("admin/staff.html", active_page="staff")


@pages_bp.route("/admin/managers")
def admin_managers():
    return render_template("admin/managers.html", active_page="managers")


@pages_bp.route("/admin/tablets")
def admin_tablets():
    return render_template("admin/tablets.html", active_page="tablets")


@pages_bp.route("/admin/customers")
def admin_customers():
    return render_template("admin/customers.html", active_page="customers")


@pages_bp.route("/admin/history")
def admin_history():
    return render_template("admin/history.html", active_page="history")


@pages_bp.route("/admin/checkin-requests")
def admin_checkin_requests():
    return render_template("admin/checkin-requests.html", active_page="checkin-requests")


@pages_bp.route("/admin/memberships")
def admin_memberships():
    """Membership plans and members (services.memberships)."""
    return render_template("admin/memberships.html", active_page="memberships")


@pages_bp.route("/admin/events")
def admin_events():
    return render_template("admin/events.html", active_page="events")


@pages_bp.route("/admin/leads")
def admin_leads():
    """Meta AI Ads: leads from Meta lead forms and WhatsApp, live -- reply status,
    centre and outcome (blueprints/leads.py)."""
    return render_template("admin/leads.html", active_page="leads")


@pages_bp.route("/kiosk")
def kiosk():
    """The tablet at the entrance: parents register themselves and ask to be
    checked in (services.checkin_requests). Its own page, outside the staff
    portal: no sidebar, no logout, its own sign-in."""
    return render_template("kiosk.html")


@pages_bp.route("/admin/overview")
def admin_overview():
    """Central dashboard across play, parties, café and retail."""
    return render_template("admin/overview.html", active_page="overview")


@pages_bp.route("/admin/families")
def admin_families():
    return render_template("admin/families.html", active_page="families")


@pages_bp.route("/admin/families/<int:customer_id>")
def admin_family(customer_id):
    return render_template("admin/family.html", active_page="families", customer_id=customer_id)


@pages_bp.route("/admin/transactions")
def admin_transactions():
    return render_template("admin/transactions.html", active_page="transactions")


@pages_bp.route("/admin/reports")
def admin_reports():
    return render_template("admin/reports.html", active_page="reports")


@pages_bp.route("/admin/team")
def admin_team():
    return render_template("admin/team.html", active_page="team")


@pages_bp.route("/admin/branches")
def admin_branches():
    """Every centre (Admin only): add a branch, edit it, close or reopen it."""
    return render_template("admin/branches.html", active_page="branches")


@pages_bp.route("/admin/messages")
def admin_messages():
    """The Messages page was removed; the old address opens the Overview."""
    return redirect("/admin/overview")


@pages_bp.route("/admin/audit")
def admin_audit():
    return render_template("admin/audit.html", active_page="audit")


@pages_bp.route("/admin/settings")
def admin_settings():
    return render_template("admin/settings.html", active_page="settings")


@pages_bp.route("/admin/select-firm")
def admin_select_firm():
    """The Super Admin's home, All Branches: every branch's numbers, opening a
    branch to work in it, and moving party bookings, stock and staff between
    branches (blueprints/branch_moves.py). The first thing they see after
    signing in, and where the sidebar's "All Branches" returns them.

    Deliberately its own shell rather than the usual admin layout: it sits
    outside any one branch, so there is nothing for the sidebar's links to be
    scoped to."""
    return render_template("admin/select-firm.html")


@pages_bp.route("/admin")
def admin_home_redirect():
    # One way in: the Ticket Counter sells, the Gate lets in. The old Quick
    # Check-in page is hidden from the menu.
    return redirect("/admin/ticket-counter")
