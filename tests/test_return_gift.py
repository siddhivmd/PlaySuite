"""The return gift, asked in the check-out popup.

The rules these pin down:

  * Yes and No are both recorded, and both reach the check-out response, the
    receipt and History.
  * Not being asked is its own state. A check-out that sends nothing (an app
    build that predates the popup) still works exactly as before and records
    None, and None never prints as "Not given" -- that would claim reception
    said no on a visit where nobody said anything.
  * Only a real boolean is accepted, and a refused request checks nobody out.
  * The column arrives on an existing database with every old row reading None.
"""
import pytest
from sqlalchemy import inspect, text

from app import create_app
from app.extensions import db
from app.models import CheckinSession, Invoice
from conftest import headers, login, make_config, make_family, make_user, stock_gifts
from test_socks_line_item import receipt_text


@pytest.fixture(autouse=True)
def _gifts_on_the_shelf(request):
    """Every gift these tests hand over is in stock: what's under test here is
    the answer, not the stock rule (test_gift_stock_rule.py)."""
    if "app" not in request.fixturenames:
        return
    request.getfixturevalue("app")
    stock_gifts("Ball", "Key chain", "Popit", "Chococat", "Mask singer", "Lightyer")


@pytest.fixture
def admin(app):
    make_user("owner@x.in", "super_admin", None, name="Owner")
    return login(app.test_client(), "owner@x.in")


def check_in(client, auth, phone, kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    response = client.post("/api/checkins", json={
        "customerId": customer.id,
        "childIds": [child.id],
        "plannedDuration": 30,
        "paymentMethod": "cash",
    }, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def check_out(client, auth, session_id, body):
    return client.patch(f"/api/checkins/{session_id}", json=body, headers=auth)


def receipt(client, auth, session_id):
    response = client.get(f"/api/checkins/{session_id}/receipt.pdf", headers=auth)
    assert response.status_code == 200
    return receipt_text(response.data)


# ------------------------------------------------------------ yes and no


@pytest.mark.parametrize("answer", [True, False])
def test_the_answer_is_recorded_but_not_printed(client, firms, admin, answer):
    """Kept on the visit for the zone's records; off the parent's receipt in
    every zone, at the client's request."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001001")
    body = {"returnGift": answer}
    if answer:
        body["returnGiftName"] = "Ball"  # required alongside True -- see the name-required tests

    response = check_out(client, auth, session["id"], body)

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["returnGift"] is answer
    assert db.session.get(CheckinSession, session["id"]).return_gift is answer
    assert "Return gift" not in receipt(client, auth, session["id"])


def test_staff_can_answer_it_too(client, firms):
    """Staff do most check-outs at the counter; this is not a manager feature."""
    make_user("desk@x.in", "staff", firms[1].id)
    auth = headers(login(client, "desk@x.in"))
    session = check_in(client, auth, "9700001002")

    response = check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    assert response.status_code == 200, response.get_json()
    assert response.get_json()["returnGift"] is True


def test_history_shows_the_answer(client, firms, admin):
    auth = headers(admin, firms[0].id)
    given = check_in(client, auth, "9700001003", kid="Ira")
    not_given = check_in(client, auth, "9700001004", kid="Myra")
    check_out(client, auth, given["id"], {"returnGift": True, "returnGiftName": "Ball"})
    check_out(client, auth, not_given["id"], {"returnGift": False})

    rows = {r["checkinId"]: r for r in client.get("/api/invoices", headers=auth).get_json()}

    assert rows[given["id"]]["returnGift"] is True
    assert rows[not_given["id"]]["returnGift"] is False


# ------------------------------------------------------------ not asked


def test_a_checkout_that_does_not_ask_is_unchanged(client, firms, admin):
    """What every phone still on the previous app build sends: an empty body."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001005")

    response = check_out(client, auth, session["id"], {})

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["status"] == "checked_out"
    assert body["returnGift"] is None
    assert Invoice.query.filter_by(checkin_id=session["id"]).count() == 1


def test_an_explicit_null_means_not_asked(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001006")

    response = check_out(client, auth, session["id"], {"returnGift": None})

    assert response.status_code == 200
    assert response.get_json()["returnGift"] is None


def test_a_receipt_nobody_was_asked_about_says_nothing(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001007")
    check_out(client, auth, session["id"], {})

    assert "Return gift" not in receipt(client, auth, session["id"])


def test_a_session_still_playing_has_no_answer(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001008")
    assert session["returnGift"] is None


# ------------------------------------------------------------ bad input


@pytest.mark.parametrize("bad", ["yes", "false", "true", 1, 0, [], {}])
def test_anything_but_a_real_boolean_is_refused(client, firms, admin, bad):
    """"false" is a truthy string: coercing it would record a gift nobody gave."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "97000011%02d" % (abs(hash(repr(bad))) % 90 + 10))

    response = check_out(client, auth, session["id"], {"returnGift": bad})

    assert response.status_code == 400
    # Refused before anything was written: still playing, nothing billed.
    row = db.session.get(CheckinSession, session["id"])
    db.session.refresh(row)
    assert row.status == "checked_in"
    assert Invoice.query.filter_by(checkin_id=session["id"]).count() == 0


# ------------------------------------------------------------ upgrade


# ------------------------------------------------------------ the gift's name


def test_the_gift_name_is_recorded_not_printed(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001010")

    response = check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Key chain"})

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["returnGift"] is True
    assert body["returnGiftName"] == "Key chain"
    assert db.session.get(CheckinSession, session["id"]).return_gift_name == "Key chain"
    text = receipt(client, auth, session["id"])
    assert "Return gift" not in text
    assert "Key chain" not in text


def test_an_app_build_without_the_name_field_can_still_check_out(client, firms, admin):
    """The Play build (versionCode 16) sends {"returnGift": true} with no name
    key at all. It must still check the kid out -- recording Given with no
    name -- or reception is stuck until every phone updates."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001029")

    response = check_out(client, auth, session["id"], {"returnGift": True})

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["returnGift"] is True
    assert body["returnGiftName"] is None


def test_a_name_is_required_when_the_gift_was_given(client, firms, admin):
    """Reception must say which gift, not just that one was given -- a blank
    name alongside Given used to check the kid out anyway, which is exactly
    the gap reported from the counter. Clients that send the name field (the
    portal, newer app builds) are held to it."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001011")

    response = check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": ""})

    assert response.status_code == 400
    assert "name of the return gift" in response.get_json()["error"]
    # Refused before anything was written: still playing, nothing billed.
    row = db.session.get(CheckinSession, session["id"])
    db.session.refresh(row)
    assert row.status == "checked_in"
    assert Invoice.query.filter_by(checkin_id=session["id"]).count() == 0


@pytest.mark.parametrize("blank_name", [None, "", "   "])
def test_a_blank_or_whitespace_only_name_is_refused_too(client, firms, admin, blank_name):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "97000010%02d" % (abs(hash(repr(blank_name))) % 90 + 1))

    response = check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": blank_name})

    assert response.status_code == 400


def test_a_name_sent_alongside_no_is_dropped(client, firms, admin):
    """A name typed and then the toggle flipped back to No before confirming
    must not linger on the record."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001012")

    response = check_out(client, auth, session["id"], {"returnGift": False, "returnGiftName": "Ball"})

    assert response.status_code == 200
    assert response.get_json()["returnGiftName"] is None


def test_a_gift_name_longer_than_120_characters_is_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001013")

    response = check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "x" * 121})

    assert response.status_code == 400
    row = db.session.get(CheckinSession, session["id"])
    db.session.refresh(row)
    assert row.status == "checked_in", "refused before anything was written"


def test_history_shows_the_gift_name(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001014")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Popit"})

    rows = {r["checkinId"]: r for r in client.get("/api/invoices", headers=auth).get_json()}

    assert rows[session["id"]]["returnGiftName"] == "Popit"


# ------------------------------------------------------------ changing it after checkout


def test_the_gift_name_can_be_added_after_checkout(client, firms, admin):
    """A row from before a name was required (Given with nothing recorded,
    carried over from an older app build or edited directly) can still have a
    name added via the correction endpoint -- it isn't stuck unnameable."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001015")
    check_out(client, auth, session["id"], {"returnGift": False})
    row = db.session.get(CheckinSession, session["id"])
    row.return_gift = True  # simulates a pre-"name required" Given-with-no-name row
    db.session.commit()

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGiftName": "Ball"}, headers=auth
    )

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["returnGift"] is True
    assert body["returnGiftName"] == "Ball"


def test_flipping_to_given_without_a_name_is_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001022")
    check_out(client, auth, session["id"], {"returnGift": False})

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGift": True}, headers=auth
    )

    assert response.status_code == 400
    assert "name of the return gift" in response.get_json()["error"]
    row = db.session.get(CheckinSession, session["id"])
    db.session.refresh(row)
    assert row.return_gift is False, "refused before anything was written"


def test_the_gift_name_can_be_corrected_after_checkout(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001016")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGiftName": "Chococat"}, headers=auth
    )

    assert response.status_code == 200
    assert response.get_json()["returnGiftName"] == "Chococat"


def test_the_return_gift_answer_itself_can_be_flipped_after_checkout(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001017")
    check_out(client, auth, session["id"], {"returnGift": False})

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift",
        json={"returnGift": True, "returnGiftName": "Mask singer"},
        headers=auth,
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["returnGift"] is True
    assert body["returnGiftName"] == "Mask singer"


def test_flipping_to_not_given_afterward_clears_any_name(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001018")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGift": False}, headers=auth
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["returnGift"] is False
    assert body["returnGiftName"] is None


def test_the_gift_cannot_be_changed_before_checkout(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001019")  # still playing

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGiftName": "Ball"}, headers=auth
    )

    assert response.status_code == 409


def test_the_return_gift_endpoint_requires_at_least_one_field(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9700001020")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    response = client.patch(f"/api/checkins/{session['id']}/return-gift", json={}, headers=auth)

    assert response.status_code == 400


def test_staff_can_correct_the_gift_too(client, firms):
    make_user("desk2@x.in", "staff", firms[1].id)
    auth = headers(login(client, "desk2@x.in"))
    session = check_in(client, auth, "9700001021")
    check_out(client, auth, session["id"], {"returnGift": True, "returnGiftName": "Ball"})

    response = client.patch(
        f"/api/checkins/{session['id']}/return-gift", json={"returnGiftName": "Lightyer"}, headers=auth
    )

    assert response.status_code == 200, response.get_json()


def test_the_column_arrives_on_an_existing_database_as_not_asked(tmp_path):
    """A live database has the table already and thousands of rows in it. The
    column must be added on start-up, and every one of those rows must read as
    "not asked" rather than as "no"."""
    config = make_config(tmp_path / "upgrade.db")
    first = create_app(config)
    with first.app_context():
        make_user("owner@x.in", "super_admin", None)
        client = first.test_client()
        firm_id = db.session.execute(text("SELECT id FROM firms ORDER BY id")).scalar()
        auth = headers(login(client, "owner@x.in"), firm_id)
        session = check_in(client, auth, "9700001099")
        check_out(client, auth, session["id"], {})
        # Put the database back the way it was before this feature.
        with db.engine.begin() as conn:
            conn.execute(text("ALTER TABLE checkin_sessions DROP COLUMN return_gift"))
        db.session.remove()
        db.engine.dispose()

    upgraded = create_app(config)
    with upgraded.app_context():
        columns = {c["name"] for c in inspect(db.engine).get_columns("checkin_sessions")}
        assert "return_gift" in columns
        assert db.session.get(CheckinSession, session["id"]).return_gift is None
