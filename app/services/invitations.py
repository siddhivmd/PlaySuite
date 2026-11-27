"""Ready-made birthday invitation cards, sent to the family on WhatsApp to
forward to their guests.

Every birthday booking gets a card with the birthday child's name on it:

* a **party booking** (online portal or counter) once its deposit or full
  payment comes in -- the moment it becomes a real party -- and again after it
  is rescheduled or moved to another branch, so the card never shows an old
  date;
* a **Birthday Party booking on Events & Birthdays** when it is saved with the
  child's name and a contact number.

Staff can also send it again, or open it, from the booking.

The card is a PNG drawn here (Pillow), served from a public, unguessable link
(``/invite/<token>``, ``/invite/<token>.png``). The token is the booking's own
``invite_token``, never the party's ``public_token``: that one opens the
family's booking and payment page, which guests must not reach.

Sending, like every other customer message, is logged in ``notification_log``
(event ``party_invitation``). With no WhatsApp account configured (the demo),
the row is ``simulated`` and shows exactly what the family would receive. With
one, the row is ``queued`` in the same transaction as the booking, and the
scheduler sends it within a minute (send_queued): a booking is never held up
or failed by WhatsApp being slow.
"""
import functools
import io
import logging
import math
import os
import random
import secrets
from datetime import date, datetime

from flask import current_app, has_request_context, request

from ..extensions import db
from ..fm_models import NotificationLog
from ..models import Event, Firm

logger = logging.getLogger(__name__)

EVENT = "party_invitation"
CARD_SIZE = (1080, 1350)  # 4:5 portrait: shows whole in a WhatsApp chat
DEFAULT_TEMPLATE = "party_invitation"

# ── Card data ─────────────────────────────────────────────────────────────


def new_token():
    return secrets.token_urlsafe(18)


def _hhmm(value):
    try:
        h, m = (int(x) for x in str(value).split(":")[:2])
    except (TypeError, ValueError):
        return None
    return f"{(h + 11) % 12 + 1}:{m:02d} {'AM' if h < 12 else 'PM'}"


def details_for_party(booking):
    from . import party_booking as pb

    firm = db.session.get(Firm, booking.firm_id)
    venue = firm.name if firm else "Funkey Monkey"
    if not pb.is_shared(booking) and booking.room_name:
        venue = f"{venue} · {booking.room_name}"
    return {
        "child": (booking.birthday_child or "").strip(), "age": booking.child_age,
        "date": booking.party_date, "start": booking.start_time, "end": booking.end_time,
        "venue": venue, "address": (firm.address or "") if firm else "",
        "host": (booking.parent_name or "").strip(), "phone": (booking.phone or "").strip(),
        "cancelled": booking.status in ("cancelled", "refunded", "expired"),
    }


def details_for_event(event):
    firm = db.session.get(Firm, event.firm_id)
    return {
        # The Birthday Party form's "Party for (child's name)" is the title.
        "child": (event.child_name or event.title or "").strip(), "age": event.child_age,
        "date": event.event_date, "start": event.start_time, "end": None,
        "venue": firm.name if firm else "Funkey Monkey", "address": (firm.address or "") if firm else "",
        "host": (event.contact_name or "").strip(), "phone": (event.contact_phone or "").strip(),
        "cancelled": False,
    }


def find(token):
    """(kind, booking, details) for a card's token, or None."""
    from ..fm_models import PartyBooking

    token = (token or "").strip()
    if not token or len(token) > 40:
        return None
    booking = PartyBooking.query.filter_by(invite_token=token).first()
    if booking is not None and (booking.birthday_child or "").strip():
        return "party", booking, details_for_party(booking)
    event = Event.query.filter_by(invite_token=token).first()
    if event is not None and event.category == "birthday_party":
        details = details_for_event(event)
        if details["child"]:
            return "event", event, details
    return None


# ── Drawing ───────────────────────────────────────────────────────────────

def _font_path(bold):
    import reportlab

    name = "VeraBd.ttf" if bold else "Vera.ttf"
    return os.path.join(os.path.dirname(reportlab.__file__), "fonts", name)


def _font(size, bold=False):
    from PIL import ImageFont

    try:
        return ImageFont.truetype(_font_path(bold), size)
    except OSError:
        return ImageFont.load_default(size=size)


def _fit(draw, text, max_width, size, bold=True, smallest=34):
    """The largest font (from ``size`` down) that fits ``text`` in ``max_width``."""
    while size > smallest:
        font = _font(size, bold)
        if draw.textlength(text, font=font) <= max_width:
            return font
        size -= 4
    return _font(smallest, bold)


def _wrap(draw, text, font, max_width, max_lines=2):
    words, lines, line = (text or "").split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width or not line:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(".,") + "…"
    return lines


def _centered(draw, y, text, font, fill, width):
    w = draw.textlength(text, font=font)
    draw.text(((width - w) / 2, y), text, font=font, fill=fill)
    box = draw.textbbox((0, 0), text, font=font)
    return y + (box[3] - box[1])


def _balloon(draw, cx, cy, rx, ry, color):
    draw.line([(cx, cy + ry), (cx - 12, cy + ry + 60), (cx + 8, cy + ry + 120), (cx - 4, cy + ry + 170)],
              fill=(255, 255, 255, 170), width=3)
    draw.polygon([(cx - 10, cy + ry + 12), (cx + 10, cy + ry + 12), (cx, cy + ry - 4)], fill=color)
    draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=color)
    draw.ellipse([cx - rx * .55, cy - ry * .7, cx - rx * .15, cy - ry * .2], fill=(255, 255, 255, 90))


def _cake(draw, cx, cy, height, age):
    """A two-tier cake about ``height`` tall, centred on (cx, cy), with a
    candle for each year (up to eight)."""
    s = height / 170
    base_w, base_h, top_w, top_h = 230 * s, 62 * s, 160 * s, 48 * s
    bottom = cy + height / 2 - 8 * s
    draw.rounded_rectangle([cx - base_w / 2 - 18 * s, bottom - 6 * s, cx + base_w / 2 + 18 * s, bottom + 6 * s],
                           radius=6 * s, fill=(230, 222, 250))
    draw.rounded_rectangle([cx - base_w / 2, bottom - base_h, cx + base_w / 2, bottom], radius=14 * s,
                           fill=(255, 140, 180))
    top_bottom = bottom - base_h
    draw.rounded_rectangle([cx - top_w / 2, top_bottom - top_h, cx + top_w / 2, top_bottom], radius=12 * s,
                           fill=(255, 214, 10))
    for x0, x1, yy in ((cx - base_w / 2, cx + base_w / 2, top_bottom), (cx - top_w / 2, cx + top_w / 2,
                                                                         top_bottom - top_h)):
        n = 7
        step = (x1 - x0) / n
        for i in range(n):
            draw.ellipse([x0 + i * step, yy - 5 * s, x0 + (i + 1) * step, yy + 14 * s], fill=(255, 255, 255))
    try:
        candles = max(1, min(int(age), 8))
    except (TypeError, ValueError):
        candles = 3
    gap = top_w / (candles + 1)
    for i in range(candles):
        x = cx - top_w / 2 + gap * (i + 1)
        top = top_bottom - top_h - 34 * s
        draw.rounded_rectangle([x - 4 * s, top, x + 4 * s, top_bottom - top_h + 2 * s], radius=3 * s,
                               fill=(91, 43, 214) if i % 2 else (64, 200, 190))
        draw.ellipse([x - 6 * s, top - 18 * s, x + 6 * s, top - 2 * s], fill=(255, 160, 40))
        draw.ellipse([x - 3 * s, top - 12 * s, x + 3 * s, top - 4 * s], fill=(255, 236, 140))


def _date_line(day):
    if not isinstance(day, date):
        return ""
    return f"{day.strftime('%A')}, {day.day} {day.strftime('%B %Y')}"


def _age_line(age):
    try:
        age = int(age)
    except (TypeError, ValueError):
        return "is having a birthday party!"
    if age < 1 or age > 120:
        return "is having a birthday party!"
    return f"is turning {age}!"


# ── The three designs ──────────────────────────────────────────────────

def _gradient(draw, size, top, bottom):
    width, height = size
    for y in range(height):
        t = y / (height - 1)
        draw.line([(0, y), (width, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))


def _decor_balloons(draw, size, rng):
    width, height = size
    palette = [(255, 214, 10), (64, 224, 208), (255, 255, 255), (255, 140, 66), (124, 255, 145)]
    for _ in range(140):
        x, y = rng.randint(0, width), rng.randint(0, height)
        dot = rng.randint(6, 16)
        color = rng.choice(palette) + (rng.randint(120, 220),)
        if rng.random() < .5:
            draw.ellipse([x, y, x + dot, y + dot], fill=color)
        else:
            draw.rectangle([x, y, x + dot * 1.8, y + dot * .7], fill=color)
    _balloon(draw, 150, 190, 82, 102, (255, 214, 10, 235))
    _balloon(draw, 265, 140, 64, 80, (64, 224, 208, 235))
    _balloon(draw, 930, 190, 82, 102, (255, 140, 66, 235))
    _balloon(draw, 815, 140, 64, 80, (124, 255, 145, 230))


def _leaf(draw, cx, cy, length, angle, color):
    """A pointed leaf of ``length`` from (cx, cy), pointing at ``angle`` degrees."""
    a = math.radians(angle)
    ux, uy = math.cos(a), math.sin(a)
    px, py = -uy, ux
    side = []
    for i in range(21):
        t = i / 20
        w = math.sin(math.pi * t) * length * .22
        side.append((ux * length * t, uy * length * t, px * w, py * w))
    points = [(cx + x + wx, cy + y + wy) for x, y, wx, wy in side]
    points += [(cx + x - wx, cy + y - wy) for x, y, wx, wy in reversed(side)]
    draw.polygon(points, fill=color)
    draw.line([(cx, cy), (cx + ux * length * .92, cy + uy * length * .92)], fill=(255, 255, 255, 70), width=3)


def _decor_jungle(draw, size, rng):
    width, height = size
    # Fireflies, vines hanging from the top, leaves in the corners, a sun.
    for _ in range(70):
        x, y, r = rng.randint(0, width), rng.randint(0, height), rng.randint(3, 8)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 236, 120, rng.randint(90, 200)))
    draw.ellipse([width / 2 - 70, 70, width / 2 + 70, 210], fill=(255, 214, 10, 255))
    for i in range(12):
        a = math.radians(i * 30)
        draw.line([(width / 2 + math.cos(a) * 90, 140 + math.sin(a) * 90),
                   (width / 2 + math.cos(a) * 120, 140 + math.sin(a) * 120)], fill=(255, 214, 10, 255), width=6)
    for x0, drop in ((300, 300), (780, 280)):
        draw.line([(x0 + 12 * math.sin(y / 30), y) for y in range(0, drop, 6)], fill=(46, 125, 50, 255), width=6)
        for y in range(40, drop, 55):
            _leaf(draw, x0 + 12 * math.sin(y / 30), y, 46, 20 if (y // 55) % 2 else 160, (102, 187, 106, 255))
    greens = [(27, 94, 32, 255), (56, 142, 60, 255), (124, 179, 66, 255), (174, 213, 129, 255)]
    for cx, cy, angles in ((0, 0, (10, 35, 60, 85)), (width, 0, (95, 120, 145, 170)),
                           (0, height, (-10, -35, -60, -85)), (width, height, (190, 215, 240, 265))):
        for i, ang in enumerate(angles):
            _leaf(draw, cx, cy, 300 - i * 30, ang, greens[i % len(greens)])


def _sparkle(draw, x, y, r, color):
    draw.polygon([(x, y - r), (x + r * .25, y - r * .25), (x + r, y), (x + r * .25, y + r * .25),
                  (x, y + r), (x - r * .25, y + r * .25), (x - r, y), (x - r * .25, y - r * .25)], fill=color)


def _decor_space(draw, size, rng):
    width, height = size
    for _ in range(220):
        x, y, r = rng.randint(0, width), rng.randint(0, height), rng.choice((1, 1, 2, 2, 3))
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rng.randint(120, 255)))
    for _ in range(14):
        _sparkle(draw, rng.randint(0, width), rng.randint(0, height), rng.randint(10, 22), (255, 236, 160, 230))
    # A ringed planet, a crescent moon and a rocket.
    draw.ellipse([90, 70, 290, 270], fill=(255, 140, 66, 255))
    draw.ellipse([120, 110, 180, 150], fill=(255, 190, 120, 255))
    draw.arc([40, 140, 340, 210], start=150, end=390, fill=(255, 214, 10, 255), width=10)
    draw.ellipse([820, 60, 980, 220], fill=(250, 245, 220, 255))
    draw.ellipse([860, 40, 1020, 200], fill=(22, 20, 75, 255))
    rx, ry = 560, 150
    draw.polygon([(rx, ry - 90), (rx + 34, ry - 30), (rx + 34, ry + 60), (rx - 34, ry + 60), (rx - 34, ry - 30)],
                 fill=(236, 239, 241, 255))
    draw.ellipse([rx - 16, ry - 30, rx + 16, ry + 2], fill=(64, 196, 255, 255))
    draw.polygon([(rx - 34, ry + 10), (rx - 64, ry + 70), (rx - 34, ry + 60)], fill=(232, 49, 128, 255))
    draw.polygon([(rx + 34, ry + 10), (rx + 64, ry + 70), (rx + 34, ry + 60)], fill=(232, 49, 128, 255))
    draw.polygon([(rx - 20, ry + 60), (rx + 20, ry + 60), (rx, ry + 120)], fill=(255, 160, 40, 255))


DESIGNS = {
    "balloons": {
        "label": "Balloon Party", "top": (91, 43, 214), "bottom": (255, 95, 162), "decor": _decor_balloons,
        "title": (91, 43, 214), "name": (232, 49, 128), "accent": (91, 43, 214), "rule": (230, 222, 250),
        "shadow": (40, 0, 80, 70), "footer": "Games · Cake · Fun at Funkey Monkey",
    },
    "jungle": {
        "label": "Jungle Safari", "top": (27, 94, 32), "bottom": (139, 195, 74), "decor": _decor_jungle,
        "title": (27, 110, 40), "name": (230, 110, 0), "accent": (27, 110, 40), "rule": (220, 237, 200),
        "shadow": (10, 50, 10, 80), "footer": "Swing into the fun at Funkey Monkey!",
    },
    "space": {
        "label": "Starry Night", "top": (10, 14, 50), "bottom": (74, 40, 150), "decor": _decor_space,
        "title": (60, 40, 170), "name": (236, 64, 122), "accent": (21, 101, 192), "rule": (225, 225, 248),
        "shadow": (0, 0, 30, 90), "footer": "A party that's out of this world!",
    },
}
DEFAULT_DESIGN = "balloons"


def design_of(value):
    """A known design key, else the default."""
    return value if value in DESIGNS else DEFAULT_DESIGN


def designs():
    return [{"key": key, "label": d["label"]} for key, d in DESIGNS.items()]


def render_card(details, design=DEFAULT_DESIGN):
    """The invitation as PNG bytes, in one of DESIGNS."""
    from PIL import Image, ImageDraw

    look = DESIGNS[design_of(design)]
    width, height = CARD_SIZE
    image = Image.new("RGBA", CARD_SIZE)
    draw = ImageDraw.Draw(image, "RGBA")
    _gradient(draw, CARD_SIZE, look["top"], look["bottom"])
    # Decorations are the same for the same child every time it is drawn.
    look["decor"](draw, CARD_SIZE, random.Random(details.get("child") or "party"))

    # The card itself.
    left, right, card_top, card_bottom = 80, width - 80, 330, height - 90
    draw.rounded_rectangle([left + 8, card_top + 12, right + 8, card_bottom + 12], radius=48, fill=look["shadow"])
    draw.rounded_rectangle([left, card_top, right, card_bottom], radius=48, fill=(255, 255, 255, 250))
    inner = right - left - 100
    title, name, accent, ink, soft = look["title"], look["name"], look["accent"], (38, 31, 64), (106, 99, 135)

    y = card_top + 54
    y = _centered(draw, y, "YOU'RE INVITED!", _font(44, True), title, width) + 26
    y = _centered(draw, y, "Come and celebrate with", _font(34), soft, width) + 26
    child = details.get("child") or "Our birthday star"
    name_font = _fit(draw, child, inner, 120)
    y = _centered(draw, y, child, name_font, name, width) + 24
    y = _centered(draw, y, _age_line(details.get("age")), _font(46, True), ink, width) + 40

    draw.line([(left + 140, y), (right - 140, y)], fill=look["rule"], width=4)
    for i, x in enumerate((width / 2 - 34, width / 2, width / 2 + 34)):
        r = 9 if i == 1 else 6
        draw.ellipse([x - r, y - r, x + r, y + r], fill=name if i == 1 else title)
    y += 40

    date_text = _date_line(details.get("date"))
    if date_text:
        y = _centered(draw, y, date_text, _fit(draw, date_text, inner, 46), ink, width) + 20
    start, end = _hhmm(details.get("start")), _hhmm(details.get("end"))
    if start:
        y = _centered(draw, y, f"{start} – {end}" if end else f"From {start}", _font(42, True), accent, width) + 34
    venue = details.get("venue") or "Funkey Monkey"
    y = _centered(draw, y, venue, _fit(draw, venue, inner, 40, smallest=28), ink, width) + 14
    address_font = _font(28)
    for line in _wrap(draw, details.get("address"), address_font, inner):
        y = _centered(draw, y, line, address_font, soft, width) + 8

    # RSVP, kept to the card's foot, and a cake in the room left above it.
    host, phone = details.get("host"), details.get("phone")
    rsvp = " · ".join(p for p in (host, phone) if p)
    footer_y = card_bottom - 130
    room = footer_y - 24 - (y + 20)
    if room >= 110:
        _cake(draw, width / 2, y + 20 + room / 2, min(room, 170), details.get("age"))
    if rsvp:
        rsvp_text = f"RSVP: {rsvp}"
        _centered(draw, footer_y, rsvp_text, _fit(draw, rsvp_text, inner, 34, smallest=24), ink, width)
    _centered(draw, card_bottom - 72, look["footer"], _font(28, True), name, width)

    out = io.BytesIO()
    image.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


# ── Links ─────────────────────────────────────────────────────────────────

def _base_url():
    base = (current_app.config.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if base:
        return base
    if has_request_context():
        return request.host_url.rstrip("/")
    return ""


def page_url(token):
    return f"{_base_url()}/invite/{token}"


def image_url(token):
    return f"{_base_url()}/invite/{token}.png"


# ── Sending ───────────────────────────────────────────────────────────────

def _live():
    cfg = current_app.config
    return bool(cfg.get("WHATSAPP_TOKEN") and cfg.get("WHATSAPP_PHONE_NUMBER_ID"))


def message_text(details, token):
    child = details.get("child") or "your child"
    name = details.get("host") or "there"
    when = _date_line(details.get("date"))
    start = _hhmm(details.get("start"))
    when = f"{when}, {start}" if start else when
    return (f"Hello {name}, here is {child}'s birthday party invitation card for {when}. "
            f"Forward it to your guests, or share this link: {page_url(token)}")


class DesignError(ValueError):
    pass


def choose_design(obj, value):
    """Sets ``obj``'s card design from a request value (None/"" leaves it)."""
    if value in (None, ""):
        return
    if value not in DESIGNS:
        raise DesignError("Please choose one of the invitation card designs.")
    obj.invite_design = value


def _queue(kind, obj, details, *, reason):
    """Adds the log row for one invitation (not committed). Returns it, or
    None when there is nobody to send it to."""
    if not details["child"] or not details["phone"] or details["cancelled"]:
        return None
    if not obj.invite_token:
        obj.invite_token = new_token()
    live = _live()
    row = NotificationLog(
        firm_id=obj.firm_id, channel="whatsapp", provider="whatsapp" if live else "mock", event=EVENT,
        recipient=details["phone"], subject=f"{details['child']}'s birthday invitation",
        body=message_text(details, obj.invite_token), status="queued" if live else "simulated",
        related_type="party_booking" if kind == "party" else "event", related_id=obj.id,
    )
    db.session.add(row)
    obj.invite_sent_at = datetime.utcnow()
    logger.info("Invitation %s for %s #%s (%s)", row.status, kind, obj.id, reason)
    return row


def queue_for_party(booking, reason="confirmed"):
    """Never raises: an invitation must not fail the payment it follows."""
    try:
        if booking.id is None:
            db.session.flush()
        return _queue("party", booking, details_for_party(booking), reason=reason)
    except Exception:  # noqa: BLE001
        logger.exception("Could not queue the invitation for party booking %s", getattr(booking, "id", None))
        return None


def queue_for_event(event, reason="saved"):
    try:
        if event.category != "birthday_party":
            return None
        if event.id is None:
            db.session.flush()
        return _queue("event", event, details_for_event(event), reason=reason)
    except Exception:  # noqa: BLE001
        logger.exception("Could not queue the invitation for event %s", getattr(event, "id", None))
        return None


def _send_now(row):
    """Sends one queued row on WhatsApp: the card as the image header of the
    approved invitation template. Sets the row's status. Does not commit."""
    from ..fm_models import PartyBooking
    from . import notifications

    obj = (db.session.get(PartyBooking, row.related_id) if row.related_type == "party_booking"
           else db.session.get(Event, row.related_id))
    if obj is None:
        row.status, row.error = "failed", "The booking no longer exists."
        return
    details = details_for_party(obj) if row.related_type == "party_booking" else details_for_event(obj)
    if details["cancelled"]:
        row.status, row.error = "failed", "The party was cancelled before the invitation was sent."
        return
    png = render_card(details, obj.invite_design)
    media_id = notifications.upload_whatsapp_media(png, f"invitation-{obj.id}.png", "image/png")
    if not media_id:
        row.status, row.error = "failed", "The invitation card could not be uploaded to WhatsApp."
        return
    template = current_app.config.get("WHATSAPP_INVITATION_TEMPLATE") or DEFAULT_TEMPLATE
    message_id = notifications.send_whatsapp_template(
        row.recipient, template, [details["host"] or "there", details["child"]],
        header={"type": "image", "image": {"id": media_id}})
    if message_id:
        row.status, row.error = "sent", None
    else:
        row.status, row.error = "failed", (f"WhatsApp did not accept the {template} template. Please check it is "
                                           f"approved, with an image header and two text parameters.")


def send_queued(limit=20):
    """Scheduler job: sends the invitations waiting to go. Each row is claimed
    with a conditional UPDATE, so two workers never send the same one."""
    sent = []
    ids = [r.id for r in NotificationLog.query.filter_by(event=EVENT, status="queued")
           .order_by(NotificationLog.id).limit(limit).all()]
    for row_id in ids:
        claimed = (NotificationLog.query.filter_by(id=row_id, status="queued")
                   .update({NotificationLog.status: "sending"}, synchronize_session=False))
        db.session.commit()
        if not claimed:
            continue
        row = db.session.get(NotificationLog, row_id)
        try:
            _send_now(row)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Invitation %s could not be sent", row_id)
            row.status, row.error = "failed", str(exc)[:300]
        db.session.commit()
        sent.append(row_id)
    return sent


def last_sent(related_type, related_id):
    row = (NotificationLog.query.filter_by(event=EVENT, related_type=related_type, related_id=related_id)
           .order_by(NotificationLog.id.desc()).first())
    if row is None:
        return None
    return {"status": row.status, "error": row.error, "recipient": row.recipient,
            "at": row.created_at.isoformat() + "Z" if row.created_at else None}


def summary(kind, obj):
    """What the staff screens show about a booking's invitation."""
    design = design_of(obj.invite_design)
    if not obj.invite_token:
        return {"available": False, "design": design}
    return {"available": True, "design": design, "pageUrl": page_url(obj.invite_token),
            "imageUrl": f"{image_url(obj.invite_token)}?design={design}",
            "last": last_sent("party_booking" if kind == "party" else "event", obj.id)}


SAMPLE = {"child": "Aarav", "age": 6, "date": None, "start": "16:00", "end": "18:00",
          "venue": "Funkey Monkey · Jungle Hall", "address": "", "host": "Rahul Sharma", "phone": "98765 43210",
          "cancelled": False}


@functools.lru_cache(maxsize=8)
def sample_png(design, width):
    """A small preview of a design, for choosing one."""
    from PIL import Image

    image = Image.open(io.BytesIO(render_card({**SAMPLE, "date": date(2026, 12, 12)}, design)))
    height = round(width * image.height / image.width)
    out = io.BytesIO()
    image.resize((width, height), Image.LANCZOS).save(out, "PNG", optimize=True)
    return out.getvalue()
