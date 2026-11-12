"""Day-to-day consequences of firm membership for the people at reception.

Less about the security boundary (test_firm_isolation covers that) and more
about what actually changes for a staff member, a manager, and someone who
moves between branches.
"""
from app.extensions import db
from app.models import AdminUser, CheckinSession
from conftest import headers, login, make_family, make_user


def _checkin(client, token, firm_id, customer, child):
    response = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=headers(token, firm_id),
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def test_staff_login_is_unchanged_and_needs_no_zone_choice(client, firms):
    """The whole simplification: email identifies the person, the person's row
    identifies the zone. Reception never picks a branch."""
    firm = firms[1]
    make_user("reception.dpe@fkm.in", "staff", firm.id)

    token = login(client, "reception.dpe@fkm.in")
    me = client.get("/api/auth/me", headers=headers(token)).get_json()

    assert me["firmId"] == firm.id
    assert me["firmName"] == "Second Test Branch"

    # And they can work immediately — no "select a branch" gate, because
    # firm_required is already satisfied from their own row.
    customer, child = make_family("9000000001")
    created = _checkin(client, token, None, customer, child)
    assert created["firmId"] == firm.id
    assert created["billNumber"].startswith("RCPT-FM2-")


def test_one_email_cannot_be_reused_at_another_branch(client, firms):
    """Emails stay globally unique, which is what keeps login free of a zone
    picker — so each branch needs its own addresses."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    first = client.post(
        "/api/auth/users",
        json={"name": "Reception", "email": "reception@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": firms[0].id},
        headers=headers(token),
    )
    assert first.status_code == 201

    clash = client.post(
        "/api/auth/users",
        json={"name": "Reception", "email": "reception@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": firms[1].id},
        headers=headers(token),
    )
    assert clash.status_code == 409
    assert "already exists" in clash.get_json()["error"]


def test_my_history_is_scoped_to_the_staff_members_own_zone(client, firms):
    """`mine=true` filters by both the person and their branch, so two staff at
    different zones never see each other's bills even though both used it."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("a@fkm.in", "staff", firm_a.id)
    make_user("b@fkm.in", "staff", firm_b.id)

    token_a, token_b = login(client, "a@fkm.in"), login(client, "b@fkm.in")
    customer_a, child_a = make_family("9000000001")
    customer_b, child_b = make_family("9000000002")
    _checkin(client, token_a, None, customer_a, child_a)
    _checkin(client, token_b, None, customer_b, child_b)

    mine_a = client.get("/api/checkins?mine=true", headers=headers(token_a)).get_json()
    mine_b = client.get("/api/checkins?mine=true", headers=headers(token_b)).get_json()

    assert [c["firmId"] for c in mine_a] == [firm_a.id]
    assert [c["firmId"] for c in mine_b] == [firm_b.id]


def test_transferring_someone_hides_their_old_branch_history_from_them(client, firms):
    """A real consequence worth knowing: after a transfer, that person's own
    "My History" shows only their new branch. The old bills are untouched and
    still visible to the old branch's manager — they just aren't the transferred
    person's to see any more, because they can no longer see that zone at all."""
    firm_a, firm_b = firms[0], firms[1]
    staff = make_user("mover@fkm.in", "staff", firm_a.id)
    make_user("mgr.a@fkm.in", "manager", firm_a.id)
    make_user("admin@fkm.in", "super_admin", None)

    token = login(client, "mover@fkm.in")
    customer, child = make_family("9000000001")
    created = _checkin(client, token, None, customer, child)

    assert len(client.get("/api/checkins?mine=true", headers=headers(token)).get_json()) == 1

    # Super admin moves them to the other branch.
    admin_token = login(client, "admin@fkm.in")
    response = client.patch(
        f"/api/auth/users/{staff.id}",
        json={"firmId": firm_b.id},
        headers=headers(admin_token),
    )
    assert response.status_code == 200
    assert response.get_json()["firmName"] == "Second Test Branch"

    # Their own history at the new branch is empty...
    token = login(client, "mover@fkm.in")
    assert client.get("/api/checkins?mine=true", headers=headers(token)).get_json() == []

    # ...but the bill itself never moved, and the old branch still has it.
    assert db.session.get(CheckinSession, created["id"]).firm_id == firm_a.id
    mgr_view = client.get("/api/checkins", headers=headers(login(client, "mgr.a@fkm.in"))).get_json()
    assert [c["id"] for c in mgr_view] == [created["id"]]
    assert mgr_view[0]["createdByName"] == "mover"


def test_a_person_working_two_branches_needs_two_accounts(client, firms):
    """firm_id is a single column, so dual membership is two logins today. This
    pins the current behaviour so it's a deliberate choice, not a surprise."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("priya.fkm@fkm.in", "staff", firm_a.id, name="Priya")
    make_user("priya.fm2@fkm.in", "staff", firm_b.id, name="Priya")

    for email, firm in (("priya.fkm@fkm.in", firm_a), ("priya.fm2@fkm.in", firm_b)):
        me = client.get("/api/auth/me", headers=headers(login(client, email))).get_json()
        assert me["name"] == "Priya"
        assert me["firmId"] == firm.id


def test_manager_daily_summary_covers_their_branch_only(client, firms):
    """Bills and revenue are the whole branch's day (every staff member), while
    the cancellation figures stay personal to the manager — both now bounded by
    the branch."""
    firm_a, firm_b = firms[0], firms[1]
    make_user("mgr.a@fkm.in", "manager", firm_a.id)
    make_user("staff.a@fkm.in", "staff", firm_a.id)
    make_user("mgr.b@fkm.in", "manager", firm_b.id)

    staff_token = login(client, "staff.a@fkm.in")
    customer_a, child_a = make_family("9000000001")
    _checkin(client, staff_token, None, customer_a, child_a)

    token_b = login(client, "mgr.b@fkm.in")
    customer_b, child_b = make_family("9000000002")
    _checkin(client, token_b, None, customer_b, child_b)

    # The manager sees their own staff member's bill, priced at their branch.
    summary_a = client.get(
        "/api/dashboard/manager-summary", headers=headers(login(client, "mgr.a@fkm.in"))
    ).get_json()
    assert summary_a["totalBills"] == 1
    assert summary_a["totalRevenue"] == 250

    summary_b = client.get("/api/dashboard/manager-summary", headers=headers(token_b)).get_json()
    assert summary_b["totalBills"] == 1


def test_staff_cannot_reach_manager_or_admin_endpoints(client, firms):
    """Role gating is unchanged by firms — worth pinning, since every route
    grew a second dimension and the first one still has to hold."""
    make_user("staff.a@fkm.in", "staff", firms[0].id)
    auth = headers(login(client, "staff.a@fkm.in"))

    assert client.get("/api/invoices", headers=auth).status_code == 403
    assert client.get("/api/dashboard/manager-summary", headers=auth).status_code == 403
    assert client.get("/api/auth/users", headers=auth).status_code == 403
    assert client.post("/api/system-config/reset-data", json={}, headers=auth).status_code == 403
    # ...but the price list they need to ring up a bill is available.
    assert client.get("/api/system-config", headers=auth).status_code == 200


def test_deactivating_a_staff_member_stops_them_at_their_branch(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("leaver@fkm.in", "staff", firms[0].id)
    token = login(client, "leaver@fkm.in")
    assert client.get("/api/checkins", headers=headers(token)).status_code == 200

    admin_token = login(client, "admin@fkm.in")
    assert client.patch(
        f"/api/auth/users/{staff.id}", json={"active": False}, headers=headers(admin_token)
    ).status_code == 200

    # The live token stops working (get_current_admin rejects an inactive
    # account) and a fresh login is refused.
    assert client.get("/api/checkins", headers=headers(token)).status_code == 401
    assert client.post(
        "/api/auth/login", json={"email": "leaver@fkm.in", "password": "pw12345"}
    ).status_code == 403


def test_disabling_a_staff_member_is_blocked_while_their_kid_is_still_playing(client, firms):
    """A disabled login can't create new sessions, but it must not be locked
    out while a kid it checked in is still on the premises with nobody
    accountable able to sign back in to check them out or handle an issue."""
    make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("reception@fkm.in", "staff", firms[0].id)
    staff_token = login(client, "reception@fkm.in")
    customer, child = make_family("9000000001")
    checkin = _checkin(client, staff_token, None, customer, child)

    admin_token = login(client, "admin@fkm.in")
    blocked = client.patch(
        f"/api/auth/users/{staff.id}", json={"active": False}, headers=headers(admin_token)
    )
    assert blocked.status_code == 409
    assert "currently playing" in blocked.get_json()["error"]
    assert db.session.get(AdminUser, staff.id).active is True, "must stay active"

    client.patch(
        f"/api/checkins/{checkin['id']}", json={}, headers=headers(staff_token)
    )  # check the kid out
    allowed = client.patch(
        f"/api/auth/users/{staff.id}", json={"active": False}, headers=headers(admin_token)
    )
    assert allowed.status_code == 200
    assert allowed.get_json()["active"] is False


def test_a_manager_can_only_be_given_one_branch_and_it_must_exist(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    missing = client.post(
        "/api/auth/users",
        json={"name": "M", "email": "m@fkm.in", "password": "pw12345",
              "role": "manager", "firmId": 9999},
        headers=headers(token),
    )
    assert missing.status_code == 404

    firms[2].active = False
    db.session.commit()
    closed = client.post(
        "/api/auth/users",
        json={"name": "M", "email": "m@fkm.in", "password": "pw12345",
              "role": "manager", "firmId": firms[2].id},
        headers=headers(token),
    )
    assert closed.status_code == 400
    assert AdminUser.query.filter_by(email="m@fkm.in").first() is None


def test_a_manager_with_an_active_checkin_cannot_be_deactivated_either(client, firms):
    """Same guard, same code path — a manager can ring up a kid too, so the
    check can't be staff-role-specific."""
    make_user("admin@fkm.in", "super_admin", None)
    manager = make_user("busy.mgr@fkm.in", "manager", firms[0].id)
    manager_token = login(client, "busy.mgr@fkm.in")
    customer, child = make_family("9000000002")
    _checkin(client, manager_token, None, customer, child)

    admin_token = login(client, "admin@fkm.in")
    blocked = client.patch(
        f"/api/auth/users/{manager.id}", json={"active": False}, headers=headers(admin_token)
    )
    assert blocked.status_code == 409
    assert db.session.get(AdminUser, manager.id).active is True


def test_a_cancelled_session_does_not_block_deactivation(client, firms):
    """The guard is specifically `status == checked_in` — a bill that's already
    cancelled must not count as "active" forever. Cancelling is a manager
    decision (staff are refused it), so this uses a manager end to end."""
    make_user("admin@fkm.in", "super_admin", None)
    manager = make_user("cancels-own@fkm.in", "manager", firms[0].id)
    manager_token = login(client, "cancels-own@fkm.in")
    customer, child = make_family("9000000003")
    created = _checkin(client, manager_token, None, customer, child)
    client.post(
        f"/api/checkins/{created['id']}/cancel",
        json={"reason": "Emergency", "refundAmount": 0},
        headers=headers(manager_token),
    )

    admin_token = login(client, "admin@fkm.in")
    allowed = client.patch(
        f"/api/auth/users/{manager.id}", json={"active": False}, headers=headers(admin_token)
    )
    assert allowed.status_code == 200


def test_users_are_listed_in_descending_order(client, firms):
    """Users should be returned in descending order (newest first)."""
    make_user("admin@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    u1 = client.post(
        "/api/auth/users",
        json={"name": "First Staff", "email": "first@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": firms[0].id},
        headers=headers(token),
    ).get_json()

    u2 = client.post(
        "/api/auth/users",
        json={"name": "Second Staff", "email": "second@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": firms[1].id},
        headers=headers(token),
    ).get_json()

    listed = client.get("/api/auth/users", headers=headers(token)).get_json()
    ids = [u["id"] for u in listed if u["role"] == "staff"]
    assert ids[0] == u2["id"]
    assert ids[1] == u1["id"]


# ------------------------------------------------------------ deleting an account


def test_an_account_that_never_worked_a_shift_can_be_deleted(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("never-used@fkm.in", "staff", firms[0].id)
    token = login(client, "admin@fkm.in")

    response = client.delete(f"/api/auth/users/{staff.id}", headers=headers(token))

    assert response.status_code == 200, response.get_json()
    assert db.session.get(AdminUser, staff.id) is None
    # Gone, not merely disabled — a fresh login must find no such account.
    assert client.post(
        "/api/auth/login", json={"email": "never-used@fkm.in", "password": "pw12345"}
    ).status_code == 401


def test_an_account_that_checked_a_kid_in_cannot_be_deleted(client, firms):
    """Deleting it would orphan the attribution on that session's receipt and
    History row — deactivate instead (see test_deactivating_a_staff_member...)."""
    make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("busy@fkm.in", "staff", firms[0].id)
    staff_token = login(client, "busy@fkm.in")
    customer, child = make_family("9000000010")
    _checkin(client, staff_token, None, customer, child)

    admin_token = login(client, "admin@fkm.in")
    response = client.delete(f"/api/auth/users/{staff.id}", headers=headers(admin_token))

    assert response.status_code == 409
    assert "deactivate" in response.get_json()["error"]
    assert db.session.get(AdminUser, staff.id) is not None


def test_an_account_that_processed_a_cancellation_cannot_be_deleted(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    manager = make_user("cancels@fkm.in", "manager", firms[0].id)
    manager_token = login(client, "cancels@fkm.in")
    customer, child = make_family("9000000011")
    created = _checkin(client, manager_token, None, customer, child)
    client.post(
        f"/api/checkins/{created['id']}/cancel",
        json={"reason": "Emergency", "refundAmount": 0},
        headers=headers(manager_token),
    )

    admin_token = login(client, "admin@fkm.in")
    response = client.delete(f"/api/auth/users/{manager.id}", headers=headers(admin_token))

    assert response.status_code == 409
    assert db.session.get(AdminUser, manager.id) is not None


def test_a_super_admin_account_cannot_be_deleted_here(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    other_admin = make_user("owner2@fkm.in", "super_admin", None)
    token = login(client, "admin@fkm.in")

    response = client.delete(f"/api/auth/users/{other_admin.id}", headers=headers(token))

    assert response.status_code == 403
    assert db.session.get(AdminUser, other_admin.id) is not None


def test_a_manager_can_delete_their_own_zones_staff_account(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("target@fkm.in", "staff", firms[0].id)
    manager = make_user("mgr@fkm.in", "manager", firms[0].id)
    manager_token = login(client, "mgr@fkm.in")

    response = client.delete(f"/api/auth/users/{staff.id}", headers=headers(manager_token))

    assert response.status_code == 200, response.get_json()
    assert db.session.get(AdminUser, staff.id) is None


def test_a_manager_cannot_delete_another_manager_or_an_admin(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    other_manager = make_user("other-mgr@fkm.in", "manager", firms[0].id)
    admin = make_user("owner2@fkm.in", "super_admin", None)
    manager = make_user("mgr@fkm.in", "manager", firms[0].id)
    manager_token = login(client, "mgr@fkm.in")

    against_manager = client.delete(f"/api/auth/users/{other_manager.id}", headers=headers(manager_token))
    against_admin = client.delete(f"/api/auth/users/{admin.id}", headers=headers(manager_token))

    # A fellow manager answers 404 (the firm-scoped "doesn't exist for you"
    # pattern this blueprint already uses) rather than 403, so a manager can
    # never confirm another manager even exists; an admin is always 403 for
    # everyone, manager included.
    assert against_manager.status_code == 404
    assert against_admin.status_code == 403
    assert db.session.get(AdminUser, other_manager.id) is not None
    assert db.session.get(AdminUser, admin.id) is not None
    assert manager.id  # sanity: the acting manager account itself is untouched


def test_deleting_an_account_logs_out_its_live_session(client, firms):
    """The login row (AuthToken) is removed along with the account — otherwise
    the foreign key would be left pointing at nothing."""
    make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("leaver2@fkm.in", "staff", firms[0].id)
    staff_token = login(client, "leaver2@fkm.in")
    assert client.get("/api/checkins", headers=headers(staff_token)).status_code == 200

    admin_token = login(client, "admin@fkm.in")
    assert client.delete(f"/api/auth/users/{staff.id}", headers=headers(admin_token)).status_code == 200

    assert client.get("/api/checkins", headers=headers(staff_token)).status_code == 401


def test_a_zone_scoped_admin_session_cannot_delete_another_zones_account(client, firms):
    """Same boundary as update_admin_user: a super admin working inside one
    zone must not even learn that an account in another zone exists."""
    admin = make_user("admin@fkm.in", "super_admin", None)
    other_zone_staff = make_user("other-zone@fkm.in", "staff", firms[1].id)
    token = login(client, "admin@fkm.in")

    response = client.delete(
        f"/api/auth/users/{other_zone_staff.id}", headers=headers(token, firms[0].id)
    )

    assert response.status_code == 404
    assert db.session.get(AdminUser, other_zone_staff.id) is not None


# ------------------------------------------------------------ manager-run Staff page


def test_a_manager_can_list_and_edit_their_own_zones_staff(client, firms):
    """The endpoint itself returns every account in the zone (same as it
    always has for a super admin with a zone selected) -- the Staff page's
    own JS is what narrows that down to role == 'staff' for display. This
    only pins that a manager's own zone-mates are visible at all, and that
    editing one of them actually works end to end."""
    manager = make_user("mgr@fkm.in", "manager", firms[0].id)
    staff = make_user("reception@fkm.in", "staff", firms[0].id, name="Reception")
    manager_token = login(client, "mgr@fkm.in")

    listed = client.get("/api/auth/users", headers=headers(manager_token)).get_json()
    assert {u["id"] for u in listed} == {manager.id, staff.id}

    response = client.patch(
        f"/api/auth/users/{staff.id}", json={"name": "Renamed"}, headers=headers(manager_token)
    )
    assert response.status_code == 200
    assert response.get_json()["name"] == "Renamed"
    assert manager.id


def test_a_manager_can_only_create_a_staff_account_never_a_manager(client, firms):
    make_user("mgr@fkm.in", "manager", firms[0].id)
    manager_token = login(client, "mgr@fkm.in")

    staff_ok = client.post(
        "/api/auth/users",
        json={"name": "New Staff", "email": "newstaff@fkm.in", "password": "pw12345", "role": "staff"},
        headers=headers(manager_token),
    )
    assert staff_ok.status_code == 201, staff_ok.get_json()
    assert staff_ok.get_json()["firmId"] == firms[0].id

    manager_blocked = client.post(
        "/api/auth/users",
        json={"name": "New Mgr", "email": "newmgr@fkm.in", "password": "pw12345", "role": "manager"},
        headers=headers(manager_token),
    )
    assert manager_blocked.status_code == 403
    assert AdminUser.query.filter_by(email="newmgr@fkm.in").first() is None


def test_a_manager_cannot_staff_a_different_zone_or_transfer_anyone(client, firms):
    manager = make_user("mgr@fkm.in", "manager", firms[0].id)
    staff = make_user("reception@fkm.in", "staff", firms[0].id)
    manager_token = login(client, "mgr@fkm.in")

    wrong_zone_create = client.post(
        "/api/auth/users",
        json={"name": "Sneaky", "email": "sneaky@fkm.in", "password": "pw12345",
              "role": "staff", "firmId": firms[1].id},
        headers=headers(manager_token),
    )
    assert wrong_zone_create.status_code == 403
    assert AdminUser.query.filter_by(email="sneaky@fkm.in").first() is None

    transfer_attempt = client.patch(
        f"/api/auth/users/{staff.id}", json={"firmId": firms[1].id}, headers=headers(manager_token)
    )
    assert transfer_attempt.status_code == 403
    assert db.session.get(AdminUser, staff.id).firm_id == firms[0].id

    role_change_attempt = client.patch(
        f"/api/auth/users/{staff.id}", json={"role": "manager"}, headers=headers(manager_token)
    )
    assert role_change_attempt.status_code == 403
    assert db.session.get(AdminUser, staff.id).role == "staff"
    assert manager.id


def test_a_manager_cannot_reach_a_staff_account_at_another_zone(client, firms):
    make_user("mgr@fkm.in", "manager", firms[0].id)
    other_zone_staff = make_user("other-zone@fkm.in", "staff", firms[1].id)
    manager_token = login(client, "mgr@fkm.in")

    edit_response = client.patch(
        f"/api/auth/users/{other_zone_staff.id}", json={"name": "Hijacked"}, headers=headers(manager_token)
    )
    delete_response = client.delete(f"/api/auth/users/{other_zone_staff.id}", headers=headers(manager_token))

    assert edit_response.status_code == 404
    assert delete_response.status_code == 404
    assert db.session.get(AdminUser, other_zone_staff.id).name != "Hijacked"

