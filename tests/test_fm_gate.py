"""Funkey Monkey gate ticketing: sales, gate entry by code or mobile, waivers, roles.
No wristbands and no ticket QR/barcode images (no scanner hardware)."""
import base64
import struct
import zlib
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from app.extensions import db
from app.fm_models import (
    AuditLog, FmSettings, GateScan, GateTicket, NotificationLog, Payment, PosOrder, TicketOrder, TicketType,
    WaiverSignature, Wristband,
)
from app.models import CheckinSession
from app.services.payments import cash_upi
from tests.conftest import headers, login, make_user

def signature_png(width=60, height=20, ink=True):
    """A signature-pad PNG data URL (RGBA, transparent background, as a
    browser canvas writes it), with a diagonal stroke when ``ink``. The server
    decodes the image and refuses a blank pad (services.waivers)."""
    def pixel(x, y):
        return b"\x1a\x22\x30\xff" if ink and abs(y - x // 3) < 2 else b"\x00\x00\x00\x00"

    raw = b"".join(b"\x00" + b"".join(pixel(x, y) for x in range(width)) for y in range(height))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


SIG = signature_png()


@pytest.fixture
def fkm(firms):
    return firms[0]


@pytest.fixture
def staff(client, fkm):
    make_user("reception@fm.in", "staff", fkm.id)
    return headers(login(client, "reception@fm.in"))


@pytest.fixture
def manager(client, fkm):
    make_user("mgr@fm.in", "manager", fkm.id)
    return headers(login(client, "mgr@fm.in"))


def pass_id(fkm, name="2 Hour Play Pass"):
    return TicketType.query.filter_by(firm_id=fkm.id, name=name).first().id


def sell(client, auth, fkm, phone="9876543210", kids=("Aarav",), method="cash", pass_name="2 Hour Play Pass", **extra):
    body = {"phone": phone, "parentName": "Rahul Sharma", "ticketTypeId": pass_id(fkm, pass_name),
            "kids": [{"name": k} for k in kids], "paymentMethod": method, **extra}
    return client.post("/api/tickets/orders", json=body, headers=auth)


def signing_token(phone, channel="self"):
    """The token of the waiver link reception would show this family (the
    counter QR): needed to sign for a family already on file."""
    from app.services.waivers import signing_link

    return parse_qs(urlparse(signing_link(phone, channel)).query)["k"][0]


def sign_waiver(client, phone="9876543210", children=("Aarav",)):
    """Signs the way the counter flow does: the parent opens the QR link."""
    return client.post("/api/public/waivers", json={
        "parentName": "Rahul Sharma", "phone": phone, "children": list(children),
        "emergencyName": "Priya Sharma", "emergencyPhone": "9123456780", "acceptedTerms": True,
        "acceptedSafety": True, "signature": SIG, "k": signing_token(phone),
    })


def scan(client, auth, code, direction="auto"):
    response = client.post("/api/gate/scan", json={"code": code, "direction": direction}, headers=auth)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def test_sale_creates_order_tickets_sessions_bands_and_one_payment(client, staff, fkm):
    response = sell(client, staff, fkm, kids=("Aarav", "Diya"), method="card")
    assert response.status_code == 201, response.get_json()
    order = response.get_json()
    assert order["total"] == 1598 and order["kidsCount"] == 2
    assert order["taxAmount"] == pytest.approx(243.76, abs=0.02)  # 18% inside 1598
    assert len(order["tickets"]) == 2
    assert all(t["qrPayload"].startswith("FMK1:") and "wristband" not in t and "qrUrl" not in t for t in order["tickets"])

    sessions = CheckinSession.query.filter(CheckinSession.id.in_([t["checkinId"] for t in order["tickets"]])).all()
    assert {float(s.paid_amount) for s in sessions} == {799.0}
    assert all(s.status == "checked_in" and s.planned_duration == 120 and s.payment_method == "card" for s in sessions)
    # Card money is neither cash nor UPI in the original reports.
    assert cash_upi(sessions[0]) == (0.0, 0.0)

    payments = Payment.query.filter_by(source_type="ticket_order", source_id=order["id"]).all()
    assert len(payments) == 1 and float(payments[0].amount) == 1598 and payments[0].method == "card"
    assert Wristband.query.count() == 0   # no wristbands any more
    assert NotificationLog.query.filter_by(event="ticket_confirmation").count() == 1


def test_group_pass_needs_minimum_kids(client, staff, fkm):
    response = sell(client, staff, fkm, pass_name="Group Pass (8+ kids)")
    assert response.status_code == 400
    assert "at least 8" in response.get_json()["error"]


def test_kid_already_inside_cannot_get_a_second_ticket(client, staff, fkm):
    assert sell(client, staff, fkm).status_code == 201
    second = sell(client, staff, fkm)
    assert second.status_code == 409


def test_staff_discount_is_capped_but_managers_are_not(client, staff, manager, fkm):
    too_much = sell(client, staff, fkm, discount={"type": "percent", "value": 20, "reason": "Friend"})
    assert too_much.status_code == 403
    no_reason = sell(client, staff, fkm, discount={"type": "percent", "value": 5})
    assert no_reason.status_code == 400
    ok = sell(client, staff, fkm, discount={"type": "percent", "value": 10, "reason": "Loyalty"})
    assert ok.status_code == 201 and ok.get_json()["total"] == pytest.approx(719.1)
    big = sell(client, manager, fkm, phone="9876500000", discount={"type": "amount", "value": 400, "reason": "Complaint"})
    assert big.status_code == 201 and big.get_json()["total"] == 399
    assert AuditLog.query.filter_by(action="ticket.discount").count() == 2


def test_entry_needs_a_waiver_then_is_valid_once(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "no_waiver"
    assert sign_waiver(client).status_code == 201

    first = scan(client, staff, ticket["qrPayload"])
    assert first["result"] == "valid" and first["accepted"]
    assert first["ticket"]["secondsLeft"] == 120 * 60
    row = db.session.get(GateTicket, ticket["id"])
    session = db.session.get(CheckinSession, ticket["checkinId"])
    assert row.inside and row.status == "active" and session.check_in_time == row.entered_at

    # Duplicate prevention: the same band again, in Entry mode and in Auto mode.
    assert scan(client, staff, ticket["qrPayload"], "in")["result"] == "already_used"
    assert scan(client, staff, ticket["qrPayload"], "auto")["result"] == "already_used"
    assert GateScan.query.count() == 4


def test_codes_resolve_by_ticket_number_and_token(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["ticketNumber"].lower(), "in")["result"] == "valid"
    assert scan(client, staff, ticket["ticketNumber"], "in")["result"] == "already_used"
    assert scan(client, staff, ticket["token"], "in")["result"] == "already_used"
    assert scan(client, staff, "FMK1:" + "0" * 32)["result"] == "invalid"
    assert scan(client, staff, "garbage")["result"] == "invalid"


def test_unused_ticket_expires(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    row = db.session.get(GateTicket, ticket["id"])
    row.valid_until = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    result = scan(client, staff, ticket["qrPayload"])
    assert result["result"] == "expired"


def test_exit_reentry_and_limits(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    code = ticket["qrPayload"]
    assert scan(client, staff, code, "in")["result"] == "valid"
    out = scan(client, staff, code, "out")
    assert out["result"] == "exit"
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_out"
    assert scan(client, staff, code, "out")["result"] == "not_inside"

    settings = FmSettings.query.filter_by(firm_id=fkm.id).first()
    settings.max_reentries = 1
    db.session.commit()
    assert scan(client, staff, code, "in")["result"] == "reentry"
    assert scan(client, staff, code, "out")["result"] == "exit"
    limited = scan(client, staff, code, "in")
    assert limited["result"] == "already_used" and "limit" in limited["message"]


def test_reentry_refused_when_policy_off_and_after_play_time(client, staff, fkm):
    sign_waiver(client, children=("Aarav", "Diya"))
    tickets = sell(client, staff, fkm, kids=("Aarav", "Diya")).get_json()["tickets"]
    for t in tickets:
        scan(client, staff, t["qrPayload"], "in")
        scan(client, staff, t["qrPayload"], "out")
    settings = FmSettings.query.filter_by(firm_id=fkm.id).first()
    settings.reentry_allowed = False
    db.session.commit()
    assert scan(client, staff, tickets[0]["qrPayload"], "in")["result"] == "already_used"

    settings.reentry_allowed = True
    row = db.session.get(GateTicket, tickets[1]["id"])
    row.play_ends_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    assert scan(client, staff, tickets[1]["qrPayload"], "in")["result"] == "expired"


def test_exit_warns_about_unpaid_cafe_tab(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    scan(client, staff, ticket["qrPayload"], "in")
    db.session.add(PosOrder(firm_id=fkm.id, order_number="POS-TEST-1", status="tab", customer_id=ticket["customerId"],
                            subtotal=250, total=250))
    db.session.commit()
    out = scan(client, staff, ticket["qrPayload"], "out")
    assert out["result"] == "exit" and out["tab"]["amount"] == 250
    assert "café tab" in out["message"]


def test_new_waiver_version_needs_a_new_signature(client, staff, manager, fkm):
    sign_waiver(client)
    published = client.post("/api/waivers/versions", json={"title": "Waiver v2", "body": "New rules. " * 10},
                            headers=manager)
    assert published.status_code == 201 and published.get_json()["version"] == 2
    versions = client.get("/api/waivers/versions", headers=manager).get_json()
    assert [v["active"] for v in versions] == [True, False]
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"])["result"] == "no_waiver"
    # Staff can't publish waiver text.
    assert client.post("/api/waivers/versions", json={"title": "x", "body": "y" * 50}, headers=staff).status_code == 403


def test_waiver_validation(client):
    bad = client.post("/api/public/waivers", json={"parentName": "Rahul Sharma", "phone": "9876543210",
                                                    "children": ["Aarav"], "emergencyName": "Priya",
                                                    "emergencyPhone": "9876543210", "acceptedTerms": True,
                                                    "acceptedSafety": True, "signature": SIG})
    assert bad.status_code == 400  # emergency contact must be someone else
    unsigned = sign_waiver(client)
    assert unsigned.status_code == 201
    no_sig = client.post("/api/public/waivers", json={"parentName": "Rahul Sharma", "phone": "9876543210",
                                                       "children": ["Aarav"], "emergencyName": "Priya",
                                                       "emergencyPhone": "9123456780", "acceptedTerms": True,
                                                       "acceptedSafety": True, "signature": ""})
    assert no_sig.status_code == 400
    assert client.get("/api/public/waiver").get_json()["version"] == 1


def test_sensitive_waiver_record_is_manager_only_and_audited(client, staff, manager):
    sign_waiver(client)
    sig = WaiverSignature.query.first()
    assert client.get(f"/api/waivers/signatures/{sig.id}", headers=staff).status_code == 403
    listing = client.get("/api/waivers/signatures", headers=staff).get_json()
    assert "medicalNotes" not in listing[0] and "signatureData" not in listing[0]
    full = client.get(f"/api/waivers/signatures/{sig.id}", headers=manager).get_json()
    assert full["emergencyPhone"] == "9123456780" and full["signatureData"].startswith("data:image/png")
    assert AuditLog.query.filter_by(action="waiver.view").count() == 1


def test_manual_entry_needs_a_manager(client, staff, manager, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    url = f"/api/tickets/{ticket['id']}/override"
    # Front Desk: only with a manager's email and password.
    refused = client.post(url, json={"action": "in", "reason": "x"}, headers=staff)
    assert refused.status_code == 403 and refused.get_json()["needsApproval"]
    wrong = {"action": "in", "reason": "x", "approval": {"email": "mgr@fm.in", "password": "nope"}}
    assert client.post(url, json=wrong, headers=staff).status_code == 403
    assert client.post(f"/api/tickets/{ticket['id']}/override", json={"action": "in"},
                       headers=manager).status_code == 400
    done = client.post(f"/api/tickets/{ticket['id']}/override", json={"action": "in", "reason": "Scanner down"},
                       headers=manager).get_json()
    assert done["result"] == "valid"
    assert GateScan.query.filter_by(manual=True).count() == 1
    assert AuditLog.query.filter_by(action="gate.override").count() == 1
    # Front Desk with the manager's approval: the exit goes through, recorded.
    approved = client.post(url, json={"action": "out", "reason": "Parent forgot phone",
                                      "approval": {"email": "mgr@fm.in", "password": "pw12345"}}, headers=staff)
    assert approved.status_code == 200, approved.get_json()
    assert approved.get_json()["result"] == "exit"
    last = GateScan.query.filter_by(manual=True).order_by(GateScan.id.desc()).first()
    assert "approved by" in last.message


def test_void_with_refund(client, staff, manager, fkm):
    sign_waiver(client)
    order = sell(client, staff, fkm).get_json()
    ticket = order["tickets"][0]
    response = client.post(f"/api/tickets/{ticket['id']}/void",
                           json={"reason": "Left before entry", "refundAmount": 799, "refundMethod": "cash"},
                           headers=manager)
    assert response.status_code == 200, response.get_json()
    refund = Payment.query.filter_by(source_type="ticket_order", source_id=order["id"], kind="refund").one()
    assert float(refund.amount) == 799
    assert scan(client, staff, ticket["qrPayload"])["result"] == "void"
    assert db.session.get(CheckinSession, ticket["checkinId"]).status == "checked_out"


def test_wristband_printing_is_gone(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert client.post(f"/api/tickets/{ticket['id']}/wristband/print", json={}, headers=staff).status_code in (404, 405)
    assert client.get("/admin/print/wristbands?ids=1").status_code == 404


def test_roles(client, fkm):
    make_user("cafe@fm.in", "cafe_staff", fkm.id)
    make_user("gate@fm.in", "gate_operator", fkm.id)
    cafe = headers(login(client, "cafe@fm.in"))
    gate = headers(login(client, "gate@fm.in"))
    assert sell(client, cafe, fkm).status_code == 403
    assert sell(client, gate, fkm).status_code == 403
    assert client.post("/api/gate/scan", json={"code": "x"}, headers=gate).status_code == 200
    assert client.post("/api/gate/scan", json={"code": "x"}, headers=cafe).status_code == 403
    assert client.post("/api/ticket-types", json={"name": "X", "minutes": 30, "price": 1}, headers=gate).status_code == 403


def test_ticket_type_crud(client, manager, fkm):
    created = client.post("/api/ticket-types", json={"name": "Toddler Hour", "minutes": 60, "price": 349,
                                                     "gstRate": 18, "color": "#123456"}, headers=manager)
    assert created.status_code == 201
    tid = created.get_json()["id"]
    assert client.post("/api/ticket-types", json={"name": "toddler hour", "minutes": 60, "price": 1},
                       headers=manager).status_code == 409
    off = client.patch(f"/api/ticket-types/{tid}", json={"active": False, "price": 399}, headers=manager).get_json()
    assert off["active"] is False and off["price"] == 399
    names = [t["name"] for t in client.get("/api/ticket-types", headers=manager).get_json()]
    assert "Toddler Hour" not in names


def test_tickets_have_no_qr_or_barcode_images(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    assert client.get(f"/t/{ticket['token']}/qr.svg").status_code == 404
    assert client.get(f"/t/{ticket['token']}/barcode.svg").status_code == 404
    assert client.get("/qr.svg?path=//evil.example").status_code == 400


def test_entries_and_stats(client, staff, fkm):
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    scan(client, staff, ticket["qrPayload"], "in")
    rows = client.get("/api/gate/entries", headers=staff).get_json()
    assert rows[0]["inside"] and rows[0]["secondsLeft"] > 0 and "token" not in rows[0]
    stats = client.get("/api/gate/stats", headers=staff).get_json()
    assert stats["insideNow"] == 1 and stats["entriesToday"] == 1


def test_family_lookup_shows_kids_and_waiver(client, staff, fkm):
    sell(client, staff, fkm, kids=("Aarav",))
    data = client.get("/api/tickets/family?phone=9876543210", headers=staff).get_json()
    assert data["found"] and data["kids"][0]["name"] == "Aarav"
    assert data["waiver"]["required"] and not data["waiver"]["valid"]
    assert data["activeTickets"][0]["childName"] == "Aarav"
    assert TicketOrder.query.count() == 1


def test_pages_render(client):
    for path in ("/admin/ticket-counter", "/admin/gate", "/admin/entries", "/admin/ticketing-setup",
                 "/admin/print/tickets?order=1", "/waiver"):
        assert client.get(path).status_code == 200, path
