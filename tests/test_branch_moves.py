"""The Super Admin's All Branches home: every branch's numbers, and moving
party bookings, stock and staff between branches. Everyone else stays in
their own branch."""
from app.extensions import db
from app.fm_models import (AuditLog, PartyAddon, PartyBooking, PartyPackage, PartyRoom, PartySlot, Payment, Product,
                            StockMovement)
from app.models import AdminUser, AuthToken
from tests.conftest import headers, login, make_user
from tests.test_fm_party import _day, _hold_body, setup  # noqa: F401


def _boss(client):
    make_user("boss@fm.in", "super_admin", None)
    return headers(login(client, "boss@fm.in"))


def _manager(client, firm, email="mgr@fm.in"):
    make_user(email, "manager", firm.id)
    return headers(login(client, email))


def _paid_booking(client, setup, manager, day=None):  # noqa: F811
    body = _hold_body(setup, day or _day(1), payment={"method": "card", "amount": 1000})
    r = client.post("/api/party/bookings", json=body, headers=manager)
    assert r.status_code in (200, 201), r.get_json()
    return r.get_json()


# ── Home ─────────────────────────────────────────────────────────────────

def test_admin_home_shows_every_branch_and_only_to_the_admin(client, firms):
    boss = _boss(client)
    data = client.get("/api/branches/summary", headers=boss).get_json()
    assert [b["id"] for b in data["branches"]] == [f.id for f in firms]
    first = data["branches"][0]
    for key in ("revenueToday", "inside", "upcomingParties", "openEnquiries", "leadsNotReplied", "team"):
        assert key in first
    manager = _manager(client, firms[0])
    for path in ("/api/branches/summary", "/api/branches/party-bookings", f"/api/branches/{firms[0].id}/stock"):
        assert client.get(path, headers=manager).status_code == 403, path
    assert client.post("/api/branches/stock-transfer", json={}, headers=manager).status_code == 403
    assert client.get("/admin/select-firm").status_code == 200


# ── Party bookings ───────────────────────────────────────────────────────

def test_admin_moves_a_paid_booking_to_another_branch(client, firms, setup):  # noqa: F811
    home, other = firms[0], firms[1]
    manager = _manager(client, home)
    booking = _paid_booking(client, setup, manager)
    boss = _boss(client)

    listed = client.get("/api/branches/party-bookings", headers=boss).get_json()
    assert booking["id"] in [b["id"] for b in listed]

    options = client.get(f"/api/branches/party-bookings/{booking['id']}/options?firmId={other.id}",
                         headers=boss).get_json()
    free = [o for o in options["options"] if o["free"]]
    assert free, options
    choice = free[0]
    r = client.post(f"/api/branches/party-bookings/{booking['id']}/move", headers=boss,
                    json={"firmId": other.id, "slotId": choice["slotId"], "roomId": choice["roomId"]})
    assert r.status_code == 200, r.get_json()
    moved = db.session.get(PartyBooking, booking["id"])
    assert moved.firm_id == other.id and moved.room_id == choice["roomId"] and moved.slot_lock
    # The agreed price and the money already paid are untouched; the payment
    # stays in the books of the branch that took it.
    assert float(moved.total) == booking["total"] and float(moved.amount_paid) == booking["amountPaid"]
    assert {p.firm_id for p in Payment.query.filter_by(customer_id=moved.customer_id).all()} == {home.id}
    assert PartyPackage.query.get(moved.package_id).firm_id == other.id
    # Both branches' audit logs record it.
    assert {a.firm_id for a in AuditLog.query.filter_by(action="party.move_branch").all()} == {home.id, other.id}
    # The old branch's manager no longer sees it; the new branch's does.
    assert client.get(f"/api/party/bookings/{booking['id']}", headers=manager).status_code == 404
    other_manager = _manager(client, other, "mgr2@fm.in")
    assert client.get(f"/api/party/bookings/{booking['id']}", headers=other_manager).status_code == 200
    # The same room and time can't be given to it twice.
    again = client.post(f"/api/branches/party-bookings/{booking['id']}/move", headers=boss,
                        json={"firmId": other.id, "slotId": choice["slotId"], "roomId": choice["roomId"]})
    assert again.status_code == 400


def test_a_booking_needs_its_package_at_the_new_branch(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    booking = _paid_booking(client, setup, manager)
    boss = _boss(client)
    PartyPackage.query.filter_by(firm_id=firms[1].id, name="Basic").update({PartyPackage.name: "Basic Plus"})
    db.session.commit()
    r = client.get(f"/api/branches/party-bookings/{booking['id']}/options?firmId={firms[1].id}", headers=boss)
    assert r.status_code == 409 and "Basic package" in r.get_json()["error"]
    taken = client.post(f"/api/branches/party-bookings/{booking['id']}/move", headers=boss,
                        json={"firmId": firms[1].id, "slotId": 1, "roomId": 1})
    assert taken.status_code == 409
    assert db.session.get(PartyBooking, booking["id"]).firm_id == firms[0].id


def test_a_booked_room_is_not_offered(client, firms, setup):  # noqa: F811
    day = _day(1)
    manager = _manager(client, firms[0])
    booking = _paid_booking(client, setup, manager, day)
    # Something already in the target branch's first room at the first time.
    other_manager = _manager(client, firms[1], "mgr2@fm.in")
    room = PartyRoom.query.filter_by(firm_id=firms[1].id, shared=False).order_by(PartyRoom.sort_order).first()
    slot = sorted(PartySlot.query.filter_by(firm_id=firms[1].id).all(), key=lambda s: s.start_time)[0]
    other_setup = {**setup, "rooms": [room], "slots": [slot],
                   "packages": {p.name: p for p in PartyPackage.query.filter_by(firm_id=firms[1].id)},
                   "addons": {a.name: a for a in PartyAddon.query.filter_by(firm_id=firms[1].id)}}
    _paid_booking(client, other_setup, other_manager, day)
    boss = _boss(client)
    options = client.get(f"/api/branches/party-bookings/{booking['id']}/options?firmId={firms[1].id}",
                         headers=boss).get_json()["options"]
    cell = next(o for o in options if o["roomId"] == room.id and o["slotId"] == slot.id)
    assert cell["free"] is False and cell["status"] == "booked"
    r = client.post(f"/api/branches/party-bookings/{booking['id']}/move", headers=boss,
                    json={"firmId": firms[1].id, "slotId": slot.id, "roomId": room.id})
    assert r.status_code == 409


# ── Stock ────────────────────────────────────────────────────────────────

def _stocked(firm, qty=20):
    product = Product.query.filter_by(firm_id=firm.id, track_stock=True).order_by(Product.id).first()
    product.stock_qty = qty
    db.session.commit()
    return product


def test_admin_sends_stock_to_another_branch(client, firms):
    boss = _boss(client)
    source = _stocked(firms[0])
    dest = Product.query.filter_by(firm_id=firms[1].id, sku=source.sku).first()
    dest_before = dest.stock_qty
    r = client.post("/api/branches/stock-transfer", headers=boss,
                    json={"productId": source.id, "toFirmId": firms[1].id, "quantity": 5, "note": "Weekend rush"})
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body["created"] is False and body["to"]["productId"] == dest.id
    db.session.expire_all()
    assert db.session.get(Product, source.id).stock_qty == 15
    assert db.session.get(Product, dest.id).stock_qty == dest_before + 5
    moves = StockMovement.query.filter_by(reason="transfer").order_by(StockMovement.id).all()
    assert [(m.firm_id, m.delta) for m in moves] == [(firms[0].id, -5), (firms[1].id, 5)]
    # More than is in stock, nothing, or a fraction: refused, nothing moves.
    for qty in (16, 0, "2.5", "", True):
        bad = client.post("/api/branches/stock-transfer", headers=boss,
                          json={"productId": source.id, "toFirmId": firms[1].id, "quantity": qty})
        assert bad.status_code == 400, qty
    assert client.post("/api/branches/stock-transfer", headers=boss,
                       json={"productId": source.id, "toFirmId": firms[0].id, "quantity": 1}).status_code == 400
    assert db.session.get(Product, source.id).stock_qty == 15


def test_stock_sent_to_a_branch_without_the_product_adds_it_there(client, firms):
    boss = _boss(client)
    source = _stocked(firms[0])
    source.sku, source.name, source.barcode = "ONLY-HERE", "Only Here Cookie", "1112223334445"
    db.session.commit()
    r = client.post("/api/branches/stock-transfer", headers=boss,
                    json={"productId": source.id, "toFirmId": firms[1].id, "quantity": "4"})
    assert r.status_code == 201 and r.get_json()["created"] is True
    copy = Product.query.filter_by(firm_id=firms[1].id, sku="ONLY-HERE").one()
    assert copy.stock_qty == 4 and copy.name == "Only Here Cookie" and copy.price == source.price


def test_the_same_barcode_at_the_other_branch_is_the_same_product(client, firms):
    boss = _boss(client)
    source = _stocked(firms[0])
    twin = Product.query.filter_by(firm_id=firms[1].id, barcode=source.barcode).one()
    source.sku = "RENAMED-SKU"
    db.session.commit()
    r = client.post("/api/branches/stock-transfer", headers=boss,
                    json={"productId": source.id, "toFirmId": firms[1].id, "quantity": 2})
    assert r.status_code == 201 and r.get_json()["created"] is False
    assert r.get_json()["to"]["productId"] == twin.id


# ── Staff, and everyone else staying in their branch ─────────────────────

def test_moving_a_staff_member_signs_them_out_into_the_new_branch(client, firms):
    boss = _boss(client)
    make_user("desk@fm.in", "staff", firms[0].id)
    desk = headers(login(client, "desk@fm.in"))
    user = AdminUser.query.filter_by(email="desk@fm.in").one()
    r = client.patch(f"/api/auth/users/{user.id}", json={"firmId": firms[1].id}, headers=boss)
    assert r.status_code == 200 and r.get_json()["firmId"] == firms[1].id
    assert client.get("/api/auth/me", headers=desk).status_code == 401
    assert AuthToken.query.filter_by(admin_id=user.id, revoked=False).count() == 0
    again = headers(login(client, "desk@fm.in"))
    assert client.get("/api/firms", headers=again).get_json() == [
        {**client.get("/api/firms", headers=boss).get_json()[1]}]


def test_a_manager_cannot_reach_another_branch(client, firms, setup):  # noqa: F811
    manager = _manager(client, firms[0])
    booking = _paid_booking(client, setup, manager)
    intruder = _manager(client, firms[1], "mgr2@fm.in")
    # Asking for the other branch by header changes nothing.
    sneaky = {**intruder, "X-Firm-Id": str(firms[0].id)}
    assert client.get(f"/api/party/bookings/{booking['id']}", headers=sneaky).status_code == 404
    listed = client.get("/api/party/bookings", headers=sneaky).get_json()
    assert booking["id"] not in [b["id"] for b in listed]
