"""Generates the printable PDFs a bill can end in.

A *receipt* is only ever produced at check-out, so it reflects the actual play
time and the final amount — base fee, plus any one-time extension charge, plus
any socks sold with the booking, each on its own priced line. The
builder still accepts a list of sessions (a bill number can cover several
siblings), but the current product flow issues one receipt per child at that
child's own check-out.

A cancelled session never reaches check-out, so it gets a *refund slip*
instead — same branding, but stating what was refunded and why."""
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A5
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from . import payments

IST = timezone(timedelta(hours=5, minutes=30))


def _payment_text(method, total=None, upi_part=None):
    """"CASH", "UPI", or "Cash Rs. 200 + UPI Rs. 100" for a Cash + UPI
    payment whose parts are known."""
    method = (method or "cash").lower()
    if method == payments.SPLIT:
        if total is not None and upi_part is not None:
            return payments.label(method, float(total) - float(upi_part), upi_part)
        return "CASH + UPI"
    return method.upper()


def _bill_payment_text(checkins):
    """The bill's own payment, extension fees aside (each extension says how it
    was paid on its own line). getattr throughout, for the reason given in
    build_receipt_pdf."""
    first = checkins[0]
    total = upi = 0.0
    for ci in checkins:
        paid = float(getattr(ci, "paid_amount", 0) or 0)
        extension = float(getattr(ci, "extension_amount", 0) or 0) if getattr(ci, "extended", False) else 0.0
        total += max(0.0, paid - extension)
        upi += float(getattr(ci, "upi_amount", 0) or 0)
    return _payment_text(getattr(first, "payment_method", None), total, min(upi, total))

# Same banner logo shown on the login page (previously this drew the small
# tab favicon instead — a receipt should carry the same branding a parent
# already recognizes from signing in). A firm may override it with its own
# file via Firm.logo_filename; this is the fallback.
IMAGES_DIR = Path(__file__).resolve().parent.parent / "static" / "images"
DEFAULT_LOGO_FILENAME = "logo.png"


# The source logo is a 1515x582 RGBA banner, but a receipt draws it about
# 110pt wide. Embedded at full size it was ~1 MB of every PDF — and, because of
# its alpha channel, a *second* soft-mask image object of the same dimensions.
# Android's PdfRenderer (the in-app receipt viewer) fails on that, which is why
# receipts opened fine on the web portal but not in the app, and why the refund
# slip never opened there either. Downscaling to roughly what the page actually
# shows, and flattening the transparency onto the white the receipt already
# has, leaves one small opaque image instead of two large masked ones.
#
# Every per-firm logo goes through exactly the same treatment — a zone that
# uploads a full-size PNG must not reintroduce the Android failure.
_LOGO_MAX_WIDTH_PX = 360
# Keyed by filename now that each firm can have its own: one prepared reader
# per distinct logo, still built at most once per process.
_logo_readers = {}


def _logo_image(filename=None):
    """The logo prepared once per process, at page resolution and without an
    alpha channel. Cached because every receipt draws the same image."""
    filename = filename or DEFAULT_LOGO_FILENAME
    if filename not in _logo_readers:
        from PIL import Image

        img = Image.open(IMAGES_DIR / filename)
        img = img.convert("RGBA")
        if img.width > _LOGO_MAX_WIDTH_PX:
            height = max(1, round(img.height * _LOGO_MAX_WIDTH_PX / img.width))
            img = img.resize((_LOGO_MAX_WIDTH_PX, height), Image.LANCZOS)
        flattened = Image.new("RGB", img.size, (255, 255, 255))
        flattened.paste(img, mask=img.split()[3])
        _logo_readers[filename] = ImageReader(flattened)
    return _logo_readers[filename]


def _draw_logo(pdf_canvas, x, y, height=42, filename=None):
    """Draws the logo with its bottom-left corner at (x, y), scaled to
    ``height`` with width derived from its own aspect ratio. Returns the
    width actually used (0 if the logo couldn't be read) so the caller can
    lay out text after it without hard-coding the image's proportions."""
    try:
        image = _logo_image(filename)
        native_width, native_height = image.getSize()
        width = height * native_width / native_height
        # No mask: the image is already flattened onto white, so there is no
        # transparency for reportlab to turn into a separate SMask object.
        pdf_canvas.drawImage(image, x, y, width=width, height=height)
        return width
    except Exception:
        # A missing or unreadable logo — including a firm's own override that
        # was never uploaded — should never block a receipt.
        return 0


def parent_display_name(customer):
    """The parent's name is optional at registration — a family is identified
    by its phone number, which is shown separately alongside the name
    wherever both are needed. So an unentered name shows as "—" here (receipt,
    refund slip, History, the check-in snapshot), not the phone number again."""
    if not customer:
        return "—"
    name = (customer.name or "").strip()
    digits = name.replace("+", "").replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if not name or name == (customer.phone or "").strip() or (digits.isdigit() and len(digits) >= 7):
        return "—"
    return name


def _wrap_to_width(c, text, font_name, font_size, max_width):
    """Greedy word wrap measured with the canvas's own font metrics.

    reportlab's ``drawString`` neither wraps nor clips — it happily draws past
    the page edge — so anything whose length isn't known up front (a firm's
    registered name, a street address) has to be measured before it's drawn or
    it silently runs off the paper.

    A single word longer than the line is left overlong rather than broken
    mid-word: that only happens for something like an unspaced 40-character
    name, where a hard break would read worse than a slight overhang.
    """
    words = (text or "").strip().split()
    if not words:
        return []

    lines, current = [], words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if c.stringWidth(candidate, font_name, font_size) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _draw_text_block(c, x, y, text, font_name, font_size, max_width, leading):
    """Draws wrapped text with its first baseline at ``y``. Returns the
    baseline the next line would occupy, so callers can stack blocks without
    tracking line counts themselves."""
    for line in _wrap_to_width(c, text, font_name, font_size, max_width):
        c.drawString(x, y, line)
        y -= leading
    return y


def _draw_document_header(c, width, margin, y, subtitle, firm=None):
    """Logo + issuing firm + one-line subtitle + rule, shared by both
    documents. Returns the y position the body should start at.

    The firm block is what makes a printout say which of the branches issued
    it — the same bill sitting in a stack of three branches' paperwork has to
    be attributable, and the address/GSTIN are the parent's (and the
    accountant's) copy of the trading entity's details.
    """
    content_width = width - 2 * margin

    # The logo carries the shared "Funkey Monkey" wordmark — the brand a parent
    # recognizes. The firm's own complete name goes directly beneath it, set
    # large enough to read as the heading it is: the logo says which business
    # this is, and this line says which entity actually issued the bill and is
    # accountable for it.
    _draw_logo(c, margin, y - 42, height=42, filename=firm.logo_filename if firm else None)
    y -= 42

    if firm:
        y -= 17
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 12.5)
        # Wrapped, never truncated or abbreviated: the name printed here is the
        # full registered name, however long it runs.
        y = _draw_text_block(c, margin, y, firm.name, "Helvetica-Bold", 12.5, content_width, 15)

        c.setFont("Helvetica", 7.5)
        c.setFillColor(colors.HexColor("#6b7280"))
        y -= 1
        if (firm.address or "").strip():
            y = _draw_text_block(c, margin, y, firm.address, "Helvetica", 7.5, content_width, 10)
        contact = _firm_contact_line(firm)
        if contact:
            y = _draw_text_block(c, margin, y, contact, "Helvetica", 7.5, content_width, 10)
        c.setFillColor(colors.black)
        y -= 3

    y -= 11
    c.setFont("Helvetica", 9)
    c.drawString(margin, y, subtitle)
    y -= 14

    c.setStrokeColor(colors.HexColor("#d7dde3"))
    c.line(margin, y, width - margin, y)
    return y - 18


def _firm_contact_line(firm):
    """Phone and GSTIN on one line, skipping whichever isn't recorded."""
    parts = []
    if (firm.phone or "").strip():
        parts.append(f"Ph: {firm.phone.strip()}")
    if (firm.gstin or "").strip():
        parts.append(f"GSTIN: {firm.gstin.strip()}")
    return "   ".join(parts)


def _label_value_writer(c, margin):
    """Returns a `row(label, value)` that draws one bold-label/plain-value line
    and walks the cursor down. The cursor lives in the closure, so the caller
    reads the final position back from `row.y`."""
    def row(label, value):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(margin, row.y, label)
        c.setFont("Helvetica", 10)
        c.drawString(margin + 130, row.y, str(value))
        row.y -= 16
    return row


def build_receipt_pdf(checkins, customer, generated_by_name=None, firm=None):
    """``checkins`` is a list of CheckinSession rows sharing one bill number
    (one row per kid checked in together). ``firm`` is the branch that issued
    the bill, and supplies the branding and statutory details in the header.
    Returns PDF bytes."""
    buffer = io.BytesIO()
    width, height = A5
    c = canvas.Canvas(buffer, pagesize=A5)

    first = checkins[0]
    checkout_dt = first.check_out_time or first.check_in_time
    checkout_local = checkout_dt.replace(tzinfo=timezone.utc).astimezone(IST)

    margin = 28
    y = _draw_document_header(c, width, margin, height - margin, "Play Zone Receipt", firm)

    row = _label_value_writer(c, margin)
    row.y = y
    row("Receipt No.", first.bill_number)
    row("Date", checkout_local.strftime("%d %b %Y, %I:%M %p"))
    row("Parent Name", parent_display_name(customer))
    row("Mobile Number", customer.phone if customer else first.phone)
    row("Payment Method", _bill_payment_text(checkins))
    if generated_by_name:
        row("Served By", generated_by_name)

    y = row.y - 6
    c.line(margin, y, width - margin, y)
    y -= 18

    c.setFont("Helvetica-Bold", 10)
    c.drawString(margin, y, "Child")
    c.drawString(margin + 150, y, "Play Time")
    c.drawRightString(width - margin, y, "Amount")
    y -= 14

    total = 0.0
    for ci in checkins:
        base = float(ci.base_amount)
        extension = float(ci.extension_amount or 0)
        # getattr, not attribute access. This builder is the one thing that must
        # never fail: if a receipt cannot be printed, reception cannot complete a
        # sale. It is deliberately tolerant of an object that predates these
        # columns -- test_receipt_branding pins that with a minimal stub, and
        # _ensure_schema's ALTER is best-effort (it logs and continues rather
        # than blocking startup), so "the column is not there" is a state worth
        # surviving rather than one to assume away.
        socks_qty = getattr(ci, "socks_quantity", 0) or 0
        socks = float(getattr(ci, "socks_amount", 0) or 0)
        # total_amount is written at check-out and already includes socks; the
        # fallback is for a receipt printed for a session that has not been
        # checked out yet, and has to add up to the same figure.
        line_total = (
            float(ci.total_amount) if ci.total_amount is not None
            else base + extension + socks
        )
        played = ci.actual_duration if ci.actual_duration is not None else ci.planned_duration

        c.setFont("Helvetica-Bold", 10)
        c.drawString(margin, y, ci.child_name)
        c.setFont("Helvetica", 10)
        c.drawString(margin + 150, y, _format_play_time(played))
        c.drawRightString(width - margin, y, f"Rs. {base:.2f}")
        y -= 15

        # Sub-lines: what was booked, and any extension charge.
        c.setFont("Helvetica-Oblique", 8)
        c.setFillColor(colors.HexColor("#6b7280"))
        c.drawString(margin + 12, y, f"Booked: {_format_duration(ci.planned_duration)}")
        y -= 12
        # Play paid from the kid's package rather than money, with what is
        # left on it now. getattr for the same reason as socks below.
        package_minutes = getattr(ci, "package_minutes", 0) or 0
        if package_minutes > 0:
            label = f"Paid from package: {getattr(ci, 'package_name', None) or 'Package'}"
            number = getattr(ci, "package_number", None)
            if number:
                label += f" ({number})"
            c.drawString(margin + 12, y, f"{label}  -{_format_hours(package_minutes)}")
            y -= 12
            left = _package_minutes_left(getattr(ci, "package_purchase_id", None))
            if left is not None:
                # Read when printed, so a reprint says which day it is true of.
                as_of = datetime.now(IST).strftime("%d %b %Y")
                c.drawString(margin + 12, y, f"Package hours left as of {as_of}: {_format_hours(left)}")
                y -= 12
        if ci.extended and extension > 0:
            paid_via = _payment_text(
                ci.extension_payment_method, extension, getattr(ci, "extension_upi_amount", None),
            ) if ci.extension_payment_method else ""
            label = "Extended play time (+30 min)"
            if paid_via:
                label += f"  (paid via {paid_via})"
            c.drawString(margin + 12, y, label)
            c.setFillColor(colors.HexColor("#b45309"))
            c.drawRightString(width - margin, y, f"+ Rs. {extension:.2f}")
            y -= 12
        # Priced out per pair so the parent can check the arithmetic. Uses the
        # amount stored on the session, not today's price from Settings, so a
        # receipt reprinted after a price change still shows what was charged.
        if socks_qty > 0 and socks > 0:
            c.setFillColor(colors.HexColor("#6b7280"))
            unit = socks / socks_qty
            pairs = "pair" if socks_qty == 1 else "pairs"
            sizes = getattr(ci, "socks_sizes", None)
            sizes_text = f", size {sizes.replace(',', ', ')}" if sizes else ""
            c.drawString(margin + 12, y, f"Socks x {socks_qty} {pairs}  (Rs. {unit:.2f} each{sizes_text})")
            c.setFillColor(colors.HexColor("#b45309"))
            c.drawRightString(width - margin, y, f"+ Rs. {socks:.2f}")
            y -= 12
        # An extra gift sold at check-out, priced (Rs. 0 included) -- unlike the
        # free return gift below, it is a charge, so the parent sees it.
        gift_name = getattr(ci, "extra_gift_name", None)
        if gift_name:
            gift_price = float(getattr(ci, "extra_gift_price", 0) or 0)
            c.setFillColor(colors.HexColor("#6b7280"))
            c.drawString(margin + 12, y, f"Extra gift: {gift_name}")
            c.setFillColor(colors.HexColor("#b45309"))
            c.drawRightString(width - margin, y, f"+ Rs. {gift_price:.2f}")
            y -= 12
        # The return gift is not printed: it is unpriced, and the client asked
        # for it off the parent's receipt in every zone. It stays on the visit
        # (Checked Out, History, the reports) for the zone's own records.
        c.setFillColor(colors.black)

        total += line_total
        y -= 4

    y -= 2
    c.line(margin, y, width - margin, y)
    y -= 18

    c.setFont("Helvetica-Bold", 12)
    c.drawString(margin, y, "Total Amount")
    c.drawRightString(width - margin, y, f"Rs. {total:.2f}")
    y -= 30

    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#4b5563"))
    c.drawString(margin, y, f"Thank you for visiting {firm.name if firm else 'Funkey Monkey'}. We hope to see you again soon.")

    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer.read()


def build_refund_slip_pdf(checkin, cancellation, customer, firm=None):
    """Proof of a cancelled-and-refunded session. ``cancellation`` may be None
    for a session cancelled before that record existed — the slip still prints,
    just without the reason/refund figures it can't know."""
    buffer = io.BytesIO()
    width, height = A5
    c = canvas.Canvas(buffer, pagesize=A5)

    cancelled_at = (cancellation.cancelled_at if cancellation else None) or checkin.check_in_time
    cancelled_local = cancelled_at.replace(tzinfo=timezone.utc).astimezone(IST)
    checkin_local = checkin.check_in_time.replace(tzinfo=timezone.utc).astimezone(IST)
    refund_amount = float(cancellation.refund_amount) if cancellation else 0.0

    margin = 28
    y = _draw_document_header(
        c, width, margin, height - margin, "Cancellation & Refund Slip", firm
    )

    # A red banner, so this can never be mistaken for a paid receipt in a
    # stack of printouts.
    c.setFillColor(colors.HexColor("#dc2626"))
    c.setFont("Helvetica-Bold", 13)
    c.drawString(margin, y, "SESSION CANCELLED")
    c.setFillColor(colors.black)
    y -= 24

    row = _label_value_writer(c, margin)
    row.y = y
    # Refund No. is this slip's own transaction number — never the shared
    # bill_number a sibling's receipt might also print (see Cancellation.
    # refund_number). Older cancellations recorded before that column existed
    # have no value, so those fall back to the original bill number.
    row("Refund No.", (cancellation.refund_number if cancellation else None) or checkin.bill_number or "—")
    row("Original Bill No.", checkin.bill_number or "—")
    row("Child", checkin.child_name)
    row("Play Time", _format_duration(checkin.planned_duration))
    row("Parent Name", parent_display_name(customer))
    row("Mobile Number", customer.phone if customer else checkin.phone)
    row("Checked In", checkin_local.strftime("%d %b %Y, %I:%M %p"))
    row("Cancelled On", cancelled_local.strftime("%d %b %Y, %I:%M %p"))
    if cancellation:
        row("Reason", cancellation.reason)
        row("Cancelled By", cancellation.manager_name or "—")
    row("Paid Via", _bill_payment_text([checkin]))

    y = row.y - 6
    c.setStrokeColor(colors.HexColor("#d7dde3"))
    c.line(margin, y, width - margin, y)
    y -= 22

    c.setFont("Helvetica-Bold", 12)
    c.drawString(margin, y, "Refund Amount")
    c.setFillColor(colors.HexColor("#dc2626"))
    c.drawRightString(width - margin, y, f"Rs. {refund_amount:.2f}")
    c.setFillColor(colors.black)
    y -= 16

    # Package hours the cancel gave back (the manager's choice). A cancellation
    # from before that choice existed gave back everything the visit spent.
    spent = getattr(checkin, "package_minutes", 0) or 0
    if spent > 0:
        returned = getattr(cancellation, "package_minutes_returned", None) if cancellation else None
        returned = spent if returned is None else returned
        name = getattr(checkin, "package_name", None) or "package"
        c.setFont("Helvetica", 9)
        c.drawString(
            margin, y,
            f"Package hours returned to {name}: {_format_hours(returned)} of {_format_hours(spent)} used",
        )
        y -= 14

    # Says why the refund is less than what was paid. Without this the slip
    # shows a smaller figure than the parent handed over and offers no reason,
    # which is the sort of gap that gets argued about at the counter. Reads off
    # the amount stored on the session, so a reprint always matches the bill.
    socks = float(getattr(checkin, "socks_amount", 0) or 0)
    socks_qty = getattr(checkin, "socks_quantity", 0) or 0
    if socks > 0:
        pairs = "pair" if socks_qty == 1 else "pairs"
        c.setFont("Helvetica-Oblique", 8)
        c.setFillColor(colors.HexColor("#4b5563"))
        c.drawString(
            margin, y,
            f"Socks ({socks_qty} {pairs}, Rs. {socks:.2f}) are not refundable once taken.",
        )
        c.setFillColor(colors.black)
        y -= 14

    y -= 16

    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#4b5563"))
    c.drawString(margin, y, "This session was cancelled, so no play-time receipt is issued.")
    y -= 12
    c.drawString(margin, y, "We apologise for the inconvenience and hope to see you again soon.")

    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer.read()


def build_package_receipt_pdf(purchase, customer, firm=None):
    """Receipt for one hour-pass sale. ``purchase`` already carries its own
    snapshot of the plan's name/hours/price (see models.PackagePurchase), so
    this never has to look the plan up — the one thing this receipt must
    never show is a price the parent didn't actually pay."""
    buffer = io.BytesIO()
    width, height = A5
    c = canvas.Canvas(buffer, pagesize=A5)

    purchased_local = purchase.purchased_at.replace(tzinfo=timezone.utc).astimezone(IST)

    margin = 28
    y = _draw_document_header(c, width, margin, height - margin, "Package Purchase Receipt", firm)

    row = _label_value_writer(c, margin)
    row.y = y
    row("Receipt No.", purchase.purchase_number)
    row("Date", purchased_local.strftime("%d %b %Y, %I:%M %p"))
    row("Parent Name", parent_display_name(customer))
    row("Mobile Number", customer.phone if customer else purchase.customer_phone)
    if getattr(purchase, "child_name", None):
        row("Child", purchase.child_name)
    row("Package", purchase.plan_name)
    row("Hours Included", purchase.hours)
    if getattr(purchase, "child_id", None):
        row("Hours Left", _format_hours(purchase.minutes_left))
    if purchase.expires_at:
        expiry_local = purchase.expires_at.replace(tzinfo=timezone.utc).astimezone(IST)
        row("Valid Until", expiry_local.strftime("%d %b %Y"))
    row("Payment Method", _payment_text(
        purchase.payment_method, purchase.price_paid, getattr(purchase, "upi_amount", None),
    ))
    if purchase.created_by_name:
        row("Served By", purchase.created_by_name)

    y = row.y - 6
    c.setStrokeColor(colors.HexColor("#d7dde3"))
    c.line(margin, y, width - margin, y)
    y -= 22

    c.setFont("Helvetica-Bold", 12)
    c.drawString(margin, y, "Amount Paid")
    c.drawRightString(width - margin, y, f"Rs. {float(purchase.price_paid):.2f}")
    y -= 30

    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#4b5563"))
    c.drawString(
        margin, y,
        "Hours are used at check-in for the child named above, at this branch, until the date shown.",
    )
    y -= 12
    c.drawString(margin, y, f"Thank you for choosing {firm.name if firm else 'Funkey Monkey'}.")

    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer.read()


def _format_hours(minutes):
    """90 -> "1.5 hours", 60 -> "1 hour" -- packages only ever move in half hours."""
    hours = minutes / 60
    return f"{hours:g} {'hour' if hours == 1 else 'hours'}"


def _package_minutes_left(purchase_id):
    """What a visit's package has left now, or None if it can't be read. A
    receipt must print regardless, so any failure here just drops the line."""
    if not purchase_id:
        return None
    try:
        from ..extensions import db
        from ..models import PackagePurchase

        purchase = db.session.get(PackagePurchase, purchase_id)
        return purchase.minutes_left if purchase else None
    except Exception:  # noqa: BLE001
        return None


def _format_duration(mins):
    known = {30: "30 Minutes", 60: "60 Minutes"}
    return known.get(mins, f"{mins} Minutes")


def _format_play_time(mins):
    """Actual minutes played, shown as e.g. '1h 25m' / '45m'."""
    if mins is None:
        return "—"
    hours, minutes = divmod(int(mins), 60)
    if hours and minutes:
        return f"{hours}h {minutes}m"
    if hours:
        return f"{hours}h"
    return f"{minutes}m"


EVENT_TITLES = {
    "birthday_party": "Birthday Party Receipt",
    "school_picnic": "School Picnic Receipt",
    "other": "Event Receipt",
}


def build_event_receipt_pdf(event, firm=None):
    """Receipt for a booking in the Events section (models.Event): what was
    booked, for when, who booked it, and what was paid and how."""
    buffer = io.BytesIO()
    width, height = A5
    c = canvas.Canvas(buffer, pagesize=A5)
    created_local = (event.created_at or datetime.utcnow()).replace(tzinfo=timezone.utc).astimezone(IST)

    margin = 28
    y = _draw_document_header(
        c, width, margin, height - margin, EVENT_TITLES.get(event.category, "Event Receipt"), firm,
    )
    row = _label_value_writer(c, margin)
    row.y = y
    row("Receipt No.", event.receipt_number or "-")
    row("Date", created_local.strftime("%d %b %Y, %I:%M %p"))
    row("Booking", event.title)
    row("Event Date", event.event_date.strftime("%d %b %Y"))
    if event.contact_name:
        row("Name", event.contact_name)
    if event.contact_phone:
        row("Mobile Number", event.contact_phone)
    row("Payment Method", _payment_text(event.payment_method, event.amount, event.upi_amount))
    if event.created_by_name:
        row("Served By", event.created_by_name)
    y = row.y
    if event.notes:
        c.setFont("Helvetica", 9)
        y = _draw_text_block(c, margin, y - 4, f"Notes: {event.notes}", "Helvetica", 9, width - 2 * margin, 12)

    y -= 6
    c.setStrokeColor(colors.HexColor("#d7dde3"))
    c.line(margin, y, width - margin, y)
    y -= 22
    c.setFont("Helvetica-Bold", 12)
    c.setFillColor(colors.black)
    c.drawString(margin, y, "Amount Paid")
    c.drawRightString(width - margin, y, f"Rs. {float(event.amount or 0):.2f}")
    y -= 30
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#4b5563"))
    c.drawString(margin, y, f"Thank you for celebrating with {firm.name if firm else 'Funkey Monkey'}.")

    c.showPage()
    c.save()
    buffer.seek(0)
    return buffer.read()
