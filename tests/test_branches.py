"""Multi-branch: only the one Admin opens branches; a new branch is set up and
ready to trade; staff are added to a chosen branch; managers stay in theirs."""
from app.extensions import db
from app.fm_models import FmSettings, PartyRoom, Product, TicketType
from app.models import AdminUser, Firm, SystemConfig
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager  # noqa: F401


def _admin(client):
    make_user("boss@fm.in", "super_admin", None)
    return headers(login(client, "boss@fm.in"))


def test_admin_opens_a_ready_branch(client, fkm):  # noqa: F811
    boss = _admin(client)
    r = client.post("/api/firms", json={"name": "Funkey Monkey Kharadi", "code": "khr", "phone": "9876500000",
                                        "address": "Kharadi, Pune"}, headers=boss)
    assert r.status_code == 201, r.get_json()
    firm = db.session.get(Firm, r.get_json()["id"])
    assert firm.code == "KHR" and firm.active
    assert SystemConfig.query.filter_by(firm_id=firm.id).one().new_features
    assert FmSettings.query.filter_by(firm_id=firm.id).first()
    assert TicketType.query.filter_by(firm_id=firm.id).count() > 0
    assert Product.query.filter_by(firm_id=firm.id).count() > 0
    assert PartyRoom.query.filter_by(firm_id=firm.id, shared=True).count() == 1


def test_branch_details_are_checked(client, fkm):  # noqa: F811
    boss = _admin(client)
    bad = [{"name": "", "code": "AB"}, {"name": "X", "code": "1AB"}, {"name": "X", "code": "TOOLONGCODE"},
           {"name": "<b>x</b>", "code": "ABC"}, {"name": "Y", "code": "ABD", "phone": "123"}]
    for body in bad:
        assert client.post("/api/firms", json=body, headers=boss).status_code == 400, body
    assert client.post("/api/firms", json={"name": "Dup", "code": fkm.code}, headers=boss).status_code == 409
    assert client.post("/api/firms", json={"name": fkm.name, "code": "NEW"}, headers=boss).status_code == 409


def test_only_the_admin_opens_branches(client, fkm, manager):  # noqa: F811
    assert client.post("/api/firms", json={"name": "Mine", "code": "MIN"}, headers=manager).status_code == 403


def test_admin_adds_a_centre_manager_to_a_chosen_branch(client, fkm, manager):  # noqa: F811
    boss = _admin(client)
    new = client.post("/api/firms", json={"name": "Baner", "code": "BNR"}, headers=boss).get_json()
    r = client.post("/api/auth/users", json={"name": "Baner Manager", "email": "bnr@fm.in", "password": "pw12345",
                                             "role": "manager", "firmId": new["id"]}, headers=boss)
    assert r.status_code == 201, r.get_json()
    assert AdminUser.query.filter_by(email="bnr@fm.in").one().firm_id == new["id"]
    # A Centre Manager cannot add staff to another branch.
    other = client.post("/api/auth/users", json={"name": "X", "email": "x@fm.in", "password": "pw12345",
                                                 "role": "staff", "firmId": new["id"]}, headers=manager)
    assert other.status_code in (400, 403)


def test_there_is_only_one_admin(client, fkm, manager):  # noqa: F811
    boss = _admin(client)
    r = client.post("/api/auth/users", json={"name": "Second", "email": "two@fm.in", "password": "pw12345",
                                             "role": "super_admin"}, headers=boss)
    assert r.status_code in (400, 403)
    assert AdminUser.query.filter_by(role="super_admin").count() == 1


def test_editing_and_closing_a_branch(client, fkm):  # noqa: F811
    boss = _admin(client)
    new = client.post("/api/firms", json={"name": "Wakad", "code": "WKD"}, headers=boss).get_json()
    assert client.patch(f"/api/firms/{new['id']}", json={"phone": "12"}, headers=boss).status_code == 400
    assert client.patch(f"/api/firms/{new['id']}", json={"name": fkm.name}, headers=boss).status_code == 409
    ok = client.patch(f"/api/firms/{new['id']}", json={"name": "Wakad Centre", "active": False}, headers=boss)
    assert ok.status_code == 200 and ok.get_json()["active"] is False
    assert client.get("/admin/branches").status_code == 200
