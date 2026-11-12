"""The numbers on the dashboards, which are the numbers the owner trusts.

Two rules carry most of the weight here:

* **A cancelled bill leaves the day's count, but only the refunded money leaves
  the day's revenue.** A partial refund keeps what was genuinely kept — zeroing
  the whole bill understated the takings, and the refund is already reported on
  its own line.
* **An extension is counted once.** ``paid_amount`` already includes the
  extension fee, so anything that adds ``extension_amount`` on top of it reports
  money that was never taken.

Everything is also checked per zone: a consolidated figure that quietly includes
another branch is the failure mode multi-firm was built to prevent, and a wrong
number that looks plausible is worse than an error.
"""
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import Cancellation, CheckinSession
from app.services.analytics import IST_OFFSET
from conftest import headers, login, make_family, make_user, stock_gifts
from test_session_money import EXTENSION, PLAN_30, PLAN_60, cancel, check_in, extend


@pytest.fixture
def admin(client):
    make_user("admin@fkm.in", "super_admin", None)
    return login(client, "admin@fkm.in")


def summary(client, auth):
    response = client.get("/api/dashboard/manager-summary", headers=auth)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def backdate(checkin_id, days):
    """Moves a session back in time, for the month and date-filter views."""
    row = db.session.get(CheckinSession, checkin_id)
    row.check_in_time = row.check_in_time - timedelta(days=days)
    db.session.commit()


# ------------------------------------------------------------ today's books ---

def test_the_days_summary_counts_every_bill_and_its_takings(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000001", method="cash")
    second = check_in(client, auth, "9000000002", duration=60, method="upi")
    client.patch(f"/api/checkins/{second['id']}", json={}, headers=auth)

    book = summary(client, auth)
    assert book["totalBills"] == 2
    assert book["totalKids"] == 2
    assert book["activeKids"] == 1
    assert book["completedVisits"] == 1
    assert book["totalRevenue"] == PLAN_30 + PLAN_60
    assert book["cashCollection"] == PLAN_30
    assert book["upiCollection"] == PLAN_60
    assert book["totalCollection"] == PLAN_30 + PLAN_60
    assert book["kidsPaidCash"] == 1
    assert book["kidsPaidUpi"] == 1
    assert book["averageBillValue"] == round((PLAN_30 + PLAN_60) / 2, 2)
    assert book["firstBillTime"] and book["lastBillTime"]
    assert book["cancelledToday"] == 0
    assert book["refundToday"] == 0


def test_a_cancelled_bill_leaves_the_days_count(client, firms, admin):
    auth = headers(admin, firms[0].id)
    kept = check_in(client, auth, "9000000001")
    scrapped = check_in(client, auth, "9000000002")
    cancel(client, auth, scrapped["id"], "Kid injured", PLAN_30)

    book = summary(client, auth)
    assert book["totalBills"] == 1, "a cancelled bill is not a bill"
    assert book["totalKids"] == 1
    assert book["cancelledToday"] == 1
    assert book["refundToday"] == PLAN_30
    assert book["totalRevenue"] == PLAN_30, "only the surviving bill's money"
    assert kept["id"] != scrapped["id"]


def test_a_full_refund_takes_its_money_out_of_the_days_revenue(client, firms, admin):
    auth = headers(admin, firms[0].id)
    only_bill = check_in(client, auth, "9000000001")
    cancel(client, auth, only_bill["id"], "Emergency", PLAN_30)

    book = summary(client, auth)
    assert book["totalRevenue"] == 0
    assert book["cashCollection"] == 0
    assert book["refundToday"] == PLAN_30


def test_a_partial_refund_only_takes_back_what_it_gave(client, firms, admin):
    """The kid played for a while and half the fee was returned. The other half
    was genuinely kept, and used to vanish from the day's takings entirely."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9000000001", method="upi")
    cancel(client, auth, session["id"], "Left early", 100)

    book = summary(client, auth)
    assert book["totalRevenue"] == PLAN_30 - 100
    assert book["upiCollection"] == PLAN_30 - 100
    assert book["cashCollection"] == 0
    assert book["refundToday"] == 100
    assert book["totalBills"] == 0, "still not a bill, even though money was kept"


def test_an_extension_is_counted_once_in_the_days_revenue(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9000000001")
    extend(client, auth, session["id"])

    book = summary(client, auth)
    assert book["totalRevenue"] == PLAN_30 + EXTENSION
    assert book["cashCollection"] == PLAN_30 + EXTENSION


def test_the_extension_fee_is_counted_by_the_method_it_was_paid_with(client, firms, admin):
    """The fee can be paid a different way from the session, and lands in the
    drawer it was paid into — while the split and the total still agree."""
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9000000001", method="cash")
    extend(client, auth, session["id"], method="upi")

    book = summary(client, auth)
    assert book["cashCollection"] == PLAN_30
    assert book["upiCollection"] == EXTENSION
    assert book["cashCollection"] + book["upiCollection"] == book["totalRevenue"]


def test_a_days_takings_never_include_another_zone(client, firms, admin):
    firm_a, firm_b = firms[0], firms[1]
    auth_a, auth_b = headers(admin, firm_a.id), headers(admin, firm_b.id)
    check_in(client, auth_a, "9000000001")
    check_in(client, auth_b, "9000000002", duration=60)
    check_in(client, auth_b, "9000000003", duration=60)

    at_a, at_b = summary(client, auth_a), summary(client, auth_b)
    assert (at_a["totalBills"], at_a["totalRevenue"]) == (1, PLAN_30)
    assert (at_b["totalBills"], at_b["totalRevenue"]) == (2, PLAN_60 * 2)


def test_a_kept_partial_refund_is_credited_to_its_own_zone(client, firms, admin):
    """The cancelled-session sweep runs its own query, so scoping only the list
    of live sessions would let one branch's kept money show up in another's
    report."""
    firm_a, firm_b = firms[0], firms[1]
    auth_a, auth_b = headers(admin, firm_a.id), headers(admin, firm_b.id)
    at_b = check_in(client, auth_b, "9000000002")
    cancel(client, auth_b, at_b["id"], "Left early", 50)

    assert summary(client, auth_a)["totalRevenue"] == 0
    assert summary(client, auth_b)["totalRevenue"] == PLAN_30 - 50


def test_the_admins_own_summary_splits_the_two_plans(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000001", duration=30)
    check_in(client, auth, "9000000002", duration=60)
    cancelled = check_in(client, auth, "9000000003", duration=60)
    cancel(client, auth, cancelled["id"], "Emergency", PLAN_60)

    stats = client.get("/api/dashboard/super-admin-summary", headers=auth).get_json()
    assert stats["totalBillCount"] == 2
    assert stats["kids30Min"] == 1
    assert stats["kids60Min"] == 1, "the cancelled 60-minute bill is not counted"


# ------------------------------------------------------ socks & gifts today ---

def test_socks_sold_today_are_totalled_on_the_summary(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000010", socksQuantity=2)
    check_in(client, auth, "9000000011", socksQuantity=1)
    check_in(client, auth, "9000000012")  # no socks

    book = summary(client, auth)
    assert book["socksQuantity"] == 3
    assert book["socksAmount"] == 90  # 3 pairs x the zone's 30-rupee default


def test_gifts_given_today_are_counted_with_a_name_breakdown(client, firms, admin):
    auth = headers(admin, firms[0].id)
    stock_gifts("Ball")
    a = check_in(client, auth, "9000000013")
    b = check_in(client, auth, "9000000014")
    c = check_in(client, auth, "9000000015")
    client.patch(f"/api/checkins/{a['id']}", json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    client.patch(f"/api/checkins/{b['id']}", json={"returnGift": True, "returnGiftName": "Ball"}, headers=auth)
    client.patch(f"/api/checkins/{c['id']}", json={"returnGift": False}, headers=auth)

    book = summary(client, auth)
    assert book["giftsGiven"] == 2
    assert book["giftBreakdown"] == [{"name": "Ball", "count": 2}]


def test_a_kid_still_playing_has_no_gift_answer_yet_and_is_not_counted(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000016")  # never checked out

    book = summary(client, auth)
    assert book["giftsGiven"] == 0
    assert book["giftBreakdown"] == []


def test_the_super_admins_summary_carries_socks_and_gifts_too(client, firms, admin):
    auth = headers(admin, firms[0].id)
    stock_gifts("Popit")
    checkin = check_in(client, auth, "9000000017", socksQuantity=1)
    client.patch(f"/api/checkins/{checkin['id']}", json={"returnGift": True, "returnGiftName": "Popit"}, headers=auth)

    stats = client.get("/api/dashboard/super-admin-summary", headers=auth).get_json()
    assert stats["socksQuantity"] == 1
    assert stats["socksAmount"] == 30
    assert stats["giftsGiven"] == 1
    assert stats["giftBreakdown"] == [{"name": "Popit", "count": 1}]


# --------------------------------------------------------- the date nav ---

def test_the_summary_reports_which_day_it_covers(client, firms, admin):
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000018")

    book = summary(client, auth)
    assert book["isToday"] is True
    today_ist = (datetime.utcnow() + IST_OFFSET).date().isoformat()
    assert book["date"] == today_ist


def test_an_earlier_day_can_be_asked_for_and_leaves_todays_books_alone(client, firms, admin):
    auth = headers(admin, firms[0].id)
    yesterday_booking = check_in(client, auth, "9000000019")
    backdate(yesterday_booking["id"], days=1)
    check_in(client, auth, "9000000020")  # stays in today's books

    yesterday_ist = (datetime.utcnow() + IST_OFFSET - timedelta(days=1)).date().isoformat()
    response = client.get(f"/api/dashboard/manager-summary?date={yesterday_ist}", headers=auth)
    assert response.status_code == 200, response.get_json()
    book = response.get_json()
    assert book["isToday"] is False
    assert book["date"] == yesterday_ist
    assert book["totalBills"] == 1

    assert summary(client, auth)["totalBills"] == 1, "today's own count is unaffected"


def test_an_unreadable_summary_date_is_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response = client.get("/api/dashboard/manager-summary?date=not-a-date", headers=auth)
    assert response.status_code == 400


# --------------------------------------------------------- who cancelled it ---

def test_every_role_at_a_branch_sees_every_cancellation_there(client, firms):
    """Two managers at the same branch. A manager's Daily Summary and Cancelled
    Bills must show the whole branch's cancellations, the same as an admin
    looking at that branch — not just what that one manager personally
    processed. (This used to be scoped to "your own" as a deliberate
    accountability feature; that read as data going missing between logins at
    the same firm, so it's now whole-firm for every role, same as
    bills/revenue already were.)"""
    firm = firms[0]
    make_user("admin@fkm.in", "super_admin", None)
    make_user("priya@fkm.in", "manager", firm.id, name="Priya")
    make_user("ravi@fkm.in", "manager", firm.id, name="Ravi")
    priya = headers(login(client, "priya@fkm.in"))
    ravi = headers(login(client, "ravi@fkm.in"))
    admin_auth = headers(login(client, "admin@fkm.in"), firm.id)

    hers = check_in(client, priya, "9000000001")
    his = check_in(client, ravi, "9000000002")
    cancel(client, priya, hers["id"], "Kid crying", PLAN_30)
    cancel(client, ravi, his["id"], "Emergency", 100)

    her_book = summary(client, priya)
    assert her_book["cancelledToday"] == 2
    assert her_book["refundToday"] == PLAN_30 + 100
    assert her_book["totalBills"] == 0

    his_list = client.get("/api/dashboard/cancellations-today", headers=ravi).get_json()
    assert sorted(row["managerName"] for row in his_list) == ["Priya", "Ravi"]

    everything = client.get("/api/dashboard/cancellations-today", headers=admin_auth).get_json()
    assert sorted(row["managerName"] for row in everything) == ["Priya", "Ravi"]
    assert all(row["reason"] for row in everything), "every row says why"


def test_the_cancellations_screen_can_ask_for_an_earlier_day(client, firms, admin):
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9000000001")
    cancel(client, auth, session["id"], "Emergency", PLAN_30)

    row = Cancellation.query.one()
    row.cancelled_at = row.cancelled_at - timedelta(days=3)
    db.session.commit()

    assert client.get("/api/dashboard/cancellations-today", headers=auth).get_json() == []

    three_days_ago = (datetime.utcnow() + IST_OFFSET - timedelta(days=3)).date().isoformat()
    listed = client.get(
        f"/api/dashboard/cancellations-today?date={three_days_ago}", headers=auth
    ).get_json()
    assert len(listed) == 1
    assert listed[0]["reason"] == "Emergency"

    all_listed = client.get(
        "/api/dashboard/cancellations-today?date=all", headers=auth
    ).get_json()
    assert len(all_listed) == 1
    assert all_listed[0]["reason"] == "Emergency"


def test_all_true_returns_every_cancellation_regardless_of_date(client, firms, admin):
    """Cancelled Bills' default view — no date picked yet — must show every
    cancellation on record, not just today's; the date picker is only for
    narrowing down to one day. The Daily Summary's own call (no params at
    all) must still mean today, unaffected by this."""
    auth = headers(admin, firms[0].id)
    today_session = check_in(client, auth, "9000000001")
    cancel(client, auth, today_session["id"], "Kid crying", PLAN_30)

    old_session = check_in(client, auth, "9000000002")
    cancel(client, auth, old_session["id"], "Emergency", 100)
    old_row = Cancellation.query.filter_by(reason="Emergency").one()
    old_row.cancelled_at = old_row.cancelled_at - timedelta(days=10)
    db.session.commit()

    today_only = client.get("/api/dashboard/cancellations-today", headers=auth).get_json()
    assert [row["reason"] for row in today_only] == ["Kid crying"], "no params still means today"

    everything = client.get("/api/dashboard/cancellations-today?all=true", headers=auth).get_json()
    assert sorted(row["reason"] for row in everything) == ["Emergency", "Kid crying"]


def test_the_two_date_words_mean_what_they_say(client, firms, admin):
    """`?date=all` and `?date=today` are words the endpoint accepts in place of
    a date. Both used to skip date validation and then fall through to the
    today-only branch, so `all` silently answered with today's rows while
    reporting itself as every cancellation on record -- and `today` was only
    right by accident. Pinned together because the bug was that the route
    recognised these two words in one place and forgot them in another."""
    auth = headers(admin, firms[0].id)
    today_session = check_in(client, auth, "9000000001")
    cancel(client, auth, today_session["id"], "Kid crying", PLAN_30)

    old_session = check_in(client, auth, "9000000002")
    cancel(client, auth, old_session["id"], "Emergency", 100)
    old_row = Cancellation.query.filter_by(reason="Emergency").one()
    old_row.cancelled_at = old_row.cancelled_at - timedelta(days=10)
    db.session.commit()

    everything = client.get("/api/dashboard/cancellations-today?date=all", headers=auth).get_json()
    assert sorted(row["reason"] for row in everything) == ["Emergency", "Kid crying"]

    just_today = client.get("/api/dashboard/cancellations-today?date=today", headers=auth).get_json()
    assert [row["reason"] for row in just_today] == ["Kid crying"]

    # Case and stray whitespace are the same words, not an unreadable date.
    assert len(client.get(
        "/api/dashboard/cancellations-today?date=%20ALL%20", headers=auth
    ).get_json()) == 2

    # An empty date is "no filter given", which the Daily Summary relies on.
    assert [row["reason"] for row in client.get(
        "/api/dashboard/cancellations-today?date=", headers=auth
    ).get_json()] == ["Kid crying"]


def test_an_unreadable_date_is_refused_rather_than_ignored(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response = client.get("/api/dashboard/cancellations-today?date=19-08-2026", headers=auth)
    assert response.status_code == 400
    assert "YYYY-MM-DD" in response.get_json()["error"]


def test_cancellations_are_listed_newest_first(client, firms, admin):
    """The Cancelled records list reads newest-first, same as every other
    checkin-derived list — the app never re-sorts these client-side."""
    auth = headers(admin, firms[0].id)
    a = check_in(client, auth, "9000000001")
    b = check_in(client, auth, "9000000002")
    cancel(client, auth, a["id"], "Emergency", 0)
    cancel(client, auth, b["id"], "Parent request", 0)

    rows = client.get("/api/dashboard/cancellations-today", headers=auth).get_json()
    assert [r["checkinId"] for r in rows] == [b["id"], a["id"]]


def test_the_dashboard_widget_shows_the_latest_three_cancellations_any_date(client, firms, admin):
    """The Dashboard's cancelled-bills widget is no longer limited to today —
    it shows the most recent 3 across any date, newest first, firm-scoped."""
    auth_a = headers(admin, firms[0].id)
    auth_b = headers(admin, firms[1].id)

    oldest = check_in(client, auth_a, "9000000001")
    cancel(client, auth_a, oldest["id"], "Emergency", 0)
    row = Cancellation.query.filter_by(checkin_id=oldest["id"]).one()
    row.cancelled_at = row.cancelled_at - timedelta(days=10)
    db.session.commit()

    checkins = [check_in(client, auth_a, f"900000000{n}") for n in (2, 3, 4)]
    for c in checkins:
        cancel(client, auth_a, c["id"], "Parent request", 0)

    # A different firm's cancellation must never show up here.
    elsewhere = check_in(client, auth_b, "9000000009")
    cancel(client, auth_b, elsewhere["id"], "Emergency", 0)

    latest = client.get("/api/dashboard/cancellations-latest", headers=auth_a).get_json()
    assert len(latest) == 3
    assert [r["checkinId"] for r in latest] == [c["id"] for c in reversed(checkins)]
    assert oldest["id"] not in [r["checkinId"] for r in latest]

    capped = client.get("/api/dashboard/cancellations-latest?limit=2", headers=auth_a).get_json()
    assert len(capped) == 2
    assert capped[0]["checkinId"] == checkins[-1]["id"]


def test_the_cancelled_bills_page_defaults_to_every_cancellation_via_date_all(client, firms, admin):
    """The Cancelled Bills page's default view — every cancellation the firm
    has ever had, uncapped, newest first — reached via `?date=all` on the
    same endpoint the date-picker browser (`cancellations-today`) uses."""
    auth_a = headers(admin, firms[0].id)
    auth_b = headers(admin, firms[1].id)

    old = check_in(client, auth_a, "9000000001")
    cancel(client, auth_a, old["id"], "Emergency", 0)
    row = Cancellation.query.filter_by(checkin_id=old["id"]).one()
    row.cancelled_at = row.cancelled_at - timedelta(days=30)
    db.session.commit()

    recent = [check_in(client, auth_a, f"900000000{n}") for n in (2, 3, 4, 5)]
    for c in recent:
        cancel(client, auth_a, c["id"], "Parent request", 0)

    # A different firm's cancellation must never show up here.
    elsewhere = check_in(client, auth_b, "9000000009")
    cancel(client, auth_b, elsewhere["id"], "Emergency", 0)

    everything = client.get("/api/dashboard/cancellations-today?date=all", headers=auth_a).get_json()
    assert len(everything) == 5, "uncapped — the 30-day-old one included, no limit like the latest-3 widget"
    assert [r["checkinId"] for r in everything] == [c["id"] for c in reversed(recent)] + [old["id"]]

    # "all" is a deliberate special-case, not a silent catch-all for garbage input.
    bad = client.get("/api/dashboard/cancellations-today?date=nonsense", headers=auth_a)
    assert bad.status_code == 400


# ------------------------------------------------------- frequent customers ---

def test_frequent_customers_ranks_by_visits_and_ignores_cancelled_ones(client, firms, admin):
    auth = headers(admin, firms[0].id)
    customer, child = make_family("9000000001", kid_name="Aarav")
    for _ in range(2):
        session = client.post(
            "/api/checkins",
            json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
            headers=auth,
        ).get_json()[0]
        client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)
    scrapped = client.post(
        "/api/checkins",
        json={"customerId": customer.id, "childIds": [child.id], "plannedDuration": 30},
        headers=auth,
    ).get_json()[0]
    cancel(client, auth, scrapped["id"], "Emergency", PLAN_30)

    once = check_in(client, auth, "9000000002", duration=60)
    client.patch(f"/api/checkins/{once['id']}", json={}, headers=auth)

    rows = client.get("/api/dashboard/frequent-customers", headers=auth).get_json()
    assert [row["childName"] for row in rows] == ["Aarav", once["childName"]]
    assert rows[0]["totalVisits"] == 2, "a cancelled visit is not a visit"
    assert rows[0]["totalSpending"] == PLAN_30 * 2, "and its money is not spend"
    assert rows[0]["phone"] == "9000000001"
    assert rows[0]["lastVisit"]


def test_siblings_who_share_a_phone_each_get_their_own_row_and_childid(client, firms, admin):
    """One row per KID, not per family — two siblings who both visit often
    share a phone number, so a client must key its list by childId, not phone
    (keying by phone crashed the Android list — two rows, one shared key)."""
    auth = headers(admin, firms[0].id)
    parent = client.post("/api/customers", json={"phone": "9000000005"}, headers=auth).get_json()
    sibling_a = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Aarav", "dob": "12/04/2019", "gender": "Male"},
        headers=auth,
    ).get_json()
    sibling_b = client.post(
        "/api/children",
        json={"parentId": parent["id"], "name": "Ishaan", "dob": "01/01/2020", "gender": "Male"},
        headers=auth,
    ).get_json()
    for child in (sibling_a, sibling_b):
        session = client.post(
            "/api/checkins",
            json={"customerId": parent["id"], "childIds": [child["id"]], "plannedDuration": 30},
            headers=auth,
        ).get_json()[0]
        client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)

    rows = client.get("/api/dashboard/frequent-customers", headers=auth).get_json()
    matching = [r for r in rows if r["phone"] == "9000000005"]
    assert len(matching) == 2, "both siblings must appear, not collapsed into one row"
    assert {r["childId"] for r in matching} == {sibling_a["id"], sibling_b["id"]}


def test_a_freshly_checked_in_kid_already_counts_as_one_visit(client, firms, admin):
    """A visit is counted at check-in, not at checkout — a kid still playing
    right now must already read as 1, not 0 until they leave."""
    auth = headers(admin, firms[0].id)
    check_in(client, auth, "9000000003")
    rows = client.get("/api/dashboard/frequent-customers", headers=auth).get_json()
    assert len(rows) == 1
    assert rows[0]["totalVisits"] == 1


def test_an_extension_is_counted_once_in_a_kids_total_spend(client, firms, admin):
    """The same rule the day's revenue follows: ``paidAmount`` already carries
    the extension fee.

    ``analytics.frequent_customers`` sums ``paid_amount + extension_amount``,
    which charges the extension twice — the exact double count
    ``_revenue_totals`` was fixed for and this one wasn't. Total Spend on the
    Frequently Visited Customers screen therefore reads high for any kid who
    ever extended.
    """
    auth = headers(admin, firms[0].id)
    session = check_in(client, auth, "9000000001")
    extend(client, auth, session["id"])
    client.patch(f"/api/checkins/{session['id']}", json={}, headers=auth)

    rows = client.get("/api/dashboard/frequent-customers", headers=auth).get_json()
    assert rows[0]["totalSpending"] == PLAN_30 + EXTENSION


def test_frequent_customers_is_per_zone(client, firms, admin):
    auth_a, auth_b = headers(admin, firms[0].id), headers(admin, firms[1].id)
    check_in(client, auth_a, "9000000001")

    assert len(client.get("/api/dashboard/frequent-customers", headers=auth_a).get_json()) == 1
    assert client.get("/api/dashboard/frequent-customers", headers=auth_b).get_json() == []


# ---------------------------------------------------------- monthly report ---

def test_the_monthly_report_totals_the_month_and_lists_its_refunds(client, firms, admin):
    auth = headers(admin, firms[0].id)
    kept = check_in(client, auth, "9000000001")
    client.patch(f"/api/checkins/{kept['id']}", json={}, headers=auth)
    refunded = check_in(client, auth, "9000000002", method="upi")
    cancel(client, auth, refunded["id"], "Kid injured", PLAN_30)

    now_ist = datetime.utcnow() + IST_OFFSET
    report = client.get(
        f"/api/dashboard/monthly-report?year={now_ist.year}&month={now_ist.month}", headers=auth
    ).get_json()

    assert report["summary"]["totalBills"] == 1
    assert report["summary"]["totalRevenue"] == PLAN_30
    assert report["summary"]["cashCollection"] == PLAN_30
    assert report["summary"]["upiCollection"] == 0
    assert report["summary"]["cancelledCount"] == 1
    assert report["summary"]["refundTotal"] == PLAN_30
    assert len(report["cancellations"]) == 1
    assert report["cancellations"][0]["reason"] == "Kid injured"


def test_the_monthly_report_leaves_out_a_bill_from_another_month(client, firms, admin):
    auth = headers(admin, firms[0].id)
    this_month = check_in(client, auth, "9000000001")
    last_month = check_in(client, auth, "9000000002")
    backdate(last_month["id"], days=40)

    now_ist = datetime.utcnow() + IST_OFFSET
    report = client.get(
        f"/api/dashboard/monthly-report?year={now_ist.year}&month={now_ist.month}", headers=auth
    ).get_json()
    assert report["summary"]["totalBills"] == 1
    assert this_month["id"] != last_month["id"]


def test_a_month_outside_the_calendar_is_refused(client, firms, admin):
    auth = headers(admin, firms[0].id)
    response = client.get("/api/dashboard/monthly-report?month=13", headers=auth)
    assert response.status_code == 400
    assert "between 1 and 12" in response.get_json()["error"]

    # 0 and a non-numeric month read as "not specified" and fall back to the
    # current month rather than erroring — the report always has something to
    # show, which is what the screen's own month picker relies on.
    for month in ("0", "abc", ""):
        fallback = client.get(f"/api/dashboard/monthly-report?month={month}", headers=auth)
        assert fallback.status_code == 200, month
        assert "summary" in fallback.get_json()


def test_a_manager_cannot_read_the_chains_admin_reports(client, firms):
    make_user("mgr@fkm.in", "manager", firms[0].id)
    auth = headers(login(client, "mgr@fkm.in"))
    for path in (
        "/api/dashboard/super-admin-summary",
        "/api/dashboard/frequent-customers",
        "/api/dashboard/monthly-report",
    ):
        assert client.get(path, headers=auth).status_code == 403, path
    # Their own branch summary is theirs to read.
    assert client.get("/api/dashboard/manager-summary", headers=auth).status_code == 200
