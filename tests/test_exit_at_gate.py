"""Ticket kids leave through the gate.

* The Live Floor / phone app check-out refuses a kid inside on a gate
  ticket, unless a manager does it (a lost band, the scanner down).
* The gate's exit scan checks them out and asks "Give a return gift?",
  answered on the gate screen (stock and the package limit apply).
* Kids checked in at reception (no gate ticket) check out as before.
"""
from app.extensions import db
from app.models import CheckinSession, GiftOption
from app.services import gate as gate_service
from tests.conftest import headers, login, make_user, stock_gifts
from tests.test_fm_gate import fkm, scan, sell, sign_waiver, staff  # noqa: F401 (fixtures)


def checkout(client, auth, checkin_id, **extra):
    return client.patch(f"/api/checkins/{checkin_id}",
                        json={"returnGift": False, "tab": {"orderIds": []}, **extra}, headers=auth)


def answer(client, auth, checkin_id, **body):
    return client.post(f"/api/gate/visits/{checkin_id}/return-gift", json=body, headers=auth)


def entered(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    return ticket


def visit(checkin_id):
    db.session.expire_all()
    return db.session.get(CheckinSession, checkin_id)


def test_staff_cannot_check_out_a_ticket_kid_on_the_live_floor(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    res = checkout(client, staff, ticket["checkinId"])
    assert res.status_code == 409
    assert "check them out at the gate" in res.get_json()["error"].lower()
    assert visit(ticket["checkinId"]).status == "checked_in"


def test_the_phone_app_cannot_either(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    import uuid
    from datetime import datetime, timedelta
    res = client.post("/api/sync/action", json={
        "clientId": str(uuid.uuid4()), "type": "checkout", "offline": False,
        "happenedAt": (datetime.utcnow() - timedelta(seconds=1)).isoformat() + "Z",
        "payload": {"checkinId": ticket["checkinId"], "returnGift": False}},
        headers={**staff, "X-Device-Id": "phone-1"})
    assert res.status_code == 409, res.get_json()
    assert res.get_json()["code"] == "EXIT_AT_GATE"
    assert visit(ticket["checkinId"]).status == "checked_in"


def test_a_manager_can_still_check_them_out(client, staff, fkm):
    make_user("gate.mgr@fm.in", "manager", fkm.id)
    mgr = headers(login(client, "gate.mgr@fm.in"))
    ticket = entered(client, staff, fkm)
    assert checkout(client, mgr, ticket["checkinId"]).status_code == 200


def test_the_exit_scan_asks_about_the_return_gift(client, staff, fkm, monkeypatch):
    # Free gifts at exit are switched off (sold at the till instead); the
    # code is kept, so it is still tested with the switch on.
    monkeypatch.setattr(gate_service, "FREE_RETURN_GIFTS", True)
    stock_gifts("Ball", stock=3)
    ticket = entered(client, staff, fkm)
    out = scan(client, staff, ticket["qrPayload"], direction="out")
    assert out["result"] == "exit"
    question = out["giftQuestion"]
    assert question["checkinId"] == ticket["checkinId"] and "Ball" in question["options"]
    res = answer(client, staff, ticket["checkinId"], returnGift=True, returnGiftName="Ball")
    assert res.status_code == 200, res.get_json()
    v = visit(ticket["checkinId"])
    assert v.return_gift is True and v.return_gift_name == "Ball"
    assert GiftOption.query.filter_by(firm_id=fkm.id, name="Ball").one().stock_quantity == 2
    # Answered once: a second answer is refused, and a re-entry's exit doesn't ask again.
    assert answer(client, staff, ticket["checkinId"], returnGift=False).status_code == 409
    assert scan(client, staff, ticket["qrPayload"], direction="in")["result"] == "reentry"
    assert scan(client, staff, ticket["qrPayload"], direction="out")["giftQuestion"] is None


def test_no_gift_is_recorded_as_no(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    scan(client, staff, ticket["qrPayload"], direction="out")
    assert answer(client, staff, ticket["checkinId"], returnGift=False).status_code == 200
    assert visit(ticket["checkinId"]).return_gift is False


def test_a_gift_not_on_the_shelf_is_refused(client, staff, fkm, monkeypatch):
    # Free gifts at exit are switched off (sold at the till instead); the
    # code is kept, so it is still tested with the switch on.
    monkeypatch.setattr(gate_service, "FREE_RETURN_GIFTS", True)
    stock_gifts("Ball", stock=1)
    GiftOption.query.filter_by(firm_id=fkm.id, name="Ball").update({"stock_quantity": 0})
    db.session.commit()
    ticket = entered(client, staff, fkm)
    out = scan(client, staff, ticket["qrPayload"], direction="out")
    assert "Ball" not in out["giftQuestion"]["options"]
    assert answer(client, staff, ticket["checkinId"], returnGift=True, returnGiftName="Ball").status_code == 400


def test_the_gate_answers_only_for_gate_visits_that_are_checked_out(client, staff, fkm):
    ticket = entered(client, staff, fkm)
    # Still inside: nothing to answer yet.
    assert answer(client, staff, ticket["checkinId"], returnGift=False).status_code == 409
    # A gift must be named.
    scan(client, staff, ticket["qrPayload"], direction="out")
    assert answer(client, staff, ticket["checkinId"], returnGift=True).status_code == 400
    assert answer(client, staff, 999999, returnGift=False).status_code == 404
