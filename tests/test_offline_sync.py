"""Offline mode, server side: POST /api/sync/action, GET /api/sync/bootstrap
and session renewal (OFFLINE-MODE-PLAN.md, "Server changes" and "Billing rules
for offline actions"; the contract is docs/OFFLINE_SYNC_API.md).

Zone prices are the model defaults: 30 min 250, 60 min 300, extension 50,
socks 30 a pair.
"""
import uuid
from datetime import datetime, timedelta

import jwt
import pytest

from app.blueprints import sync as sync_module
from app.extensions import db
from app.models import (
    AuthToken,
    CheckinSession,
    Child,
    ClientAction,
    Customer,
    GiftOption,
    Invoice,
    PackagePurchase,
)
from app.services.defaults import get_or_create_system_config
from conftest import headers, login, make_family, make_user


# ---------------------------------------------------------------- helpers


@pytest.fixture
def staff(client, firms):
    make_user("staff@x.in", "staff", firms[0].id, name="Desk")
    return headers(login(client, "staff@x.in"))


@pytest.fixture
def manager(client, firms):
    make_user("mgr@x.in", "manager", firms[0].id, name="Boss")
    return headers(login(client, "mgr@x.in"))


def uid():
    return str(uuid.uuid4())


def iso(dt):
    return dt.isoformat() + "Z"


def ago(**kwargs):
    return datetime.utcnow().replace(microsecond=0) - timedelta(**kwargs)


def act(client, auth, action_type, payload, *, offline=True, at=None, client_id=None,
        device="phone-1", expect=None):
    body = {
        "clientId": client_id or uid(),
        "type": action_type,
        "happenedAt": iso(at or ago(seconds=1)),
        "offline": offline,
        "payload": payload,
    }
    hdrs = dict(auth)
    if device:
        hdrs["X-Device-Id"] = device
    response = client.post("/api/sync/action", json=body, headers=hdrs)
    if expect is not None:
        assert response.status_code == expect, response.get_json()
    return response


def checkin_payload(customer, kids, minutes=60, fees=None, package_minutes=None, socks=0,
                    socks_amount=None, use_package=False, total=None, payment="cash"):
    """kids: list of (child, visitClientId)."""
    fees = fees if fees is not None else [300 if minutes == 60 else 250] * len(kids)
    package_minutes = package_minutes or [0] * len(kids)
    socks_amount = socks_amount if socks_amount is not None else 30 * socks
    per_kid = [
        {"visitClientId": v, "fee": f, "packageMinutes": m}
        for (_, v), f, m in zip(kids, fees, package_minutes)
    ]
    return {
        "customerId": customer.id,
        "kids": [{"childId": c.id, "visitClientId": v} for c, v in kids],
        "plannedDuration": minutes,
        "paymentMethod": payment,
        "socksQuantity": socks,
        "usePackage": use_package,
        "collected": {
            "total": total if total is not None else sum(fees) + socks_amount,
            "perKid": per_kid,
            "socksAmount": socks_amount,
        },
    }


def visit(vcid):
    db.session.expire_all()
    return CheckinSession.query.filter_by(client_id=vcid).one()


def give_package(customer, child, firm_id, hours=1, used=0, expires_at=None, number="PKG-T-1",
                 purchased_at=None):
    purchase = PackagePurchase(
        firm_id=firm_id, purchase_number=number, customer_id=customer.id,
        customer_name="Parent", customer_phone=customer.phone, plan_name="Pass",
        hours=hours, price_paid=0, child_id=child.id, child_name=child.name,
        minutes_used=used, expires_at=expires_at or datetime.utcnow() + timedelta(days=30),
        purchased_at=purchased_at or ago(days=10),
    )
    db.session.add(purchase)
    db.session.commit()
    return purchase


def minutes_used(purchase_id):
    db.session.expire_all()
    return db.session.get(PackagePurchase, purchase_id).minutes_used


def checked_in(client, auth, phone="9800000001", minutes=30, at=None, offline=True, kid="Aarav"):
    customer, child = make_family(phone, kid_name=kid)
    vcid = uid()
    act(client, auth, "checkin", checkin_payload(customer, [(child, vcid)], minutes=minutes),
        at=at or ago(minutes=5), offline=offline, expect=201)
    return customer, child, vcid


# ---------------------------------------------------------------- check-in


def test_online_checkin_is_priced_by_the_server_and_keeps_the_app_ids(client, staff):
    customer, child = make_family("9800000001")
    vcid, at = uid(), ago(seconds=5)
    response = act(client, staff, "checkin", checkin_payload(customer, [(child, vcid)]),
                   offline=False, at=at, expect=201)

    body = response.get_json()
    assert body["replayed"] is False
    assert body["visits"] == [{"visitClientId": vcid, "checkinId": body["checkins"][0]["id"], "childId": child.id}]
    session = body["checkins"][0]
    assert session["paidAmount"] == 300
    assert session["clientId"] == vcid
    assert session["offline"] is False
    assert session["syncedAt"] is None
    assert session["checkInTime"] == iso(at)
    assert visit(vcid).device_id == "phone-1"


def test_online_checkin_with_a_total_that_no_longer_holds_writes_nothing(client, staff, firms):
    customer, child = make_family("9800000001")
    get_or_create_system_config(firms[0].id).plan_60_price = 350
    db.session.commit()
    response = act(client, staff, "checkin",
                   checkin_payload(customer, [(child, uid())]), offline=False, expect=409)

    body = response.get_json()
    assert body["code"] == "AMOUNT_CHANGED"
    assert body["chargedAmount"] == 350
    assert body["retryable"] is False
    assert CheckinSession.query.count() == 0
    assert ClientAction.query.count() == 0


def test_offline_checkin_records_what_was_collected_and_flags_the_difference(client, staff, firms):
    config = get_or_create_system_config(firms[0].id)
    config.plan_60_price = 350
    config.socks_price = 40
    config.socks_stock = 10
    db.session.commit()
    customer, child = make_family("9800000001")
    vcid, at = uid(), ago(minutes=40)

    response = act(client, staff, "checkin",
                   checkin_payload(customer, [(child, vcid)], socks=2, socks_amount=60),
                   at=at, expect=201)

    body = response.get_json()
    row = visit(vcid)
    assert float(row.base_amount) == 300
    assert float(row.socks_amount) == 60
    assert float(row.paid_amount) == 360
    assert row.check_in_time == at
    assert row.offline is True
    assert row.synced_at is not None and row.synced_at > at
    assert "Price differed for Aarav: server ₹350, collected ₹300" in row.sync_note
    assert "Socks price differed: server ₹80, collected ₹60" in row.sync_note
    assert len(body["flags"]) == 2
    assert body["checkins"][0]["syncNote"] == row.sync_note
    # Stock moves exactly as on the ordinary check-in.
    db.session.expire_all()
    assert get_or_create_system_config(firms[0].id).socks_stock == 8


def test_bill_numbers_are_minted_at_sync_time(client, staff):
    customer, child = make_family("9800000001")
    vcid = uid()
    before = int(datetime.utcnow().timestamp() * 1000)
    act(client, staff, "checkin", checkin_payload(customer, [(child, vcid)]), at=ago(hours=5), expect=201)
    stamp = int(visit(vcid).bill_number.rsplit("-", 1)[1])
    assert stamp >= before - 1000


def test_two_kids_offline_each_get_their_own_visit_and_socks_land_once(client, staff):
    customer, first = make_family("9800000001")
    second = Child(parent_id=customer.id, name="Diya", gender="Female")
    db.session.add(second)
    db.session.commit()
    a, b = uid(), uid()
    act(client, staff, "checkin",
        checkin_payload(customer, [(first, a), (second, b)], socks=1), expect=201)
    assert visit(a).socks_quantity == 1 and visit(b).socks_quantity == 0
    assert float(visit(a).paid_amount) == 330 and float(visit(b).paid_amount) == 300


def test_offline_checkin_must_describe_the_money(client, staff):
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    payload["collected"]["total"] = 999
    assert act(client, staff, "checkin", payload, expect=400).get_json()["code"] == "INVALID_REQUEST"
    del payload["collected"]
    act(client, staff, "checkin", payload, expect=400)
    assert CheckinSession.query.count() == 0


# ---------------------------------------------------------------- idempotency


def test_a_repeat_returns_the_first_result_and_does_nothing(client, staff, firms):
    get_or_create_system_config(firms[0].id).socks_stock = 10
    db.session.commit()
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())], socks=1)
    client_id = uid()

    first = act(client, staff, "checkin", payload, client_id=client_id, expect=201)
    second = act(client, staff, "checkin", payload, client_id=client_id, expect=201)

    assert second.get_json()["replayed"] is True
    assert second.get_json()["checkins"] == first.get_json()["checkins"]
    assert CheckinSession.query.count() == 1
    assert ClientAction.query.count() == 1
    db.session.expire_all()
    assert get_or_create_system_config(firms[0].id).socks_stock == 9


def test_every_later_action_is_idempotent(client, staff, firms):
    db.session.add(GiftOption(firm_id=firms[0].id, name="Balloon", stock_quantity=5))
    db.session.commit()
    _, _, vcid = checked_in(client, staff)
    steps = [
        ("add_socks", {"visitClientId": vcid, "quantity": 1, "collected": {"amount": 30}}),
        ("extend", {"visitClientId": vcid, "paymentMethod": "cash", "collected": {"amount": 50}}),
        ("checkout", {"visitClientId": vcid, "returnGift": True, "returnGiftName": "Balloon"}),
        ("change_gift", {"visitClientId": vcid, "returnGift": False}),
    ]
    for action_type, payload in steps:
        client_id = uid()
        first = act(client, staff, action_type, payload, client_id=client_id, expect=200)
        again = act(client, staff, action_type, payload, client_id=client_id, expect=200)
        assert again.get_json()["replayed"] is True
        assert again.get_json()["checkin"] == first.get_json()["checkin"]

    row = visit(vcid)
    assert row.socks_quantity == 1
    assert float(row.extension_amount) == 50
    assert float(row.paid_amount) == 250 + 30 + 50
    assert Invoice.query.count() == 1
    assert row.return_gift is False
    db.session.expire_all()
    # Given once, then taken back once.
    assert GiftOption.query.one().stock_quantity == 5


def test_a_client_id_cannot_be_reused_for_another_action(client, staff):
    _, _, vcid = checked_in(client, staff)
    client_id = uid()
    act(client, staff, "add_socks", {"visitClientId": vcid, "quantity": 1, "collected": {"amount": 30}},
        client_id=client_id, expect=200)
    response = act(client, staff, "checkout", {"visitClientId": vcid}, client_id=client_id, expect=409)
    assert response.get_json()["code"] == "CLIENT_ID_REUSED"


def test_a_visit_client_id_cannot_be_used_twice(client, staff):
    customer, child = make_family("9800000001")
    _, other = make_family("9800000002", kid_name="Kabir")
    vcid = uid()
    act(client, staff, "checkin", checkin_payload(customer, [(child, vcid)]), expect=201)
    other_customer = db.session.get(Customer, other.parent_id)
    response = act(client, staff, "checkin", checkin_payload(other_customer, [(other, vcid)]), expect=409)
    assert response.get_json()["code"] == "VISIT_CLIENT_ID_REUSED"


def test_a_race_lost_before_the_insert_answers_with_the_winner(client, staff, monkeypatch):
    """The second worker's look-up misses (the first had not committed yet),
    then the first commits and the second sees its own kid "already inside":
    it answers with the winner's result, not the refusal."""
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    client_id = uid()
    first = act(client, staff, "checkin", payload, client_id=client_id, expect=201)

    real = sync_module._find_action
    calls = {"n": 0}

    def late_lookup(cid):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(cid)

    monkeypatch.setattr(sync_module, "_find_action", late_lookup)
    second = act(client, staff, "checkin", payload, client_id=client_id, expect=201)

    assert second.get_json()["replayed"] is True
    assert second.get_json()["checkins"] == first.get_json()["checkins"]
    assert CheckinSession.query.count() == 1
    assert ClientAction.query.count() == 1


def test_two_workers_racing_on_one_client_id_land_one_action(client, staff, monkeypatch):
    """Both workers pass every check; the second one's insert into
    client_actions hits the unique index, its whole transaction rolls back
    and it answers with the winner's stored result."""
    from app.services import visits as visits_module

    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    client_id = uid()
    first = act(client, staff, "checkin", payload, client_id=client_id, expect=201)

    real = sync_module._find_action
    calls = {"n": 0}

    def late_lookup(cid):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(cid)

    monkeypatch.setattr(sync_module, "_find_action", late_lookup)
    monkeypatch.setattr(visits_module, "open_session_error", lambda child, firm: None)
    monkeypatch.setattr(sync_module, "_check_visit_client_ids_free", lambda ids: None)
    second = act(client, staff, "checkin", payload, client_id=client_id, expect=201)

    assert calls["n"] == 2  # the pre-check, then on_conflict after the IntegrityError
    assert second.get_json()["replayed"] is True
    assert second.get_json()["checkins"] == first.get_json()["checkins"]
    assert CheckinSession.query.count() == 1
    assert ClientAction.query.count() == 1


def test_a_race_whose_winner_cannot_be_read_yet_asks_the_app_to_retry(client, staff, monkeypatch):
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    client_id = uid()
    act(client, staff, "checkin", payload, client_id=client_id, expect=201)

    from app.services import visits as visits_module

    monkeypatch.setattr(sync_module, "_find_action", lambda cid: None)
    monkeypatch.setattr(visits_module, "open_session_error", lambda child, firm: None)
    monkeypatch.setattr(sync_module, "_check_visit_client_ids_free", lambda ids: None)
    response = act(client, staff, "checkin", payload, client_id=client_id, expect=409)

    assert response.get_json()["code"] == "IN_PROGRESS"
    assert response.get_json()["retryable"] is True
    assert CheckinSession.query.count() == 1


def test_a_refused_action_is_judged_again_when_repeated(client, staff):
    _, child, vcid = checked_in(client, staff)
    customer = db.session.get(Customer, child.parent_id)
    client_id = uid()
    payload = checkin_payload(customer, [(child, uid())])
    act(client, staff, "checkin", payload, client_id=client_id, expect=409)
    act(client, staff, "checkout", {"visitClientId": vcid}, expect=200)
    act(client, staff, "checkin", payload, client_id=client_id, expect=201)


# ---------------------------------------------------------------- ordering and times


def test_an_action_on_a_visit_the_server_never_accepted_is_refused(client, staff):
    for action_type, payload in (
        ("add_socks", {"visitClientId": uid(), "quantity": 1, "collected": {"amount": 30}}),
        ("extend", {"visitClientId": uid(), "paymentMethod": "cash", "collected": {"amount": 50}}),
        ("checkout", {"visitClientId": uid()}),
        ("change_gift", {"visitClientId": uid(), "returnGift": False}),
    ):
        response = act(client, staff, action_type, payload, expect=409)
        assert response.get_json()["code"] == "DEPENDENCY_NOT_ACCEPTED"


def test_change_gift_before_the_checkout_is_refused_then_accepted_after(client, staff):
    _, _, vcid = checked_in(client, staff)
    early = act(client, staff, "change_gift", {"visitClientId": vcid, "returnGift": False}, expect=409)
    assert early.get_json()["code"] == "NOT_CHECKED_OUT"
    act(client, staff, "checkout", {"visitClientId": vcid}, expect=200)
    act(client, staff, "change_gift", {"visitClientId": vcid, "returnGift": False}, expect=200)


def test_later_actions_also_find_a_visit_by_its_server_id(client, staff):
    customer, child = make_family("9800000001")
    made = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash",
    }, headers=staff).get_json()[0]
    response = act(client, staff, "checkout", {"checkinId": made["id"]}, expect=200)
    assert response.get_json()["checkin"]["status"] == "checked_out"
    missing = act(client, staff, "checkout", {"checkinId": 999999}, expect=404)
    assert missing.get_json()["code"] == "VISIT_NOT_FOUND"


def test_happened_at_is_required_and_not_in_the_future(client, staff):
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    future = act(client, staff, "checkin", payload, at=datetime.utcnow() + timedelta(minutes=5), expect=400)
    assert future.get_json()["code"] == "HAPPENED_IN_FUTURE"
    # A little ahead is a phone clock, not a problem.
    act(client, staff, "checkin", payload, at=datetime.utcnow() + timedelta(seconds=60), expect=201)

    body = {"clientId": uid(), "type": "checkin", "offline": True, "payload": payload}
    assert client.post("/api/sync/action", json=body, headers=staff).status_code == 400
    body["happenedAt"] = "yesterday"
    assert client.post("/api/sync/action", json=body, headers=staff).status_code == 400
    body["happenedAt"] = iso(ago(minutes=1))
    body["clientId"] = "not-a-uuid"
    assert client.post("/api/sync/action", json=body, headers=staff).status_code == 400


def test_happened_at_with_an_offset_is_read_as_utc(client, staff):
    customer, child = make_family("9800000001")
    vcid = uid()
    at = ago(hours=1)
    payload = checkin_payload(customer, [(child, vcid)])
    body = {
        "clientId": uid(), "type": "checkin", "offline": True, "payload": payload,
        "happenedAt": (at + timedelta(hours=5, minutes=30)).isoformat() + "+05:30",
    }
    assert client.post("/api/sync/action", json=body, headers=staff).status_code == 201
    assert visit(vcid).check_in_time == at


def test_actions_before_the_check_in_are_refused(client, staff):
    _, _, vcid = checked_in(client, staff, at=ago(minutes=30))
    for action_type, payload in (
        ("checkout", {"visitClientId": vcid}),
        ("extend", {"visitClientId": vcid, "paymentMethod": "cash", "collected": {"amount": 50}}),
        ("add_socks", {"visitClientId": vcid, "quantity": 1, "collected": {"amount": 30}}),
    ):
        response = act(client, staff, action_type, payload, at=ago(minutes=45), expect=400)
        assert response.get_json()["code"] == "HAPPENED_BEFORE_CHECKIN"


def test_an_action_over_a_day_old_is_accepted_and_flagged(client, staff):
    customer, child = make_family("9800000001")
    vcid = uid()
    response = act(client, staff, "checkin", checkin_payload(customer, [(child, vcid)], minutes=30),
                   at=ago(hours=30), expect=201)
    assert "Check-in synced 30 hours after it happened" in response.get_json()["flags"]
    assert "synced 30 hours after" in visit(vcid).sync_note

    act(client, staff, "checkout", {"visitClientId": vcid}, at=ago(hours=29), expect=200)
    row = visit(vcid)
    assert "Check-out synced 29 hours after it happened" in row.sync_note
    assert row.check_out_time == ago(hours=29) or abs((row.check_out_time - ago(hours=29)).total_seconds()) < 5
    assert row.actual_duration == 60


# ---------------------------------------------------------------- add socks / extend / checkout / gift


def test_offline_add_socks_records_the_collected_amount(client, staff, firms):
    get_or_create_system_config(firms[0].id).socks_stock = 10
    db.session.commit()
    _, _, vcid = checked_in(client, staff)
    response = act(client, staff, "add_socks",
                   {"visitClientId": vcid, "quantity": 2, "collected": {"amount": 50}}, expect=200)
    row = visit(vcid)
    assert row.socks_quantity == 2 and row.socks_added_after_checkin == 2
    assert float(row.socks_amount) == 50
    assert float(row.paid_amount) == 300
    assert "Socks price differed for Aarav: server ₹60, collected ₹50" in row.sync_note
    assert response.get_json()["flags"] == ["Socks price differed for Aarav: server ₹60, collected ₹50"]
    db.session.expire_all()
    assert get_or_create_system_config(firms[0].id).socks_stock == 8


def test_online_add_socks_refuses_a_stale_amount(client, staff):
    _, _, vcid = checked_in(client, staff, offline=False)
    response = act(client, staff, "add_socks",
                   {"visitClientId": vcid, "quantity": 1, "collected": {"amount": 20}},
                   offline=False, expect=409)
    assert response.get_json()["chargedAmount"] == 30
    assert visit(vcid).socks_quantity == 0


def test_offline_extend_uses_the_time_it_happened_for_the_cutoff(client, staff):
    _, _, vcid = checked_in(client, staff, at=ago(hours=3))
    act(client, staff, "extend", {"visitClientId": vcid, "paymentMethod": "upi", "collected": {"amount": 50}},
        at=ago(hours=3) + timedelta(minutes=25), expect=200)
    row = visit(vcid)
    assert row.planned_duration == 60 and row.extended
    assert float(row.extension_amount) == 50 and row.extension_payment_method == "upi"
    assert float(row.paid_amount) == 300
    assert row.sync_note is None


def test_extend_long_after_check_in_is_accepted_with_the_new_features(client, staff):
    _, _, vcid = checked_in(client, staff, at=ago(hours=3))
    act(client, staff, "extend", {"visitClientId": vcid, "paymentMethod": "cash", "collected": {"amount": 50}},
        at=ago(hours=3) + timedelta(minutes=73), expect=200)
    row = visit(vcid)
    assert row.planned_duration == 60 and row.extended


def test_offline_extend_records_a_changed_fee(client, staff, firms):
    _, _, vcid = checked_in(client, staff)
    get_or_create_system_config(firms[0].id).extension_price = 70
    db.session.commit()
    act(client, staff, "extend", {"visitClientId": vcid, "paymentMethod": "cash", "collected": {"amount": 50}},
        expect=200)
    row = visit(vcid)
    assert float(row.extension_amount) == 50
    assert "Extension price differed for Aarav: server ₹70, collected ₹50" in row.sync_note


def test_online_extend_refuses_a_stale_fee(client, staff, firms):
    _, _, vcid = checked_in(client, staff, offline=False)
    get_or_create_system_config(firms[0].id).extension_price = 70
    db.session.commit()
    response = act(client, staff, "extend",
                   {"visitClientId": vcid, "paymentMethod": "cash", "collected": {"amount": 50}},
                   offline=False, expect=409)
    assert response.get_json()["code"] == "AMOUNT_CHANGED"
    assert response.get_json()["chargedAmount"] == 70
    assert not visit(vcid).extended


def test_offline_checkout_bills_at_the_time_it_happened_and_moves_gift_stock(client, staff, firms):
    db.session.add(GiftOption(firm_id=firms[0].id, name="Balloon", stock_quantity=5))
    db.session.commit()
    _, _, vcid = checked_in(client, staff, minutes=60, at=ago(hours=2))
    out_at = ago(hours=1)
    response = act(client, staff, "checkout",
                   {"visitClientId": vcid, "returnGift": True, "returnGiftName": "balloon"},
                   at=out_at, expect=200)

    session = response.get_json()["checkin"]
    assert session["status"] == "checked_out"
    assert session["checkOutTime"] == iso(out_at)
    assert session["actualDuration"] == 60
    assert session["totalAmount"] == 300
    assert session["offline"] is True
    invoice = Invoice.query.one()
    assert invoice.date == out_at.strftime("%Y-%m-%d")
    assert float(invoice.amount) == 300
    db.session.expire_all()
    assert GiftOption.query.one().stock_quantity == 4


def test_offline_change_gift_moves_stock_like_the_portal(client, staff, firms):
    db.session.add_all([
        GiftOption(firm_id=firms[0].id, name="Balloon", stock_quantity=5),
        GiftOption(firm_id=firms[0].id, name="Car", stock_quantity=5),
    ])
    db.session.commit()
    _, _, vcid = checked_in(client, staff)
    act(client, staff, "checkout", {"visitClientId": vcid, "returnGift": True, "returnGiftName": "Balloon"},
        expect=200)
    act(client, staff, "change_gift", {"visitClientId": vcid, "returnGift": True, "returnGiftName": "Car"},
        expect=200)
    db.session.expire_all()
    stock = {g.name: g.stock_quantity for g in GiftOption.query.all()}
    assert stock == {"Balloon": 5, "Car": 4}
    assert visit(vcid).return_gift_name == "Car"
    bad = act(client, staff, "change_gift", {"visitClientId": vcid, "returnGift": True, "returnGiftName": ""},
              expect=400)
    assert bad.get_json()["code"] == "INVALID_REQUEST"


# ---------------------------------------------------------------- packages


def test_an_offline_package_visit_spends_at_the_time_it_happened(client, staff, firms):
    customer, child = make_family("9800000001")
    # Expired an hour ago -- after the visit, three hours ago.
    purchase = give_package(customer, child, firms[0].id, hours=2, expires_at=ago(hours=1))
    vcid = uid()
    response = act(client, staff, "checkin",
                   checkin_payload(customer, [(child, vcid)], fees=[0], package_minutes=[60], use_package=True),
                   at=ago(hours=3), expect=201)
    row = visit(vcid)
    assert row.package_minutes == 60 and row.package_shortfall_minutes == 0
    assert row.package_purchase_id == purchase.id
    assert float(row.paid_amount) == 0
    assert response.get_json()["flags"] == []
    assert minutes_used(purchase.id) == 60


def test_a_package_spent_on_another_phone_keeps_the_visit_and_flags_a_shortfall(client, staff, manager, firms):
    customer, child = make_family("9800000001")
    purchase = give_package(customer, child, firms[0].id, hours=1)
    # The other phone, online: half an hour of the hour.
    other = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30,
        "paymentMethod": "cash", "usePackage": True,
    }, headers=staff)
    assert other.status_code == 201
    client.patch(f"/api/checkins/{other.get_json()[0]['id']}", json={}, headers=staff)
    assert minutes_used(purchase.id) == 30

    vcid = uid()
    response = act(client, staff, "checkin",
                   checkin_payload(customer, [(child, vcid)], fees=[0], package_minutes=[60], use_package=True),
                   at=ago(hours=2), expect=201)

    row = visit(vcid)
    assert float(row.paid_amount) == 0
    assert row.package_minutes == 30
    assert row.package_shortfall_minutes == 30
    assert "Package shortfall: 0.5 hours for Aarav" in row.sync_note
    assert response.get_json()["checkins"][0]["packageShortfallMinutes"] == 30
    assert minutes_used(purchase.id) == 60

    # Cancelling gives back only what was really spent.
    cancelled = client.post(f"/api/checkins/{row.id}/cancel", json={"reason": "Test", "refundAmount": 0},
                            headers=manager)
    assert cancelled.status_code == 200, cancelled.get_json()
    assert minutes_used(purchase.id) == 30


def test_a_package_used_up_entirely_spends_nothing_and_flags_it_all(client, staff, firms):
    customer, child = make_family("9800000001")
    purchase = give_package(customer, child, firms[0].id, hours=1, used=60)
    vcid = uid()
    act(client, staff, "checkin",
        checkin_payload(customer, [(child, vcid)], fees=[0], package_minutes=[60], use_package=True),
        expect=201)
    row = visit(vcid)
    assert row.package_minutes == 0 and row.package_purchase_id is None
    assert row.package_shortfall_minutes == 60
    assert "Package shortfall: 1 hour" in row.sync_note
    assert minutes_used(purchase.id) == 60


def test_an_offline_extension_from_the_package(client, staff, firms):
    customer, child = make_family("9800000001")
    purchase = give_package(customer, child, firms[0].id, hours=1)
    vcid = uid()
    act(client, staff, "checkin",
        checkin_payload(customer, [(child, vcid)], minutes=30, fees=[0], package_minutes=[30], use_package=True),
        expect=201)
    act(client, staff, "extend", {"visitClientId": vcid, "usePackage": True, "collected": {"amount": 0}}, expect=200)
    row = visit(vcid)
    assert row.package_minutes == 60 and row.extended
    assert float(row.extension_amount) == 0 and row.extension_payment_method is None
    assert minutes_used(purchase.id) == 60
    assert row.sync_note is None


def test_an_offline_extension_the_package_no_longer_covers_is_flagged(client, staff, firms):
    customer, child = make_family("9800000001")
    purchase = give_package(customer, child, firms[0].id, hours=1)
    vcid = uid()
    act(client, staff, "checkin",
        checkin_payload(customer, [(child, vcid)], minutes=30, fees=[0], package_minutes=[30], use_package=True),
        expect=201)
    # The last half hour goes on another phone.
    purchase = db.session.get(PackagePurchase, purchase.id)
    purchase.minutes_used = 60
    db.session.commit()

    response = act(client, staff, "extend",
                   {"visitClientId": vcid, "usePackage": True, "collected": {"amount": 0}}, expect=200)
    row = visit(vcid)
    assert row.extended and row.package_minutes == 30
    assert row.package_shortfall_minutes == 30
    assert float(row.paid_amount) == 0
    assert "Package shortfall: 0.5 hours on the extension" in response.get_json()["flags"][0]


def test_online_package_checkin_quote_is_strict(client, staff, firms):
    customer, child = make_family("9800000001")
    give_package(customer, child, firms[0].id, hours=1, used=30)
    payload = checkin_payload(customer, [(child, uid())], fees=[0], package_minutes=[60], use_package=True)
    response = act(client, staff, "checkin", payload, offline=False, expect=409)
    # 30 of the 60 minutes covered: the rest costs the extension fee.
    assert response.get_json()["chargedAmount"] == 50


# ---------------------------------------------------------------- new families


def new_family_payload(phone, kids, existing=None, minutes=60, name="Riya Shah"):
    """kids: list of (name, dob, gender, visitClientId or None, localId)."""
    checked = [k for k in kids if k[3]]
    return {
        "customer": {"name": name, "phone": phone},
        "newKids": [
            {"name": n, "dob": d, "gender": g, "visitClientId": v, "localId": local}
            for n, d, g, v, local in kids
        ],
        "existingKids": existing or [],
        "plannedDuration": minutes,
        "paymentMethod": "cash",
        "socksQuantity": 0,
        "usePackage": False,
        "collected": {
            "total": 300 * (len(checked) + len(existing or [])),
            "perKid": [{"visitClientId": k[3], "fee": 300, "packageMinutes": 0} for k in checked]
            + [{"visitClientId": e["visitClientId"], "fee": 300, "packageMinutes": 0} for e in existing or []],
            "socksAmount": 0,
        },
    }


def test_a_new_family_is_registered_and_checked_in_in_one_go(client, staff):
    a = uid()
    payload = new_family_payload("9811111111", [
        ("Ira", "12/04/2019", "Female", a, "local-1"),
        ("Vir", "2021-01-05", "Male", None, "local-2"),
    ])
    response = act(client, staff, "register_and_checkin", payload, expect=201)

    body = response.get_json()
    assert body["customerCreated"] is True
    customer = Customer.query.filter_by(phone="9811111111").one()
    assert body["customerId"] == customer.id and customer.name == "Riya Shah"
    kids = {c.name: c for c in Child.query.filter_by(parent_id=customer.id).all()}
    assert set(kids) == {"Ira", "Vir"}
    assert body["newKids"] == [
        {"localId": "local-1", "visitClientId": a, "childId": kids["Ira"].id, "name": "Ira", "created": True},
        {"localId": "local-2", "visitClientId": None, "childId": kids["Vir"].id, "name": "Vir", "created": True},
    ]
    assert [v["childId"] for v in body["visits"]] == [kids["Ira"].id]
    assert visit(a).customer_id == customer.id


def test_a_family_registered_on_two_phones_is_found_by_phone(client, staff):
    first = new_family_payload("9811111111", [("Ira", "12/04/2019", "Female", uid(), "p1")])
    act(client, staff, "register_and_checkin", first, expect=201)
    ira = Child.query.filter_by(name="Ira").one()
    act(client, staff, "checkout", {"checkinId": CheckinSession.query.one().id}, expect=200)

    second = new_family_payload("9811111111", [
        ("Ira", "2019-04-12", "Female", uid(), "p2"),
        ("Kabir", "01/01/2020", "Male", uid(), "p3"),
    ])
    body = act(client, staff, "register_and_checkin", second, expect=201).get_json()

    assert body["customerCreated"] is False
    assert Customer.query.count() == 1
    assert body["newKids"][0]["childId"] == ira.id and body["newKids"][0]["created"] is False
    assert body["newKids"][1]["created"] is True
    assert Child.query.count() == 2


def test_a_new_kid_for_a_known_family_with_existing_kids(client, staff):
    customer, child = make_family("9800000001")
    existing_vcid, new_vcid = uid(), uid()
    payload = new_family_payload("ignored", [("Mira", "05/05/2020", "Female", new_vcid, "n1")],
                                 existing=[{"childId": child.id, "visitClientId": existing_vcid}])
    payload["customer"] = {"existingId": customer.id}
    body = act(client, staff, "register_and_checkin", payload, expect=201).get_json()
    assert body["customerId"] == customer.id
    assert {v["visitClientId"] for v in body["visits"]} == {existing_vcid, new_vcid}
    assert visit(existing_vcid).child_id == child.id


def test_new_family_validation_matches_the_registration_screens(client, staff):
    bad_phone = new_family_payload("1234567890", [("Ira", "12/04/2019", "Female", uid(), "x")])
    assert act(client, staff, "register_and_checkin", bad_phone, expect=400).get_json()["error"].startswith(
        "Please enter a valid 10-digit mobile number")
    bad_dob = new_family_payload("9811111111", [("Ira", "31/02/2019", "Female", uid(), "x")])
    assert act(client, staff, "register_and_checkin", bad_dob, expect=400).get_json()["error"] == \
        "Please enter the date of birth as DD/MM/YYYY."
    bad_gender = new_family_payload("9811111111", [("Ira", "12/04/2019", "Other", uid(), "x")])
    act(client, staff, "register_and_checkin", bad_gender, expect=400)
    assert Customer.query.count() == 0


def test_a_failed_new_family_check_in_leaves_nothing_behind(client, staff):
    vcid = uid()
    act(client, staff, "register_and_checkin",
        new_family_payload("9811111111", [("Ira", "12/04/2019", "Female", vcid, "x")]), expect=201)
    # Same family, same kid, still inside: refused, and nothing new created.
    again = new_family_payload("9811111111", [
        ("Ira", "12/04/2019", "Female", uid(), "x"),
        ("Zoya", "12/04/2020", "Female", uid(), "y"),
    ])
    response = act(client, staff, "register_and_checkin", again, expect=409)
    assert response.get_json()["code"] == "KID_ALREADY_INSIDE"
    assert Child.query.count() == 1


# ---------------------------------------------------------------- conflicts


def test_a_kid_already_inside_is_refused(client, staff):
    customer, child, _ = checked_in(client, staff)
    response = act(client, staff, "checkin", checkin_payload(customer, [(child, uid())]), expect=409)
    body = response.get_json()
    assert body["code"] == "KID_ALREADY_INSIDE"
    assert body["error"] == "Aarav is already inside the play zone."
    assert body["checkinId"] == CheckinSession.query.one().id


def test_checkout_of_a_visit_cancelled_meanwhile_is_refused(client, staff, manager):
    _, _, vcid = checked_in(client, staff)
    row = visit(vcid)
    client.post(f"/api/checkins/{row.id}/cancel", json={"reason": "Left", "refundAmount": 0}, headers=manager)
    response = act(client, staff, "checkout", {"visitClientId": vcid}, expect=409)
    assert response.get_json()["code"] == "VISIT_CANCELLED"
    assert visit(vcid).status == "cancelled"
    assert Invoice.query.count() == 0


def test_a_second_checkout_from_another_phone_is_refused(client, staff):
    _, _, vcid = checked_in(client, staff)
    act(client, staff, "checkout", {"visitClientId": vcid}, expect=200)
    response = act(client, staff, "checkout", {"visitClientId": vcid}, device="phone-2", expect=409)
    assert response.get_json()["code"] == "ALREADY_CHECKED_OUT"
    assert Invoice.query.count() == 1


def test_another_zones_visit_is_not_reachable(client, staff, firms):
    _, _, vcid = checked_in(client, staff)
    make_user("other@x.in", "staff", firms[1].id)
    other = headers(login(client, "other@x.in"))
    response = act(client, other, "checkout", {"visitClientId": vcid}, expect=409)
    assert response.get_json()["code"] == "DEPENDENCY_NOT_ACCEPTED"


def test_device_id_is_limited(client, staff):
    customer, child = make_family("9800000001")
    act(client, staff, "checkin", checkin_payload(customer, [(child, uid())]), device="x" * 65, expect=400)


# ---------------------------------------------------------------- gating


@pytest.mark.new_features_off
def test_everything_is_off_where_the_new_features_are_off(client, staff):
    customer, child = make_family("9800000001")
    response = act(client, staff, "checkin", checkin_payload(customer, [(child, uid())]), expect=403)
    assert response.get_json()["code"] == "NOT_ENABLED"
    assert response.get_json()["retryable"] is True
    assert client.get("/api/sync/bootstrap", headers=staff).status_code == 403
    # The ordinary endpoints still work there, unchanged.
    plain = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 60, "paymentMethod": "cash",
    }, headers=staff)
    assert plain.status_code == 201


def test_sync_needs_a_login(client):
    assert client.post("/api/sync/action", json={}).status_code == 401
    assert client.get("/api/sync/bootstrap").status_code == 401


def test_a_super_admin_must_pick_a_zone_first(client, firms):
    make_user("owner@x.in", "super_admin", None)
    token = login(client, "owner@x.in")
    response = client.get("/api/sync/bootstrap", headers=headers(token))
    assert response.status_code == 400
    assert response.get_json()["code"] == "NO_FIRM_SELECTED"


# ---------------------------------------------------------------- old clients unchanged


def test_the_ordinary_endpoints_answer_as_before(client, staff):
    customer, child = make_family("9800000001")
    made = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash",
    }, headers=staff)
    assert made.status_code == 201
    session = made.get_json()[0]
    assert session["offline"] is False and session["syncNote"] is None and session["clientId"] is None
    again = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash",
    }, headers=staff)
    assert again.status_code == 409
    assert again.get_json() == {"error": "Aarav is already inside the play zone."}
    extend = client.patch(f"/api/checkins/{session['id']}/extend", json={"paymentMethod": "cash"}, headers=staff)
    assert extend.status_code == 200 and extend.get_json()["paidAmount"] == 300
    out = client.patch(f"/api/checkins/{session['id']}", json={"returnGift": False}, headers=staff)
    assert out.status_code == 200 and out.get_json()["totalAmount"] == 300
    twice = client.patch(f"/api/checkins/{session['id']}", json={}, headers=staff)
    assert twice.get_json() == {"error": "This session has already been checked out."}
    assert ClientAction.query.count() == 0


# ---------------------------------------------------------------- bootstrap


def test_bootstrap_has_everything_the_app_caches(client, staff, firms):
    db.session.add(GiftOption(firm_id=firms[0].id, name="Balloon", stock_quantity=3))
    db.session.add(GiftOption(firm_id=firms[0].id, name="Retired", stock_quantity=3, active=False))
    db.session.commit()
    regular, regular_kid, vcid = checked_in(client, staff)
    pkg_family, pkg_kid = make_family("9800000002", kid_name="Kabir")
    purchase = give_package(pkg_family, pkg_kid, firms[0].id, hours=2, used=30)
    old_family, old_kid = make_family("9800000003", kid_name="Old")
    old = CheckinSession(
        firm_id=firms[0].id, customer_id=old_family.id, child_id=old_kid.id, child_name="Old",
        parent_name="Parent", phone=old_family.phone, check_in_time=ago(days=100), planned_duration=30,
        base_amount=250, paid_amount=250, status="checked_out", bill_number="RCPT-OLD-1",
        check_out_time=ago(days=100),
    )
    db.session.add(old)
    elsewhere_family, elsewhere_kid = make_family("9800000004", kid_name="Far")
    db.session.add(CheckinSession(
        firm_id=firms[1].id, customer_id=elsewhere_family.id, child_id=elsewhere_kid.id, child_name="Far",
        parent_name="Parent", phone=elsewhere_family.phone, check_in_time=ago(days=1), planned_duration=30,
        base_amount=250, paid_amount=250, status="checked_out", bill_number="RCPT-FAR-1",
    ))
    db.session.commit()

    response = client.get("/api/sync/bootstrap", headers=staff)
    assert response.status_code == 200
    body = response.get_json()

    assert set(body) >= {"serverTime", "firm", "systemConfig", "gifts", "families", "visits", "packageBalances"}
    assert body["firm"]["id"] == firms[0].id
    assert body["systemConfig"]["plan60Price"] == 300
    assert body["systemConfig"]["extensionPrice"] == 50
    assert body["systemConfig"]["socksPrice"] == 30
    assert [g["name"] for g in body["gifts"]] == ["Balloon"]
    phones = {f["phone"]: f for f in body["families"]}
    assert set(phones) == {"9800000001", "9800000002"}
    assert phones["9800000001"]["kids"] == [
        {"id": regular_kid.id, "name": "Aarav", "dob": None, "gender": "Male"}
    ]
    assert [v["clientId"] for v in body["visits"]] == [vcid]
    balances = client.get(f"/api/packages/balances?childIds={pkg_kid.id}", headers=staff).get_json()
    assert body["packageBalances"] == balances
    assert balances[0]["purchaseId"] == purchase.id and balances[0]["minutesLeft"] == 90


# ---------------------------------------------------------------- session renewal


def _token_near_expiry(app, token, days_left):
    payload = jwt.decode(token, app.config["JWT_SECRET_KEY"], algorithms=["HS256"])
    payload["exp"] = datetime.utcnow() + timedelta(days=days_left)
    return jwt.encode(payload, app.config["JWT_SECRET_KEY"], algorithm="HS256"), payload["jti"]


def test_a_token_near_its_ceiling_is_renewed_for_the_same_login(client, app, firms):
    make_user("staff@x.in", "staff", firms[0].id)
    fresh = login(client, "staff@x.in")
    assert "X-Renewed-Token" not in client.get("/api/auth/me", headers=headers(fresh)).headers

    old, jti = _token_near_expiry(app, fresh, days_left=10)
    response = client.get("/api/auth/me", headers=headers(old))
    assert response.status_code == 200
    renewed = response.headers["X-Renewed-Token"]
    claims = jwt.decode(renewed, app.config["JWT_SECRET_KEY"], algorithms=["HS256"])
    assert claims["jti"] == jti
    assert datetime.utcfromtimestamp(claims["exp"]) > datetime.utcnow() + timedelta(days=360)
    assert AuthToken.query.count() == 1

    assert client.get("/api/checkins", headers=headers(renewed)).status_code == 200
    # Logging out with either ends both: it is one session.
    client.post("/api/auth/logout", headers=headers(renewed))
    assert client.get("/api/auth/me", headers=headers(old)).status_code == 401
    assert client.get("/api/auth/me", headers=headers(fresh)).status_code == 401


def test_a_revoked_session_is_not_renewed(client, app, firms):
    make_user("staff@x.in", "staff", firms[0].id)
    old, _ = _token_near_expiry(app, login(client, "staff@x.in"), days_left=5)
    client.post("/api/auth/logout", headers=headers(old))
    response = client.get("/api/auth/me", headers=headers(old))
    assert response.status_code == 401
    assert "X-Renewed-Token" not in response.headers


# ---------------------------------------------------------------- upgrade


def test_the_offline_columns_arrive_on_an_existing_database(tmp_path):
    """The live database gets these by ALTER on a table that already holds
    rows, plus the unique index on client_id; every existing visit reads as
    online and unflagged."""
    from sqlalchemy import inspect, text

    from app import create_app
    from conftest import make_config

    config = make_config(tmp_path / "upgrade-offline.db")
    first = create_app(config)
    with first.app_context():
        from app.models import Firm

        customer, child = make_family("9800000001")
        firm_id = Firm.query.order_by(Firm.id).first().id
        db.session.add(CheckinSession(
            firm_id=firm_id, customer_id=customer.id, child_id=child.id, child_name="Aarav",
            parent_name="Parent", phone=customer.phone, planned_duration=30, base_amount=250,
            paid_amount=250, bill_number="RCPT-UP-1",
        ))
        db.session.commit()
        with db.engine.begin() as conn:
            conn.execute(text("DROP INDEX uq_checkins_client_id"))
            conn.execute(text("DROP INDEX ix_package_purchases_firm_child"))
            for column in ("client_id", "offline", "synced_at", "device_id", "sync_note",
                           "package_shortfall_minutes"):
                conn.execute(text(f"ALTER TABLE checkin_sessions DROP COLUMN {column}"))
            conn.execute(text("DROP TABLE client_actions"))
        db.session.remove()
        db.engine.dispose()

    upgraded = create_app(config)
    with upgraded.app_context():
        inspector = inspect(db.engine)
        columns = {c["name"] for c in inspector.get_columns("checkin_sessions")}
        assert {"client_id", "offline", "synced_at", "device_id", "sync_note",
                "package_shortfall_minutes"} <= columns
        indexes = {i["name"]: i for i in inspector.get_indexes("checkin_sessions")}
        assert indexes["uq_checkins_client_id"]["unique"]
        assert "client_actions" in inspector.get_table_names()
        package_indexes = {i["name"]: i for i in inspector.get_indexes("package_purchases")}
        assert package_indexes["ix_package_purchases_firm_child"]["column_names"] == ["firm_id", "child_id"]
        assert not package_indexes["ix_package_purchases_firm_child"]["unique"]
        row = CheckinSession.query.filter_by(bill_number="RCPT-UP-1").one().to_dict()
        assert row["offline"] is False and row["syncNote"] is None and row["packageShortfallMinutes"] == 0
        db.session.remove()
        db.engine.dispose()

    # And a third start is a no-op.
    again = create_app(config)
    with again.app_context():
        assert "uq_checkins_client_id" in {i["name"] for i in inspect(db.engine).get_indexes("checkin_sessions")}
        db.session.remove()
        db.engine.dispose()


# ---------------------------------------------------------------- review follow-ups


def test_a_kids_package_is_locked_by_its_own_id_only(app, firms, monkeypatch):
    """The locked read lists candidates without a lock, then locks the chosen
    row by primary key -- never a range over the zone's packages."""
    from app.services import packages

    customer, child = make_family("9800000001")
    later = give_package(customer, child, firms[0].id, hours=1, number="PKG-T-2",
                         expires_at=datetime.utcnow() + timedelta(days=20))
    first = give_package(customer, child, firms[0].id, hours=1, number="PKG-T-3",
                         expires_at=datetime.utcnow() + timedelta(days=5))
    locked = []
    real = packages._lock_by_id
    monkeypatch.setattr(packages, "_lock_by_id", lambda pid: locked.append(pid) or real(pid))

    assert packages.usable_package(firms[0].id, child.id, lock=True).id == first.id
    assert locked == [first.id]
    # Used up meanwhile (as another worker would): the next one is locked instead.
    db.session.get(PackagePurchase, first.id).minutes_used = 60
    db.session.commit()
    locked.clear()
    assert packages.usable_package(firms[0].id, child.id, lock=True).id == later.id
    assert locked == [later.id]
    assert packages.usable_package(firms[0].id, child.id).id == later.id


def test_happened_at_more_than_seven_days_ago_is_refused(client, staff):
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    old = act(client, staff, "checkin", payload, at=ago(days=7, minutes=5), expect=400)
    assert old.get_json()["code"] == "TOO_OLD"
    assert old.get_json()["retryable"] is False
    act(client, staff, "checkin", payload, at=ago(days=6, hours=23), expect=201)


def test_an_online_send_must_be_live(client, staff):
    customer, child = make_family("9800000001")
    vcid = uid()
    payload = checkin_payload(customer, [(child, vcid)])
    client_id = uid()
    late = act(client, staff, "checkin", payload, offline=False, at=ago(minutes=15),
               client_id=client_id, expect=400)
    assert late.get_json()["code"] == "NOT_LIVE"
    assert late.get_json()["retryable"] is False
    assert CheckinSession.query.count() == 0
    # The same action, resent as offline, is accepted.
    act(client, staff, "checkin", payload, offline=True, at=ago(minutes=15), client_id=client_id, expect=201)
    act(client, staff, "checkout", {"visitClientId": vcid}, offline=False, at=ago(minutes=9), expect=200)


def test_a_late_online_resend_of_an_accepted_action_is_still_replayed(client, staff):
    customer, child = make_family("9800000001")
    payload = checkin_payload(customer, [(child, uid())])
    client_id = uid()
    act(client, staff, "checkin", payload, offline=False, at=ago(minutes=1), client_id=client_id, expect=201)
    again = act(client, staff, "checkin", payload, offline=False, at=ago(minutes=30),
                client_id=client_id, expect=201)
    assert again.get_json()["replayed"] is True


def test_a_package_sold_after_the_visit_does_not_pay_for_it(client, staff, firms):
    customer, child = make_family("9800000001")
    purchase = give_package(customer, child, firms[0].id, hours=2, purchased_at=ago(hours=1))
    vcid = uid()
    act(client, staff, "checkin",
        checkin_payload(customer, [(child, vcid)], fees=[0], package_minutes=[60], use_package=True),
        at=ago(hours=3), expect=201)
    row = visit(vcid)
    assert row.package_minutes == 0 and row.package_shortfall_minutes == 60
    assert minutes_used(purchase.id) == 0


def test_an_offline_extension_ignores_a_package_sold_after_it(app, firms):
    from app.services import packages

    customer, child = make_family("9800000001")
    purchase = give_package(customer, child, firms[0].id, hours=2, purchased_at=ago(hours=1))
    assert packages.spend_block_from(purchase.id, ago(hours=2)) is False
    assert packages.spend_block_from(purchase.id, ago(minutes=30)) is True
    db.session.commit()
    assert minutes_used(purchase.id) == 30


def new_family_raw_phone(phone):
    payload = new_family_payload("9811111111", [("Ira", "12/04/2019", "Female", uid(), "x")])
    payload["customer"]["phone"] = phone
    return payload


def test_a_new_family_needs_a_real_phone_number(client, staff):
    # A legacy customer with no number must never be matched by a blank one.
    db.session.add(Customer(name="Legacy", phone="", email="", address=""))
    db.session.commit()
    for phone in ("", "   ", "98765"):
        response = act(client, staff, "register_and_checkin", new_family_raw_phone(phone), expect=400)
        assert response.get_json()["code"] == "INVALID_REQUEST"
        assert response.get_json()["error"].startswith("Please enter a valid 10-digit mobile number")
    del_phone = new_family_raw_phone("x")
    del del_phone["customer"]["phone"]
    act(client, staff, "register_and_checkin", del_phone, expect=400)
    assert CheckinSession.query.count() == 0
    assert Customer.query.count() == 1


def test_bootstrap_purges_old_client_actions_a_batch_at_a_time(client, staff, firms, monkeypatch):
    for days in (90, 80, 70, 1):
        db.session.add(ClientAction(firm_id=firms[0].id, client_id=uid(), action_type="checkin",
                                    status_code=201, response_json="{}", created_at=ago(days=days)))
    db.session.commit()
    monkeypatch.setattr(sync_module, "PURGE_BATCH", 2)

    assert client.get("/api/sync/bootstrap", headers=staff).status_code == 200
    db.session.expire_all()
    assert ClientAction.query.count() == 2
    assert client.get("/api/sync/bootstrap", headers=staff).status_code == 200
    db.session.expire_all()
    remaining = ClientAction.query.all()
    assert len(remaining) == 1 and remaining[0].created_at > ago(days=2)


def test_history_and_daily_summary_show_offline_and_flagged_visits(client, staff, manager, firms):
    _, _, online = checked_in(client, staff, phone="9800000002", kid="Kabir", offline=False)
    get_or_create_system_config(firms[0].id).plan_30_price = 280
    db.session.commit()
    _, _, flagged = checked_in(client, staff)  # collected 250, server 280: flagged
    get_or_create_system_config(firms[0].id).plan_30_price = 250
    db.session.commit()
    _, _, plain_offline = checked_in(client, staff, phone="9800000003", kid="Mira")
    for vcid in (flagged, online, plain_offline):
        act(client, staff, "checkout", {"visitClientId": vcid}, expect=200)

    invoices = {i["childName"]: i for i in client.get("/api/invoices", headers=manager).get_json()}
    assert invoices["Aarav"]["offline"] is True
    assert "Price differed" in invoices["Aarav"]["syncNote"]
    assert invoices["Aarav"]["syncedAt"].endswith("Z")
    assert invoices["Kabir"]["offline"] is True  # its checkout was offline
    assert invoices["Kabir"]["syncNote"] is None
    assert invoices["Mira"]["offline"] is True and invoices["Mira"]["syncNote"] is None

    summary = client.get("/api/dashboard/manager-summary", headers=manager).get_json()
    assert summary["offlineVisits"] == 3
    assert summary["flaggedVisits"] == 1


def test_an_ordinary_invoice_reads_as_online(client, staff, manager):
    customer, child = make_family("9800000001")
    made = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash",
    }, headers=staff).get_json()[0]
    client.patch(f"/api/checkins/{made['id']}", json={}, headers=staff)
    invoice = client.get("/api/invoices", headers=manager).get_json()[0]
    assert invoice["offline"] is False and invoice["syncNote"] is None and invoice["syncedAt"] is None
    summary = client.get("/api/dashboard/manager-summary", headers=manager).get_json()
    assert summary["offlineVisits"] == 0 and summary["flaggedVisits"] == 0


@pytest.mark.parametrize("path", ["/admin/today-checkins", "/admin/checked-out", "/admin/history"])
def test_the_portal_lists_can_filter_offline_and_flagged_visits(client, path):
    page = client.get(path).get_data(as_text=True)
    assert 'id="filterSync"' in page
    assert "applySyncFilter(" in page and "syncBadgesHtml(" in page and "syncNoteHtml(" in page


def test_the_daily_summary_has_the_offline_tile(client):
    page = client.get("/admin/daily-summary").get_data(as_text=True)
    assert 'id="statOfflineTile"' in page and "/admin/history?sync=1" in page
    assert "?v=20261102a" in page
    script = client.get("/static/js/admin.js").get_data(as_text=True)
    assert "function syncBadgesHtml(" in script and "function applySyncFilter(" in script
