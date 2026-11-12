"""Socks taken/not-taken, asked in the check-out popup.

Mirrors test_return_gift.py's contract almost exactly:

  * Yes and No are both recorded, and both reach the check-out response and
    History/Today's Check-ins/Checked Out.
  * Not being asked is its own state (None) -- a session that bought no
    socks, or a check-out from an app build that predates the question,
    reads as "never asked", never as "Not taken".
  * Only a real boolean is accepted, and a refused request checks nobody out.
  * The column arrives on an existing database with every old row reading
    None, same additive-migration guarantee as every other such column.
"""
import pytest
from sqlalchemy import inspect, text

from app import create_app
from app.extensions import db
from app.models import CheckinSession, Invoice
from conftest import headers, login, make_config, make_family, make_user


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def check_in(client, auth, phone, socks=0, kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    body = {
        "customerId": customer.id,
        "childIds": [child.id],
        "plannedDuration": 30,
        "paymentMethod": "cash",
    }
    if socks:
        body["socksQuantity"] = socks
    response = client.post("/api/checkins", json=body, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def check_out(client, auth, session_id, body):
    return client.patch(f"/api/checkins/{session_id}", json=body, headers=auth)


# ------------------------------------------------------------ yes and no


@pytest.mark.parametrize("answer", [True, False])
def test_the_answer_is_recorded(client, firms, admin, answer):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002001", socks=2)

    response = check_out(client, auth, session["id"], {"socksTaken": answer})

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["socksTaken"] is answer
    assert db.session.get(CheckinSession, session["id"]).socks_taken is answer


def test_staff_can_answer_it_too(client, firms):
    make_user("desk@x.in", "staff", firms[1].id)
    auth = headers(login(client, "desk@x.in"))
    session = check_in(client, auth, "9700002002", socks=1)

    response = check_out(client, auth, session["id"], {"socksTaken": False})

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["socksTaken"] is False


def test_history_shows_the_answer(client, firms, admin):
    auth = headers(admin, firms[0].id)
    taken = check_in(client, auth, "9700002003", socks=1, kid="Ira")
    not_taken = check_in(client, auth, "9700002004", socks=1, kid="Myra")
    check_out(client, auth, taken["id"], {"socksTaken": True})
    check_out(client, auth, not_taken["id"], {"socksTaken": False})

    rows = {r["checkinId"]: r for r in client.get("/api/invoices", headers=auth).get_json()}

    assert rows[taken["id"]]["socksTaken"] is True
    assert rows[not_taken["id"]]["socksTaken"] is False


# ------------------------------------------------------------ not asked


def test_a_checkout_that_does_not_ask_is_unchanged(client, firms, admin):
    """What a client sends for a kid who never bought socks, or an app build
    that predates the question: an empty body."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002005")

    response = check_out(client, auth, session["id"], {})

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["status"] == "checked_out"
    assert body["socksTaken"] is None
    assert Invoice.query.filter_by(checkin_id=session["id"]).count() == 1


def test_an_explicit_null_means_not_asked(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002006", socks=1)

    response = check_out(client, auth, session["id"], {"socksTaken": None})

    assert response.status_code == 200
    assert response.get_json()["socksTaken"] is None


def test_a_session_still_playing_has_no_answer(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002007", socks=1)
    assert session["socksTaken"] is None


def test_it_is_accepted_even_for_a_session_with_no_socks(client, firms, admin):
    """The UI never asks in this case, but the server doesn't need to know
    why a client sent what it sent -- same permissiveness as returnGift."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700002008")

    response = check_out(client, auth, session["id"], {"socksTaken": True})

    assert response.status_code == 200
    assert response.get_json()["socksTaken"] is True


# ------------------------------------------------------------ bad input


@pytest.mark.parametrize("bad", ["yes", "false", "true", 1, 0, [], {}])
def test_anything_but_a_real_boolean_is_refused(client, firms, admin, bad):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "97000021%02d" % (abs(hash(repr(bad))) % 90 + 10), socks=1)

    response = check_out(client, auth, session["id"], {"socksTaken": bad})

    assert response.status_code == 400
    row = db.session.get(CheckinSession, session["id"])
    db.session.refresh(row)
    assert row.status == "checked_in"
    assert Invoice.query.filter_by(checkin_id=session["id"]).count() == 0


# ------------------------------------------------------------ upgrade


def test_the_column_arrives_on_an_existing_database_as_not_asked(tmp_path):
    config = make_config(tmp_path / "upgrade-socks-taken.db")
    first = create_app(config)
    with first.app_context():
        make_user("owner@x.in", "super_admin", None)
        client = first.test_client()
        firm_id = db.session.execute(text("SELECT id FROM firms ORDER BY id")).scalar()
        auth = headers(login(client, "owner@x.in"), firm_id)
        session = check_in(client, auth, "9700002099", socks=1)
        check_out(client, auth, session["id"], {})
        with db.engine.begin() as conn:
            conn.execute(text("ALTER TABLE checkin_sessions DROP COLUMN socks_taken"))
        db.session.remove()
        db.engine.dispose()

    upgraded = create_app(config)
    with upgraded.app_context():
        columns = {c["name"] for c in inspect(db.engine).get_columns("checkin_sessions")}
        assert "socks_taken" in columns
        assert db.session.get(CheckinSession, session["id"]).socks_taken is None
