"""The Android app's contract, end to end.

The app scopes requests with an ``X-Firm-Id`` header and never calls
``/api/auth/active-firm`` — unlike the web portal, which records the zone on the
login session. Both paths are supported, and the session takes precedence when
both are present, so this pins the header path the shipped APK actually depends
on. Every request below sends exactly what the app sends and nothing else.
"""
from app.extensions import db
from app.models import CheckinSession
from conftest import login, make_family, make_user


def app_headers(token, firm_id=None):
    """Precisely what AuthInterceptor puts on the wire."""
    h = {"Authorization": f"Bearer {token}"}
    if firm_id is not None:
        h["X-Firm-Id"] = str(firm_id)
    return h


def test_admin_journey_through_the_app(client, firms):
    """Sign in, land on the picker, choose a zone, then work in it -- the exact
    sequence FirmSelectScreen and AppRoot drive, with no session POST."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    # SplashViewModel / LoginViewModel read role and firm off /auth/me.
    me = client.get("/api/auth/me", headers=app_headers(token)).get_json()
    assert me["role"] == "super_admin"
    assert me["firmId"] is None, "an admin has no home zone, so startRouteFor sends them to the picker"

    # FirmSelectScreen lists the zones -- must work with no zone selected.
    listed = client.get("/api/firms", headers=app_headers(token))
    assert listed.status_code == 200
    offered = [f for f in listed.get_json() if f["active"]]
    assert [f["name"] for f in offered] == [
        "Funkey Monkey", "Second Test Branch", "Third Test Branch"
    ]

    # The app persists the choice locally; from here every call carries the header.
    auth = app_headers(token, firm_a.id)

    customer, child = make_family("9000000001")
    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=auth,
    )
    assert created.status_code == 201, created.get_json()
    session = created.get_json()[0]
    assert session["firmId"] == firm_a.id
    assert session["billNumber"].startswith("RCPT-FKM-")

    # Playing / Checked Out / My History all hit this endpoint.
    assert client.get("/api/checkins?status=checked_in", headers=auth).status_code == 200
    assert client.get("/api/checkins?mine=true", headers=auth).status_code == 200

    # Register Kid prices the session from this zone's price list.
    config = client.get("/api/system-config", headers=auth)
    assert config.status_code == 200
    assert config.get_json()["plan30Price"] == 250

    # Check out, then pull the receipt the way ReceiptOpener does.
    assert client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth).status_code == 200
    pdf = client.get(f"/api/checkins/{session['id']}/receipt.pdf", headers=auth)
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")

    # Admin dashboards.
    for path in (
        "/api/dashboard/super-admin-summary",
        "/api/dashboard/manager-summary",
        "/api/dashboard/frequent-customers",
        "/api/dashboard/cancellations-today",
        "/api/dashboard/monthly-report",
        "/api/invoices",
        "/api/customers",
        "/api/children",
        "/api/auth/users",
    ):
        assert client.get(path, headers=auth).status_code == 200, path

    # Switching zone in the drawer is just a different header from then on.
    other = app_headers(token, firm_b.id)
    assert client.get("/api/checkins", headers=other).get_json() == []
    assert len(client.get("/api/checkins", headers=auth).get_json()) == 1


def test_staff_journey_through_the_app(client, firms):
    """Reception never picks a zone and the app sends no header for them until
    /auth/me has resolved -- so the first calls must already be scoped."""
    firm_a = firms[0]
    make_user("staff.a@fkm.in", "staff", firm_a.id)
    token = login(client, "staff.a@fkm.in")

    me = client.get("/api/auth/me", headers=app_headers(token)).get_json()
    assert me["firmId"] == firm_a.id
    assert me["firmName"] == "Funkey Monkey"

    # No header at all: their zone comes from their own account row.
    bare = app_headers(token)
    customer, child = make_family("9000000001")
    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 60},
        headers=bare,
    )
    assert created.status_code == 201
    assert created.get_json()[0]["firmId"] == firm_a.id

    assert client.get("/api/checkins", headers=bare).status_code == 200
    assert client.get("/api/system-config", headers=bare).status_code == 200
    # Register Kid's type-ahead spans the chain so a family is never duplicated.
    assert client.get("/api/customers/search?q=900", headers=bare).status_code == 200
    assert client.get(f"/api/children?parentId={customer.id}", headers=bare).status_code == 200


def test_an_old_apk_that_sends_no_header_cannot_see_merged_data(client, firms):
    """The APK that predates this work sends no X-Firm-Id. An admin on it must be
    refused, not handed all three zones added together."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    customer_a, child_a = make_family("9000000001")
    customer_b, child_b = make_family("9000000002")
    token = login(client, "admin@fkm.in")

    for firm, customer, child in ((firm_a, customer_a, child_a), (firm_b, customer_b, child_b)):
        client.post(
            "/api/checkins",
            json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
            headers=app_headers(token, firm.id),
        )

    refused = client.get("/api/checkins", headers=app_headers(token))
    assert refused.status_code == 400
    assert "select a branch" in refused.get_json()["error"].lower()


def test_the_apps_header_still_works_once_a_session_zone_exists(client, firms):
    """The app and the portal can be signed in as the same admin at once. Tokens
    are separate, so the portal's session zone must not leak into the app's
    header-scoped requests."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)

    portal_token = login(client, "admin@fkm.in")
    client.post(
        "/api/auth/active-firm", json={"firmId": firm_a.id},
        headers=app_headers(portal_token),
    )

    app_token = login(client, "admin@fkm.in")
    customer, child = make_family("9000000001")
    created = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=app_headers(app_token, firm_b.id),
    )
    assert created.status_code == 201
    assert created.get_json()[0]["firmId"] == firm_b.id, "the portal's zone leaked into the app"

    # And each surface keeps reading its own zone.
    portal_view = client.get("/api/checkins", headers=app_headers(portal_token)).get_json()
    assert portal_view == []
    app_view = client.get("/api/checkins", headers=app_headers(app_token, firm_b.id)).get_json()
    assert len(app_view) == 1
    assert db.session.get(CheckinSession, app_view[0]["id"]).firm_id == firm_b.id


def test_account_create_and_edit_tolerate_an_explicit_null_firm(client, firms):
    """The app's CreateStaffRequest/UpdateStaffRequest carry a nullable firmId.
    Moshi omits nulls today, so this is latent rather than live -- but a null had
    to mean "not specified" rather than "transfer to nowhere", or every ordinary
    rename and deactivate would have started failing the moment any client
    serialised one."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")
    auth = app_headers(token, firm_a.id)

    # Explicit null on create: falls back to the zone in scope.
    created = client.post(
        "/api/auth/users",
        json={"name": "Reception", "email": "r1@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": None},
        headers=auth,
    )
    assert created.status_code == 201, created.get_json()
    assert created.get_json()["firmId"] == firm_a.id

    # Omitted entirely on create: same fallback.
    omitted = client.post(
        "/api/auth/users",
        json={"name": "Reception Two", "email": "r2@fkm.in", "password": "pw12345",
              "role": "staff"},
        headers=auth,
    )
    assert omitted.status_code == 201
    assert omitted.get_json()["firmId"] == firm_a.id

    # An ordinary edit carrying a null firmId must not move them.
    user_id = created.get_json()["id"]
    edited = client.patch(
        f"/api/auth/users/{user_id}",
        json={"name": "Renamed", "active": True, "password": None, "firmId": None},
        headers=auth,
    )
    assert edited.status_code == 200, edited.get_json()
    assert edited.get_json()["name"] == "Renamed"
    assert edited.get_json()["firmId"] == firm_a.id, "a null firmId moved the account"

    # A real transfer still works.
    moved = client.patch(
        f"/api/auth/users/{user_id}", json={"firmId": firm_b.id}, headers=auth
    )
    assert moved.status_code == 200
    assert moved.get_json()["firmName"] == "Second Test Branch"
