"""Builds the Funkey Monkey Staff & Admin User Manual (PDF).

The manual is a static file served at ``/manual`` and linked only from the
portal sidebar, once signed in -- not from any public page. It is generated rather than
hand-authored so that when a rule changes (a price, a role, a new screen) the
change is made once, here, and the PDF is rebuilt:

    python scripts/build_user_manual.py

Output: app/static/docs/funkey-monkey-user-manual.pdf

Only reportlab's built-in Helvetica is used, so this runs anywhere the app runs
with no font files to ship. Helvetica has no rupee glyph, so amounts are written
"Rs." exactly as the printed receipts already write them (see services/receipts).
"""
import io
from datetime import date
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents

# ---------------------------------------------------------------- constants --

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "app" / "static" / "images" / "logo.png"
OUT_DIR = ROOT / "app" / "static" / "docs"
OUT_FILE = OUT_DIR / "funkey-monkey-user-manual.pdf"

SITE = "https://funkeymonkey.example"
MANUAL_VERSION = "1.0"

# Print-friendly versions of the brand colours in static/css/style.css.
PURPLE = colors.HexColor("#5B21B6")
PURPLE_SOFT = colors.HexColor("#EDE9FE")
PINK = colors.HexColor("#DB2777")
INK = colors.HexColor("#111827")
BODY = colors.HexColor("#1F2937")
MUTED = colors.HexColor("#6B7280")
RULE = colors.HexColor("#D1D5DB")
ZEBRA = colors.HexColor("#F7F7FB")

GREEN = colors.HexColor("#047857")
GREEN_SOFT = colors.HexColor("#E7F8F1")
AMBER = colors.HexColor("#B45309")
AMBER_SOFT = colors.HexColor("#FEF3C7")
RED = colors.HexColor("#B91C1C")
RED_SOFT = colors.HexColor("#FEE2E2")
BLUE = colors.HexColor("#1D4ED8")
BLUE_SOFT = colors.HexColor("#E8F0FE")

MARGIN_X = 18 * mm
MARGIN_TOP = 20 * mm
MARGIN_BOTTOM = 18 * mm
CONTENT_W = A4[0] - 2 * MARGIN_X

# ------------------------------------------------------------------- styles --

_base = getSampleStyleSheet()

S_TITLE = ParagraphStyle(
    "fkmTitle", parent=_base["Title"], fontName="Helvetica-Bold",
    fontSize=30, leading=35, textColor=PURPLE, spaceAfter=4,
)
S_SUBTITLE = ParagraphStyle(
    "fkmSubtitle", parent=_base["Normal"], fontName="Helvetica",
    fontSize=13.5, leading=19, textColor=BODY, alignment=TA_CENTER,
)
S_COVER_META = ParagraphStyle(
    "fkmCoverMeta", parent=_base["Normal"], fontName="Helvetica",
    fontSize=10, leading=16, textColor=MUTED, alignment=TA_CENTER,
)
S_H1 = ParagraphStyle(
    "fkmH1", parent=_base["Heading1"], fontName="Helvetica-Bold",
    fontSize=17, leading=21, textColor=PURPLE,
    spaceBefore=0, spaceAfter=2, keepWithNext=1,
)
S_H2 = ParagraphStyle(
    "fkmH2", parent=_base["Heading2"], fontName="Helvetica-Bold",
    fontSize=12, leading=16, textColor=INK,
    spaceBefore=13, spaceAfter=4, keepWithNext=1,
)
S_H3 = ParagraphStyle(
    "fkmH3", parent=_base["Heading3"], fontName="Helvetica-Bold",
    fontSize=10.5, leading=14, textColor=PINK,
    spaceBefore=9, spaceAfter=2, keepWithNext=1,
)
S_BODY = ParagraphStyle(
    "fkmBody", parent=_base["BodyText"], fontName="Helvetica",
    fontSize=10, leading=15, textColor=BODY, spaceAfter=6, alignment=TA_LEFT,
)
S_LEAD = ParagraphStyle("fkmLead", parent=S_BODY, fontSize=10.5, leading=16, textColor=INK)
S_LIST = ParagraphStyle("fkmList", parent=S_BODY, spaceAfter=3)
S_TH = ParagraphStyle(
    "fkmTh", parent=S_BODY, fontName="Helvetica-Bold",
    fontSize=8.8, leading=11.5, textColor=colors.white, spaceAfter=0,
)
S_TD = ParagraphStyle("fkmTd", parent=S_BODY, fontSize=8.8, leading=11.5, spaceAfter=0)
S_TD_B = ParagraphStyle("fkmTdB", parent=S_TD, fontName="Helvetica-Bold", textColor=INK)
S_CALLOUT = ParagraphStyle("fkmCallout", parent=S_BODY, fontSize=9.4, leading=13.5, spaceAfter=0)
S_BOX = ParagraphStyle(
    "fkmBox", parent=S_BODY, fontSize=9, leading=12,
    alignment=TA_CENTER, spaceAfter=0, textColor=INK,
)
S_ARROW = ParagraphStyle(
    "fkmArrow", parent=S_BODY, fontSize=14, leading=16,
    alignment=TA_CENTER, spaceAfter=0, textColor=PINK,
)
S_TOC1 = ParagraphStyle(
    "fkmToc1", parent=S_BODY, fontName="Helvetica-Bold", fontSize=10,
    leading=13, textColor=INK, spaceBefore=6, spaceAfter=0,
)
S_TOC2 = ParagraphStyle(
    "fkmToc2", parent=S_BODY, fontSize=9, leading=12,
    textColor=BODY, leftIndent=14, spaceBefore=0, spaceAfter=0,
)

# -------------------------------------------------------------- flowable API --


def h1(text):
    """A numbered top-level section. Starts a new page (added by build_story)."""
    para = Paragraph(text, S_H1)
    para.toc_level = 0
    return para


def h2(text):
    para = Paragraph(text, S_H2)
    para.toc_level = 1
    return para


def h3(text):
    return Paragraph(text, S_H3)


def p(text, style=S_BODY):
    return Paragraph(text, style)


def rule(color=PURPLE, thickness=2, space_after=10):
    bar = Table([[""]], colWidths=[CONTENT_W], rowHeights=[thickness])
    bar.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), color),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [bar, Spacer(1, space_after)]


def steps(items):
    """A numbered do-this-then-that list."""
    return [ListFlowable(
        [ListItem(Paragraph(t, S_LIST), leftIndent=20, value=i + 1)
         for i, t in enumerate(items)],
        bulletType="1", bulletFormat="%s.", bulletFontName="Helvetica-Bold",
        bulletFontSize=10, bulletColor=PURPLE, leftIndent=20, spaceAfter=7,
    )]


def bullets(items):
    return [ListFlowable(
        [ListItem(Paragraph(t, S_LIST), leftIndent=14) for t in items],
        bulletType="bullet", bulletChar="•", bulletFontSize=9,
        bulletColor=PINK, leftIndent=14, spaceAfter=7,
    )]


_CALLOUT_KINDS = {
    "tip": ("Tip", GREEN, GREEN_SOFT),
    "note": ("Note", BLUE, BLUE_SOFT),
    "important": ("Important", AMBER, AMBER_SOFT),
    "never": ("Careful", RED, RED_SOFT),
}


def callout(kind, text):
    label, accent, fill = _CALLOUT_KINDS[kind]
    body = Paragraph(f'<font color="{accent.hexval()}"><b>{label}:</b></font> {text}', S_CALLOUT)
    box = Table([[body]], colWidths=[CONTENT_W])
    box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), fill),
        ("LINEBEFORE", (0, 0), (0, -1), 3, accent),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return [box, Spacer(1, 9)]


def table(header, rows, widths, bold_first_col=True, align_right=()):
    """A header-row table sized to the content width."""
    data = [[Paragraph(c, S_TH) for c in header]]
    for row in rows:
        cells = []
        for i, cell in enumerate(row):
            style = S_TD_B if (bold_first_col and i == 0) else S_TD
            cells.append(Paragraph(cell, style))
        data.append(cells)

    total = sum(widths)
    scaled = [w / total * CONTENT_W for w in widths]
    tbl = Table(data, colWidths=scaled, repeatRows=1, hAlign="LEFT")
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), PURPLE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.4, RULE),
        ("LINEBELOW", (0, 0), (-1, 0), 0.4, PURPLE),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for i in range(1, len(data)):
        if i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), ZEBRA))
    for col in align_right:
        style.append(("ALIGN", (col, 0), (col, -1), "RIGHT"))
    tbl.setStyle(style)
    return [tbl, Spacer(1, 10)]


def flow_strip(labels):
    """A row of boxes joined by arrows -- the counter routine at a glance."""
    cells, widths = [], []
    for i, label in enumerate(labels):
        if i:
            cells.append(Paragraph("→", S_ARROW))
            widths.append(0.34)
        cells.append(Paragraph(label, S_BOX))
        widths.append(1.6)

    total = sum(widths)
    scaled = [w / total * CONTENT_W for w in widths]
    strip = Table([cells], colWidths=scaled, hAlign="LEFT")
    style = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    for i in range(0, len(cells), 2):
        style += [
            ("BACKGROUND", (i, 0), (i, 0), PURPLE_SOFT),
            ("BOX", (i, 0), (i, 0), 0.6, PURPLE),
        ]
    strip.setStyle(style)
    return [strip, Spacer(1, 10)]


# ------------------------------------------------------------ page furniture --


def draw_cover(canvas, doc):
    canvas.saveState()
    width, height = A4
    canvas.setFillColor(PURPLE)
    canvas.rect(0, height - 14 * mm, width, 14 * mm, stroke=0, fill=1)
    canvas.setFillColor(PINK)
    canvas.rect(0, height - 17 * mm, width, 3 * mm, stroke=0, fill=1)
    canvas.setFillColor(PURPLE)
    canvas.rect(0, 0, width, 10 * mm, stroke=0, fill=1)
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 8.5)
    canvas.drawCentredString(width / 2, 3.6 * mm, "FUNKEY MONKEY  ·  STAFF & ADMIN USER MANUAL")
    canvas.restoreState()


def draw_page(canvas, doc):
    canvas.saveState()
    width, _ = A4
    top = A4[1] - 12 * mm
    canvas.setStrokeColor(RULE)
    canvas.setLineWidth(0.5)
    canvas.line(MARGIN_X, top, width - MARGIN_X, top)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 7.5)
    canvas.drawString(MARGIN_X, top + 3, "Funkey Monkey  ·  Staff & Admin User Manual")
    canvas.drawRightString(width - MARGIN_X, top + 3, f"Version {MANUAL_VERSION}")

    bottom = 11 * mm
    canvas.line(MARGIN_X, bottom + 8, width - MARGIN_X, bottom + 8)
    canvas.setFont("Helvetica", 7.5)
    canvas.drawString(MARGIN_X, bottom, SITE)
    canvas.setFont("Helvetica-Bold", 8)
    canvas.setFillColor(PURPLE)
    canvas.drawRightString(width - MARGIN_X, bottom, f"Page {canvas.getPageNumber()}")
    canvas.restoreState()


class ManualDoc(SimpleDocTemplate):
    """SimpleDocTemplate that feeds its headings to the table of contents."""

    def afterFlowable(self, flowable):
        level = getattr(flowable, "toc_level", None)
        if level is None:
            return
        self.notify("TOCEntry", (level, flowable.getPlainText(), self.page))


# ------------------------------------------------------------------ content --


def _cover_logo(draw_width):
    """The banner logo, downscaled to roughly the size the cover prints it at.

    Embedded at its native 1515x582 with an alpha channel it added ~900 KB to
    a manual staff download over mobile data -- the same problem receipts.py
    solves for receipts, for the same reason.
    """
    from PIL import Image as PILImage

    src = PILImage.open(LOGO).convert("RGBA")
    target_px = int(draw_width / mm * 300 / 25.4)  # 300 dpi is plenty for print
    if src.width > target_px:
        height = max(1, round(src.height * target_px / src.width))
        src = src.resize((target_px, height), PILImage.LANCZOS)
    flattened = PILImage.new("RGB", src.size, (255, 255, 255))
    flattened.paste(src, mask=src.split()[3])

    buffer = io.BytesIO()
    flattened.save(buffer, format="PNG", optimize=True)
    buffer.seek(0)

    logo = Image(buffer)
    logo.drawWidth = draw_width
    logo.drawHeight = draw_width * flattened.height / flattened.width
    logo.hAlign = "CENTER"
    return logo


def cover():
    story = [Spacer(1, 34 * mm)]
    if LOGO.exists():
        story += [_cover_logo(62 * mm), Spacer(1, 16 * mm)]

    story += [
        Paragraph("Staff &amp; Admin<br/>User Manual", S_TITLE),
        Spacer(1, 6 * mm),
        Paragraph(
            "How to run the counter, step by step — "
            "registering a family, taking payment, checking a kid out, "
            "refunds, and the day’s reports.",
            S_SUBTITLE,
        ),
        Spacer(1, 12 * mm),
    ]

    who = Table(
        [[Paragraph("<b>For</b><br/>Staff · Manager · Super Admin", S_BOX),
          Paragraph("<b>Web console</b><br/>"
                    + SITE.replace("https://", "") + "/login", S_BOX),
          Paragraph("<b>Mobile app</b><br/>Funkey Monkey (Android)", S_BOX)]],
        colWidths=[CONTENT_W / 3] * 3,
    )
    who.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), PURPLE_SOFT),
        ("BOX", (0, 0), (-1, -1), 0.6, PURPLE),
        ("INNERGRID", (0, 0), (-1, -1), 0.6, colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story += [
        who,
        Spacer(1, 14 * mm),
        Paragraph(
            f"Version {MANUAL_VERSION} · {date.today().strftime('%d %B %Y')}<br/>"
            "Funkey Monkey",
            S_COVER_META,
        ),
        PageBreak(),
    ]
    return story


def contents():
    toc = TableOfContents()
    toc.levelStyles = [S_TOC1, S_TOC2]
    toc.dotsMinLevel = 0
    return [Paragraph("Contents", S_H1)] + rule() + [toc, PageBreak()]


def section_1():
    return [
        h1("1.  What this system is"),
        *rule(),
        p("Funkey Monkey runs on one system that does four jobs: it remembers every "
          "family, it takes the money, it keeps track of who is inside the play "
          "zone right now, and it adds the day up for you at closing time.", S_LEAD),

        h2("Two ways to use it — one set of books"),
        p("You can work from a computer or from a phone. Both talk to the same "
          "system, so anything one person does appears for everyone else within a "
          "few seconds."),
        *table(
            ["", "Where", "Best for"],
            [["Web console", f"{SITE}/login in any browser",
              "The reception desk. Big screen, easy typing, every report."],
             ["Android app", "The <b>Funkey Monkey</b> app on a phone or tablet",
              "Walking the floor, a second counter, checking a kid out away from the desk."]],
            [1.1, 2.3, 2.6],
        ),
        callout("note",
                "Your email and password are the same on both. There is nothing to "
                "keep in sync and nothing to “send” from one to the other."),

        h2("Three branches"),
        p("The business runs three zones, and each one keeps its own books:"),
        *table(
            ["Zone", "Code", "What is separate", "What is shared"],
            [["Funkey Monkey", "FKM",
              "Its own prices, its own bills, its own reports.",
              "Families and kids are shared across all three zones."],
             ["Second Test Branch", "FM2",
              "Its own prices, its own bills, its own reports.",
              "A kid registered at one zone is already known at the others."],
             ["Third Test Branch", "FM3",
              "Its own prices, its own bills, its own reports.",
              "A kid can only be inside <b>one</b> zone at a time."]],
            [1.5, 0.6, 2.2, 2.4],
        ),
        p("The zone code is printed on every bill number, so a receipt always says "
          "which zone issued it — for example <b>RCPT-FKM-1756...</b>"),

        h2("The words used in this manual"),
        *table(
            ["Word", "What it means"],
            [["Check in", "The kid has paid and gone inside to play."],
             ["Check out", "The kid has come out. This is when the receipt is created."],
             ["Session", "One kid’s single visit, from check in to check out."],
             ["Bill / Receipt number",
              "The number on a session, like RCPT-FKM-1756... Every kid gets their own, "
              "even brothers and sisters who came together."],
             ["Extension", "Adding 30 more minutes to a 30-minute session, once, for a small fee."],
             ["Cancel &amp; Refund",
              "Ending a session early and giving money back. Manager or Super Admin only."],
             ["Refund slip",
              "The printed proof of a refund. A cancelled session gets this <b>instead of</b> a receipt."],
             ["Branch", "One of the three branches. Also called “firm” or “zone”."]],
            [1.1, 4.5],
        ),
    ]


def section_2():
    yes, no = "<b>Yes</b>", "–"
    return [
        h1("2.  The three roles — who can do what"),
        *rule(),
        p("What you see on screen depends on your role. If a screen in this manual "
          "is not on your menu, your role is not meant to use it — nothing is broken.", S_LEAD),
        *table(
            ["Task", "Staff", "Manager", "Super Admin"],
            [["Register a kid and check in", yes, yes, yes],
             ["Extend play time (+30 min)", yes, yes, yes],
             ["Check a kid out", yes, yes, yes],
             ["View and print a receipt", yes, yes, yes],
             ["<b>Cancel &amp; Refund</b>", no, yes, yes],
             ["Today’s Checked Out", yes, yes, yes],
             ["My History (own bills only)", yes, yes, yes],
             ["Today’s Check-ins (everybody’s)", no, yes, yes],
             ["Daily Summary", no, yes, yes],
             ["Platform History (all past bills)", no, yes, yes],
             ["Cancelled Bills", no, yes, yes],
             ["Dashboard, Monthly Report, Frequent Customers", no, no, yes],
             ["Customers list", no, no, yes],
             ["Add / edit Staff and Managers", no, no, yes],
             ["Settings — prices and extension fee", no, no, yes],
             ["Switch between the three branches", no, no, yes]],
            [3.4, 0.75, 0.85, 1.05],
        ),
        callout("note",
                "A Staff or Manager account belongs to <b>one</b> branch — the one "
                "chosen when the account was created. Only the Super Admin moves between zones."),

        h2("Where each role lands after signing in"),
        *bullets([
            "<b>Staff</b> → Register Kid.",
            "<b>Manager</b> → Register Kid.",
            "<b>Super Admin</b> → the branch picker first, then the Dashboard.",
        ]),
    ]


def section_3():
    return [
        h1("3.  Before you start"),
        *rule(),
        h2("What you need"),
        *bullets([
            "A computer or an Android phone with a working internet connection.",
            "Your <b>email</b> and <b>password</b>. The Super Admin creates these for you.",
            "For the web: open <b>" + SITE + "/login</b>.",
            "For the phone: the <b>Funkey Monkey</b> app, installed and opened at least once.",
        ]),
        callout("important",
                "There is no “Forgot password” link. If you forget your password, "
                "the Super Admin sets a new one for you from the Staff or Managers screen. "
                "Never share your login — every bill records the name of the person who made it."),

        h2("Signing in on the web"),
        *steps([
            f"Open <b>{SITE}/login</b>.",
            "Type your email and password. Tap the eye icon if you want to check what you typed.",
            "Press <b>Login</b>.",
        ]),
        p("If you see <i>“Invalid email or password”</i>, check for a typo or an "
          "extra space. If you see <i>“This account has been deactivated”</i>, ask "
          "the Super Admin to switch your account back on."),

        h2("Signing in on the app"),
        *steps([
            "Open the <b>Funkey Monkey</b> app.",
            "Choose your language if you want — English, Hindi or Marathi.",
            "Type your email and password and press <b>Login</b>.",
        ]),

        h2("Super Admin: choose the branch first"),
        p("A Super Admin works in one zone at a time. Straight after signing in you "
          "pick which zone’s books you are working in. Everything you then see — "
          "prices, bills, reports, staff — belongs to that zone."),
        *bullets([
            "To change zone later, use <b>Switch Branch</b> at the top of the sidebar (web) "
            "or in the menu (app).",
            "The zone you are in is always shown under the logo. Check it before you "
            "change a price or delete anything.",
        ]),

        h2("Signing out"),
        p("Press the <b>logout</b> arrow at the bottom of the sidebar (web) or "
          "<b>Logout</b> in the ⋮ menu (app). You stay signed in until you log out — "
          "the system will not sign you out by itself, so always log out on a shared machine."),
    ]


def section_4():
    return [
        h1("4.  The counter routine at a glance"),
        *rule(),
        p("Almost everything you do at the counter is this one loop:", S_LEAD),
        *flow_strip(["Family<br/>arrives", "Register Kid<br/>+ take payment",
                     "Kid plays", "Check out", "Hand over<br/>the receipt"]),
        p("Two things can happen in the middle of it:"),
        *flow_strip(["Parent wants<br/>more time", "Extend<br/>+30 min", "Kid keeps<br/>playing"]),
        *flow_strip(["Something<br/>goes wrong", "Cancel &amp; Refund<br/>(Manager)",
                     "Hand over the<br/>refund slip"]),

        h2("The five screens you will use every day"),
        *table(
            ["Screen", "When you use it", "Who sees it"],
            [["Register Kid", "A family walks in. Find them, pick the kids, take the money.",
              "Everyone"],
             ["Currently Playing", "The heart of the counter. Who is inside, how much time is "
              "left, extend, check out, cancel.", "Everyone"],
             ["Today’s Checked Out", "Reprint a receipt for someone who has already left.",
              "Everyone"],
             ["Today’s Check-ins", "The full list of everyone who came in today.",
              "Manager, Super Admin"],
             ["Daily Summary", "Closing time. Cash total, UPI total, bill count.",
              "Manager, Super Admin"]],
            [1.3, 3.3, 1.4],
        ),
        callout("tip",
                "Keep <b>Currently Playing</b> open on the counter screen all day. "
                "It refreshes itself about every 15 seconds, so the remaining time "
                "is always live."),
    ]


def section_5():
    return [
        h1("5.  Register a kid and check in"),
        *rule(),
        p("This is the busiest job at the counter. It is one screen with three or "
          "four steps, and the screen only shows you the step you are on.", S_LEAD),

        h2("Step 1 — Ask for the parent’s mobile number"),
        *steps([
            "Open <b>Register Kid</b>.",
            "Type the parent’s <b>10-digit mobile number</b>. Suggestions appear as you type.",
            "If the family is already in the system, tap their name in the suggestion list. "
            "If nothing appears, the number is new — carry on to Step 2B.",
        ]),
        callout("important",
                "The mobile number is how a family is found forever after. It must be "
                "10 digits and start with <b>6, 7, 8 or 9</b>. A wrong number means the "
                "family cannot be found next time and the parent gets no WhatsApp message."),

        h2("Step 2A — The parent is already in the system"),
        p("Their name and number appear under <b>Parent Found</b>, with a card for each "
          "kid they have registered before."),
        *steps([
            "Tap the kid or kids who are playing today. Tap again to unselect. "
            "You can select more than one.",
            "If they have brought a new child, press <b>Add Another Kid</b>, fill in "
            "name, date of birth and gender, then press <b>Save &amp; Select</b>.",
            "Press <b>Continue with Selected Kids</b>.",
        ]),
        p("Wrong family on screen? Press <b>Search a Different Number</b> and start again."),

        h2("Step 2B — A new family"),
        p("The kid is who you are really registering, so their details come first and "
          "are all required. The parent’s name is optional — the family is "
          "identified by the mobile number."),
        *steps([
            "Fill in the kid’s <b>Name</b>.",
            "Fill in the <b>Date of Birth</b> as <b>DD/MM/YYYY</b> — for example "
            "<b>05/09/2019</b> for 5 September 2019.",
            "Choose <b>Male</b> or <b>Female</b>.",
            "More than one kid? Press <b>Add Another Kid</b> and fill in the next one.",
            "Type the parent’s name if they give it, then press <b>Save &amp; Continue</b>.",
        ]),

        h2("Step 3 — Play time and payment"),
        *steps([
            "Check the kid chips at the top — these are the kids you are about to check in.",
            "Choose <b>Play Time</b>: <b>30 Minutes</b> or <b>60 Minutes</b>.",
            "Choose <b>Payment Method</b>: <b>Cash</b> or <b>UPI</b>.",
            "Add a <b>Note</b> if there is anything to record. This is optional.",
            "Read the <b>Total Amount</b> back to the parent and take the money.",
            "Press <b>CHECK IN</b>.",
        ]),
        callout("note",
                "The total is worked out by the system — the plan price multiplied by "
                "the number of kids. There is no box to type an amount into, so a bill can "
                "never be typed down to a different figure. If a price is wrong, the Super "
                "Admin fixes it in <b>Settings</b>."),

        h2("Step 4 — The confirmation"),
        p("A <b>Checked In</b> card appears showing the parent, the check-in time, the "
          "duration, the kids, the amount paid and the payment method. Press <b>Done</b> "
          "and the screen is ready for the next family."),
        callout("important",
                "No receipt is printed at check-in, and this is deliberate. The final "
                "amount is not known yet — the parent may still extend. "
                "<b>The receipt is created at check-out.</b>"),

        h2("Rules this screen enforces"),
        *table(
            ["Rule", "Why"],
            [["Mobile number: 10 digits, starting 6-9",
              "So the family can be found again and can be reached on WhatsApp."],
             ["Date of birth: DD/MM/YYYY",
              "Typed by hand from the parent’s form; the system will not guess a format."],
             ["A kid already inside cannot be checked in again",
              "The kid is physically in one place. The message names the zone if they are "
              "at another branch."],
             ["Each kid gets their own bill number",
              "Brothers and sisters get separate receipts, so one can be refunded without "
              "touching the other."],
             ["Only 30 or 60 minutes",
              "There are just two plans. No other duration exists anywhere in the system."]],
            [2.1, 3.9],
        ),
    ]


def section_6():
    return [
        h1("6.  While the kids are playing"),
        *rule(),
        p("<b>Currently Playing</b> shows everyone inside the zone right now, with the "
          "time left counting down. It refreshes by itself — you never need to reload it.", S_LEAD),

        h2("Finding one kid quickly"),
        p("Use the <b>Search</b> box at the top. It matches the kid’s name, the parent’s "
          "name, the mobile number or the bill number. The list narrows as you type."),

        h2("Extend play time (+30 minutes)"),
        p("The parent wants a little longer. Anyone — Staff, Manager or Super Admin "
          "— can do this."),
        *steps([
            "Find the kid in <b>Currently Playing</b>.",
            "Press <b>Extend</b>.",
            "Check the <b>Extension Fee</b> shown and take the money.",
            "Choose how it was paid: <b>Cash</b> or <b>UPI</b>. This can be different from "
            "the original payment.",
            "Press <b>Confirm Extension</b>. The remaining time jumps up by 30 minutes.",
        ]),
        callout("important",
                "An extension is <b>once only</b>, and <b>only on a 30-minute plan</b> "
                "(it becomes a 60-minute session). A 60-minute plan cannot be extended, "
                "and an already-extended session cannot be extended a second time. For more "
                "time than that, check the kid out and do a fresh check-in."),

        h2("Check a kid out"),
        *steps([
            "Find the kid in <b>Currently Playing</b>.",
            "Press <b>Check Out</b>.",
            "The <b>Checkout</b> card asks <b>Give a return gift?</b> Press <b>Yes</b> if "
            "the kid was given one, or <b>No</b> if not. Either answer checks the kid out. "
            "Press <b>Cancel</b> to leave them playing.",
            "The <b>Checkout Complete</b> card shows the real play time, the base amount, "
            "the extension if there was one, the total, and the return gift answer.",
            "Press <b>View Receipt</b> to open the PDF, then print it or share it with the parent.",
        ]),
        callout("note",
                "The return gift answer is printed on the receipt and shown in "
                "<b>Today’s Checked Out</b>, <b>Today’s Check-ins</b> and "
                "<b>Platform History</b>. Visits from before this question existed show "
                "a dash, because nobody was asked."),
        callout("tip",
                "If two people press Check Out at the same moment, only the first one "
                "counts — the second sees <i>“Already checked out”</i>. "
                "The visit is never billed twice. Just open the receipt from "
                "<b>Today’s Checked Out</b>."),

        h2("Cancel &amp; Refund — Manager and Super Admin only"),
        p("Use this when a kid cannot finish their session: they are hurt, they are "
          "upset, there is an emergency, or the parent asks to leave. Staff cannot do "
          "this — call a manager."),
        *steps([
            "Find the kid in <b>Currently Playing</b> and press <b>Cancel / Refund</b>.",
            "Choose a <b>Reason</b>: Kid injured, Kid crying, Emergency, Parent request, "
            "or Other.",
            "For <b>Emergency</b> or <b>Other</b>, type a short detail (up to 50 characters). "
            "This is optional but it makes the report far more useful.",
            "Type the <b>Refund Amount</b>. Give back all of it, or only part of it.",
            "Press <b>Confirm Cancellation</b>.",
        ]),
        *table(
            ["What happens next", ""],
            [["The kid leaves the Currently Playing list",
              "The session is closed as cancelled. It can never be checked out."],
             ["The parent gets a WhatsApp message",
              "It names the kid, the reason and the refund amount. The Cancelled Bills "
              "screen shows <b>Sent</b> or <b>Failed</b> — if it says Failed, tell the "
              "parent yourself."],
             ["A refund slip is created",
              "Open it from <b>Cancelled Bills</b> → <b>Refund Slip</b>. This is the "
              "parent’s proof, and it is what the day’s books are checked against."],
             ["The money is taken off the day’s revenue",
              "Only the refunded part. A partial refund leaves the rest counted as income."]],
            [1.8, 4.2],
        ),
        callout("never",
                "A refund can never be more than what the parent actually paid (including "
                "an extension fee). A session that has <b>already been checked out</b> cannot "
                "be cancelled — the sale is complete. Cancel before you check out, not after."),
    ]


def section_7():
    return [
        h1("7.  Receipts and refund slips"),
        *rule(),
        p("Every finished visit ends in one document. Which one depends on how the "
          "visit ended.", S_LEAD),
        *table(
            ["The visit ended with...", "The document is...", "Where to get it"],
            [["A normal check-out", "<b>Receipt</b> — number starts <b>RCPT-</b>",
              "The Checkout Complete card, <b>Today’s Checked Out</b>, "
              "<b>Platform History</b>, or <b>My History</b>"],
             ["A cancellation", "<b>Refund slip</b> — number starts <b>RFND-</b>",
              "<b>Cancelled Bills</b> → the <b>Refund Slip</b> button on that row"]],
            [1.6, 1.9, 2.5],
        ),
        p("Both open as a PDF. On the web they open in a browser tab — use the "
          "browser’s print or download button. In the app they open in the built-in "
          "viewer, with buttons to share or save."),

        h2("What is on a receipt"),
        *bullets([
            "The branch’s name and logo, so it is clear which branch issued it.",
            "The receipt number, the date and the time.",
            "The kid’s name, the parent’s name and mobile number.",
            "The real play time, the base amount, the extension fee if any, and the total.",
            "The name of the person at the counter who handled the visit.",
        ]),

        h2("Common questions"),
        *table(
            ["Question", "Answer"],
            [["“Receipt is available after check-out”",
              "The kid is still playing. Check them out first."],
             ["“This session was cancelled — a refund slip is issued instead”",
              "This visit was refunded, so it has no receipt. Look in <b>Cancelled Bills</b> "
              "for the refund slip."],
             ["The parent lost the receipt",
              "Nothing is lost. Find the visit in <b>Today’s Checked Out</b> (today) or "
              "<b>Platform History</b> (any day) and open it again. It can be reprinted "
              "any number of times."],
             ["Two kids came together — one receipt or two?",
              "Two. Each kid has their own bill number and their own receipt."]],
            [2.2, 3.8],
        ),
    ]


def section_8():
    return [
        h1("8.  The day’s lists"),
        *rule(),

        h2("Today’s Checked Out — everyone"),
        p("Everyone who has finished and left today, newest first. Columns: kid, parent, "
          "check-in time, check-out time, duration, amount paid, and (for Manager and "
          "Super Admin) the payment method and who checked them in. Each row has a "
          "<b>Receipt</b> button."),

        h2("Today’s Check-ins — Manager and Super Admin"),
        p("Everyone who came in today, whether they are still inside or not. Filter by "
          "<b>Payment</b> method or by <b>Staff</b> member, and search by kid, parent, "
          "mobile or bill number. Use it to answer “how many families came in today?”"),

        h2("My History — everyone"),
        p("Only the visits <b>you</b> checked in, so you can find your own bill without "
          "scrolling past everybody else’s. Shows the kid, the parent, the check-in "
          "time, the status and a <b>Receipt</b> button."),

        h2("Exporting to Excel"),
        p("Most list screens have an <b>Export CSV</b> button. It downloads exactly the "
          "rows you can currently see — filters and searches included — as a file "
          "that opens in Excel or Google Sheets."),
        callout("tip",
                "Narrow the list <i>first</i> with the filters, then press Export CSV. "
                "You will get a much shorter, more useful sheet than exporting everything "
                "and deleting rows afterwards."),
    ]


def section_9():
    return [
        h1("9.  Reports"),
        *rule(),

        h2("Daily Summary — Manager and Super Admin"),
        p("The closing-time screen. It counts the day from midnight to midnight, Indian "
          "time, and shows the whole zone’s numbers — not just your own."),
        *table(
            ["Section", "What it tells you"],
            [["Today’s Summary",
              "Total Kids, Active Kids (still inside), Completed Visits, Average Bill Value, "
              "and the time of the first and last bill."],
             ["Daily Income Report",
              "<b>Cash Collection</b>, <b>UPI Collection</b> and <b>Total Collection</b>, "
              "plus how many kids paid each way. This is what you count the cash drawer against."],
             ["Cancellations Today",
              "How many bills were cancelled and how much was refunded."]],
            [1.5, 4.5],
        ),
        callout("tip",
                "At closing: count the physical cash, then compare it with <b>Cash "
                "Collection</b>. If they differ, open <b>Today’s Check-ins</b> and check "
                "the payment method on each row — a UPI payment recorded as cash is the "
                "usual reason."),

        h2("Platform History — Manager and Super Admin"),
        p("Every past bill, not just today’s. Filter by <b>date range</b> (From / To) "
          "and by <b>Staff</b> member, and search by kid, parent, mobile number or bill "
          "number. Each row has a <b>Receipt</b> button, so this is where you go to "
          "reprint an old receipt. Export CSV gives you the same rows for Excel."),

        h2("Cancelled Bills — Manager and Super Admin"),
        p("Every cancellation with its date, time, bill number, mobile number, kid, who "
          "cancelled it, the reason, the refund amount, whether the parent’s WhatsApp "
          "message went through, and a <b>Refund Slip</b> button. Leave the date picker "
          "empty to see every day on record, or pick a date to see just that day."),
        callout("note",
                "A Manager sees the cancellations for their own zone. A Super Admin sees "
                "the zone they are currently switched into."),

        h2("Dashboard — Super Admin"),
        p("The zone at a glance: how many are Currently Playing, Checked Out Today and "
          "Today’s Check-ins, plus counts of Staff, Managers and Customers. Below "
          "that: Frequently Visited Customers, today’s Cancelled Bills, and four charts "
          "— Check-ins over the last 14 days, Revenue over the last 14 days, the "
          "Cash-versus-UPI split, and the Busiest Hours."),
        callout("tip",
                "<b>Busiest Hours</b> is the one to act on: it tells you when to put extra "
                "staff on the floor and when to run an offer."),

        h2("Monthly Report — Super Admin"),
        p("Pick a <b>Month</b> and a <b>Year</b>. You get the total number of bills and "
          "the total collection, split into <b>Cash Collection</b> and <b>UPI "
          "Collection</b>; the month’s cancellations and the total refunded; and a "
          "<b>By Manager</b> breakdown showing who cancelled and refunded what."),

        h2("Frequent Customers — Super Admin"),
        p("Your regulars, ranked: kid name, mobile number, total visits, last visit and "
          "total spending. Export it to CSV and you have your list for a membership "
          "offer or a birthday-party campaign."),
    ]


def section_10():
    return [
        h1("10.  People and accounts — Super Admin"),
        *rule(),

        h2("Customers"),
        p("Every family on record: kid name, date of birth, parent name, mobile number "
          "and total visits. Search by kid, parent or mobile. Customers and kids are "
          "shared by all three zones — a family registered at one branch is already "
          "known at the others."),

        h2("Staff and Managers"),
        p("Two screens that work exactly the same way, one for each role."),
        h3("Creating an account"),
        *steps([
            "Open <b>Staff</b> or <b>Managers</b> and press <b>Add Account</b>.",
            "Fill in <b>Full Name</b>, <b>Email</b> and a <b>Password</b>.",
            "Press <b>Create Account</b>.",
        ]),
        p("The account belongs to the branch you are currently switched into. "
          "Check the zone name in the sidebar before you create it."),
        h3("Editing an account"),
        *bullets([
            "<b>Rename</b> someone: change Full Name and press Save Changes.",
            "<b>Reset a password</b>: type the new one in <b>New Password</b>. "
            "Leave it blank to keep the current password unchanged.",
            "<b>Disable</b> an account: switch it off. They keep their history but can "
            "no longer sign in.",
        ]),
        callout("important",
                "You cannot disable someone while a kid they checked in is still playing. "
                "The system says so and refuses. Check that kid out first — otherwise "
                "there would be a child inside with nobody accountable able to sign in."),
        callout("note",
                "Every email address can only be used once across the whole system. "
                "Super Admin accounts cannot be created or edited from these screens."),
    ]


def section_11():
    return [
        h1("11.  Settings — Super Admin"),
        *rule(),
        callout("important",
                "Settings changes the prices for the branch you are <b>currently "
                "switched into</b>, and only that one. The zone’s name is printed on "
                "the screen. Read it before you save."),

        h2("Pricing"),
        p("Three numbers control every amount the system charges:"),
        *table(
            ["Setting", "What it does", "Default"],
            [["30-Minute Plan", "The price of one kid’s 30-minute session.", "Rs. 250"],
             ["60-Minute Plan", "The price of one kid’s 60-minute session.", "Rs. 300"],
             ["Extension Fee",
              "The one-time fee to turn a 30-minute session into a 60-minute one.", "Rs. 50"]],
            [1.5, 3.7, 0.8],
        ),
        p("Change a number and press <b>Save Pricing</b>. New prices apply to the next "
          "check-in. Bills already taken are never changed."),
        p("There is no weekday and weekend split, no per-hour billing and no overtime "
          "charge. Two flat plans and one extension fee — that is the whole price list."),

        h2("Danger Zone — Reset This Zone’s Check-In Data"),
        *table(
            ["This deletes", "This is kept"],
            [["Every check-in for this zone", "Customers and kids (shared by all three zones)"],
             ["Every invoice for this zone", "Staff and manager accounts"],
             ["Every cancellation for this zone", "The other two zones — completely untouched"]],
            [1, 1],
        ),
        callout("never",
                "This cannot be undone. There is no restore. Export what you need to CSV "
                "from <b>Platform History</b> and <b>Cancelled Bills</b> <i>before</i> you "
                "press it, and read the zone name in the confirmation box one more time."),
    ]


def section_12():
    return [
        h1("12.  Using the Android app"),
        *rule(),
        p("The app does everything the web console does. It is the same login and the "
          "same data — only the layout is different, because it is built for a phone.", S_LEAD),

        h2("Getting around"),
        *table(
            ["Role", "How you navigate"],
            [["Staff", "Four tabs along the bottom: <b>Register</b>, <b>Playing</b>, "
              "<b>Checked Out</b>, <b>My History</b>."],
             ["Manager", "Five bottom tabs (the four above plus <b>Check-ins</b>), and a "
              "side menu with <b>Daily Summary</b>, <b>Platform History</b> and "
              "<b>Cancelled Bills</b>."],
             ["Super Admin", "A side menu grouped into Dashboard, User Management, "
              "Operations, Reports and Settings."]],
            [0.8, 5.2],
        ),
        p("Open the side menu with the ≡ button at the top left. The ⋮ button at the "
          "top right holds the language choice and <b>Logout</b>."),

        h2("Language"),
        p("The app is available in <b>English</b>, <b>Hindi</b> and <b>Marathi</b>. Change "
          "it from the ⋮ menu at any time, or on the login screen before you sign in. "
          "The choice is remembered on that phone; it does not change anything for anyone "
          "else, and it does not change what is printed on receipts."),

        h2("Registering a kid on the app"),
        p("Same three steps as the web, one per screen: <b>Find Parent</b> → "
          "<b>Play Time</b> → <b>Payment</b>. Use the back arrow to go back a step; "
          "what you have already typed is kept."),

        h2("Receipts on the app"),
        p("Receipts and refund slips open in the app’s own PDF viewer, with buttons to "
          "share or save. Share them straight to the parent on WhatsApp if they do not "
          "want a printed copy."),

        h2("If the app says there is no internet"),
        *steps([
            "Check the phone is actually online — open any website.",
            "Press <b>Retry</b> on the message.",
            "Still nothing? Use the web console on the counter computer and carry on "
            "working. Nothing is lost — it is the same system.",
        ]),
        callout("note",
                "The app needs a live connection. It does not store bills on the phone to "
                "send later, so a check-in only counts once the app confirms it."),
    ]


def section_13():
    return [
        h1("13.  Rules the system will not let you break"),
        *rule(),
        p("These are deliberate. If one of them stops you, it is protecting the money or "
          "protecting a child — it is not a fault.", S_LEAD),
        *table(
            ["The system refuses to...", "Because", "Do this instead"],
            [["Check in a kid who is already inside",
              "A kid can only be in one place. The message names the branch if they are "
              "at another zone.",
              "Check them out there first."],
             ["Let you type a different amount",
              "Amounts come from the price list, so a bill cannot be written down.",
              "Super Admin changes the price in Settings."],
             ["Extend a 60-minute session, or extend twice",
              "An extension is a one-time 30-to-60 upgrade.",
              "Check out and do a new check-in."],
             ["Let Staff cancel and refund",
              "Money leaving the till needs a manager.",
              "Call the Manager or Super Admin."],
             ["Refund more than was paid",
              "The till cannot give back money it never took.",
              "Refund the full paid amount at most."],
             ["Cancel a session that is already checked out",
              "That sale is finished and invoiced.",
              "Cancel <i>before</i> checking out."],
             ["Bill the same visit twice",
              "Only the first Check Out counts, even on a double tap.",
              "Open the receipt from Today’s Checked Out."],
             ["Disable a staff member with a kid still playing",
              "Someone accountable must be able to sign in.",
              "Check that kid out first."],
             ["Reuse an email address",
              "The email is the login, so it must be unique.",
              "Use a different address."],
             ["Accept a made-up mobile number",
              "The number is how a family is found and messaged.",
              "Ask again for a real 10-digit number starting 6-9."]],
            [1.9, 2.3, 1.8],
        ),
    ]


def section_14():
    return [
        h1("14.  Messages you may see, and what to do"),
        *rule(),
        *table(
            ["On screen", "It means", "What to do"],
            [["Invalid email or password", "The login does not match.",
              "Check for a typo or a trailing space. Ask the Super Admin to reset it."],
             ["This account has been deactivated", "The account is switched off.",
              "Ask the Super Admin to switch it back on."],
             ["<i>Kid</i> is already inside the play zone",
              "That kid has an open session here.",
              "Find them in Currently Playing and check them out."],
             ["<i>Kid</i> is still checked in at <i>Zone</i>",
              "The kid is open at another branch.",
              "That branch must check them out first."],
             ["Already checked out", "Someone else finished this check-out.",
              "Nothing to do. Get the receipt from Today’s Checked Out."],
             ["This session was cancelled",
              "You are trying to check out a refunded session.",
              "Nothing to do. Its refund slip is in Cancelled Bills."],
             ["This session is not eligible for an extension",
              "It is a 60-minute plan, or it has already been extended.",
              "Check out and do a fresh check-in."],
             ["Refund cannot exceed the session amount",
              "The refund is larger than what was paid.",
              "Check the amount on the bill and enter that or less."],
             ["Receipt is available after check-out", "The kid is still inside.",
              "Check them out, then open the receipt."],
             ["A refund slip is issued instead of a receipt",
              "This visit was cancelled.",
              "Open the refund slip from Cancelled Bills."],
             ["Kid under this staff is currently playing and cannot be disabled",
              "They checked in a kid who is still inside.",
              "Check that kid out, then disable the account."],
             ["An account with this email already exists",
              "That email is already in use.",
              "Use a different email address."],
             ["Parent Notified: <b>Failed</b> on a cancellation",
              "The WhatsApp message did not go through.",
              "Tell the parent yourself and hand over the refund slip."]],
            [2.0, 2.0, 2.0],
        ),
        callout("tip",
                "If a screen looks stuck or out of date, reload the page (web) or press "
                "<b>Retry</b> (app) before assuming something is wrong. The live lists "
                "refresh themselves about every 15 seconds anyway."),
    ]


def section_15():
    return [
        h1("15.  Daily checklists"),
        *rule(),

        h2("Opening"),
        *bullets([
            "Sign in on the counter computer. Super Admin: check the correct branch is selected.",
            "Open <b>Currently Playing</b> — it should be empty. If a kid from yesterday "
            "is still listed, check them out and tell the Manager.",
            "Check today’s prices on the board match <b>Settings</b>.",
        ]),

        h2("During the day"),
        *bullets([
            "Keep <b>Currently Playing</b> on screen. Watch the remaining-time column.",
            "Take the money <i>before</i> pressing CHECK IN.",
            "Give every leaving parent their receipt — printed or shared on WhatsApp.",
            "Refunds go through a Manager, every time.",
        ]),

        h2("Closing"),
        *bullets([
            "<b>Currently Playing</b> must be empty. Check out anyone left on the list.",
            "Open <b>Daily Summary</b>. Count the cash and compare it with <b>Cash Collection</b>.",
            "Compare the UPI total in the app or bank with <b>UPI Collection</b>.",
            "Check <b>Cancelled Bills</b> for the day and confirm every refund slip was handed over.",
            "Export <b>Today’s Check-ins</b> to CSV if your manager keeps a daily file.",
            "<b>Log out</b> — especially on a shared machine.",
        ]),

        h2("Every month — Super Admin"),
        *bullets([
            "Open <b>Monthly Report</b> for the closed month, for each zone.",
            "Check <b>Cancellations &amp; Refunds</b> and the <b>By Manager</b> breakdown.",
            "Export <b>Frequent Customers</b> and pick your regulars for an offer.",
            "Review Staff and Manager accounts — disable anyone who has left.",
        ]),

        h2("Who to ask for help"),
        *steps([
            "<b>Your Manager</b> — anything at the counter: refunds, a stuck session, a "
            "confused bill.",
            "<b>The Super Admin</b> — passwords, new accounts, prices, reports.",
            "<b>Technical support</b> — if the site or app itself is down. "
            "Contact: <b>[SUPPORT CONTACT — TO BE FILLED IN]</b>",
        ]),
    ]


def quick_card():
    """Deliberately sized to one printed page -- it is meant to be pinned up at
    the counter, so nothing here may spill onto a second sheet."""
    return [
        h1("16.  Quick reference — print this page"),
        *rule(),

        h2("The loop"),
        *flow_strip(["Register Kid", "Take money", "CHECK IN", "CHECK OUT", "Receipt"]),

        h2("Must-remember"),
        *bullets([
            "Plans: <b>30 or 60 minutes only</b>. Payment: <b>Cash or UPI</b>. "
            "Amounts come from Settings and cannot be typed.",
            "Mobile number: <b>10 digits, starting 6-9</b>. Date of birth: <b>DD/MM/YYYY</b>.",
            "Extension: <b>+30 min, once, on a 30-minute plan only.</b>",
            "The receipt is created at <b>check-out</b>, never at check-in.",
            "A cancelled visit gets a <b>refund slip</b>, not a receipt.",
            "Only a <b>Manager</b> or <b>Super Admin</b> can cancel and refund.",
            "A refund can never be more than what was paid.",
            "Cancel <b>before</b> check-out. After check-out it is final.",
            "Each kid gets their own bill number — siblings included.",
            "<b>Log out</b> when you leave the counter.",
        ]),

        h2("Where to find it"),
        *table(
            ["I need to...", "Go to"],
            [["Check a kid in", "Register Kid"],
             ["See who is inside, extend, check out, cancel", "Currently Playing"],
             ["Reprint today’s receipt", "Today’s Checked Out"],
             ["Reprint an older receipt", "Platform History (Manager, Admin)"],
             ["Find my own bill", "My History"],
             ["Get a refund slip", "Cancelled Bills (Manager, Admin)"],
             ["Count the day’s cash and UPI", "Daily Summary (Manager, Admin)"],
             ["Change a price", "Settings (Super Admin)"],
             ["Add a staff member", "Staff (Super Admin)"]],
            [2.6, 3.4],
        ),
        p(f"Funkey Monkey · Staff &amp; Admin User Manual · Version {MANUAL_VERSION} "
          f"· {SITE}",
          ParagraphStyle("fkmEnd", parent=S_BODY, fontSize=8.5, textColor=MUTED,
                         alignment=TA_CENTER)),
    ]


SECTIONS = (
    section_1, section_2, section_3, section_4, section_5, section_6,
    section_7, section_8, section_9, section_10, section_11, section_12,
    section_13, section_14, section_15, quick_card,
)


def _flatten(items):
    """Several helpers return a small list of flowables (a table and its
    trailing spacer, a callout box and its gap). Flattening here means a
    section can write either `callout(...)` or `*callout(...)` and both are
    correct -- reportlab itself accepts only a flat sequence."""
    flat = []
    for item in items:
        if isinstance(item, (list, tuple)):
            flat.extend(_flatten(item))
        else:
            flat.append(item)
    return flat


def build_story():
    story = cover() + contents()
    for i, section in enumerate(SECTIONS):
        if i:
            story.append(PageBreak())
        story.extend(section())
    return _flatten(story)


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    doc = ManualDoc(
        str(OUT_FILE),
        pagesize=A4,
        leftMargin=MARGIN_X, rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP, bottomMargin=MARGIN_BOTTOM,
        title="Funkey Monkey - Staff & Admin User Manual",
        author="Funkey Monkey",
        subject="How to use the Funkey Monkey check-in, billing and reporting system",
    )
    # multiBuild so the contents page can print real page numbers: the first
    # pass records where each heading landed, the second prints them.
    doc.multiBuild(build_story(), onFirstPage=draw_cover, onLaterPages=draw_page)
    print(f"Wrote {OUT_FILE} ({OUT_FILE.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
