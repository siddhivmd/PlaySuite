"""The firm boundary.

These exist because every one of these leaks was *correct behaviour* while
there was one branch: a bare ``db.session.get(Model, id)`` only becomes a
cross-tenant read once a second firm exists. They are the regression net for
the next route someone adds.
"""
from app.extensions import db
from app.models import CheckinSession, Customer, Firm, Invoice
from conftest import headers, login, make_family, make_user


def _checkin(client, token, firm_id, customer, child, duration=30):
    response = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": duration},
        headers=headers(token, firm_id),
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def test_seeds_the_three_named_fun_zones(firms):
    assert [(f.code, f.name) for f in firms] == [
        ("FKM", "Funkey Monkey"),
        ("FM2", "Second Test Branch"),
        ("FM3", "Third Test Branch"),
    ]


def test_manager_only_sees_their_own_zones_checkins(client, firms):
    firm_a, firm_b = firms[0], firms[1]
    make_user("mgr.a@fkm.in", "manager", firm_a.id)
    make_user("mgr.b@fkm.in", "manager", firm_b.id)
    customer_a, child_a = make_family("9000000001")
    customer_b, child_b = make_family("9000000002")

    token_a = login(client, "mgr.a@fkm.in")
    token_b = login(client, "mgr.b@fkm.in")
    _checkin(client, token_a, firm_a.id, customer_a, child_a)
    _checkin(client, token_b, firm_b.id, customer_b, child_b)

    listed_a = client.get("/api/checkins", headers=headers(token_a)).get_json()
    listed_b = client.get("/api/checkins", headers=headers(token_b)).get_json()

    assert [c["childName"] for c in listed_a] == ["Aarav"]
    assert {c["firmId"] for c in listed_a} == {firm_a.id}
    assert {c["firmId"] for c in listed_b} == {firm_b.id}


def test_manager_cannot_touch_another_zones_session(client, firms):
    """Checkout, extend, cancel and both receipt routes, by guessed id."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("mgr.a@fkm.in", "manager", firm_a.id)
    make_user("mgr.b@fkm.in", "manager", firm_b.id)
    customer_b, child_b = make_family("9000000002")

    token_b = login(client, "mgr.b@fkm.in")
    session_b = _checkin(client, token_b, firm_b.id, customer_b, child_b)

    token_a = login(client, "mgr.a@fkm.in")
    auth_a = headers(token_a)
    session_id = session_b["id"]

    assert client.patch(f"/api/checkins/{session_id}", json={}, headers=auth_a).status_code == 404
    assert client.patch(
        f"/api/checkins/{session_id}/extend", json={"paymentMethod": "cash"}, headers=auth_a
    ).status_code == 404
    assert client.post(
        f"/api/checkins/{session_id}/cancel",
        json={"reason": "Emergency", "refundAmount": 0},
        headers=auth_a,
    ).status_code == 404
    assert client.get(f"/api/checkins/{session_id}/receipt.pdf", headers=auth_a).status_code == 404
    assert client.get(
        f"/api/checkins/{session_id}/refund-slip.pdf", headers=auth_a
    ).status_code == 404

    # ...and the by-bill-number route, which doesn't even need a guessed id.
    bill = session_b["billNumber"]
    assert client.get(f"/api/checkins/receipt/{bill}.pdf", headers=auth_a).status_code == 404

    # The session is untouched: still checked in at firm B.
    assert db.session.get(CheckinSession, session_id).status == "checked_in"


def test_forged_firm_header_is_ignored_for_staff(client, firms):
    """A staff member's zone comes from their own row. The header they send is
    not consulted at all — this is the whole basis for letting an untrusted
    client send it."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("staff.a@fkm.in", "staff", firm_a.id)
    make_user("mgr.b@fkm.in", "manager", firm_b.id)
    customer_b, child_b = make_family("9000000002")

    token_b = login(client, "mgr.b@fkm.in")
    _checkin(client, token_b, firm_b.id, customer_b, child_b)

    token_staff = login(client, "staff.a@fkm.in")
    # Claiming firm B, and even a nonexistent firm, changes nothing.
    for claimed in (firm_b.id, 9999):
        listed = client.get("/api/checkins", headers=headers(token_staff, claimed)).get_json()
        assert listed == []

    customer_a, child_a = make_family("9000000001")
    created = _checkin(client, token_staff, firm_b.id, customer_a, child_a)
    assert created["firmId"] == firm_a.id


def test_reset_data_only_clears_the_active_zone(client, firms):
    firm_a, firm_b = firms[0], firms[1]
    admin = make_user("admin@fkm.in", "super_admin", None)
    assert admin.firm_id is None

    customer_a, child_a = make_family("9000000001")
    customer_b, child_b = make_family("9000000002")

    token = login(client, "admin@fkm.in")
    session_a = _checkin(client, token, firm_a.id, customer_a, child_a)
    session_b = _checkin(client, token, firm_b.id, customer_b, child_b)
    # Check both out so there are invoices to clear too.
    for session, firm in ((session_a, firm_a), (session_b, firm_b)):
        assert client.patch(
            f"/api/checkins/{session['id']}", json={}, headers=headers(token, firm.id)
        ).status_code == 200

    response = client.post(
        "/api/system-config/reset-data", json={}, headers=headers(token, firm_a.id)
    )
    assert response.status_code == 200

    assert CheckinSession.query.filter_by(firm_id=firm_a.id).count() == 0
    assert Invoice.query.filter_by(firm_id=firm_a.id).count() == 0
    assert CheckinSession.query.filter_by(firm_id=firm_b.id).count() == 1
    assert Invoice.query.filter_by(firm_id=firm_b.id).count() == 1
    # Families are shared across zones, so clearing one branch's books must not
    # delete the customers another branch still relies on.
    assert Customer.query.count() == 2


def test_super_admin_write_without_a_selected_zone_is_refused(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family("9000000001")
    token = login(client, "admin@fkm.in")

    response = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=headers(token),  # no X-Firm-Id
    )
    assert response.status_code == 400
    assert "select a branch" in response.get_json()["error"]


def test_reads_never_merge_zones_when_none_is_selected(client, firms):
    """No zone selected must refuse, not quietly return all three added
    together. A client that fails to send X-Firm-Id -- an older app build, a
    stale cached script -- would otherwise be shown wrong numbers that look
    perfectly plausible."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    customer_a, child_a = make_family("9000000001")
    customer_b, child_b = make_family("9000000002")

    token = login(client, "admin@fkm.in")
    _checkin(client, token, firm_a.id, customer_a, child_a)
    _checkin(client, token, firm_b.id, customer_b, child_b)

    for path in (
        "/api/checkins",
        "/api/invoices",
        "/api/customers",
        "/api/children",
        "/api/dashboard/manager-summary",
        "/api/dashboard/super-admin-summary",
        "/api/dashboard/frequent-customers",
        "/api/dashboard/monthly-report",
        "/api/system-config",
    ):
        response = client.get(path, headers=headers(token))
        assert response.status_code == 400, f"{path} answered without a zone"
        assert "select a branch" in response.get_json()["error"], path

    # With a zone selected, the same reads work and show only that zone.
    scoped = client.get("/api/checkins", headers=headers(token, firm_a.id)).get_json()
    assert {c["firmId"] for c in scoped} == {firm_a.id}


def test_account_administration_takes_the_zone_as_an_argument(client, firms):
    """Deliberately exempt from the gate above. Operational data is scoped by
    whichever zone is currently selected, but an account's zone is an explicit
    property of the account -- you pick it on the form, and adding staff to one
    branch while looking at another is a reasonable thing to do."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    created = client.post(
        "/api/auth/users",
        json={"name": "Reception", "email": "r@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": firms[1].id},
        headers=headers(token),  # no X-Firm-Id
    )
    assert created.status_code == 201
    assert created.get_json()["firmName"] == "Second Test Branch"

    # And with no zone selected the list spans all zones, each row saying which.
    # (The super admin itself is in there too, with no zone of its own.)
    listed = client.get("/api/auth/users", headers=headers(token)).get_json()
    by_email = {u["email"]: u for u in listed}
    assert by_email["r@fkm.in"]["firmName"] == "Second Test Branch"
    assert by_email["admin@fkm.in"]["firmName"] is None


def test_choosing_a_zone_works_before_one_is_chosen(client, firms):
    """The picker has to be reachable with no zone selected, or an admin can
    never get past the gate."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    # /auth/me tells the client its role, and /api/firms offers the choice.
    me = client.get("/api/auth/me", headers=headers(token))
    assert me.status_code == 200
    assert me.get_json()["firmId"] is None

    listed = client.get("/api/firms", headers=headers(token))
    assert listed.status_code == 200
    assert len(listed.get_json()) == 3


def test_unknown_firm_header_is_rejected_not_silently_widened(client, firms):
    """A bad id must not fall through to "all zones" — that would answer a
    question about one branch with the whole chain's numbers."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    assert client.get("/api/checkins", headers=headers(token, 9999)).status_code == 404
    assert client.get(
        "/api/checkins", headers={"Authorization": f"Bearer {token}", "X-Firm-Id": "abc"}
    ).status_code == 400


def test_bill_numbers_carry_the_zone_and_dont_collide(client, firms):
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    customer_a, child_a = make_family("9000000001")
    customer_b, child_b = make_family("9000000002")

    token = login(client, "admin@fkm.in")
    bill_a = _checkin(client, token, firm_a.id, customer_a, child_a)["billNumber"]
    bill_b = _checkin(client, token, firm_b.id, customer_b, child_b)["billNumber"]

    assert bill_a.startswith("RCPT-FKM-")
    assert bill_b.startswith("RCPT-FM2-")
    assert bill_a != bill_b


def test_a_kid_inside_one_zone_cannot_check_into_another(client, firms):
    """The already-checked-in guard stays chain-wide: a kid is physically in one
    place, and the refusal names the branch so reception can act on it."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family("9000000001")

    token = login(client, "admin@fkm.in")
    _checkin(client, token, firm_a.id, customer, child)

    response = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=headers(token, firm_b.id),
    )
    assert response.status_code == 409
    assert "Funkey Monkey" in response.get_json()["error"]


def test_pricing_is_per_zone(client, firms):
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    assert client.post(
        "/api/system-config", json={"plan30Price": 400}, headers=headers(token, firm_a.id)
    ).status_code == 200

    assert client.get(
        "/api/system-config", headers=headers(token, firm_a.id)
    ).get_json()["plan30Price"] == 400
    assert client.get(
        "/api/system-config", headers=headers(token, firm_b.id)
    ).get_json()["plan30Price"] == 250

    customer, child = make_family("9000000001")
    created = _checkin(client, token, firm_a.id, customer, child)
    assert created["baseAmount"] == 400


def test_account_creation_assigns_a_zone_and_scopes_the_list(client, firms):
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    for email, firm in (("s1@fkm.in", firm_a), ("s2@fkm.in", firm_b)):
        response = client.post(
            "/api/auth/users",
            json={
                "name": "Reception",
                "email": email,
                "password": "pw12345",
                "role": "staff",
                "firmId": firm.id,
            },
            headers=headers(token),
        )
        assert response.status_code == 201, response.get_json()
        assert response.get_json()["firmId"] == firm.id
        assert response.get_json()["firmName"] == firm.name

    scoped = client.get("/api/auth/users", headers=headers(token, firm_a.id)).get_json()
    assert [u["email"] for u in scoped] == ["s1@fkm.in"]

    # A new staff member logs in and lands in their own zone with no firm
    # header of their own — the whole point of keeping login unchanged.
    staff_token = login(client, "s1@fkm.in")
    me = client.get("/api/auth/me", headers=headers(staff_token)).get_json()
    assert me["firmId"] == firm_a.id
    assert me["firmName"] == "Funkey Monkey"


def test_customers_are_shared_but_the_directory_is_per_zone(client, firms):
    """A family registered at one branch is found by phone at another (no
    duplicate record), while each branch's Customers list shows only the
    families that have actually visited it."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    make_user("mgr.b@fkm.in", "manager", firm_b.id)
    customer, child = make_family("9000000001", kid_name="Ishaan")

    token = login(client, "admin@fkm.in")
    _checkin(client, token, firm_a.id, customer, child)

    # Firm B's manager can still find the family by phone...
    found = client.get(
        "/api/customers?phone=9000000001", headers=headers(login(client, "mgr.b@fkm.in"))
    ).get_json()
    assert found["id"] == customer.id

    # ...but they aren't in firm B's directory until they visit.
    token_b = login(client, "mgr.b@fkm.in")
    assert client.get("/api/customers", headers=headers(token_b)).get_json() == []
    assert len(client.get("/api/customers", headers=headers(token, firm_a.id)).get_json()) == 1


def test_receipt_pdf_renders_with_the_issuing_zones_branding(client, firms):
    firm_a = firms[0]
    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family("9000000001")
    token = login(client, "admin@fkm.in")

    firm_a.address = "Shop 4, Link Road, Mumbai"
    firm_a.phone = "022-40001234"
    firm_a.gstin = "27AAAAA0000A1Z5"
    db.session.commit()

    session = _checkin(client, token, firm_a.id, customer, child)
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=headers(token, firm_a.id))

    response = client.get(
        f"/api/checkins/{session['id']}/receipt.pdf", headers=headers(token, firm_a.id)
    )
    assert response.status_code == 200
    assert response.data.startswith(b"%PDF")
    assert len(response.data) > 1000


def test_firms_endpoint_shows_the_picker_only_to_the_admin(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    make_user("staff.a@fkm.in", "staff", firms[0].id)

    admin_view = client.get("/api/firms", headers=headers(login(client, "admin@fkm.in"))).get_json()
    assert len(admin_view) == 3
    assert [f["name"] for f in admin_view] == [
        "Funkey Monkey",
        "Second Test Branch",
        "Third Test Branch",
    ]

    staff_view = client.get(
        "/api/firms", headers=headers(login(client, "staff.a@fkm.in"))
    ).get_json()
    assert [f["id"] for f in staff_view] == [firms[0].id]


# ---------------------------------------------------------------------------
# The zone lives on the login session, not in the browser. This is the fix for
# an unbreakable pick-a-zone loop: when the choice was held in localStorage, a
# browser that silently refused to persist it sent the admin back to the picker
# forever, with nothing observable to explain why.
# ---------------------------------------------------------------------------

def test_choosing_a_zone_sticks_without_any_header(client, firms):
    """The whole point: after choosing, later requests need send nothing."""
    firm_a = firms[0]
    make_user("admin@fkm.in", "super_admin", None)
    customer, child = make_family("9000000001")
    token = login(client, "admin@fkm.in")

    # Before choosing: the picker is offered and operational reads refuse.
    assert client.get("/api/auth/me", headers=headers(token)).get_json()["activeFirmId"] is None
    assert client.get("/api/checkins", headers=headers(token)).status_code == 400

    chosen = client.post(
        "/api/auth/active-firm", json={"firmId": firm_a.id}, headers=headers(token)
    )
    assert chosen.status_code == 200
    assert chosen.get_json()["activeFirmId"] == firm_a.id
    assert chosen.get_json()["activeFirmName"] == "Funkey Monkey"

    # No X-Firm-Id from here on -- the session remembers.
    assert client.get("/api/auth/me", headers=headers(token)).get_json()["activeFirmId"] == firm_a.id
    assert client.get("/api/checkins", headers=headers(token)).status_code == 200
    created = _checkin(client, token, None, customer, child)
    assert created["firmId"] == firm_a.id


def test_the_session_zone_beats_a_stale_header(client, firms):
    """A leftover header must not override a deliberate choice."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")
    client.post("/api/auth/active-firm", json={"firmId": firm_a.id}, headers=headers(token))

    customer, child = make_family("9000000001")
    created = _checkin(client, token, firm_b.id, customer, child)  # header says B
    assert created["firmId"] == firm_a.id, "the header overrode the session"


def test_clearing_the_zone_offers_the_picker_again(client, firms):
    """What "Switch Branch" does."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")
    client.post("/api/auth/active-firm", json={"firmId": firms[0].id}, headers=headers(token))

    cleared = client.post("/api/auth/active-firm", json={"firmId": None}, headers=headers(token))
    assert cleared.status_code == 200
    assert cleared.get_json()["activeFirmId"] is None
    assert client.get("/api/checkins", headers=headers(token)).status_code == 400


def test_a_fresh_login_starts_with_no_zone(client, firms):
    """Per token, so signing in again means choosing again rather than
    inheriting whichever branch the last session was looking at."""
    make_user("admin@fkm.in", "super_admin", None)
    first = login(client, "admin@fkm.in")
    client.post("/api/auth/active-firm", json={"firmId": firms[2].id}, headers=headers(first))
    assert client.get("/api/auth/me", headers=headers(first)).get_json()["activeFirmId"] == firms[2].id

    second = login(client, "admin@fkm.in")
    assert client.get("/api/auth/me", headers=headers(second)).get_json()["activeFirmId"] is None
    # ...and the first session is untouched, so two devices can differ.
    assert client.get("/api/auth/me", headers=headers(first)).get_json()["activeFirmId"] == firms[2].id


def test_staff_report_their_own_zone_as_active_and_cannot_change_it(client, firms):
    """No picker for them, and no endpoint to misuse either."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("staff.a@fkm.in", "staff", firm_a.id)
    token = login(client, "staff.a@fkm.in")

    me = client.get("/api/auth/me", headers=headers(token)).get_json()
    assert me["activeFirmId"] == firm_a.id
    assert me["activeFirmName"] == "Funkey Monkey"

    # The endpoint is super-admin only.
    assert client.post(
        "/api/auth/active-firm", json={"firmId": firm_b.id}, headers=headers(token)
    ).status_code == 403
    assert client.get("/api/auth/me", headers=headers(token)).get_json()["activeFirmId"] == firm_a.id


def test_choosing_a_nonexistent_or_closed_zone_is_refused(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    assert client.post(
        "/api/auth/active-firm", json={"firmId": 9999}, headers=headers(token)
    ).status_code == 404
    assert client.post(
        "/api/auth/active-firm", json={}, headers=headers(token)
    ).status_code == 400

    firms[2].active = False
    db.session.commit()
    assert client.post(
        "/api/auth/active-firm", json={"firmId": firms[2].id}, headers=headers(token)
    ).status_code == 403
