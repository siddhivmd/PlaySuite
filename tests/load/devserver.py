"""A seeded server on port 5000 with one kid already checked in.

For driving the real app against something that is not production: point a debug
build at http://10.0.2.2:5000/ (the emulator's alias for the host loopback) and
sign in as admin@load.test / pw12345.

    python tests/load/devserver.py
"""
import time

import harness
import run_load


def main():
    server = harness.LoadServer(families=3)
    server.port = 5000
    server.base = "http://127.0.0.1:5000"
    server.seed()
    server.start()

    admin = run_load.Client(server.base, "admin@load.test", server.firms[0])
    customer_id, child_id = server.fresh_family()
    created = admin.post("/api/checkins", {
        "customerId": customer_id, "childIds": [child_id],
        "plannedDuration": 30, "paymentMethod": "cash",
    })
    if created.status_code != 201:
        print(f"check-in failed: {created.status_code} {created.text[:300]}", flush=True)
        raise SystemExit(1)
    row = created.json()[0]
    print(f"checked in: {row['childName']} ({row['billNumber']})", flush=True)
    print(f"login: admin@load.test / {harness.PASSWORD}   zones {server.firms}", flush=True)
    print("READY on http://127.0.0.1:5000", flush=True)

    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
