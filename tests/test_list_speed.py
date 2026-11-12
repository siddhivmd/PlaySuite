"""What keeps the live screens quick as the history grows.

Today's Check-ins and Checked Out poll every 15 seconds. They used to download
every check-in the zone ever had and keep today's on the phone; now they ask
for one day. And an unchanged list answers 304 with no body, so most polls
cost nothing to download.
"""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import CheckinSession
from conftest import headers, login, make_family, make_user


@pytest.fixture
def auth(client, firms):
    make_user("admin@fkm.in", "super_admin", None)
    return headers(login(client, "admin@fkm.in"), firms[0].id)


def check_in(client, auth, phone):
    customer, child = make_family(phone)
    response = client.post("/api/checkins", json={
        "customerId": customer.id, "childIds": [child.id], "plannedDuration": 30, "paymentMethod": "cash",
    }, headers=auth)
    assert response.status_code == 201, response.get_json()
    return response.get_json()[0]


def move_back(checkin_id, days):
    row = db.session.get(CheckinSession, checkin_id)
    row.check_in_time -= timedelta(days=days)
    if row.check_out_time:
        row.check_out_time -= timedelta(days=days)
    db.session.commit()


def ids(response):
    assert response.status_code == 200, response.get_json()
    return {row["id"] for row in response.get_json()}


def test_today_only_leaves_out_earlier_days(client, auth):
    today = check_in(client, auth, "9000000001")
    older = check_in(client, auth, "9000000002")
    move_back(older["id"], 3)

    assert ids(client.get("/api/checkins?date=today", headers=auth)) == {today["id"]}
    # Without it, the list is what it always was.
    assert ids(client.get("/api/checkins", headers=auth)) == {today["id"], older["id"]}


def test_checked_out_today_is_by_when_they_left(client, auth):
    left_today = check_in(client, auth, "9000000001")
    client.patch(f"/api/checkins/{left_today['id']}", json={}, headers=auth)
    left_before = check_in(client, auth, "9000000002")
    client.patch(f"/api/checkins/{left_before['id']}", json={}, headers=auth)
    move_back(left_before["id"], 2)

    assert ids(client.get("/api/checkins?status=checked_out&date=today", headers=auth)) == {left_today["id"]}


def test_a_past_day_can_be_asked_for_and_a_bad_one_is_refused(client, auth):
    row = check_in(client, auth, "9000000001")
    move_back(row["id"], 1)
    day = db.session.get(CheckinSession, row["id"]).check_in_time + timedelta(hours=5, minutes=30)
    assert ids(client.get(f"/api/checkins?date={day.date().isoformat()}", headers=auth)) == {row["id"]}
    assert client.get("/api/checkins?date=yesterday-ish", headers=auth).status_code == 400


def test_an_unchanged_list_answers_304_and_a_changed_one_does_not(client, auth):
    check_in(client, auth, "9000000001")
    first = client.get("/api/checkins?date=today", headers=auth)
    etag = first.headers.get("ETag")
    assert etag
    assert "no-cache" in first.headers["Cache-Control"] and "private" in first.headers["Cache-Control"]
    assert "Authorization" in first.headers["Vary"] and "X-Firm-Id" in first.headers["Vary"]

    again = client.get("/api/checkins?date=today", headers={**auth, "If-None-Match": etag})
    assert again.status_code == 304
    assert again.data == b""

    check_in(client, auth, "9000000002")
    changed = client.get("/api/checkins?date=today", headers={**auth, "If-None-Match": etag})
    assert changed.status_code == 200
    assert len(changed.get_json()) == 2


def test_another_zones_list_never_matches(client, auth, firms):
    check_in(client, auth, "9000000001")
    etag = client.get("/api/checkins", headers=auth).headers["ETag"]
    other = {**auth, "X-Firm-Id": str(firms[1].id), "If-None-Match": etag}
    response = client.get("/api/checkins", headers=other)
    assert response.status_code == 200
    assert response.get_json() == []


def test_writes_and_files_are_left_alone(client, auth):
    row = check_in(client, auth, "9000000001")
    client.patch(f"/api/checkins/{row['id']}", json={}, headers=auth)
    pdf = client.get(f"/api/checkins/receipt/{row['billNumber']}.pdf", headers=auth)
    assert pdf.status_code == 200 and "ETag" not in pdf.headers
    post = client.post("/api/auth/logout", headers=auth)
    assert "ETag" not in post.headers


@pytest.mark.parametrize("path", [
    "/static/vendor/bootstrap/bootstrap.min.css",
    "/static/vendor/bootstrap/bootstrap.bundle.min.js",
    "/static/vendor/bootstrap-icons/bootstrap-icons.min.css",
    "/static/vendor/bootstrap-icons/fonts/bootstrap-icons.woff2",
    "/static/vendor/chartjs/chart.umd.min.js",
])
def test_the_portal_libraries_are_served_from_here(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert len(response.data) > 10_000


@pytest.mark.parametrize("page", ["/login", "/admin/register-kid", "/admin/dashboard"])
def test_portal_pages_no_longer_wait_on_an_outside_cdn(client, page):
    html = client.get(page).get_data(as_text=True)
    assert "cdn.jsdelivr.net" not in html
    assert "/static/vendor/bootstrap/bootstrap.min.css" in html
