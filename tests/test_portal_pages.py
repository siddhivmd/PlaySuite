"""The web portal's server-rendered shell.

Thin but worth having: every /admin page renders server-side with no role check
of its own, so a template that fails to render is a blank console. These assert
the pages still build after the multi-firm changes, and that the pieces the
firm gate depends on are actually present in the markup it has to find.
"""
import re

import pytest

ADMIN_PAGES = [
    "/admin/register-kid",
    "/admin/playing",
    "/admin/checked-out",
    "/admin/my-history",
    "/admin/today-checkins",
    "/admin/daily-summary",
    "/admin/cancellations",
    "/admin/dashboard",
    "/admin/frequent-customers",
    "/admin/monthly-report",
    "/admin/staff",
    "/admin/managers",
    "/admin/customers",
    "/admin/history",
    "/admin/settings",
    "/admin/select-firm",
]


@pytest.mark.parametrize("path", ADMIN_PAGES)
def test_admin_page_renders(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    assert b"<!DOCTYPE html>" in response.data


def test_login_page_clears_any_previous_zone(client):
    """Otherwise whoever logs in next inherits the last session's branch."""
    body = client.get("/login").get_data(as_text=True)
    assert "fkm_active_firm_id" in body
    assert "removeItem('fkm_active_firm_id')" in body


def test_firm_picker_is_admin_only_and_skips_its_own_gate(client):
    """Without the skip flag the guard would bounce an Admin here forever."""
    body = client.get("/admin/select-firm").get_data(as_text=True)
    assert "window.__PAGE_ROLES = ['super_admin']" in body
    assert "window.__PAGE_SKIP_FIRM_GATE = true" in body
    # The All Branches home: every branch's numbers, outside any one branch.
    assert "/api/branches/summary" in body
    # It must not pull in the sidebar shell — there is nothing to scope yet.
    assert "adm-sidebar" not in body


def test_every_shell_page_carries_the_firm_strip_and_no_switcher(client):
    """The sidebar names the branch on every page. Funkey Monkey runs a single
    branch, so there is no "Switch Branch" button to offer."""
    body = client.get("/admin/playing").get_data(as_text=True)
    assert 'id="admFirmBlock"' in body
    assert 'id="admFirmStripName"' in body
    assert "adm-firm-switch" not in body
    # The strip starts hidden so it never flashes a stale name before the JS runs.
    assert re.search(r'id="admFirmBlock"[^>]*hidden', body)


def test_settings_has_no_pricing_and_still_names_the_zone(client):
    """The old Pricing card was removed (passes are priced on the Ticket
    Counter); the WhatsApp card still names the zone it applies to."""
    body = client.get("/admin/settings").get_data(as_text=True)
    assert 'id="pricingFirmName"' not in body
    assert 'id="whatsappFirmName"' in body


def test_settings_offers_no_way_to_delete_a_zones_books(client):
    """The Danger Zone card was removed at the client's request once the zones
    held real takings: a one-tap button that deletes a branch's check-ins,
    invoices and cancellations does not belong on a screen reception can reach.

    Asserted from several directions because the danger is in it coming back by
    accident -- a restored block, a re-added handler, a stray button.

    The Erase Demo Data card (and its endpoint) went too, in Nov 2026, once
    every zone was live."""
    body = client.get("/admin/settings").get_data(as_text=True)
    assert "Danger Zone" not in body
    assert "adm-danger-card" not in body
    assert "reset-data" not in body, "no client may call the wipe endpoint"
    assert "resetDataBtn" not in body
    assert "resetConfirmOverlay" not in body
    assert "Permanently deletes" not in body
    assert "Delete" not in body
    assert "Erase" not in body
    assert "erase-demo-data" not in body


def test_no_admin_page_offers_the_wipe_endpoint(client):
    """Not just Settings -- nothing in the portal may reach it."""
    for path in ADMIN_PAGES:
        body = client.get(path).get_data(as_text=True)
        assert "reset-data" not in body, path


def test_auth_guard_sends_the_firm_header_and_gates_the_admin(app):
    """The guard is the portal's single choke point for the zone, mirroring the
    Android app's AuthInterceptor."""
    guard = (
        app.static_folder and
        __import__("pathlib").Path(app.static_folder, "js", "admin-auth-guard.js").read_text(
            encoding="utf-8"
        )
    )
    assert "'X-Firm-Id'" in guard
    assert "function adminAuthHeaders" in guard
    # The gate is decided from the server's answer, not from local storage --
    # deciding it locally is what caused the pick-a-zone loop.
    assert "admin.activeFirmId" in guard
    assert "FIRM_SELECT_PAGE" in guard
    # Switching tells the server rather than only forgetting locally.
    assert "/api/auth/active-firm" in guard
    # Cross-tab: a switch elsewhere must not leave this tab on another branch.
    assert "fkm_active_firm_id" in guard
    # Logging out must not leave the zone behind for the next person.
    assert "clearActiveFirm()" in guard


def test_manual_serves_the_generated_pdf(client):
    """/manual is written on the counter notice board and sent to new joiners,
    so it must keep working even though the PDF is a build artefact of
    scripts/build_user_manual.py rather than a checked-in template."""
    response = client.get("/manual")
    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    assert response.data[:4] == b"%PDF"


def test_manual_is_linked_from_the_signed_in_portal(client):
    """The sidebar every role sees once signed in."""
    body = client.get("/admin/playing").get_data(as_text=True)
    assert 'href="/manual"' in body
    assert "User Manual" in body


@pytest.mark.parametrize("path", [
    "/", "/party/book", "/waiver", "/privacy", "/login",
])
def test_manual_is_not_linked_from_any_public_page(client, path):
    """The client asked for the manual to be offered only inside the portal,
    not to the public -- so no page reachable without signing in links it,
    the login page included. /manual itself keeps working (see above)."""
    body = client.get(path).get_data(as_text=True)
    assert 'href="/manual"' not in body, path
    assert "User Manual" not in body, path


def test_the_erase_demo_data_endpoint_is_gone(client):
    """Every zone is live, so nothing may erase a zone's visits and bills."""
    assert client.post("/api/system-config/erase-demo-data", json={}).status_code in (404, 405)


def test_the_play_and_nutrition_report_at_checkout_is_gone(client):
    """The optional play & nutrition report at checkout was removed."""
    playing = client.get("/admin/playing").get_data(as_text=True)
    assert "btnCheckoutDoneHealth" not in playing
    assert "healthOverlay" not in playing
    assert "/api/play-reports" not in playing
    setup = client.get("/admin/ticketing-setup").get_data(as_text=True)
    assert "rReportFee" not in setup
    assert "playReportFee" not in setup
    assert client.get("/api/play-reports/form?checkinId=1").status_code == 404
    assert client.post("/api/play-reports", json={}).status_code == 404
