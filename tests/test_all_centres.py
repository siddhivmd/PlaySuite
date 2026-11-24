"""The Admin's "All centres" view: Overview and Reports for every branch added
together (?scope=all), refused to anyone else."""
import pytest

from app.services.combined import _add, combine
from tests.conftest import headers, login, make_user
from tests.test_fm_gate import fkm, manager, sell, staff  # noqa: F401


@pytest.fixture
def boss(client):
    make_user("boss@fm.in", "super_admin", None)
    return login(client, "boss@fm.in")


def test_admin_sees_all_centres_added_together(client, firms, boss, fkm, staff):  # noqa: F811
    assert sell(client, staff, fkm).status_code == 201
    one = client.get("/api/fm/overview", headers=headers(boss, fkm.id)).get_json()
    every = client.get("/api/fm/overview?scope=all", headers=headers(boss)).get_json()
    assert every["scope"] == "all" and every["branch"]["name"] == "All centres"
    assert [b["id"] for b in every["branches"]] == [f.id for f in firms if f.active]
    # Only one branch sold anything, so the total equals that branch's.
    assert every["revenue"]["net"] == one["revenue"]["net"] > 0
    assert sum(b["net"] for b in every["branches"]) == every["revenue"]["net"]
    assert all(r.get("branchName") for r in every["recent"])

    rep = client.get("/api/fm/reports?from=2026-06-01&to=2026-12-31&scope=all", headers=headers(boss))
    assert rep.status_code == 200, rep.get_json()
    assert rep.get_json()["scope"] == "all"


def test_others_cannot_see_all_centres(client, manager):  # noqa: F811
    for url in ("/api/fm/overview?scope=all", "/api/fm/reports?from=2026-01-01&to=2026-01-31&scope=all"):
        r = client.get(url, headers=manager)
        assert r.status_code == 403
        assert "Admin" in r.get_json()["error"]


def test_one_branch_still_needs_a_branch(client, boss):
    r = client.get("/api/fm/overview", headers=headers(boss))
    assert r.status_code == 400
    assert client.get("/api/fm/reports?from=2026-01-01&to=2026-01-31", headers=headers(boss)).status_code == 400


def test_manager_still_sees_own_branch(client, manager):  # noqa: F811
    r = client.get("/api/fm/overview", headers=manager)
    assert r.status_code == 200 and r.get_json().get("scope") != "all"


def test_adding_rules():
    a = {"net": 100.5, "date": "2026-11-01", "passes": [{"name": "2h", "count": 2}], "series": [1, 2],
         "days": [{"date": "d1", "net": 5}], "themes": [["Jungle", 2]]}
    b = {"net": 50, "date": "2026-11-01", "passes": [{"name": "2h", "count": 3}, {"name": "1h", "count": 1}],
         "series": [3, 4], "days": [{"date": "d1", "net": 7}], "themes": [["Jungle", 1], ["Space", 4]]}
    out = _add(a, b)
    assert out["net"] == 150.5 and out["date"] == "2026-11-01"
    assert {p["name"]: p["count"] for p in out["passes"]} == {"2h": 5, "1h": 1}
    assert out["series"] == [4, 6]
    assert out["days"] == [{"date": "d1", "net": 12}]
    assert out["themes"] == [["Space", 4], ["Jungle", 3]]


def test_combine_with_no_data(app, firms):
    out = combine(lambda firm_id: {"revenue": {"net": 0}, "recent": []})
    assert out["revenue"]["net"] == 0 and len(out["branches"]) == len([f for f in firms if f.active])
