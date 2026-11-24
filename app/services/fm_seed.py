"""Default catalogue for a Funkey Monkey branch.

``ensure_catalog(firm)`` runs on startup for every branch and fills each part
of the catalogue only when that part is empty, so a fresh install is ready to
sell and an admin's later edits are never overwritten. Prices are
GST-inclusive placeholders, editable from the admin screens.
"""
from ..extensions import db
from ..fm_models import (
    FmSettings, PartyAddon, PartyPackage, PartyRoom, PartySlot, Product, ProductCategory,
    TicketType, WaiverVersion,
)

TICKET_TYPES = [
    # name, minutes, price, gst, min_kids, color, description
    ("1 Hour Play Pass", 60, 499, 18, 1, "#0E7C66", "Unlimited access to every play zone for an hour"),
    ("2 Hour Play Pass", 120, 799, 18, 1, "#2F6FDE", "Our most popular pass"),
    ("3 Hour Play Pass", 180, 999, 18, 1, "#8B5CF6", "For the little explorers who never want to leave"),
    ("Full Day Pass", 600, 1299, 18, 1, "#F59E0B", "In and out all day, until closing"),
    ("Group Pass (8+ kids)", 120, 449, 18, 8, "#D9472F", "Schools, clubs and big families — per kid, minimum 8"),
]

WAIVER_TITLE = "Funkey Monkey Play Safety Waiver & Parental Consent"
WAIVER_BODY = """By signing this form I confirm that I am the parent or legal guardian of the child(ren) named, and I agree to the following on their behalf and my own.

1. Supervision. Children under 4 years must be accompanied by an adult at all times. Older children must stay within the play arena while I remain on the premises.

2. Safety rules. My child(ren) will follow staff instructions and the posted rules: grip socks at all times, no food or drinks in play areas, no climbing outside designated structures, age-appropriate zones only, and no rough play.

3. Health. My child(ren) are in good health and fit to take part in active play. I have disclosed any medical condition or allergy staff should know about. I will not bring a child with a fever or infectious illness.

4. Risk of injury. Active play carries an inherent risk of bumps, bruises, sprains and, rarely, more serious injury. Funkey Monkey maintains its equipment and supervises the arena, and I accept the remaining inherent risk of participation.

5. First aid. I authorise Funkey Monkey staff to give first aid and, if I cannot be reached in an emergency, to arrange medical help for my child at my cost.

6. Belongings. Funkey Monkey is not responsible for lost or damaged personal belongings.

7. Photos and CCTV. The premises are covered by CCTV for safety. Promotional photography will only include my child with my separate consent.

8. Personal data. The details on this form are used to manage visits, contact me in an emergency and keep a record of this consent. They are stored securely and are not shared for marketing.

This consent is valid for the period shown on confirmation, or until the waiver text changes, whichever comes first."""

ROOMS = [
    ("Jungle Hall", "Our biggest party hall with a private soft-play corner", 30, 60, "#0E7C66"),
    ("Treehouse Room", "Cosy themed room overlooking the main arena", 20, 40, "#8B5CF6"),
    ("Banana Lounge", "Perfect for smaller celebrations", 12, 25, "#F59E0B"),
]

SLOTS = [
    ("Late morning", "11:00", "13:30", "0123456"),
    ("Afternoon", "14:00", "16:30", "0123456"),
    ("Evening", "17:00", "19:30", "0123456"),
    ("Night", "20:00", "22:00", "456"),  # Fri, Sat, Sun
]

PACKAGES = [
    # name, tagline, price, weekend, included, max, extra, minutes, popular, inclusions
    ("Basic", "Everything you need for a fun party", 14999, 16999, 10, 15, 699, 150, False,
     "2.5 hours of play access for every kid\nBasic balloon decoration\nReserved party area\nPaper plates, cups & tableware\nInvitation e-card"),
    ("Premium", "Our most-booked birthday experience", 24999, 27999, 15, 25, 899, 180, True,
     "3 hours of play access for every kid\nPremium theme decoration\nKids' food package (pizza, fries, juice)\nDedicated party coordinator\nCake table set-up\nInvitation e-card"),
    ("Deluxe", "The full Funkey Monkey celebration", 39999, 44999, 20, 35, 1099, 210, False,
     "3.5 hours of play access for every kid\nPremium themed decoration & entrance arch\nFood & beverages for kids and adults\nSpecial activities: magic show or games host\nPersonalised birthday banner & return-gift table\nDedicated party coordinator"),
]

THEMES = [
    ("Superhero", "Capes, city skyline backdrop and hero masks", 3500, "🦸"),
    ("Princess", "Castle backdrop, tiaras and pastel décor", 3500, "👑"),
    ("Jungle Safari", "Our signature theme with monkeys and vines", 2500, "🐒"),
    ("Space Explorer", "Rockets, planets and glow-in-the-dark stars", 4000, "🚀"),
    ("Cartoon Carnival", "Bright carnival colours and cartoon cut-outs", 3000, "🎪"),
    ("Custom Theme", "Tell us your idea — our team will design it", 6000, "✨"),
]

SERVICES = [
    # name, description, price, unit, emoji, gst
    ("Birthday cake (1 kg)", "Choice of chocolate, vanilla or black forest", 1800, "flat", "🎂", 5),
    ("Balloon decoration upgrade", "Balloon arch, ceiling balloons and table bunches", 3500, "flat", "🎈", 18),
    ("Photography (2 hours)", "Professional photographer with edited gallery", 6000, "flat", "📸", 18),
    ("Party host / emcee", "Games, music and announcements", 4000, "flat", "🎤", 18),
    ("Return gifts", "Curated gift bag for every kid", 250, "per_kid", "🎁", 12),
    ("Additional food platter", "Extra snacks platter per kid", 350, "per_kid", "🍟", 5),
    ("Extra 30 minutes playtime", "Keep the fun going for half an hour more", 2500, "flat", "⏱️", 18),
    ("Face painting", "Artist for the whole party", 2000, "flat", "🎨", 18),
]

# Socks and gifts are sold at the till under one Retail category (no separate
# Gifts & Socks page).
MERCH_AND_GIFTS = "Merchandise & gifts"

CATEGORIES = [
    ("Pizza", "cafe", "🍕"), ("Burgers", "cafe", "🍔"), ("Sandwiches", "cafe", "🥪"),
    ("Beverages", "cafe", "🥤"), ("Snacks", "cafe", "🍟"), ("Desserts", "cafe", "🍨"),
    ("Toys", "retail", "🧸"), (MERCH_AND_GIFTS, "retail", "🎁"), ("Accessories", "retail", "🎀"),
]

# category, name, sku, price, cost, gst, emoji, stock, low
PRODUCTS = [
    ("Pizza", "Margherita Pizza (8\")", "CF-PZ-001", 249, 95, 5, "🍕", 40, 8),
    ("Pizza", "Farmhouse Pizza (8\")", "CF-PZ-002", 299, 115, 5, "🍕", 35, 8),
    ("Pizza", "Paneer Tikka Pizza (8\")", "CF-PZ-003", 329, 130, 5, "🍕", 30, 8),
    ("Burgers", "Crispy Veg Burger", "CF-BG-001", 149, 55, 5, "🍔", 50, 10),
    ("Burgers", "Cheese Burst Burger", "CF-BG-002", 189, 70, 5, "🍔", 40, 10),
    ("Sandwiches", "Grilled Veg Sandwich", "CF-SW-001", 129, 45, 5, "🥪", 45, 10),
    ("Sandwiches", "Corn & Cheese Sandwich", "CF-SW-002", 139, 48, 5, "🥪", 40, 10),
    ("Beverages", "Fresh Orange Juice", "CF-BV-001", 99, 30, 5, "🧃", 60, 12),
    ("Beverages", "Chocolate Milkshake", "CF-BV-002", 149, 45, 5, "🥤", 50, 12),
    ("Beverages", "Mineral Water 500ml", "CF-BV-003", 30, 9, 18, "💧", 120, 24),
    ("Beverages", "Cappuccino", "CF-BV-004", 129, 32, 5, "☕", 80, 12),
    ("Snacks", "French Fries", "CF-SN-001", 119, 35, 5, "🍟", 70, 15),
    ("Snacks", "Popcorn Tub", "CF-SN-002", 99, 25, 5, "🍿", 60, 15),
    ("Snacks", "Nachos with Cheese", "CF-SN-003", 159, 50, 5, "🌮", 40, 10),
    ("Desserts", "Chocolate Brownie", "CF-DS-001", 119, 38, 5, "🍫", 30, 8),
    ("Desserts", "Ice Cream Sundae", "CF-DS-002", 149, 45, 5, "🍨", 35, 8),
    ("Desserts", "Rainbow Cupcake", "CF-DS-003", 89, 28, 5, "🧁", 6, 8),
    ("Toys", "Monkey Plush Toy", "RT-TY-001", 699, 320, 12, "🐵", 25, 5),
    ("Toys", "Bubble Blaster Gun", "RT-TY-002", 399, 170, 12, "🫧", 18, 5),
    ("Toys", "Building Blocks Set", "RT-TY-003", 999, 480, 12, "🧱", 12, 4),
    ("Toys", "Glow Ball", "RT-TY-004", 149, 55, 12, "⚽", 3, 6),
    (MERCH_AND_GIFTS, "Birthday Gift Hamper", "RT-GF-001", 599, 280, 12, "🎁", 15, 4),
    (MERCH_AND_GIFTS, "Return Gift Pack", "RT-GF-002", 249, 110, 12, "🛍️", 60, 15),
    (MERCH_AND_GIFTS, "Funkey Monkey T-shirt", "RT-MR-001", 499, 190, 5, "👕", 30, 6),
    (MERCH_AND_GIFTS, "Funkey Monkey Cap", "RT-MR-002", 349, 120, 12, "🧢", 20, 5),
    (MERCH_AND_GIFTS, "Sipper Bottle", "RT-MR-003", 299, 110, 18, "🍼", 22, 5),
    (MERCH_AND_GIFTS, "Grip Socks (Kids)", "RT-AC-001", 99, 35, 5, "🧦", 150, 30),
    (MERCH_AND_GIFTS, "Grip Socks (Adult)", "RT-AC-002", 129, 45, 5, "🧦", 80, 20),
    ("Accessories", "Hair Clips Set", "RT-AC-003", 149, 50, 12, "🎀", 25, 5),
]


def _barcode(sku):
    """A stable 13-digit EAN-style number derived from the SKU (with a valid
    check digit, so a real scanner configured for EAN-13 accepts it)."""
    digits = "890" + "".join(str(ord(ch) % 10) for ch in sku.replace("-", ""))[:9].ljust(9, "0")
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return digits + str((10 - total % 10) % 10)


def ensure_catalog(firm):
    """Fills empty parts of ``firm``'s catalogue. Idempotent; commits."""
    fid = firm.id
    if not FmSettings.query.filter_by(firm_id=fid).first():
        db.session.add(FmSettings(firm_id=fid))

    if not TicketType.query.filter_by(firm_id=fid).first():
        for i, (name, minutes, price, gst, min_kids, color, desc) in enumerate(TICKET_TYPES):
            db.session.add(TicketType(firm_id=fid, name=name, minutes=minutes, price=price, gst_rate=gst,
                                      min_kids=min_kids, color=color, description=desc, sort_order=i))

    if not WaiverVersion.query.filter_by(firm_id=fid).first():
        db.session.add(WaiverVersion(firm_id=fid, version=1, title=WAIVER_TITLE, body=WAIVER_BODY,
                                     active=True, created_by_name="system"))

    if not PartyRoom.query.filter_by(firm_id=fid).first():
        for i, (name, desc, kids, guests, color) in enumerate(ROOMS):
            db.session.add(PartyRoom(firm_id=fid, name=name, description=desc, max_kids=kids,
                                     max_guests=guests, color=color, sort_order=i))

    if not PartySlot.query.filter_by(firm_id=fid).first():
        for label, start, end, weekdays in SLOTS:
            db.session.add(PartySlot(firm_id=fid, label=label, start_time=start, end_time=end, weekdays=weekdays))

    if not PartyPackage.query.filter_by(firm_id=fid).first():
        for i, (name, tag, price, wk, inc, mx, extra, minutes, popular, incl) in enumerate(PACKAGES):
            db.session.add(PartyPackage(firm_id=fid, name=name, tagline=tag, price=price, weekend_price=wk,
                                        included_kids=inc, max_kids=mx, extra_kid_price=extra,
                                        duration_minutes=minutes, popular=popular, inclusions=incl,
                                        gst_rate=18, sort_order=i))

    if not PartyAddon.query.filter_by(firm_id=fid).first():
        for i, (name, desc, price, emoji) in enumerate(THEMES):
            db.session.add(PartyAddon(firm_id=fid, kind="theme", name=name, description=desc, price=price,
                                      unit="flat", emoji=emoji, gst_rate=18, sort_order=i))
        for i, (name, desc, price, unit, emoji, gst) in enumerate(SERVICES):
            db.session.add(PartyAddon(firm_id=fid, kind="service", name=name, description=desc, price=price,
                                      unit=unit, emoji=emoji, gst_rate=gst, sort_order=i))

    if not ProductCategory.query.filter_by(firm_id=fid).first():
        categories = {}
        for i, (name, kind, emoji) in enumerate(CATEGORIES):
            cat = ProductCategory(firm_id=fid, name=name, kind=kind, emoji=emoji, sort_order=i)
            db.session.add(cat)
            categories[name] = cat
        db.session.flush()
        for cat_name, name, sku, price, cost, gst, emoji, stock, low in PRODUCTS:
            db.session.add(Product(firm_id=fid, category_id=categories[cat_name].id, name=name, sku=sku,
                                   barcode=_barcode(sku), price=price, cost_price=cost, gst_rate=gst,
                                   emoji=emoji, stock_qty=stock, low_stock_level=low, track_stock=True))
    db.session.commit()


def ensure_merch_and_gifts(firm_id):
    """Existing branches: put grip socks and gift/merchandise items in one
    Retail category, "Merchandise & gifts". Renames the old "Merchandise"
    category (or makes one), moves products from "Gifts" and any socks into
    it, and switches off a "Gifts" category left empty. Safe to run on every
    start (it only moves what is still outside)."""
    target = ProductCategory.query.filter_by(firm_id=firm_id, kind="retail", name=MERCH_AND_GIFTS).first()
    if target is None:
        target = ProductCategory.query.filter_by(firm_id=firm_id, kind="retail", name="Merchandise").first()
        if target is not None:
            target.name, target.emoji = MERCH_AND_GIFTS, "🎁"
        else:
            if not ProductCategory.query.filter_by(firm_id=firm_id).first():
                return  # catalogue not made yet; ensure_catalog will use the new layout
            target = ProductCategory(firm_id=firm_id, name=MERCH_AND_GIFTS, kind="retail", emoji="🎁", sort_order=7)
            db.session.add(target)
            db.session.flush()
    gifts = ProductCategory.query.filter_by(firm_id=firm_id, kind="retail", name="Gifts").first()
    retail_ids = [c.id for c in ProductCategory.query.filter_by(firm_id=firm_id, kind="retail")]
    for product in Product.query.filter(Product.firm_id == firm_id, Product.category_id.in_(retail_ids),
                                        Product.category_id != target.id):
        if (gifts is not None and product.category_id == gifts.id) or "sock" in product.name.lower():
            product.category_id = target.id
    db.session.flush()
    if gifts is not None and gifts.active and not Product.query.filter_by(category_id=gifts.id, active=True).first():
        gifts.active = False
    db.session.commit()


SHARED_AREA_NAME = "Shared play area"


def ensure_shared_area(firm_id):
    """Every branch has exactly one active "Shared play area" room, where its
    non-private (shared) parties are held. Makes it when missing, switches it
    back on if it was switched off, and switches off any extra shared rooms.
    Safe to run on every start; commits only when it changed something.
    Returns the shared room."""
    rows = PartyRoom.query.filter_by(firm_id=firm_id, shared=True).order_by(PartyRoom.id).all()
    changed = False
    if not rows:
        room = PartyRoom(firm_id=firm_id, name=SHARED_AREA_NAME, shared=True, active=True, sort_order=999,
                         description="The main play arena, shared with other visitors", max_kids=500,
                         max_guests=1000, color="#14B8A6")
        db.session.add(room)
        changed = True
    else:
        room = rows[0]  # the oldest: existing shared bookings point at it
        if not room.active:
            room.active = True
            changed = True
        for extra in rows:
            if extra is not room and extra.active:
                extra.active = False
                changed = True
    if changed:
        db.session.commit()
    return room
