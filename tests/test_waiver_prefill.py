"""A waiver link made by staff (Sign at counter, the QR, Register Kid,
Customers) opens the waiver with everything the system already knows:
the family, the kids, and the emergency contact and medical notes from
the family's last signed waiver -- or the emergency contact typed at the
counter. The plain website form still shows nothing."""
from datetime import datetime, timedelta

from app.extensions import db
from app.fm_models import WaiverSignature
from tests.test_fm_gate import SIG, fkm, sell, signing_token, staff  # noqa: F401 (fixtures)

PHONE = "9876543210"


def sign(client, children=("Aarav Sharma",), medical="Nut allergy"):
    res = client.post("/api/public/waivers", json={
        "parentName": "Rahul Sharma", "phone": PHONE, "email": "rahul@example.com", "children": list(children),
        "emergencyName": "Priya Sharma", "emergencyPhone": "9123456780", "medicalNotes": medical,
        "acceptedTerms": True, "acceptedSafety": True, "signature": SIG, "k": signing_token(PHONE),
    })
    assert res.status_code == 201, res.get_json()


def prefill(client, staff, **body):
    made = client.post("/api/waivers/requests", json={"phone": PHONE, **body}, headers=staff)
    assert made.status_code == 201, made.get_json()
    token = made.get_json()["url"].split("r=")[1]
    return client.get(f"/api/public/waiver?r={token}").get_json()["prefill"]


def test_a_new_kid_gets_the_last_waivers_emergency_contact_and_medical_notes(client, staff, fkm):
    sign(client)
    sell(client, staff, fkm, kids=("Aarav Sharma", "Diya Sharma"))
    p = prefill(client, staff, kids=[{"name": "Diya Sharma"}])
    assert p["emergencyName"] == "Priya Sharma" and p["emergencyPhone"] == "9123456780"
    assert p["medicalNotes"] == "Nut allergy" and p["fromLastWaiver"] is True
    assert p["parentName"] == "Rahul Sharma" and p["email"] == "rahul@example.com"
    assert [k["name"] for k in p["kids"]] == ["Diya Sharma"]
    assert [k["name"] for k in p["otherKids"]] == ["Aarav Sharma"]


def test_an_expired_waiver_still_fills_the_new_one(client, staff, fkm):
    sign(client)
    WaiverSignature.query.update({"expires_at": datetime.utcnow() - timedelta(days=1)})
    db.session.commit()
    p = prefill(client, staff, kids=[{"name": "Aarav Sharma"}])
    assert p["emergencyName"] == "Priya Sharma" and p["fromLastWaiver"] is True


def test_the_counters_emergency_contact_wins(client, staff, fkm):
    sign(client)
    p = prefill(client, staff, kids=[{"name": "Aarav Sharma"}],
                emergencyName="Anil Mehta", emergencyPhone="9988776655")
    assert p["emergencyName"] == "Anil Mehta" and p["emergencyPhone"] == "9988776655"
    assert p["medicalNotes"] == "Nut allergy"  # still from the last waiver


def test_a_new_family_gets_the_counters_emergency_contact(client, staff, fkm):
    p = prefill(client, staff, parentName="Neha Rao", kids=[{"name": "Kabir Rao"}],
                emergencyName="Suresh Rao", emergencyPhone="9811122233")
    assert p["emergencyName"] == "Suresh Rao" and p["emergencyPhone"] == "9811122233"
    assert p["medicalNotes"] == "" and p["fromLastWaiver"] is False


def test_a_new_family_without_one_gets_empty_fields(client, staff, fkm):
    p = prefill(client, staff, parentName="Neha Rao", kids=[{"name": "Kabir Rao"}])
    assert p["emergencyName"] == "" and p["emergencyPhone"] == "" and p["fromLastWaiver"] is False


def test_a_bad_emergency_contact_from_the_counter_is_left_for_the_parent(client, staff, fkm):
    # The parent's own number, or not a number: not used (and not refused).
    p = prefill(client, staff, parentName="Neha Rao", kids=[{"name": "Kabir Rao"}],
                emergencyName="<b>x</b>", emergencyPhone=PHONE)
    assert p["emergencyName"] == "" and p["emergencyPhone"] == ""


def test_the_plain_website_form_shows_nothing(client, staff, fkm):
    sign(client)
    assert client.get("/api/public/waiver").get_json().get("prefill") is None
    assert client.get(f"/api/public/waiver?phone={PHONE}").get_json().get("prefill") is None


def test_another_branchs_waiver_is_not_used(client, staff, fkm, firms):
    sign(client)
    WaiverSignature.query.update({"firm_id": firms[1].id})
    db.session.commit()
    p = prefill(client, staff, kids=[{"name": "Aarav Sharma"}])
    assert p["emergencyName"] == "" and p["fromLastWaiver"] is False
