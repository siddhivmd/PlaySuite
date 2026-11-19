"""Phase 2 of the proposal: no wristbands. The gate takes the ticket on the
parent's phone, a printed slip, or the parent's mobile number."""
from tests.test_fm_gate import fkm, manager, scan, sell, sign_waiver, staff  # noqa: F401 (fixtures)

PHONE = "9876543210"


def test_one_ticket_found_by_mobile(client, staff, fkm):
    sign_waiver(client)
    sell(client, staff, fkm, phone=PHONE)
    entry = scan(client, staff, PHONE, "in")
    assert entry["result"] == "valid" and entry["ticket"]["childName"] == "Aarav"
    assert scan(client, staff, f"+91 {PHONE[:5]} {PHONE[5:]}", "out")["result"] == "exit"


def test_several_tickets_ask_which_child(client, staff, fkm):
    sign_waiver(client, children=("Aarav", "Diya"))
    sell(client, staff, fkm, phone=PHONE, kids=("Aarav", "Diya"))
    choose = scan(client, staff, PHONE, "in")
    assert choose["result"] == "choose" and not choose["accepted"]
    assert sorted(o["childName"] for o in choose["options"]) == ["Aarav", "Diya"]
    picked = next(o for o in choose["options"] if o["childName"] == "Diya")
    entry = scan(client, staff, picked["ticketNumber"], "in")
    assert entry["result"] == "valid" and entry["ticket"]["childName"] == "Diya"
    # Only Aarav is still outside: the number now goes straight to him.
    assert scan(client, staff, PHONE, "in")["ticket"]["childName"] == "Aarav"


def test_a_mobile_with_no_ticket(client, staff, fkm):
    res = scan(client, staff, "9811122233", "in")
    assert res["result"] == "invalid" and "mobile number" in res["message"]


def test_the_wristband_setting(client, manager, fkm):
    assert client.get("/api/fm/settings", headers=manager).get_json()["useWristbands"] is True
    res = client.patch("/api/fm/settings", json={"useWristbands": False}, headers=manager)
    assert res.status_code == 200, res.get_json()
    assert client.get("/api/fm/settings", headers=manager).get_json()["useWristbands"] is False
