"""The concurrency scenarios, as tests that can fail a build.

Skipped by default: each one boots a real threaded server and fires dozens of
simultaneous requests, which takes seconds rather than milliseconds and would
slow every ordinary ``pytest tests/`` run. Opt in with::

    FKM_CONCURRENCY=1 python -m pytest tests/load/test_concurrency.py -v

The fanout is deliberately high. At a fanout of 12 every scenario passes; the
bill-number collision only appears somewhere above 30, which is precisely why
it survived this long — reception never taps that fast, but two tills plus a
retrying phone on a slow connection is the same shape of event.

These findings transfer to production even though this harness runs on SQLite:
SQLite serialises writes, so if a race shows up *here* it is strictly easier to
hit on MySQL, where the writes actually overlap.
"""
import os

import pytest

import harness
import run_load

FANOUT = int(os.environ.get("FKM_CONCURRENCY_FANOUT", "40"))

pytestmark = pytest.mark.skipif(
    os.environ.get("FKM_CONCURRENCY") != "1",
    reason="slow: set FKM_CONCURRENCY=1 to run the concurrency suite",
)


@pytest.fixture(scope="module")
def server():
    running = harness.LoadServer(families=10).seed().start()
    yield running
    running.stop()


@pytest.fixture
def admin(server):
    return run_load._client(server)


def test_concurrent_checkins_get_unique_bill_numbers(server):
    """A bill number is the only handle on a receipt. Two families holding the
    same one means ``/api/checkins/receipt/<bill_number>.pdf`` cannot tell them
    apart, and the day's takings reconcile against a number that names two
    different transactions.

    ``_next_bill_number`` picks a millisecond stamp, asks whether it is taken,
    and inserts — with nothing between the asking and the inserting, and no
    unique constraint underneath to catch it.
    """
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    families = [server.fresh_family() for _ in range(FANOUT)]

    def check_in(family):
        body = {"customerId": family[0], "childIds": [family[1]],
                "plannedDuration": 30, "paymentMethod": "cash"}
        return run_load._client(server).post("/api/checkins", body)

    with ThreadPoolExecutor(max_workers=FANOUT) as pool:
        responses = list(pool.map(check_in, families))

    created = [r.json()[0] for r in responses if r.status_code == 201]
    bills = [c["billNumber"] for c in created]
    duplicated = sorted(b for b, n in Counter(bills).items() if n > 1)
    assert not duplicated, (
        f"{len(bills) - len(set(bills))} of {len(bills)} check-ins shared a bill "
        f"number: {duplicated}"
    )


def test_the_one_time_extension_is_charged_once(server, admin):
    """"One-time" is the whole rule: a 30-minute session may be extended to 60
    once, for one fee. ``extend_checkin`` guards on ``checkin.extended``, reads
    it, and only later writes it — so simultaneous taps all read False and all
    proceed.

    The stored total can still look right afterwards, because each writer
    computes ``paid_amount + fee`` from the same stale read and the last write
    wins. That is luck, not correctness: the same race with the writes spread
    slightly further apart bills the parent for every tap.
    """
    from concurrent.futures import ThreadPoolExecutor

    session = run_load._new_session(admin, server)

    with ThreadPoolExecutor(max_workers=FANOUT) as pool:
        responses = list(pool.map(
            lambda _: run_load._client(server).patch(
                f"/api/checkins/{session['id']}/extend", {"paymentMethod": "cash"}),
            range(FANOUT)))

    accepted = [r for r in responses if r.status_code == 200]
    assert len(accepted) == 1, (
        f"{len(accepted)} of {FANOUT} simultaneous extensions were accepted; "
        "exactly one may be"
    )


def test_a_double_tapped_checkout_bills_once(server, admin):
    session = run_load._new_session(admin, server)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=FANOUT) as pool:
        list(pool.map(lambda _: run_load._client(server).patch(
            f"/api/checkins/{session['id']}"), range(FANOUT)))

    invoices = [i for i in admin.get("/api/invoices").json()
                if i.get("checkinId") == session["id"]]
    assert len(invoices) == 1, f"{len(invoices)} invoice rows for one checkout"


def test_concurrent_cancels_refund_once(server, admin):
    session = run_load._new_session(admin, server)
    paid = float(session.get("paidAmount") or session.get("baseAmount"))
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=FANOUT) as pool:
        list(pool.map(lambda _: run_load._client(server).post(
            f"/api/checkins/{session['id']}/cancel",
            {"reason": "Parent request", "refundAmount": paid}), range(FANOUT)))

    rows = [c for c in admin.get("/api/dashboard/cancellations-today").json()
            if c["checkinId"] == session["id"]]
    refunded = sum(float(c["refundAmount"]) for c in rows)
    assert len(rows) == 1, f"{len(rows)} cancellation rows for one session"
    assert refunded <= paid + 0.001, f"refunded {refunded} against {paid} paid"


def test_cancel_racing_checkout_settles_once(server, admin):
    """A session is either checked out or cancelled. Never filed as both."""
    from concurrent.futures import ThreadPoolExecutor

    session = run_load._new_session(admin, server)

    def act(i):
        client = run_load._client(server)
        if i % 2:
            return client.post(f"/api/checkins/{session['id']}/cancel",
                               {"reason": "Emergency", "refundAmount": 0})
        return client.patch(f"/api/checkins/{session['id']}")

    with ThreadPoolExecutor(max_workers=FANOUT) as pool:
        list(pool.map(act, range(FANOUT)))

    invoices = [i for i in admin.get("/api/invoices").json()
                if i.get("checkinId") == session["id"]]
    cancellations = [c for c in admin.get("/api/dashboard/cancellations-today").json()
                     if c["checkinId"] == session["id"]]
    assert not (invoices and cancellations), (
        "the same session was both invoiced and refunded: "
        f"{len(invoices)} invoice(s), {len(cancellations)} cancellation(s)"
    )
