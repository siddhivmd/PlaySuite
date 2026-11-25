"""Builds the Funkey Monkey client-demo database.

    python scripts/seed_funkeymonkey_demo.py            # (re)builds demo/funkeymonkey_demo.db

Run it on the morning of the demo: everything is placed relative to *today*
(two weeks of history, today's floor, upcoming parties).

Separation from real data
-------------------------
The script forces ``DEMO=1`` before the app is imported, which points the app
at its own SQLite file (``demo/funkeymonkey_demo.db``, see app/config.py). It
never touches MySQL or ``funkeymonkey.db``. Start the demo server the same
way: ``DEMO=1 flask --app wsgi run``.

How the data is made
--------------------
Through the real HTTP API, as the screens would do it — ticket sales, gate
scans, waivers signed on the public page, online party bookings paid on the
simulated gateway, counter bookings, café and retail sales, tabs. Rows for
past days are then back-dated, so the dashboards show history. Nothing is
inserted that the application itself could not have produced.
"""
import base64
import io
import os
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

os.environ["DEMO"] = "1"
os.environ["SCHEDULER_ENABLED"] = "false"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from werkzeug.security import generate_password_hash  # noqa: E402

from app import create_app  # noqa: E402
from app.config import DEMO_DB_PATH, DevelopmentConfig  # noqa: E402
from app.extensions import db  # noqa: E402

PASSWORD = "Demo@2026"
IST = timedelta(hours=5, minutes=30)
random.seed(16112026)

ACCOUNTS = [
    ("Ananya Rao", "admin@funkeymonkey.demo", "super_admin"),
    ("Vikram Mehta", "manager@funkeymonkey.demo", "manager"),
    ("Pooja Nair", "reception@funkeymonkey.demo", "staff"),
    ("Rohit Pawar", "gate@funkeymonkey.demo", "gate_operator"),
    ("Sneha Kulkarni", "parties@funkeymonkey.demo", "party_manager"),
    ("Arjun Desai", "cafe@funkeymonkey.demo", "cafe_staff"),
    ("Kavya Iyer", "shop@funkeymonkey.demo", "retail_staff"),
    ("Manish Gupta", "accounts@funkeymonkey.demo", "accountant"),
]

FAMILIES = [
    ("Rahul Sharma", "9876543210", "rahul.sharma@example.com", [("Aarav", 7), ("Anaya", 4)]),
    ("Priya Menon", "9823011122", "priya.menon@example.com", [("Kabir", 6)]),
    ("Amit Joshi", "9822334455", "", [("Ishaan", 8), ("Myra", 5)]),
    ("Neha Kapoor", "9811223344", "neha.k@example.com", [("Vivaan", 5)]),
    ("Sanjay Patil", "9765432109", "", [("Arnav", 9)]),
    ("Divya Reddy", "9890011223", "divya.reddy@example.com", [("Diya", 6), ("Reyansh", 3)]),
    ("Karan Malhotra", "9850123456", "", [("Advik", 7)]),
    ("Meera Iyer", "9845678901", "meera.iyer@example.com", [("Saanvi", 4)]),
    ("Rakesh Verma", "9812345670", "", [("Vihaan", 10), ("Kiara", 7)]),
    ("Sunita Deshpande", "9898765432", "", [("Atharv", 6)]),
    ("Farhan Shaikh", "9867001234", "farhan.s@example.com", [("Zayan", 5), ("Inaya", 8)]),
    ("Gauri Kulkarni", "9819876543", "", [("Shaurya", 7)]),
    ("Harish Nambiar", "9881234567", "", [("Aadhya", 5)]),
    ("Isha Bansal", "9930011223", "isha.bansal@example.com", [("Krish", 6)]),
    ("Jatin Chawla", "9920012345", "", [("Riya", 9), ("Om", 4)]),
    ("Lata Pillai", "9870098765", "", [("Ayaan", 3)]),
    ("Mohit Saxena", "9860543210", "mohit.saxena@example.com", [("Avni", 8)]),
    ("Nikita Bhosale", "9850987654", "", [("Rudra", 6)]),
    ("Omkar Jadhav", "9822776655", "", [("Tara", 5), ("Yash", 9)]),
    ("Pallavi Shetty", "9845098765", "pallavi.s@example.com", [("Aditi", 7)]),
    ("Qasim Ansari", "9819012345", "", [("Ayaan", 6)]),
    ("Ritu Agarwal", "9899012345", "ritu.agarwal@example.com", [("Navya", 4), ("Dev", 8)]),
]


def signature_png():
    """A plausible hand-drawn signature as a PNG data URL (what the waiver
    page's signature pad produces)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (360, 120), (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    x, y = 20, 70
    pts = []
    for i in range(46):
        x += random.randint(4, 9)
        y = 70 + int(28 * random.uniform(-1, 1) * (1 if i % 3 else 0.4))
        pts.append((x, y))
    d.line(pts, fill=(26, 34, 48, 255), width=3, joint="curve")
    d.line([(30, 95), (300, 92)], fill=(26, 34, 48, 255), width=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class Demo:
    def __init__(self):
        DEMO_DB_PATH.parent.mkdir(exist_ok=True)
        if DEMO_DB_PATH.exists():
            DEMO_DB_PATH.unlink()

        class Config(DevelopmentConfig):
            SQLALCHEMY_DATABASE_URI = f"sqlite:///{DEMO_DB_PATH}"
            SQLALCHEMY_ENGINE_OPTIONS = {}
            WHATSAPP_SEND_IN_BACKGROUND = False
            SCHEDULER_ENABLED = False
            DEBUG = False

        self.app = create_app(Config)
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.client = self.app.test_client()
        from app.models import Firm

        self.firm = Firm.query.filter_by(code="FKM").first()
        self.tokens = {}
        self.today = (datetime.utcnow() + IST).date()

    # ── helpers ──────────────────────────────────────────────────────────
    def call(self, method, url, who=None, json=None, expect=(200, 201)):
        headers = {}
        if who:
            headers["Authorization"] = "Bearer " + self.tokens[who]
            headers["X-Firm-Id"] = str(self.firm.id)
        response = self.client.open(url, method=method, json=json, headers=headers)
        if response.status_code not in expect:
            raise RuntimeError(f"{method} {url} -> {response.status_code}: {response.get_json()}")
        return response.get_json()

    @staticmethod
    def at(day, hour, minute=0):
        """UTC datetime for an IST wall-clock time on ``day``."""
        return datetime(day.year, day.month, day.day, hour, minute) - IST

    # ── steps ────────────────────────────────────────────────────────────
    def setup_branch(self):
        from app.fm_models import FmSettings
        from app.models import AdminUser, GiftOption, SystemConfig

        firm = self.firm
        firm.name = "Funkey Monkey"
        firm.address = "Funkey Monkey Play Arena, Demo Branch"
        firm.phone = "9000012345"
        firm.gstin = "27AAAAA0000A1Z5"
        config = SystemConfig.query.filter_by(firm_id=firm.id).first()
        config.new_features = True
        config.socks_stock = 250
        config.whatsapp_receipts = False
        for name in ("Bubble Wand", "Mini Puzzle", "Sticker Pack"):
            db.session.add(GiftOption(firm_id=firm.id, name=name, stock_quantity=80, active=True))
        settings = FmSettings.query.filter_by(firm_id=firm.id).first()
        settings.play_capacity = 60
        for name, email, role in ACCOUNTS:
            db.session.add(AdminUser(email=email, name=name, role=role, active=True,
                                     password_hash=generate_password_hash(PASSWORD),
                                     firm_id=None if role == "super_admin" else firm.id))
        db.session.commit()
        for name, email, role in ACCOUNTS:
            token = self.call("POST", "/api/auth/login", json={"email": email, "password": PASSWORD})["token"]
            self.tokens[role] = token
        # The Super Admin works in the one branch.
        self.call("POST", "/api/auth/active-firm", "super_admin", {"firmId": self.firm.id})
        print(f"  branch + {len(ACCOUNTS)} accounts")

    def enquiries(self):
        """Birthday enquiries from every lead source (scripts/seed_demo_enquiries.py)."""
        from app.models import AdminUser
        from seed_demo_enquiries import seed_enquiries

        manager = AdminUser.query.filter_by(role="manager", firm_id=self.firm.id).first()
        count = seed_enquiries(self.client, self.tokens["super_admin"], self.firm.id,
                               manager.id if manager else None)
        print(f"  {count} birthday enquiries from every lead source")

    def sign_waivers(self):
        signed = 0
        for i, (parent, phone, email, kids) in enumerate(FAMILIES):
            if parent == "Rahul Sharma":
                continue  # signs live during Demo 1
            self.call("POST", "/api/public/waivers", json={
                "parentName": parent, "phone": phone, "email": email, "children": [k for k, _ in kids],
                "emergencyName": "Grandparent", "emergencyPhone": "9" + phone[1:][::-1],
                "medicalNotes": "Mild peanut allergy" if i % 7 == 3 else "",
                "acceptedTerms": True, "acceptedSafety": True, "signature": signature_png(),
                "channel": "counter" if i % 3 == 0 else "self",
            })
            signed += 1
        # Back-date them across the last few weeks.
        from app.fm_models import WaiverSignature

        for row in WaiverSignature.query.all():
            back = timedelta(days=random.randint(1, 40), hours=random.randint(0, 8))
            row.signed_at -= back
            row.expires_at -= back
        db.session.commit()
        print(f"  {signed} waivers")

    def topup_stock(self):
        from app.fm_models import Product

        for product in Product.query.filter_by(firm_id=self.firm.id).all():
            if product.sku in ("CF-DS-003", "RT-TY-004"):
                continue  # left low on purpose — the low-stock alert
            self.call("POST", "/api/pos/stock", "manager", {
                "productId": product.id, "type": "purchase", "quantity": 120,
                "unitCost": float(product.cost_price or 0), "reference": "PO-OPENING", "note": "Opening stock"})
        print("  stock purchases")

    def ticket_types(self):
        rows = self.call("GET", "/api/ticket-types", "staff")
        return {r["name"]: r for r in rows}

    def sell(self, family, kids, pass_name, method, discount=None, who="staff"):
        parent, phone, email, _ = family
        body = {"phone": phone, "parentName": parent, "email": email,
                "ticketTypeId": self.passes[pass_name]["id"], "paymentMethod": method,
                "kids": [{"name": n, "age": a} for n, a in kids]}
        if discount:
            body["discount"] = discount
        return self.call("POST", "/api/tickets/orders", who, body)

    def history(self, days=13):
        """Two weeks of trading: tickets, entries/exits and café/retail sales."""
        from app.fm_models import GateScan, GateTicket, Payment, PosOrder, Product, StockMovement, TicketOrder
        from app.models import CheckinSession

        products = {p.sku: p for p in Product.query.filter_by(firm_id=self.firm.id)}
        cafe = ["CF-PZ-001", "CF-PZ-002", "CF-BG-001", "CF-SW-001", "CF-BV-001", "CF-BV-002", "CF-BV-004",
                "CF-SN-001", "CF-SN-002", "CF-DS-001", "CF-DS-002", "CF-BV-003"]
        retail = ["RT-TY-001", "RT-TY-002", "RT-GF-002", "RT-MR-001", "RT-AC-001", "RT-MR-002"]
        weights = {"1 Hour Play Pass": 4, "2 Hour Play Pass": 5, "3 Hour Play Pass": 2, "Full Day Pass": 1}
        pass_pool = [p for p, w in weights.items() for _ in range(w)]
        tickets_made = orders_made = 0

        for back in range(days, 0, -1):
            day = self.today - timedelta(days=back)
            weekend = day.weekday() >= 5
            visits = random.randint(9, 13) if weekend else random.randint(4, 7)
            for _ in range(visits):
                family = random.choice(FAMILIES[1:])
                kids = family[3] if random.random() < .6 else family[3][:1]
                pass_name = random.choice(pass_pool)
                method = random.choice(["upi", "upi", "upi", "cash", "card"])
                sale = self.sell(family, kids, pass_name, method)
                hour = random.choice([11, 12, 13, 15, 16, 16, 17, 17, 18, 19])
                sold_at = self.at(day, hour, random.randint(0, 50))
                order = db.session.get(TicketOrder, sale["id"])
                order.created_at = sold_at
                for p in Payment.query.filter_by(source_type="ticket_order", source_id=order.id):
                    p.created_at = sold_at
                for t in GateTicket.query.filter_by(order_id=order.id):
                    entered = sold_at + timedelta(minutes=random.randint(1, 6))
                    played = min(t.minutes, 240) - random.randint(0, 15)
                    exited = entered + timedelta(minutes=max(played, 20))
                    t.created_at, t.entered_at, t.last_entered_at = sold_at, entered, entered
                    t.play_ends_at, t.exited_at = entered + timedelta(minutes=t.minutes), exited
                    t.valid_until = sold_at + timedelta(hours=12)
                    t.status, t.inside = "exited", False
                    db.session.add(GateScan(firm_id=self.firm.id, ticket_id=t.id, raw_code=t.ticket_number,
                                            direction="in", result="valid", message="Welcome",
                                            operator_name="Rohit Pawar", scanned_at=entered))
                    db.session.add(GateScan(firm_id=self.firm.id, ticket_id=t.id, raw_code=t.ticket_number,
                                            direction="out", result="exit", message="Goodbye",
                                            operator_name="Rohit Pawar", scanned_at=exited))
                    c = db.session.get(CheckinSession, t.checkin_id)
                    if c:
                        c.check_in_time, c.check_out_time = entered, exited
                        c.actual_duration = int((exited - entered).total_seconds() // 60)
                        c.total_amount, c.status = c.paid_amount, "checked_out"
                    tickets_made += 1
                db.session.commit()

                # About two thirds of families eat or shop.
                if random.random() < .68:
                    items = [{"productId": products[random.choice(cafe)].id, "quantity": random.randint(1, 2)}
                             for _ in range(random.randint(1, 3))]
                    if random.random() < .3:
                        items.append({"productId": products[random.choice(retail)].id, "quantity": 1})
                    customer_id = order.customer_id
                    quote = self.call("POST", "/api/pos/quote", "cafe_staff", {"items": items})
                    pos = self.call("POST", "/api/pos/orders", "cafe_staff", {
                        "items": items, "mode": "pay", "customerId": customer_id,
                        "payments": [{"method": random.choice(["upi", "upi", "cash", "card"]),
                                      "amount": quote["total"]}]})
                    when = sold_at + timedelta(minutes=random.randint(30, 90))
                    row = db.session.get(PosOrder, pos["id"])
                    row.created_at = row.paid_at = when
                    for p in Payment.query.filter_by(source_type="pos_order", source_id=row.id):
                        p.created_at = when
                    for m in StockMovement.query.filter_by(reference=row.order_number):
                        m.created_at = when
                    db.session.commit()
                    orders_made += 1
        print(f"  history: {tickets_made} tickets, {orders_made} café/retail orders over {days} days")

    def _move_visit_back(self, order_id, minutes):
        """Moves one family's visit ``minutes`` earlier -- the sale, its
        payment, every kid's ticket, gate scans and play session together, so
        the times on every screen agree with each other and with the pass
        length (entry + pass minutes = play end)."""
        from app.fm_models import GateScan, GateTicket, Payment, TicketOrder
        from app.models import CheckinSession

        shift = timedelta(minutes=minutes)
        order = db.session.get(TicketOrder, order_id)
        order.created_at -= shift
        for p in Payment.query.filter_by(source_type="ticket_order", source_id=order.id):
            p.created_at -= shift
        for t in GateTicket.query.filter_by(order_id=order.id):
            for attr in ("created_at", "entered_at", "last_entered_at", "play_ends_at"):
                if getattr(t, attr):
                    setattr(t, attr, getattr(t, attr) - shift)
            for s in GateScan.query.filter_by(ticket_id=t.id, direction="in"):
                s.scanned_at -= shift
            c = db.session.get(CheckinSession, t.checkin_id) if t.checkin_id else None
            if c and c.check_in_time:
                c.check_in_time -= shift

    def today_floor(self):
        """Today: kids on the floor right now, a few already gone, one tab open."""
        from app.fm_models import GateTicket
        from app.models import CheckinSession

        # Spread today's entries over the last couple of hours so the hourly
        # chart has a shape — never earlier than opening (10:30 IST), however
        # early in the day the script is run. Each family's visit moves back
        # as one piece (_move_visit_back); most are still inside their paid
        # time, and every fourth family has run a little over, which is what a
        # real floor looks like and what the overstay alert is for.
        now = datetime.utcnow()
        since_open = int((now - self.at(self.today, 10, 30)).total_seconds() // 60)
        max_back = max(1, min(140, since_open))
        inside_families = [FAMILIES[i] for i in (1, 2, 3, 5, 6, 8, 10, 13, 16, 19)]
        for i, family in enumerate(inside_families):
            pass_name = random.choice(["1 Hour Play Pass", "2 Hour Play Pass", "3 Hour Play Pass"])
            sale = self.sell(family, family[3], pass_name, random.choice(["upi", "cash", "card"]),
                             discount={"type": "percent", "value": 10, "reason": "Member offer"} if i == 4 else None)
            for t in sale["tickets"]:
                self.call("POST", "/api/gate/scan", "gate_operator", {"code": "FMK1:" + t["token"], "direction": "in"})
            pass_minutes = self.passes[pass_name]["minutes"]
            limit = pass_minutes + 20 if i % 4 == 3 else pass_minutes - 10
            self._move_visit_back(sale["id"], random.randint(0, max(0, min(max_back, limit))))
        db.session.commit()

        # Two families who came and went this morning: an hour's pass, about
        # 50 minutes played, out a few minutes ago.
        for family in (FAMILIES[4], FAMILIES[11]):
            sale = self.sell(family, family[3], "1 Hour Play Pass", "upi")
            for t in sale["tickets"]:
                code = "FMK1:" + t["token"]
                self.call("POST", "/api/gate/scan", "gate_operator", {"code": code, "direction": "in"})
                self.call("POST", "/api/gate/scan", "gate_operator", {"code": code, "direction": "out"})
            played = max(0, min(since_open, random.randint(45, 55)))
            self._move_visit_back(sale["id"], played)
            for t in GateTicket.query.filter_by(order_id=sale["id"]):
                c = db.session.get(CheckinSession, t.checkin_id) if t.checkin_id else None
                if c and c.check_in_time and c.check_out_time:
                    c.actual_duration = int((c.check_out_time - c.check_in_time).total_seconds() // 60)
        db.session.commit()

        # Today's café, including a tab on a kid who is playing.
        from app.fm_models import Product

        products = {p.sku: p.id for p in Product.query.filter_by(firm_id=self.firm.id)}
        for family, skus, method in ((FAMILIES[2], ["CF-PZ-002", "CF-BV-002"], "upi"),
                                     (FAMILIES[8], ["CF-BG-002", "CF-SN-001", "CF-BV-004"], "card"),
                                     (FAMILIES[16], ["RT-TY-001"], "cash")):
            items = [{"productId": products[s], "quantity": 1} for s in skus]
            quote = self.call("POST", "/api/pos/quote", "cafe_staff", {"items": items})
            customer = self.call("GET", f"/api/pos/customers/search?q={family[1]}", "cafe_staff")[0]
            self.call("POST", "/api/pos/orders", "cafe_staff", {"items": items, "mode": "pay", "customerId": customer["id"],
                                                                "payments": [{"method": method, "amount": quote["total"]}]})
        tab_family = FAMILIES[5]
        customer = self.call("GET", f"/api/pos/customers/search?q={tab_family[1]}", "cafe_staff")[0]
        active = GateTicket.query.filter_by(customer_id=customer["id"], status="active").first()
        self.call("POST", "/api/pos/orders", "cafe_staff", {
            "items": [{"productId": products["CF-SN-002"], "quantity": 2}, {"productId": products["CF-BV-001"], "quantity": 2}],
            "mode": "tab", "customerId": customer["id"], "gateTicketId": active.id if active else None,
            "checkinId": active.checkin_id if active else None})
        print("  today's floor, café sales and one open tab")

    def parties(self):
        from app.fm_models import PartyBooking, PartySlot, Payment

        cfg = self.call("GET", "/api/public/party/config")
        packages = {p["name"]: p["id"] for p in cfg["packages"]}
        themes = {t["name"]: t["id"] for t in cfg["themes"]}
        services = {s["name"]: s["id"] for s in cfg["services"]}
        rooms = {r["name"]: r["id"] for r in cfg["rooms"]}
        slots = {s.label: s.id for s in PartySlot.query.filter_by(firm_id=self.firm.id)}

        def free_day(start_offset, weekday=None):
            d = self.today + timedelta(days=start_offset)
            while weekday is not None and d.weekday() != weekday:
                d += timedelta(days=1)
            return d

        def body(family, child, age, day, room, slot, package, kids, theme, extras, adults=10):
            return {"date": day.isoformat(), "roomId": rooms[room], "slotId": slots[slot], "packageId": packages[package],
                    "kids": kids, "adults": adults, "themeId": themes[theme], "serviceIds": [services[s] for s in extras],
                    "parentName": family[0], "phone": family[1], "email": family[2] or "", "childName": child,
                    "childAge": age, "acceptTerms": True}

        def pay_online(checkout):
            ref = checkout["orderRef"]
            sim = self.call("POST", f"/api/payments/simulate/{ref}", json={"outcome": "success", "method": "upi"})
            self.call("POST", "/api/payments/verify", json={"orderRef": ref, "paymentId": sim["paymentId"],
                                                            "signature": sim["signature"]})

        sat = free_day(1, 5)
        sun = sat + timedelta(days=1)
        plan = [
            # family idx, child, age, day, room, slot, package, kids, theme, extras, how
            (2, "Myra", 6, sat, "Jungle Hall", "Afternoon", "Premium", 18, "Princess", ["Birthday cake (1 kg)", "Photography (2 hours)", "Return gifts"], "deposit"),
            (9, "Atharv", 7, sat, "Treehouse Room", "Evening", "Basic", 12, "Superhero", ["Birthday cake (1 kg)"], "full"),
            (14, "Om", 5, sun, "Jungle Hall", "Late morning", "Deluxe", 24, "Jungle Safari", ["Party host / emcee", "Face painting", "Return gifts"], "deposit"),
            (17, "Rudra", 7, sun, "Banana Lounge", "Afternoon", "Basic", 10, "Space Explorer", [], "counter"),
            (21, "Navya", 5, self.today + timedelta(days=9), "Treehouse Room", "Afternoon", "Premium", 16, "Cartoon Carnival", ["Balloon decoration upgrade"], "deposit"),
            (12, "Aadhya", 6, self.today + timedelta(days=12), "Jungle Hall", "Evening", "Premium", 20, "Princess", ["Photography (2 hours)"], "full"),
            (15, "Ayaan", 4, self.today + timedelta(days=4), "Banana Lounge", "Late morning", "Basic", 8, "Cartoon Carnival", [], "awaiting"),
            (18, "Tara", 6, self.today + timedelta(days=6), "Treehouse Room", "Late morning", "Basic", 12, "Superhero", [], "cancel"),
        ]
        made = 0
        for idx, child, age, day, room, slot, package, kids, theme, extras, how in plan:
            fam = FAMILIES[idx]
            b = body(fam, child, age, day, room, slot, package, kids, theme, extras)
            if how == "counter":
                detail = self.call("POST", "/api/party/bookings", "party_manager", dict(b, payment={"method": "upi", "amount": 8000}))
                made += 1
                continue
            if how == "awaiting":
                # Taken at the counter with nothing paid yet: held as Pending
                # for 24 hours (party_booking.COUNTER_HOLD_HOURS), so the
                # "awaiting payment" alert and booking last the whole demo
                # day. An online hold would lapse 15 minutes after seeding.
                self.call("POST", "/api/party/bookings", "party_manager", b)
                made += 1
                continue
            b["paymentOption"] = "full" if how == "full" else "deposit"
            hold = self.call("POST", "/api/public/party/hold", json=b)
            if how in ("deposit", "full", "cancel"):
                pay_online(hold["checkout"])
            if how == "cancel":
                booking = PartyBooking.query.filter_by(public_token=hold["token"]).first()
                self.call("POST", f"/api/party/bookings/{booking.id}/cancel", "manager",
                          {"reason": "Family travelling — date moved", "refundAmount": float(booking.amount_paid),
                           "refundMethod": "online"})
            made += 1

        # Today's evening party (for linking a café order to a party in the demo).
        tonight = self.call("POST", "/api/party/bookings", "party_manager",
                            dict(body(FAMILIES[19], "Aditi", 8, self.today, "Jungle Hall", "Evening", "Premium", 15,
                                      "Superhero", ["Birthday cake (1 kg)", "Party host / emcee"]),
                                 payment={"method": "card", "amount": 25000}))
        made += 1

        # Spread when those bookings were made (and paid) over the last two
        # weeks — parties are booked days ahead, not all this morning. The
        # pending counter booking keeps today's date: its 24-hour hold runs
        # from now, so it shows as awaiting payment all day.
        from app.fm_models import AuditLog

        for booking in PartyBooking.query.filter(PartyBooking.status != "pending").all():
            days_ago = random.randint(2, 12)
            booked_at = self.at(self.today - timedelta(days=days_ago), random.choice([10, 13, 19, 21]), random.randint(0, 59))
            shift = booking.created_at - booked_at
            booking.created_at = booked_at
            if booking.confirmed_at:
                booking.confirmed_at -= shift
            if booking.cancelled_at:
                booking.cancelled_at = booked_at + timedelta(days=1, hours=3)
            for p in Payment.query.filter_by(source_type="party_booking", source_id=booking.id):
                p.created_at = booking.cancelled_at if p.kind == "refund" and booking.cancelled_at else p.created_at - shift
        db.session.commit()

        # Parties already held: book them as counter bookings in a free future
        # slot, then move them back to their real dates and mark them done --
        # except the most recent, left Confirmed so "Mark completed" has a
        # past party to act on (test plan PM-12).
        past = [(1, "Kabir", 6, 3, "Jungle Hall", "Afternoon", "Premium", "Superhero"),
                (7, "Saanvi", 4, 5, "Banana Lounge", "Late morning", "Basic", "Princess"),
                (10, "Inaya", 8, 8, "Treehouse Room", "Evening", "Deluxe", "Space Explorer"),
                (3, "Vivaan", 5, 10, "Jungle Hall", "Late morning", "Premium", "Jungle Safari"),
                (20, "Ayaan", 6, 12, "Treehouse Room", "Afternoon", "Basic", "Cartoon Carnival")]
        future_slot_day = self.today + timedelta(days=40)
        for i, (idx, child, age, ago, room, slot, package, theme) in enumerate(past):
            fam = FAMILIES[idx]
            d = future_slot_day + timedelta(days=i)
            detail = self.call("POST", "/api/party/bookings", "party_manager",
                               dict(body(fam, child, age, d, room, slot, package, 10 if room == "Banana Lounge" else 14, theme,
                                         ["Birthday cake (1 kg)"]),
                                    payment={"method": "upi", "amount": 5000}))
            booking = db.session.get(PartyBooking, detail["id"])
            self.call("POST", f"/api/party/bookings/{booking.id}/payments", "party_manager",
                      {"method": random.choice(["cash", "card", "upi"]), "amount": float(booking.balance_due)})
            real_day = self.today - timedelta(days=ago)
            booking.party_date = real_day
            booking.slot_lock = f"{booking.room_id}:{real_day.isoformat()}:{booking.slot_id}"
            booked_at = self.at(real_day - timedelta(days=random.randint(10, 25)), 20, 15)
            booking.created_at = booked_at
            pays = Payment.query.filter_by(source_type="party_booking", source_id=booking.id).order_by(Payment.id).all()
            if pays:
                pays[0].created_at = booked_at
                for p in pays[1:]:
                    p.created_at = self.at(real_day, 17, 30)
            booking.status = "confirmed" if i == 0 else "completed"
            db.session.commit()
            made += 1
        print(f"  {made} party bookings")

    def children_birthdays(self):
        """Dates of birth for the demo children (from their ages), so Events &
        Birthdays has birthdays to show: two today, several in the next two
        weeks, a few later this month and the rest spread over the year."""
        from app.models import Child

        kids = Child.query.order_by(Child.id).all()
        rng = random.Random(7)
        today = self.today
        offsets = [0, 0, 2, 4, 6, 9, 12, 14, 18, 22, 26]
        for i, kid in enumerate(kids):
            age = kid.age or rng.randint(3, 10)
            if i < len(offsets):
                day = today + timedelta(days=offsets[i])
            else:
                day = today + timedelta(days=rng.randint(30, 360))
            # The birthday falls on ``day``, when the child turns ``age``.
            year = day.year - age
            try:
                kid.dob = day.replace(year=year)
            except ValueError:  # 29 February
                kid.dob = day.replace(year=year, day=28)
        db.session.commit()
        print(f"  {len(kids)} children with dates of birth")

    def network_passes(self):
        """Passes sold as network passes (the network fee on top): usable at
        any centre for 30 days, not used yet. Let a child in with "Network
        pass check-in" on the Ticket Counter, or the parent's mobile at the
        gate."""
        pass_name = next(iter(self.passes))
        sold = 0
        for idx, kids in ((5, [("Ira", 6)]), (13, [("Reyansh", 8), ("Kiara", 5)])):
            parent, phone, email, _ = FAMILIES[idx]
            self.call("POST", "/api/tickets/orders", "staff", {
                "phone": phone, "parentName": parent, "email": email, "network": True,
                "ticketTypeId": self.passes[pass_name]["id"], "paymentMethod": "upi",
                "kids": [{"name": n, "age": a} for n, a in kids]})
            sold += len(kids)
        print(f"  {sold} network passes sold ({pass_name} + network fee), ready to use at any centre")

    def play_reports(self):
        """Play & nutrition reports filled in at check-out for a few kids, one
        of them twice (a month apart) so the growth comparison shows."""
        from app.fm_models import PlayReport
        from app.models import CheckinSession

        visits = (CheckinSession.query.filter_by(firm_id=self.firm.id, status="checked_out")
                  .order_by(CheckinSession.check_out_time.desc()).all())
        seen, picked = set(), []
        for v in visits:
            if v.child_id not in seen:
                seen.add(v.child_id)
                picked.append(v)
            if len(picked) == 5:
                break
        answers = [
            # sex, age y, cm, kg, active, screen, fruit&veg, water, milk, junk, sleep
            ("boy", 7, 122, 23, 70, 90, 5, 7, 2, 1, 10),
            ("girl", 5, 108, 17.5, 150, 45, 3, 5, 2, 3, 11),
            ("boy", 9, 133, 36, 30, 200, 2, 4, 1, 6, 8),
            ("girl", 6, 115, 19, 60, 120, 4, 6, 3, 2, 9.5),
            ("boy", 4, 102, 16, 190, 30, 5, 5, 2, 1, 11),
        ]
        made = 0
        for visit, (sex, age, cm, kg, active, screen, fv, water, milk, junk, sleep) in zip(picked, answers):
            body = {"checkinId": visit.id, "sex": sex, "ageYears": age, "ageMonths": 0, "heightCm": cm,
                    "weightKg": kg, "exerciseMinutes": active, "screenMinutes": screen, "fruitVegServings": fv,
                    "waterGlasses": water, "milkCups": milk, "junkPerWeek": junk, "sleepHours": sleep,
                    "paymentMethod": "upi"}
            report = self.call("POST", "/api/play-reports", "staff", body)
            made += 1
            if made == 1:
                # The same child a month earlier: 1.5 cm shorter, 0.6 kg lighter.
                earlier = self.call("POST", "/api/play-reports", "staff",
                                    dict(body, heightCm=cm - 1.5, weightKg=kg - 0.6, exerciseMinutes=45))
                row = db.session.get(PlayReport, earlier["id"])
                row.created_at = db.session.get(PlayReport, report["id"]).created_at - timedelta(days=31)
                db.session.commit()
                made += 1
        print(f"  {made} play & nutrition reports (sent on WhatsApp, simulated)")

    def birthday_events(self):
        """Birthday Party bookings on Events & Birthdays, each sending its
        invitation card with the child's name to the contact's WhatsApp
        (simulated in the demo: see the card from the booking's "Card")."""
        plan = [
            # child, age, days ahead, start, family idx, amount, method, card design
            ("Riya", 5, 3, "16:00", 4, 12000, "upi", "balloons"),
            ("Arjun", 8, 7, "11:30", 6, 15000, "cash", "jungle"),
            ("Zara", 3, 10, "17:00", 8, 9500, "upi", "space"),
            ("Dhruv", 10, 14, "15:00", 11, 18000, "cash", "jungle"),
        ]
        made = 0
        for child, age, ahead, start, idx, amount, method, design in plan:
            fam = FAMILIES[idx]
            self.call("POST", "/api/events", "manager", {
                "category": "birthday_party", "title": child, "childAge": age, "startTime": start,
                "date": (self.today + timedelta(days=ahead)).isoformat(), "contactName": fam[0],
                "contactPhone": fam[1], "amount": amount, "paymentMethod": method,
                "notes": "Cake from home; balloon arch at the entrance", "inviteDesign": design,
            })
            made += 1
        # The party bookings' cards in all three designs, chosen by theme.
        from app.fm_models import PartyBooking

        by_theme = {"Jungle Safari": "jungle", "Space Explorer": "space", "Superhero": "space"}
        for booking in PartyBooking.query.filter(PartyBooking.invite_token.isnot(None)).all():
            booking.invite_design = by_theme.get(booking.theme_name, "balloons")
        db.session.commit()
        from app.fm_models import NotificationLog

        cards = NotificationLog.query.filter_by(event="party_invitation").count()
        print(f"  {made} Events & Birthdays birthday bookings · {cards} invitation cards sent (simulated)")

    def hour_packages(self):
        """Hour-package plans for the Hour Packages screen (test plan RG-05),
        made through the API like everything else."""
        for name, hours, price, days, benefits in (
            ("5-Hour Play Card", 5, 2199, 60, "Five hours of play to use across visits within 60 days"),
            ("10-Hour Play Card", 10, 3999, 90, "Ten hours of play to use across visits within 90 days"),
        ):
            self.call("POST", "/api/packages/plans", "manager",
                      {"name": name, "hours": hours, "price": price, "validityDays": days, "benefits": benefits})
        print("  2 hour-package plans")

    def redate_numbers(self):
        """Document numbers carry the IST day they were issued
        (TKT-FKM-261112-K7P3Q), but the app numbers everything as of *now*, so
        the back-dated history all said today. fm_common.next_number takes no
        date, so each back-dated document is renumbered with its own day here,
        and every copy of the old number (payment references, stock moves,
        gate scans, messages, the audit log) follows it."""
        import re

        from app.fm_models import (AuditLog, GateScan, GateTicket, NotificationLog, PartyBooking, Payment,
                                   PosOrder, StockMovement, TicketOrder)

        today_code = self.today.strftime("%y%m%d")
        renames = {}
        for model, attr in ((TicketOrder, "order_number"), (GateTicket, "ticket_number"), (PosOrder, "order_number"),
                            (Payment, "payment_number"), (PartyBooking, "booking_number")):
            for row in model.query.filter(getattr(model, attr).like(f"%-{today_code}-%")):
                code = (row.created_at + IST).strftime("%y%m%d")
                if code != today_code:
                    old = getattr(row, attr)
                    renames[old] = old.replace(f"-{today_code}-", f"-{code}-", 1)
                    setattr(row, attr, renames[old])
        pattern = re.compile(r"[A-Z]{2,4}-[A-Z0-9]{2,6}-\d{6}-[A-Z0-9]{4,8}")
        for model, attr in ((Payment, "reference"), (StockMovement, "reference"), (GateScan, "raw_code"),
                            (NotificationLog, "subject"), (NotificationLog, "body"), (AuditLog, "details_json")):
            for row in model.query.all():
                value = getattr(row, attr) or ""
                fixed = pattern.sub(lambda m: renames.get(m.group(0), m.group(0)), value)
                if fixed != value:
                    setattr(row, attr, fixed)
        db.session.commit()
        print(f"  {len(renames)} back-dated document numbers re-dated")

    def finish(self):
        # A cash count for yesterday, so the reconciliation screen has history.
        yesterday = self.today - timedelta(days=1)
        expected = self.call("GET", f"/api/fm/cash-reconciliation?date={yesterday.isoformat()}", "accountant")["expected"]
        self.call("POST", "/api/fm/cash-reconciliation", "accountant",
                  {"date": yesterday.isoformat(), "note": "₹50 short in the drawer — change error at the café",
                   "counted": {"cash": max(expected["cash"] - 50, 0), "upi": expected["upi"], "card": expected["card"]}})
        # The seed signs every account in through the API to do its work.
        # Those logins must not ship with the database as live sessions.
        from app.models import AuthToken

        AuthToken.query.update({AuthToken.revoked: True}, synchronize_session=False)
        db.session.commit()
        self.ctx.pop()


def main():
    print(f"Building the Funkey Monkey demo database at {DEMO_DB_PATH}")
    demo = Demo()
    demo.setup_branch()
    demo.passes = demo.ticket_types()
    demo.sign_waivers()
    demo.topup_stock()
    demo.history()
    demo.today_floor()
    demo.parties()
    demo.birthday_events()
    demo.play_reports()
    demo.children_birthdays()
    demo.network_passes()
    demo.hour_packages()
    demo.redate_numbers()
    demo.enquiries()
    demo.finish()
    print("\nDone. Start the demo server with:")
    print("  Windows (PowerShell):  $env:DEMO='1'; .venv\\Scripts\\flask --app wsgi run")
    print("  macOS/Linux:           DEMO=1 flask --app wsgi run")
    print(f"\nLogins (password {PASSWORD}):")
    for name, email, role in ACCOUNTS:
        print(f"  {role:<14} {email}")


if __name__ == "__main__":
    main()
