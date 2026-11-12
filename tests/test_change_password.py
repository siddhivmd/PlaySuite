"""Change Password: every role changes their own password, nobody else's.

The current password is required, a wrong one leaves the session signed in
(400, not 401), and on success the account's other logins are signed out
while this one keeps working.
"""
import pytest

from conftest import headers, login, make_user


def change(client, token, current, new, firm_id=None):
    return client.post(
        "/api/auth/change-password",
        json={"currentPassword": current, "newPassword": new},
        headers=headers(token, firm_id),
    )


@pytest.mark.parametrize("role", ["super_admin", "manager", "staff"])
def test_every_role_can_change_their_own_password(client, firms, role):
    firm_id = None if role == "super_admin" else firms[0].id
    make_user("me@x.in", role, firm_id)
    token = login(client, "me@x.in")

    response = change(client, token, "pw12345", "NewPass#1")
    assert response.status_code == 200, response.get_json()

    assert client.post("/api/auth/login", json={"email": "me@x.in", "password": "pw12345"}).status_code == 401
    login(client, "me@x.in", "NewPass#1")


def test_a_wrong_current_password_is_refused_without_signing_out(client, firms):
    make_user("me@x.in", "staff", firms[0].id)
    token = login(client, "me@x.in")

    response = change(client, token, "not-it", "NewPass#1")
    assert response.status_code == 400
    assert "current password" in response.get_json()["error"]
    # Still signed in, and the old password still works.
    assert client.get("/api/auth/me", headers=headers(token)).status_code == 200
    login(client, "me@x.in")


@pytest.mark.parametrize("new", ["", "12345", " padded ", "pw12345"])
def test_a_weak_or_unchanged_new_password_is_refused(client, firms, new):
    make_user("me@x.in", "staff", firms[0].id)
    token = login(client, "me@x.in")
    assert change(client, token, "pw12345", new).status_code == 400
    login(client, "me@x.in")


def test_other_logins_are_signed_out_and_this_one_stays(client, firms):
    make_user("me@x.in", "manager", firms[0].id)
    phone = login(client, "me@x.in")
    laptop = login(client, "me@x.in")

    assert change(client, laptop, "pw12345", "NewPass#1").status_code == 200

    assert client.get("/api/auth/me", headers=headers(laptop)).status_code == 200
    assert client.get("/api/auth/me", headers=headers(phone)).status_code == 401


def test_it_needs_a_signed_in_account(client, firms):
    response = client.post("/api/auth/change-password", json={"currentPassword": "a", "newPassword": "bbbbbb"})
    assert response.status_code == 401


def test_it_only_ever_changes_the_signed_in_account(client, firms):
    """There is no user id to send: a staff member cannot aim it at a colleague."""
    make_user("me@x.in", "staff", firms[0].id)
    make_user("colleague@x.in", "staff", firms[0].id)
    token = login(client, "me@x.in")
    response = client.post(
        "/api/auth/change-password",
        json={"currentPassword": "pw12345", "newPassword": "NewPass#1", "userId": 999, "email": "colleague@x.in"},
        headers=headers(token),
    )
    assert response.status_code == 200
    login(client, "colleague@x.in")  # unchanged
    login(client, "me@x.in", "NewPass#1")
