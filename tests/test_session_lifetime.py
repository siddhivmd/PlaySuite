"""A login lasts until someone logs out.

Reception signed in again most shifts: the token was good for 12 hours flat, so
it expired mid-day, the next request came back 401, and the app wiped the
session and bounced to the login screen. Nothing had gone wrong — the clock had
run out.

Sessions now slide. Any authenticated request pushes the idle window back out,
so a device in regular use never signs itself out; only one left untouched for
the whole window does. An absolute ceiling still bounds a session that is used
every day forever.
"""
from datetime import datetime, timedelta

from app.extensions import db
from app.models import AuthToken
from conftest import headers, login, make_user


def token_row(app):
    return AuthToken.query.order_by(AuthToken.id.desc()).first()


def test_a_login_outlives_the_old_twelve_hours(client, app, firms):
    """The specific regression: signing in at 9am and still being signed in the
    next morning."""
    make_user("staff@fkm.in", "staff", firms[0].id)
    token = login(client, "staff@fkm.in")

    row = token_row(app)
    lifetime = row.expires_at - row.issued_at
    assert lifetime > timedelta(hours=12), (
        f"a session still lapses after {lifetime}; it used to be 12 hours and that "
        "is what signed reception out mid-shift"
    )
    assert lifetime >= timedelta(days=30)
    assert client.get("/api/checkins", headers=headers(token)).status_code == 200


def test_using_the_app_pushes_the_expiry_back_out(client, app, firms):
    """The sliding part. A session most of the way to lapsing is renewed by being
    used, so a till that is open every day never reaches the end of the window."""
    make_user("staff@fkm.in", "staff", firms[0].id)
    token = login(client, "staff@fkm.in")

    row = token_row(app)
    # Wind it down to nearly spent, the way two months of quiet would.
    row.expires_at = datetime.utcnow() + timedelta(days=1)
    db.session.commit()
    nearly_spent = row.expires_at

    assert client.get("/api/checkins", headers=headers(token)).status_code == 200

    db.session.refresh(row)
    assert row.expires_at > nearly_spent + timedelta(days=30), (
        "using the app did not renew the session, so it will still lapse on its "
        "original schedule"
    )


def test_a_session_with_plenty_left_is_not_rewritten_on_every_request(client, app, firms):
    """Renewal is worth a database write; saying "still here" on every request is
    not. Only a session past the halfway mark is touched."""
    make_user("staff@fkm.in", "staff", firms[0].id)
    token = login(client, "staff@fkm.in")

    row = token_row(app)
    untouched = row.expires_at

    for _ in range(3):
        assert client.get("/api/checkins", headers=headers(token)).status_code == 200

    db.session.refresh(row)
    assert row.expires_at == untouched, "a fresh session was rewritten needlessly"


def test_logging_out_still_ends_it_immediately(client, app, firms):
    """The long window must not weaken the one thing that should end a session."""
    make_user("staff@fkm.in", "staff", firms[0].id)
    token = login(client, "staff@fkm.in")
    assert client.get("/api/checkins", headers=headers(token)).status_code == 200

    assert client.post("/api/auth/logout", headers=headers(token)).status_code == 200
    assert client.get("/api/checkins", headers=headers(token)).status_code == 401


def test_a_session_left_untouched_past_the_window_does_lapse(client, app, firms):
    """Sliding is not "never expires". A device nobody has opened for the whole
    window — a lost phone, a staff member long gone — is still shut out."""
    make_user("staff@fkm.in", "staff", firms[0].id)
    token = login(client, "staff@fkm.in")

    row = token_row(app)
    row.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()

    assert client.get("/api/checkins", headers=headers(token)).status_code == 401


def test_deactivating_an_account_still_shuts_it_out(client, app, firms):
    """A long-lived session must not outlive the account behind it."""
    admin_user = make_user("admin@fkm.in", "super_admin", None)
    staff = make_user("staff@fkm.in", "staff", firms[0].id)
    staff_token = login(client, "staff@fkm.in")
    assert client.get("/api/checkins", headers=headers(staff_token)).status_code == 200

    admin_token = login(client, "admin@fkm.in")
    disabled = client.patch(
        f"/api/auth/users/{staff.id}",
        json={"active": False},
        headers=headers(admin_token, firms[0].id),
    )
    assert disabled.status_code == 200

    assert client.get("/api/checkins", headers=headers(staff_token)).status_code == 401


def test_the_absolute_ceiling_is_longer_than_the_idle_window(app):
    """The JWT's own exp is a hard stop no amount of use extends. If it were
    shorter than the idle window, an actively-used session would die when the
    token expired underneath it — the very bug this file exists to prevent,
    reintroduced by configuration."""
    idle = app.config["SESSION_IDLE_DAYS"]
    absolute = app.config["SESSION_ABSOLUTE_DAYS"]
    assert absolute > idle, (
        f"absolute cap ({absolute}d) must outlast the idle window ({idle}d)"
    )
