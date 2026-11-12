"""Load, stress and concurrency-correctness runs against a local seeded server.

    python run_load.py            # everything
    python run_load.py read       # one section: read|write|race|stress|soak

Read the caveats in harness.py before quoting any throughput number. The
`race` section is the one whose findings transfer directly to production:
two requests contending for the same row contend the same way on MySQL.
"""
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

import harness

TIMEOUT = 30


def pct(values, p):
    if not values:
        return 0.0
    ordered = sorted(values)
    k = min(int(round((p / 100.0) * (len(ordered) - 1))), len(ordered) - 1)
    return ordered[k]


class Client:
    """One worker's session. Connection reuse matters: without it the run
    measures TCP setup as much as it measures the application."""

    def __init__(self, base, email, firm_id=None):
        self.base = base
        self.session = requests.Session()
        r = self.session.post(base + "/api/auth/login",
                              json={"email": email, "password": harness.PASSWORD}, timeout=TIMEOUT)
        r.raise_for_status()
        self.headers = {"Authorization": "Bearer " + r.json()["token"]}
        if firm_id is not None:
            self.headers["X-Firm-Id"] = str(firm_id)

    def get(self, path):
        return self.session.get(self.base + path, headers=self.headers, timeout=TIMEOUT)

    def post(self, path, payload):
        return self.session.post(self.base + path, json=payload, headers=self.headers, timeout=TIMEOUT)

    def patch(self, path, payload=None):
        return self.session.patch(self.base + path, json=payload or {}, headers=self.headers, timeout=TIMEOUT)


def timed(fn):
    start = time.perf_counter()
    try:
        response = fn()
        return (time.perf_counter() - start) * 1000, response.status_code
    except Exception as exc:  # noqa: BLE001
        return (time.perf_counter() - start) * 1000, type(exc).__name__


def report(name, latencies, codes, seconds):
    ok = sum(n for c, n in codes.items() if isinstance(c, int) and 200 <= c < 300)
    total = sum(codes.values())
    bad = total - ok
    rps = total / seconds if seconds else 0
    print("  {:<24} {:>6} reqs {:>7.1f} rps  p50 {:>7.1f}ms  p95 {:>8.1f}ms  p99 {:>8.1f}ms  errors {}/{}".format(
        name, total, rps, pct(latencies, 50), pct(latencies, 95), pct(latencies, 99), bad, total))
    if bad:
        detail = ", ".join(
            "{}x{}".format(c, n) for c, n in sorted(codes.items(), key=lambda kv: str(kv[0]))
            if not (isinstance(c, int) and 200 <= c < 300))
        print("  {:<24} `-- {}".format("", detail))
    return rps, pct(latencies, 95), (bad / total if total else 0)


READ_PATHS = [
    "/api/checkins?status=checked_in",
    "/api/checkins",
    "/api/customers",
    "/api/children",
    "/api/dashboard/manager-summary",
    "/api/dashboard/super-admin-summary",
    "/api/dashboard/frequent-customers",
    "/api/dashboard/cancellations-today",
    "/api/invoices",
    "/api/system-config",
]


def _read_batch(client, count):
    out = []
    for i in range(count):
        path = READ_PATHS[i % len(READ_PATHS)]
        out.append(timed(lambda p=path: client.get(p)))
    return out


def read_load(server, levels=(1, 2, 4, 8, 16, 32), per_worker=25):
    print("\nREAD LOAD - mixed dashboard/list endpoints, rising concurrency")
    for workers in levels:
        clients = [Client(server.base, "admin@load.test", server.firms[0]) for _ in range(workers)]
        latencies, codes = [], Counter()
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_read_batch, c, per_worker) for c in clients]
            for f in as_completed(futures):
                for ms, code in f.result():
                    latencies.append(ms)
                    codes[code] += 1
        report("concurrency " + str(workers), latencies, codes, time.perf_counter() - start)


def write_load(server, workers=8, per_worker=10):
    print("\nWRITE LOAD - concurrent check-ins (SQLite write lock is the ceiling here)")
    clients = [Client(server.base, "admin@load.test", server.firms[0]) for _ in range(workers)]
    latencies, codes = [], Counter()

    def batch(client):
        out = []
        for _ in range(per_worker):
            customer_id, child_id = server.fresh_family()
            body = {"customerId": customer_id, "childIds": [child_id],
                    "plannedDuration": 30, "paymentMethod": "cash"}
            out.append(timed(lambda b=body: client.post("/api/checkins", b)))
        return out

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(batch, c) for c in clients]):
            for ms, code in f.result():
                latencies.append(ms)
                codes[code] += 1
    report("check-in x" + str(workers), latencies, codes, time.perf_counter() - start)


def _check(label, ok, detail):
    print("  [{}] {}".format("PASS" if ok else "FAIL", label))
    if detail:
        print("         " + detail)
    return ok


def _client(server):
    return Client(server.base, "admin@load.test", server.firms[0])


def _new_session(admin, server):
    customer_id, child_id = server.fresh_family()
    body = {"customerId": customer_id, "childIds": [child_id],
            "plannedDuration": 30, "paymentMethod": "cash"}
    return admin.post("/api/checkins", body).json()[0]


def races(server, fanout=12):
    """Where the real bugs live: two staff tapping the same button at once."""
    print("\nCONCURRENCY CORRECTNESS - {} simultaneous attempts per scenario".format(fanout))
    admin = _client(server)
    passed = []

    # 1. Bill numbers come from a SELECT-then-INSERT loop. If two check-ins read
    #    the same free number before either commits, both can take it.
    families = [server.fresh_family() for _ in range(fanout)]

    def do_checkin(family):
        body = {"customerId": family[0], "childIds": [family[1]],
                "plannedDuration": 30, "paymentMethod": "cash"}
        return _client(server).post("/api/checkins", body)

    with ThreadPoolExecutor(max_workers=fanout) as pool:
        responses = list(pool.map(do_checkin, families))
    created = [r.json()[0] for r in responses if r.status_code == 201]
    bills = [c["billNumber"] for c in created]
    dupes = [b for b, n in Counter(bills).items() if n > 1]
    passed.append(_check(
        "concurrent check-ins get unique bill numbers",
        not dupes and len(created) == fanout,
        "{}/{} created, {} distinct numbers{}".format(
            len(created), fanout, len(set(bills)),
            ", DUPLICATED: " + str(dupes) if dupes else "")))

    # 2. A double-tapped checkout must bill once.
    session = _new_session(admin, server)
    with ThreadPoolExecutor(max_workers=fanout) as pool:
        outs = list(pool.map(
            lambda _: _client(server).patch("/api/checkins/{}".format(session["id"])), range(fanout)))
    ok_count = sum(1 for r in outs if r.status_code == 200)
    mine = [i for i in admin.get("/api/invoices").json() if i.get("checkinId") == session["id"]]
    passed.append(_check(
        "a double-tapped checkout bills once",
        len(mine) == 1,
        "{}/{} returned 200, {} invoice row(s) written".format(ok_count, fanout, len(mine))))

    # 3. Cancel and checkout racing for the same session: one outcome, not both.
    session = _new_session(admin, server)

    def cancel_or_checkout(i):
        c = _client(server)
        if i % 2:
            return c.post("/api/checkins/{}/cancel".format(session["id"]),
                          {"reason": "Emergency", "refundAmount": 0})
        return c.patch("/api/checkins/{}".format(session["id"]))

    with ThreadPoolExecutor(max_workers=fanout) as pool:
        codes = [r.status_code for r in pool.map(cancel_or_checkout, range(fanout))]
    final = [c for c in admin.get("/api/checkins").json() if c["id"] == session["id"]][0]
    invoices = [i for i in admin.get("/api/invoices").json() if i.get("checkinId") == session["id"]]
    cancellations = [c for c in admin.get("/api/dashboard/cancellations-today").json()
                     if c["checkinId"] == session["id"]]
    settled_once = not (invoices and cancellations)
    passed.append(_check(
        "cancel racing checkout settles as one or the other, not both",
        final["status"] in ("checked_out", "cancelled") and settled_once,
        "final status {}, {} ok of {}, {} invoice(s), {} cancellation(s)".format(
            final["status"], sum(1 for c in codes if c == 200), fanout,
            len(invoices), len(cancellations))))

    # 4. The refund ceiling is paid_amount. Concurrent cancels must not each pay out.
    session = _new_session(admin, server)
    paid = session.get("paidAmount") or session.get("baseAmount")
    with ThreadPoolExecutor(max_workers=fanout) as pool:
        outs = list(pool.map(
            lambda _: _client(server).post("/api/checkins/{}/cancel".format(session["id"]),
                                           {"reason": "Parent request", "refundAmount": paid}),
            range(fanout)))
    accepted = sum(1 for r in outs if r.status_code == 200)
    rows = [c for c in admin.get("/api/dashboard/cancellations-today").json()
            if c["checkinId"] == session["id"]]
    refunded = sum(float(c["refundAmount"]) for c in rows)
    passed.append(_check(
        "concurrent cancels refund the session once",
        len(rows) == 1 and refunded <= float(paid) + 0.001,
        "{}/{} accepted, {} cancellation row(s), refunded {} of {} paid".format(
            accepted, fanout, len(rows), refunded, paid)))

    # 5. The one-time extension must be chargeable once.
    session = _new_session(admin, server)
    with ThreadPoolExecutor(max_workers=fanout) as pool:
        outs = list(pool.map(
            lambda _: _client(server).patch("/api/checkins/{}/extend".format(session["id"]),
                                            {"paymentMethod": "cash"}), range(fanout)))
    accepted = sum(1 for r in outs if r.status_code == 200)
    after = [c for c in admin.get("/api/checkins").json() if c["id"] == session["id"]][0]
    base = float(session.get("baseAmount") or 0)
    extension = float(after.get("extensionAmount") or 0)
    charged = float(after.get("paidAmount") or 0)
    passed.append(_check(
        "the one-time extension is charged once",
        accepted == 1 and abs(charged - (base + extension)) < 0.001,
        "{}/{} accepted, extension {}, paid {} against base {}".format(
            accepted, fanout, extension, charged, base)))

    return passed


def soak(server, seconds=180, workers=12):
    """Sustained mixed traffic, reported per minute, to catch drift a burst hides.

    Buckets holding only a handful of requests are dropped from the comparison:
    the last one always catches workers winding down, and comparing against a
    12-request tail reports a leak that is not there.
    """
    print(f"\nSOAK - {workers} workers, mixed read/write, {seconds}s")
    buckets, codes = {}, Counter()
    started = time.perf_counter()
    stop_at = started + seconds

    def worker(_):
        client = Client(server.base, "admin@load.test", server.firms[0])
        i = 0
        while time.perf_counter() < stop_at:
            i += 1
            if i % 5 == 0:                      # ~20% writes, like a real desk
                customer_id, child_id = server.fresh_family()
                body = {"customerId": customer_id, "childIds": [child_id],
                        "plannedDuration": 30, "paymentMethod": "cash"}
                ms, code = timed(lambda b=body: client.post("/api/checkins", b))
            else:
                path = READ_PATHS[i % len(READ_PATHS)]
                ms, code = timed(lambda p=path: client.get(p))
            buckets.setdefault(int((time.perf_counter() - started) // 60), []).append(ms)
            codes[code] += 1

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(worker, range(workers)))

    print("  minute  requests      p50       p95       max")
    for minute in sorted(buckets):
        v = buckets[minute]
        print("  {:>6}  {:>8}  {:>7.1f}ms {:>8.1f}ms {:>8.1f}ms".format(
            minute + 1, len(v), pct(v, 50), pct(v, 95), max(v)))

    total = sum(codes.values())
    bad = total - sum(n for c, n in codes.items() if isinstance(c, int) and 200 <= c < 300)
    print(f"  {total} requests, {bad} errors")

    # Only minutes that actually carried load are comparable.
    full = [m for m in sorted(buckets) if len(buckets[m]) >= 100]
    if len(full) >= 2:
        first, last = pct(buckets[full[0]], 50), pct(buckets[full[-1]], 50)
        print("  p50 drift across {} full minutes: {:.2f}x ({:.0f}ms -> {:.0f}ms)".format(
            len(full), last / max(first, 0.001), first, last))
    else:
        print("  too few full minutes to judge drift")


def stress(server, levels=(16, 32, 64, 96, 128), per_worker=8):
    """Ramp until it bends: watch p95 and the error rate, not the rps."""
    print("\nSTRESS - ramping past comfortable concurrency")
    for workers in levels:
        try:
            clients = [Client(server.base, "admin@load.test", server.firms[0]) for _ in range(workers)]
        except Exception as exc:  # noqa: BLE001
            print("  concurrency {}: could not even log in - {}".format(workers, type(exc).__name__))
            break
        latencies, codes = [], Counter()
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for f in as_completed([pool.submit(_read_batch, c, per_worker) for c in clients]):
                for ms, code in f.result():
                    latencies.append(ms)
                    codes[code] += 1
        _, _, err = report("concurrency " + str(workers), latencies, codes, time.perf_counter() - start)
        if err > 0.02:
            print("  -> error rate {:.1%} above 2% at {} concurrent; that is the knee".format(err, workers))
            break


def main():
    section = sys.argv[1] if len(sys.argv) > 1 else "all"
    print("Kids Branch - local load harness (SQLite + Flask threaded server)")
    server = harness.LoadServer(families=40).seed().start()
    print("server on {}, zones {}".format(server.base, server.firms))
    race_results = []
    try:
        if section in ("all", "read"):
            read_load(server)
        if section in ("all", "write"):
            write_load(server)
        if section in ("all", "race"):
            race_results = races(server)
        if section in ("all", "stress"):
            stress(server)
        if section == "soak":
            soak(server)
    finally:
        server.stop()

    if race_results:
        failed = race_results.count(False)
        print("\nCorrectness: {}/{} scenarios passed{}".format(
            race_results.count(True), len(race_results),
            " - {} FAILED".format(failed) if failed else ""))
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
