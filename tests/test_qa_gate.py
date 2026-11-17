"""QA run, Nov 2026 -- gate, waiver, ticketing and play sessions fixes.

One test (or a few) per finding, named after what the finding broke:
QA-08 replaced wristbands, QA-09 blank signatures, QA-10 strangers signing for
a family on file, QA-11 names in any script, QA-14 one "Inside now" and the
end-of-day close, QA-26 cash counts, QA-36 Play Sessions for a past day,
QA-41 bad query parameters, QA-42 input checks, QA-43 a NaN refund, QA-48
money in gate messages, and a Live Floor cancel voiding the gate ticket."""
import base64
import struct
import zlib
from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.fm_models import AuditLog, GateScan, GateTicket, NotificationLog, Payment, PosOrder, WaiverSignature, Wristband
from app.models import Cancellation, CheckinSession, Child, Customer, Invoice
from app.services import fm_analytics, gate, waivers
from app.services import fm_common as fm
from app.services.validation import is_full_name, is_valid_email
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import (  # noqa: F401 (fixtures)
    SIG, manager, scan, sell, sign_waiver, signature_png, signing_token, staff,
)


@pytest.fixture
def fkm(firms):
    return firms[0]


def waiver_body(phone="9876543210", **overrides):
    body = {"parentName": "Rahul Sharma", "phone": phone, "children": ["Aarav"], "emergencyName": "Priya Sharma",
            "emergencyPhone": "9123456780", "acceptedTerms": True, "acceptedSafety": True, "signature": SIG}
    body.update(overrides)
    return body


def post_waiver(client, **overrides):
    return client.post("/api/public/waivers", json=waiver_body(**overrides))


def raw_json(client, method, url, text, auth=None):
    """A request with a JSON body the json module wouldn't write (NaN)."""
    return client.open(url, method=method, data=text, content_type="application/json", headers=auth or {})


def _ticket_inside(client, staff, fkm, **kw):  # noqa: F811
    sign_waiver(client)
    ticket = sell(client, staff, fkm, **kw).get_json()["tickets"][0]
    assert scan(client, staff, ticket["qrPayload"], "in")["result"] == "valid"
    return ticket


# ── QA-08 replaced wristbands ────────────────────────────────────────────

def test_a_replaced_band_is_refused_at_the_gate_and_the_pos(client, staff, manager, fkm):  # noqa: F811
    sign_waiver(client)
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    old_band = ticket["wristband"]["bandCode"]
    url = f"/api/tickets/{ticket['id']}/wristband/print"
    assert client.post(url, json={}, headers=staff).status_code == 200
    new_band = client.post(url, json={"replace": True, "reason": "Lost band"}, headers=manager).get_json()["bandCode"]
    assert new_band != old_band

    refused = scan(client, staff, old_band, "in")
    assert refused["result"] == "void" and not refused["accepted"]
    assert "wristband has been replaced" in refused["message"]
    assert not db.session.get(GateTicket, ticket["id"]).inside
    assert scan(client, staff, new_band, "in")["result"] == "valid"

    make_user("cafe@fm.in", "cafe_staff", fkm.id)
    cafe = headers(login(client, "cafe@fm.in"))
    pos_old = client.get(f"/api/pos/resolve?code={old_band}", headers=cafe)
    assert pos_old.status_code == 409 and "old wristband" in pos_old.get_json()["error"]
    pos_new = client.get(f"/api/pos/resolve?code={new_band}", headers=cafe)
    assert pos_new.status_code == 200 and pos_new.get_json()["ticketId"] == ticket["id"]


# ── QA-09 blank signatures ───────────────────────────────────────────────

def _png(width, height, pixel, filter_type=0, colour=6, level=6):
    """A PNG with every row filtered with ``filter_type`` (0-4), so the
    decoder's unfilter paths are all exercised."""
    bpp = {6: 4, 2: 3}[colour]
    rows, prev = [], bytes(width * bpp)
    for y in range(height):
        raw = b"".join(pixel(x, y) for x in range(width))
        out = bytearray([filter_type])
        for i, v in enumerate(raw):
            a = raw[i - bpp] if i >= bpp else 0
            b, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
            p = a + b - c
            paeth = a if abs(p - a) <= abs(p - b) and abs(p - a) <= abs(p - c) else b if abs(p - b) <= abs(p - c) else c
            out.append((v - (0, a, b, (a + b) >> 1, paeth)[filter_type]) & 255)
        rows.append(bytes(out))
        prev = raw

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), level)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(data).decode()


INK, CLEAR, WHITE = b"\x1a\x22\x30\xff", b"\x00\x00\x00\x00", b"\xff\xff\xff\xff"


@pytest.mark.parametrize("filter_type", (0, 1, 2, 3, 4))
def test_the_signature_must_have_ink_whatever_the_png_filter(filter_type):
    def stroke(bg):
        return lambda x, y: INK if abs(y - (x // 4 + 5)) < 2 and 10 < x < 110 else bg

    assert waivers.signature_has_ink(_png(120, 40, stroke(CLEAR), filter_type))
    assert waivers.signature_has_ink(_png(120, 40, stroke(WHITE), filter_type))
    assert not waivers.signature_has_ink(_png(120, 40, lambda x, y: CLEAR, filter_type))   # blank pad
    assert not waivers.signature_has_ink(_png(120, 40, lambda x, y: WHITE, filter_type))   # one colour
    assert not waivers.signature_has_ink(_png(120, 40, lambda x, y: INK if (x, y) in ((3, 3), (4, 3)) else CLEAR,
                                              filter_type))                                # a speck


def test_a_blank_signature_pad_is_refused(client):
    blank = _png(100, 50, lambda x, y: CLEAR, level=0)
    assert 400 < len(blank) < waivers.MAX_SIGNATURE_BYTES  # what the old length check let through
    for signature in (blank, "data:image/png;base64," + "A" * 800, "data:image/png;base64,!!!"):
        response = post_waiver(client, signature=signature)
        assert response.status_code == 400
        assert response.get_json() == {"error": "Please add your signature in the signature box.", "field": "signature"}
    assert WaiverSignature.query.count() == 0
    assert post_waiver(client).status_code == 201  # a new family, with a real signature


# ── QA-10 strangers signing for a family on file ─────────────────────────

def test_a_stranger_cannot_sign_for_a_family_on_file(client, staff, fkm):  # noqa: F811
    sell(client, staff, fkm, kids=("Aarav",))
    family = Customer.query.filter_by(phone="9876543210").one()
    response = post_waiver(client, parentName="Some Stranger", children=["Zed"], emergencyName="Other Person",
                           medicalNotes="none", channel="counter")
    assert response.status_code == 403
    assert "sign at the Funkey Monkey counter" in response.get_json()["error"]
    assert [c.name for c in Child.query.filter_by(parent_id=family.id)] == ["Aarav"]
    assert family.name == "Rahul Sharma"
    assert WaiverSignature.query.count() == 0
    assert NotificationLog.query.filter_by(event="waiver_signed").count() == 0


def test_a_new_family_can_sign_at_home_and_channel_is_never_taken_from_the_form(client):
    response = post_waiver(client, phone="9000000011", channel="counter")
    assert response.status_code == 201
    assert WaiverSignature.query.one().channel == "self"


def test_reception_links_let_the_parent_sign_and_set_the_channel(client, staff, fkm):  # noqa: F811
    sell(client, staff, fkm, kids=("Aarav",))
    links = client.get("/api/tickets/family?phone=9876543210", headers=staff).get_json()["waiverLinks"]
    assert links["qr"].startswith("/waiver?phone=9876543210&k=")
    assert links["counter"].endswith("&channel=counter")

    # The counter's own screen ("Sign at counter"): channel counter, kids added.
    token = signing_token("9876543210", "counter")
    response = post_waiver(client, k=token, children=["Aarav", "Diya"], parentName="Priya Sharma",
                           emergencyName="Rahul Sharma", emergencyPhone="9123456781")
    assert response.status_code == 201, response.get_json()
    row = WaiverSignature.query.one()
    assert row.channel == "counter"
    family = Customer.query.filter_by(phone="9876543210").one()
    assert family.name == "Rahul Sharma"  # never renamed by a waiver
    assert sorted(c.name for c in Child.query.filter_by(parent_id=family.id)) == ["Aarav", "Diya"]


def test_a_signing_link_only_works_for_its_number_and_while_fresh(client, staff, fkm, monkeypatch):  # noqa: F811
    sell(client, staff, fkm, phone="9876543210")
    other = post_waiver(client, phone="9876543210", k=signing_token("9000000022"))
    assert other.status_code == 403 and other.get_json()["field"] == "phone"
    assert post_waiver(client, k="not-a-real-link").status_code == 403
    assert post_waiver(client, k=12345).status_code == 403
    token = signing_token("9876543210")
    monkeypatch.setattr(waivers, "SIGNING_LINK_MINUTES", -1)
    expired = post_waiver(client, k=token)
    assert expired.status_code == 403 and "expired" in expired.get_json()["error"]
    monkeypatch.setattr(waivers, "SIGNING_LINK_MINUTES", 60)
    assert post_waiver(client, k=token).status_code == 201


def test_the_gate_no_waiver_link_lets_the_parent_sign(client, staff, fkm):  # noqa: F811
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    refused = scan(client, staff, ticket["qrPayload"], "in")
    assert refused["result"] == "no_waiver"
    token = refused["waiverUrl"].split("r=")[1]
    assert post_waiver(client, requestToken=token).status_code == 201
    assert scan(client, staff, ticket["qrPayload"], "in")["result"] == "valid"


# ── QA-11 names in any script ────────────────────────────────────────────

@pytest.mark.parametrize("name", ("Zoë", "Ñuñez", "Élodie Roy", "D'Souza", "Anne-Marie", "आरव", "किरण शर्मा"))
def test_names_in_any_script_are_names(name):
    assert is_full_name(name)


@pytest.mark.parametrize("name", ("12345", "Zoë <b>", "<script>", "आरव 2", ""))
def test_digits_and_markup_still_are_not(name):
    assert not is_full_name(name)


def test_a_family_with_non_english_names_can_buy_and_sign(client, staff, fkm):  # noqa: F811
    sold = sell(client, staff, fkm, phone="9000000033", kids=("Zoë D'Souza", "आरव"))
    assert sold.status_code == 201, sold.get_json()
    assert [t["childName"] for t in sold.get_json()["tickets"]] == ["Zoë D'Souza", "आरव"]
    signed = post_waiver(client, phone="9000000033", k=signing_token("9000000033"), parentName="Élodie Roy",
                         children=["आरव", "Ñuñez"], emergencyName="Kiran Ñuñez")
    assert signed.status_code == 201, signed.get_json()
    family = Customer.query.filter_by(phone="9000000033").one()
    assert sorted(c.name for c in Child.query.filter_by(parent_id=family.id)) == sorted(["Zoë D'Souza", "आरव", "Ñuñez"])


# ── QA-14 one "Inside now", and the end-of-day close ─────────────────────

def test_inside_now_is_the_same_on_the_overview_and_the_gate_and_counts_overstays(client, staff, fkm):  # noqa: F811
    sign_waiver(client, children=("Aarav", "Diya"))
    tickets = sell(client, staff, fkm, kids=("Aarav", "Diya")).get_json()["tickets"]
    for t in tickets:
        scan(client, staff, t["qrPayload"], "in")
    overstay = db.session.get(GateTicket, tickets[0]["id"])
    overstay.play_ends_at = datetime.utcnow() - timedelta(minutes=5)
    db.session.commit()
    rows = client.get("/api/gate/entries", headers=staff).get_json()  # refreshes: the overstay goes "expired"
    assert db.session.get(GateTicket, tickets[0]["id"]).status == "expired"
    gate_count = client.get("/api/gate/stats", headers=staff).get_json()["insideNow"]
    assert gate_count == fm_analytics.inside_now(fkm.id) == sum(1 for r in rows if r["inside"]) == 2


def _move_to_yesterday(ticket_id, hours=24):
    row = db.session.get(GateTicket, ticket_id)
    for field in ("created_at", "entered_at", "last_entered_at", "play_ends_at", "valid_until"):
        if getattr(row, field):
            setattr(row, field, getattr(row, field) - timedelta(hours=hours))
    checkin = db.session.get(CheckinSession, row.checkin_id)
    checkin.check_in_time -= timedelta(hours=hours)
    db.session.commit()
    return row


def test_kids_left_inside_from_a_previous_day_are_closed_at_the_end_of_the_day(client, staff, fkm):  # noqa: F811
    from app.services import scheduler

    old = _ticket_inside(client, staff, fkm, phone="9876543210")
    sign_waiver(client, phone="9000000044", children=("Diya",))
    today = sell(client, staff, fkm, phone="9000000044", kids=("Diya",)).get_json()["tickets"][0]
    scan(client, staff, today["qrPayload"], "in")
    row = _move_to_yesterday(old["id"])
    play_end = row.play_ends_at
    assert gate.inside_count(fkm.id) == 2

    assert "gate end-of-day close" in scheduler.run_once()
    row = db.session.get(GateTicket, old["id"])
    assert not row.inside and row.status == "exited" and row.exited_at == play_end
    logged = GateScan.query.filter_by(ticket_id=row.id, operator_name="End-of-day close").one()
    assert logged.result == "exit" and logged.scanned_at == play_end
    checkin = db.session.get(CheckinSession, old["checkinId"])
    assert checkin.status == "checked_out" and checkin.check_out_time == play_end
    assert Invoice.query.filter_by(checkin_id=checkin.id).count() == 1
    # Today's kid is untouched, and the count is right everywhere.
    assert db.session.get(GateTicket, today["id"]).inside
    assert gate.inside_count(fkm.id) == fm_analytics.inside_now(fkm.id) == 1
    assert gate.close_previous_days() == []  # nothing left to close; safe to run again


# ── QA-26 cash reconciliation ────────────────────────────────────────────

def test_a_cash_count_must_be_a_real_amount_on_a_real_day(client, manager):  # noqa: F811
    url = "/api/fm/cash-reconciliation"
    for text in ('{"counted": {"cash": NaN}}', '{"counted": {"cash": Infinity}}', '{"counted": {"cash": 1e12}}',
                 '{"counted": {"cash": -1}}'):
        response = raw_json(client, "POST", url, text, manager)
        assert response.status_code == 400, text
    tomorrow = (fm.ist_today() + timedelta(days=1)).isoformat()
    assert client.post(url, json={"date": tomorrow, "counted": {"cash": 100}}, headers=manager).status_code == 400
    assert client.post(url, json={"date": "2030-01-01", "counted": {"cash": 100}}, headers=manager).status_code == 400
    for day in ("0001-01-01", "9999-12-31", "abc"):
        assert client.get(f"{url}?date={day}", headers=manager).status_code == 400, day
    assert AuditLog.query.filter_by(action="cash.reconcile").count() == 0
    ok = client.post(url, json={"counted": {"cash": 1500.5}}, headers=manager)
    assert ok.status_code == 201 and ok.get_json()["counted"] == {"cash": 1500.5}
    assert client.get(url, headers=manager).status_code == 200


# ── QA-36 Play Sessions for a past day ───────────────────────────────────

def test_a_past_day_lists_only_that_days_tickets(client, staff, fkm):  # noqa: F811
    yesterday_ticket = _ticket_inside(client, staff, fkm, phone="9876543210")
    _move_to_yesterday(yesterday_ticket["id"])
    sign_waiver(client, phone="9000000055")
    today_ticket = sell(client, staff, fkm, phone="9000000055", kids=("Diya",)).get_json()["tickets"][0]
    scan(client, staff, today_ticket["qrPayload"], "in")

    yesterday = (fm.ist_today() - timedelta(days=1)).isoformat()
    past = client.get(f"/api/gate/entries?date={yesterday}", headers=staff).get_json()
    assert [r["id"] for r in past] == [yesterday_ticket["id"]]
    today = client.get("/api/gate/entries", headers=staff).get_json()
    # Today's list still shows yesterday's kid, who is (still) inside.
    assert {r["id"] for r in today} == {yesterday_ticket["id"], today_ticket["id"]}


# ── QA-41 bad query parameters ───────────────────────────────────────────

def test_bad_query_parameters_are_400_not_500(client, staff, fkm):  # noqa: F811
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    for url in ("/qr.svg?path=/waiver&s=abc", "/qr.svg?path=/waiver&s=0", "/qr.svg?path=/waiver&s=99999",
                f"/t/{ticket['token']}/qr.svg?s=abc", f"/t/{ticket['token']}/qr.svg?s=0"):
        response = client.get(url)
        assert response.status_code == 400 and "QR size" in response.get_json()["error"], url
    assert client.get("/qr.svg?path=/waiver&s=300").status_code == 200
    assert client.get(f"/t/{ticket['token']}/qr.svg?s=120").status_code == 200
    assert client.get("/api/tickets/print-data?order=abc", headers=staff).status_code == 400
    for day in ("0001-01-01", "9999-12-31", "2026-02-30"):
        response = client.get(f"/api/gate/entries?date={day}", headers=staff)
        assert response.status_code == 400 and response.get_json()["error"], day
    pass_id = ticket["ticketTypeId"]
    assert client.post("/api/tickets/quote", json={"ticketTypeId": pass_id, "kidsCount": "abc"},
                       headers=staff).status_code == 400
    # Lists that share the IST day helper get an empty day, not an overflow.
    assert fm.ist_day_bounds(date(1, 1, 1))[0] == fm.ist_day_bounds(date(9999, 12, 31))[1]


# ── QA-42 input checks ───────────────────────────────────────────────────

def test_a_kids_age_must_be_sensible(client, staff, fkm):  # noqa: F811
    for age in (-5, 250, "abc", 5.5, True):
        response = client.post("/api/tickets/orders", headers=staff, json={
            "phone": "9876543210", "parentName": "Rahul Sharma", "ticketTypeId": _pass(fkm),
            "kids": [{"name": "Aarav", "age": age}], "paymentMethod": "cash"})
        assert response.status_code == 400 and "age" in response.get_json()["error"], age
    ok = client.post("/api/tickets/orders", headers=staff, json={
        "phone": "9876543210", "parentName": "Rahul Sharma", "ticketTypeId": _pass(fkm),
        "kids": [{"name": "Aarav", "age": 5}], "paymentMethod": "cash"})
    assert ok.status_code == 201
    assert Child.query.one().age == 5


def _pass(fkm):
    from tests.test_fm_gate import pass_id
    return pass_id(fkm)


def test_extra_spaces_do_not_make_a_second_kid(client, staff, fkm):  # noqa: F811
    sell(client, staff, fkm, kids=("Aarav Kumar",))
    signed = post_waiver(client, k=signing_token("9876543210"), children=["aarav   kumar", " Diya  Kumar "])
    assert signed.status_code == 201
    family = Customer.query.filter_by(phone="9876543210").one()
    assert sorted(c.name for c in Child.query.filter_by(parent_id=family.id)) == ["Aarav Kumar", "Diya Kumar"]
    assert WaiverSignature.query.one().children == ["Aarav Kumar", "Diya Kumar"]  # the kids on record


def test_waiver_fields_are_checked_not_truncated(client):
    cases = [
        ({"children": "Aarav"}, "children"),                       # a string, not a list of names
        ({"children": [123]}, "children"),
        ({"parentName": "Rahul " + "x" * 300}, "parentName"),      # longer than the column
        ({"emergencyName": "Priya " + "y" * 200}, "emergencyName"),
        ({"emergencyName": "12345"}, "emergencyName"),             # not a name
        ({"email": "a@b..com"}, "email"),
        ({"versionId": "abc"}, None),
    ]
    for overrides, field in cases:
        response = post_waiver(client, phone="9000000066", **overrides)
        assert response.status_code in (400, 409), overrides
        assert response.get_json().get("field") == field, overrides
    assert WaiverSignature.query.count() == 0


@pytest.mark.parametrize("email", ("a@b..com", "a@b.c", "a@-b.com", ".a@b.com", "a.@b.com", "a@b", "a@@b.com"))
def test_broken_email_addresses_are_refused(email):
    assert not is_valid_email(email)


@pytest.mark.parametrize("email", ("rahul@example.com", "first.last@mail.example.co.in", "name+fkm@gmail.com",
                                   "a@b.co", "o'brien@x.in"))
def test_normal_email_addresses_are_fine(email):
    assert is_valid_email(email)


def test_a_sale_with_a_broken_email_is_refused(client, staff, fkm):  # noqa: F811
    response = sell(client, staff, fkm, email="a@b..com")
    assert response.status_code == 400 and "email" in response.get_json()["error"]


# ── QA-43 a NaN refund ───────────────────────────────────────────────────

def test_a_void_with_a_nan_refund_is_refused(client, staff, manager, fkm):  # noqa: F811
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    response = raw_json(client, "POST", f"/api/tickets/{ticket['id']}/void",
                        '{"reason": "Left", "refundAmount": NaN, "refundMethod": "cash"}', manager)
    assert response.status_code == 400 and response.get_json()["error"] == "Please enter the refund amount as a number."
    assert db.session.get(GateTicket, ticket["id"]).status == "not_entered"


# ── QA-48 money in gate messages ─────────────────────────────────────────

def test_gate_messages_show_rupees_with_the_rupee_sign(client, staff, fkm):  # noqa: F811
    ticket = _ticket_inside(client, staff, fkm)
    db.session.add(PosOrder(firm_id=fkm.id, order_number="POS-QA-1", status="tab", customer_id=ticket["customerId"],
                            subtotal=1047, total=1047))
    db.session.commit()
    out = scan(client, staff, ticket["qrPayload"], "out")
    assert "₹1,047" in out["message"] and "Rs." not in out["message"]
    assert fm.inr(449.1) == "₹449.10" and fm.inr(-499) == "−₹499"


# ── Live Floor cancel voids the gate ticket ──────────────────────────────

def test_a_live_floor_cancel_voids_the_gate_ticket_without_a_second_refund(client, staff, manager, fkm):  # noqa: F811
    ticket = _ticket_inside(client, staff, fkm)
    refused_before = client.get("/api/gate/stats", headers=staff).get_json()["refusedToday"]
    response = client.post(f"/api/checkins/{ticket['checkinId']}/cancel",
                           json={"reason": "Kid unwell", "refundAmount": 799}, headers=manager)
    assert response.status_code == 200, response.get_json()

    row = db.session.get(GateTicket, ticket["id"])
    assert row.status == "void" and not row.inside and row.void_reason == "Kid unwell"
    assert Wristband.query.filter_by(ticket_id=row.id, status="active").count() == 0
    logged = GateScan.query.filter_by(ticket_id=row.id, result="cancelled").one()
    assert logged.manual and "Kid unwell" in logged.message
    # One refund: the cancellation's. Nothing on the ticket order.
    assert Cancellation.query.filter_by(checkin_id=ticket["checkinId"]).count() == 1
    assert Payment.query.filter_by(source_type="ticket_order", kind="refund").count() == 0
    stats = client.get("/api/gate/stats", headers=staff).get_json()
    assert stats["insideNow"] == 0 and stats["refusedToday"] == refused_before
    again = scan(client, staff, ticket["qrPayload"], "in")
    assert again["result"] == "void" and "Kid unwell" in again["message"]
    band = scan(client, staff, ticket["wristband"]["bandCode"], "in")
    assert band["result"] == "void"


def test_cancelling_a_visit_before_the_gate_voids_its_ticket_too(client, staff, manager, fkm):  # noqa: F811
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    response = client.post(f"/api/checkins/{ticket['checkinId']}/cancel",
                           json={"reason": "Changed their mind", "refundAmount": 0}, headers=manager)
    assert response.status_code == 200, response.get_json()
    row = db.session.get(GateTicket, ticket["id"])
    assert row.status == "void" and row.void_reason == "Changed their mind" and row.exited_at is None
