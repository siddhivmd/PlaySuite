"""Waivers name each kid, and the counter's link fills the waiver in.

1. The counter / gate hand the parent a waiver request link (/waiver?r=…)
   that carries the branch, the number and the kids: the page fills itself
   in, the number can't be changed, and nothing about a family can be read
   from a phone number alone.
2. The gate lets a kid in only when a valid waiver names that kid.
3. The signature belongs to the branch of the link.
4. The counter sees which kids are covered.
5. A name very close to a kid already on record asks "did you mean …?".
6. A kid already let in today isn't turned away on re-entry because the
   waiver text changed; a new entry says to sign the new version.
"""
import json
from datetime import datetime, timedelta

from app.extensions import db
from app.fm_models import GateTicket, WaiverRequest, WaiverSignature
from app.models import Child, Customer
from app.services import waivers
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import SIG, fkm, scan, sell, signing_token, staff  # noqa: F401 (fixtures)

PHONE = "9876543210"


def sign(client, children, phone=PHONE, **extra):
    # A family already on file signs through a link from reception (QA-10):
    # a waiver request ("requestToken") or else a signed counter link ("k").
    link = {} if "requestToken" in extra else {"k": signing_token(phone)}
    return client.post("/api/public/waivers", json={
        "parentName": "Rahul Sharma", "phone": phone, "children": children,
        "emergencyName": "Priya Sharma", "emergencyPhone": "9123456780", "acceptedTerms": True,
        "acceptedSafety": True, "signature": SIG, **link, **extra,
    })


def make_request(client, auth, kids, phone=PHONE, **extra):
    res = client.post("/api/waivers/requests", json={"phone": phone, "parentName": "Rahul Sharma",
                                                     "kids": kids, **extra}, headers=auth)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def child_id(name, phone=PHONE):
    customer = Customer.query.filter_by(phone=phone).one()
    return Child.query.filter_by(parent_id=customer.id, name=name).one().id


# ── 1. The request link fills the waiver in ─────────────────────────────

def test_counter_link_prefills_the_waiver_with_the_family_and_kids(client, staff, fkm):
    sell(client, staff, fkm, kids=("Aarav", "Diya"))
    aarav = child_id("Aarav")
    req = make_request(client, staff, [{"childId": aarav, "name": "Aarav"}])
    assert req["url"] == f"/waiver?r={req['token']}"

    page = client.get(f"/api/public/waiver?r={req['token']}").get_json()
    prefill = page["prefill"]
    assert prefill["phone"] == PHONE and prefill["parentName"] == "Rahul Sharma"
    assert [k["name"] for k in prefill["kids"]] == ["Aarav"]
    assert [k["name"] for k in prefill["otherKids"]] == ["Diya"]  # offered to tick


def test_the_link_fixes_the_number_so_the_waiver_cant_drift_to_another_family(client, staff, fkm):
    sell(client, staff, fkm)
    req = make_request(client, staff, [{"childId": child_id("Aarav"), "name": "Aarav"}])
    res = sign(client, [{"childId": child_id("Aarav")}], phone="9000000001", requestToken=req["token"])
    assert res.status_code == 201, res.get_json()
    row = WaiverSignature.query.one()
    assert row.phone == PHONE and row.request_id is not None
    assert WaiverRequest.query.one().signed_at is not None


def test_new_kids_typed_at_the_counter_travel_in_the_link(client, staff, fkm):
    req = make_request(client, staff, [{"name": "Kabir"}], phone="9811122233")
    prefill = client.get(f"/api/public/waiver?r={req['token']}").get_json()["prefill"]
    assert prefill["kids"] == [{"childId": None, "name": "Kabir"}]
    assert sign(client, [{"name": "Kabir"}], phone="9811122233", requestToken=req["token"]).status_code == 201
    assert WaiverSignature.query.one().children == ["Kabir"]


def test_an_expired_link_is_refused_not_silently_reused(client, staff, fkm):
    req = make_request(client, staff, [{"name": "Aarav"}])
    WaiverRequest.query.update({WaiverRequest.expires_at: datetime.utcnow() - timedelta(minutes=1)})
    db.session.commit()
    assert client.get(f"/api/public/waiver?r={req['token']}").status_code == 410
    assert sign(client, ["Aarav"], requestToken=req["token"]).status_code == 410
    assert client.get("/api/public/waiver?r=" + "0" * 32).status_code == 410


def test_requests_need_staff(client, fkm):
    assert client.post("/api/waivers/requests", json={"phone": PHONE, "kids": []}).status_code == 401


# ── 2. The gate checks this kid ─────────────────────────────────────────

def test_a_kid_not_named_on_the_waiver_is_refused_with_a_link(client, staff, fkm):
    tickets = sell(client, staff, fkm, kids=("Aarav", "Diya")).get_json()["tickets"]
    by_name = {t["childName"]: t for t in tickets}
    assert sign(client, ["Diya"]).status_code == 201  # only Diya on the waiver

    refused = scan(client, staff, by_name["Aarav"]["qrPayload"])
    assert refused["result"] == "no_waiver"
    assert "Aarav is not named" in refused["message"]
    assert refused["waiverUrl"].startswith("/waiver?r=")
    assert scan(client, staff, by_name["Diya"]["qrPayload"])["result"] == "valid"

    # The gate's link is for Aarav: signing it lets him in.
    token = refused["waiverUrl"].split("r=")[1]
    prefill = client.get(f"/api/public/waiver?r={token}").get_json()["prefill"]
    assert [k["name"] for k in prefill["kids"]] == ["Aarav"]
    assert sign(client, [{"childId": prefill["kids"][0]["childId"]}], requestToken=token).status_code == 201
    assert scan(client, staff, by_name["Aarav"]["qrPayload"])["result"] == "valid"


def test_a_refused_scan_reuses_the_same_link(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    first = scan(client, staff, ticket["qrPayload"])["waiverUrl"]
    again = scan(client, staff, ticket["qrPayload"])["waiverUrl"]
    assert first == again and WaiverRequest.query.count() == 1


def test_an_older_name_only_waiver_still_covers_the_kids_it_names(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    sign(client, ["Aarav"])
    # As a waiver signed before kids were recorded by id.
    WaiverSignature.query.update({WaiverSignature.child_ids_json: None, WaiverSignature.children_json: '["aarav "]'})
    db.session.commit()
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"


# ── 3. The signature lands at the link's branch ─────────────────────────

def test_a_waiver_from_another_branchs_link_counts_at_that_branch(client, firms):
    other = firms[1]
    if waivers.active_version(other.id) is None:
        waivers.create_version(other.id, "Safety waiver", "Play safely and follow staff instructions. " * 3, "Test")
        db.session.commit()
    make_user("desk@branch2.in", "staff", other.id)
    desk = headers(login(client, "desk@branch2.in"))
    ticket = sell(client, desk, other).get_json()["tickets"][0]
    req = make_request(client, desk, [{"childId": ticket["childId"], "name": "Aarav"}])
    assert client.get(f"/api/public/waiver?r={req['token']}").get_json()["branch"] == other.name
    assert sign(client, [{"childId": ticket["childId"]}], requestToken=req["token"]).status_code == 201
    assert WaiverSignature.query.one().firm_id == other.id
    assert scan(client, desk, ticket["qrPayload"])["result"] == "valid"


# ── 4. The counter sees each kid ────────────────────────────────────────

def test_status_says_which_kids_are_covered(client, staff, fkm):
    sell(client, staff, fkm, kids=("Aarav", "Diya"))
    sign(client, ["Aarav"])
    status = client.get(f"/api/waivers/status?phone={PHONE}", headers=staff).get_json()
    assert status["valid"] is True
    assert {k["name"]: k["covered"] for k in status["kids"]} == {"Aarav": True, "Diya": False}
    assert "aarav" in status["coveredNames"] and child_id("Aarav") in status["coveredChildIds"]
    family = client.get(f"/api/tickets/family?phone={PHONE}", headers=staff).get_json()
    assert {k["name"]: k["covered"] for k in family["waiver"]["kids"]} == {"Aarav": True, "Diya": False}


# ── 5. "Did you mean …?" ────────────────────────────────────────────────

def test_a_near_miss_name_asks_before_adding_a_second_kid(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    asked = sign(client, ["Arav"])
    assert asked.status_code == 409
    assert asked.get_json()["suggestions"] == [{"typed": "Arav", "childId": child_id("Aarav"), "name": "Aarav"}]
    assert WaiverSignature.query.count() == 0
    assert Child.query.filter_by(name="Arav").count() == 0

    # "Yes, Aarav": the waiver names the kid with the ticket.
    assert sign(client, [{"childId": child_id("Aarav")}]).status_code == 201
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"


def test_a_genuinely_different_child_can_be_confirmed(client, staff, fkm):
    sell(client, staff, fkm)
    res = sign(client, [{"name": "Arav", "confirmNew": True}])
    assert res.status_code == 201
    customer = Customer.query.filter_by(phone=PHONE).one()
    assert sorted(c.name for c in Child.query.filter_by(parent_id=customer.id)) == ["Aarav", "Arav"]


def test_a_kid_from_another_family_cannot_be_signed_for(client, staff, fkm):
    sell(client, staff, fkm, phone="9811100099", kids=("Zoya",))
    zoya = child_id("Zoya", phone="9811100099")
    res = sign(client, [{"childId": zoya}])
    assert res.status_code == 400
    assert WaiverSignature.query.count() == 0


# ── 6. A new waiver version ─────────────────────────────────────────────

def test_re_entry_today_survives_a_new_waiver_version(client, staff, fkm):
    ticket = sell(client, staff, fkm).get_json()["tickets"][0]
    sign(client, ["Aarav"])
    assert scan(client, staff, ticket["qrPayload"])["result"] == "valid"
    assert scan(client, staff, ticket["qrPayload"], direction="out")["result"] == "exit"

    waivers.create_version(fkm.id, "Safety waiver v2", "Updated rules: socks are required on all equipment. " * 3, "Test")
    db.session.commit()
    assert scan(client, staff, ticket["qrPayload"], direction="in")["result"] == "reentry"

    # A new ticket for the same kid needs the new version, and says so.
    # Re-entry put Aarav back on the Live Floor: scan him out first.
    assert scan(client, staff, ticket["qrPayload"], direction="out")["result"] == "exit"
    GateTicket.query.update({GateTicket.status: "exited"})
    db.session.commit()
    fresh = sell(client, staff, fkm).get_json()["tickets"][0]
    refused = scan(client, staff, fresh["qrPayload"])
    assert refused["result"] == "no_waiver" and "waiver was updated" in refused["message"]
    status = client.get(f"/api/waivers/status?phone={PHONE}", headers=staff).get_json()
    assert status["needsResign"] is True and status["olderVersion"] == 1


def test_signature_records_kid_ids(client, staff, fkm):
    sell(client, staff, fkm, kids=("Aarav", "Diya"))
    sign(client, ["aarav", "Diya"])  # case doesn't matter
    row = WaiverSignature.query.one()
    assert sorted(json.loads(row.child_ids_json)) == sorted([child_id("Aarav"), child_id("Diya")])
    assert row.children == ["Aarav", "Diya"]
