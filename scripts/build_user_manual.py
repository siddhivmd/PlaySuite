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

SITE = "https://funkeymonkey.idyllictechnology.com"
HOST = SITE.replace("https://", "")
MANUAL_VERSION = "2.1"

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
            cells.append(Paragraph("›", S_ARROW))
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
            "How to run Funkey Monkey, step by step — "
            "selling play passes, the gate, birthday parties, the café and "
            "shop till, the play-zone counter, and the day’s reports.",
            S_SUBTITLE,
        ),
        Spacer(1, 12 * mm),
    ]

    who = Table(
        [[Paragraph("<b>For</b><br/>Every staff role", S_BOX),
          Paragraph(f"<b>Staff login</b><br/>{HOST}/login", S_BOX),
          Paragraph("<b>Parents’ pages</b><br/>/waiver · /party/book", S_BOX)]],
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
    # Tighter rows than reportlab's default padding: with every module listed,
    # the default spacing ran the contents onto a fourth, nearly empty page.
    toc.tableStyle = TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ])
    return [Paragraph("Contents", S_H1)] + rule() + [toc, PageBreak()]


def section_1():
    return [
        h1("1.  What this system is"),
        *rule(),
        p("Funkey Monkey runs the whole venue on one system: play passes at the ticket "
          "counter and the gate, birthday parties booked online or at the desk, the café "
          "and the shop, and the original play-zone counter. Every sale lands on one "
          "family account and one ledger, so the day adds itself up.", S_LEAD),

        h2("The parts of the system"),
        *table(
            ["Part", "What it does", "Where it is in the menu"],
            [["Gate &amp; Play",
              "Sells play passes with QR tickets and wristbands, checks safety waivers, "
              "scans kids in and out at the gate, and runs the original 30 or 60-minute "
              "play-zone counter.",
              "Ticket Counter, Gate Scanner, Play Sessions, Live Floor, Quick Check-in, "
              "Kiosk Requests, Checked Out Today"],
             ["Parties",
              "Parents book and pay for a birthday party online at any hour; the party "
              "desk runs the bookings.",
              "Party Bookings, Party Setup, Events &amp; Birthdays"],
             ["Café &amp; Retail",
              "The till for food, drinks and the shop, with tabs and stock.",
              "Point of Sale, Products &amp; Stock"],
             ["Customers",
              "One record per family, found by mobile number, with everything they have bought.",
              "Families, Frequent Visitors"],
             ["Back office",
              "The owner’s view, one ledger, reports, the team, prices and rules.",
              "Overview, Reports, Transactions, Back Office and Administration"]],
            [1.1, 2.9, 2.4],
        ),

        h2("Where it is used"),
        *table(
            ["", "Where", "Who uses it"],
            [["Staff console", f"<b>{SITE}/login</b> in any browser — computer, tablet or phone",
              "Every staff role. This is the main way to work."],
             ["Parents’ pages",
              f"The public site {SITE}, the safety waiver at <b>/waiver</b> and party "
              "booking at <b>/party/book</b>",
              "Parents, on their own phone. No login."],
             ["Kiosk tablet", f"<b>{HOST}/kiosk</b> on the tablet at the entrance",
              "Parents registering themselves; reception approves them."],
             ["Android app", "The <b>Funkey Monkey</b> app on a phone or tablet",
              "The play-zone counter: Quick Check-in, the Live Floor and receipts."]],
            [1.1, 2.9, 2.4],
        ),
        callout("note",
                "Your email and password are the same on the web and on the app. Both "
                "talk to the same system, so anything one person does appears for "
                "everyone else within a few seconds."),

        h2("Branches and their codes"),
        p("Every branch (centre) has a short code, for example <b>FKM</b> for Funkey Monkey. "
          "The code is part of every document number, so a ticket or receipt always says "
          "where it came from:"),
        *table(
            ["Number starts", "Document", "Where you see it"],
            [["TKT-FKM-…", "Play ticket — one per kid", "Ticket Counter, Gate Scanner, Play Sessions"],
             ["TKO-FKM-…", "Ticket sale — one per family purchase", "Ticket Counter (today’s sales)"],
             ["FM-…", "Wristband band code", "The wristband, Play Sessions"],
             ["PTY-FKM-…", "Party booking", "Party Bookings, the parent’s confirmation page"],
             ["INV-FKM-…", "Café or shop bill", "Point of Sale receipt"],
             ["RCPT-FKM-…", "Play-zone receipt", "Live Floor check-out, Checked Out Today, Visit History"],
             ["RFND-FKM-…", "Play-zone refund slip", "Cancelled Bills"]],
            [1.2, 2.3, 2.9],
        ),
        callout("note",
                "Each branch keeps its own prices, bills and reports. Every account works in "
                "its own branch only, and sees nothing of the others. The Super Admin lands on "
                "<b>All Branches</b> after signing in (section 23) and opens a branch from "
                "there. The branch name is shown under the logo at the top of the menu."),

        h2("The words used in this manual"),
        *table(
            ["Word", "What it means"],
            [["Pass", "What the Ticket Counter sells, for example a 1 or 2-hour play pass. "
              "Each kid gets their own ticket and wristband."],
             ["Gate scan", "Scanning a ticket or wristband at the gate. The play time on a "
              "ticket starts at the first scan in, not when it was sold."],
             ["Waiver", "The safety form a parent signs once for the family before entry."],
             ["Check in / check out",
              "On the play-zone counter (Quick Check-in and Live Floor): the kid has paid "
              "and gone in / has come out. The receipt is created at check-out."],
             ["Session", "One kid’s single visit, from going in to coming out."],
             ["Extension", "Adding 30 more minutes to a 30-minute play-zone session, once, "
              "for a small fee."],
             ["Tab", "Café or shop items a family takes now and pays for on the way out. "
              "Owed, not yet paid."],
             ["Cancel &amp; Refund",
              "Ending a play-zone session early and giving money back. Manager or Super "
              "Admin only. A cancelled session gets a <b>refund slip</b> instead of a receipt."],
             ["Branch", "Funkey Monkey (FKM). Older screens also call it a “firm” or “zone”."]],
            [1.3, 4.7],
        ),
    ]


def section_2():
    return [
        h1("2.  Roles — who can do what"),
        *rule(),
        p("Every person has their own login and one role. The menu shows only the "
          "screens your role may use. If a screen in this manual is not on your menu, "
          "your role is not meant to use it — nothing is broken. Typing the address of "
          "such a screen just takes you back to your home page.", S_LEAD),

        h2("The roles, and where each one starts"),
        *table(
            ["Role", "Opens on after sign-in", "Day-to-day work"],
            [["Super Admin", "Overview",
              "Everything, including Settings, Kiosk Tablets and the Super Admin-only reports."],
             ["Branch Manager", "Overview",
              "Runs the branch: every selling screen, refunds, voids and overrides, setup, "
              "the team and the reports."],
             ["Reception", "Ticket Counter",
              "Sells passes, runs the play-zone counter, the gate and the till, looks up "
              "families, and takes party payments."],
             ["Gate Operator", "Gate Scanner", "Scans kids in and out, and watches Play Sessions."],
             ["Party Manager", "Party Bookings", "Runs party bookings and Party Setup; looks up families."],
             ["Café Staff", "Point of Sale (Café)", "The café till, and stock entries."],
             ["Retail Staff", "Point of Sale (Retail)", "The shop till, and stock entries."],
             ["Accountant", "Overview",
              "Overview, Reports, Transactions and the daily cash count; can read family "
              "records but not change them."],
             ["Kiosk Tablet", f"{HOST}/kiosk",
              "Not a person: the self check-in tablet at the entrance. It cannot sign in to "
              "the staff console."]],
            [1.2, 1.5, 3.5],
        ),

        h2("Who can open which screen"),
        *table(
            ["Screen", "Who can open it"],
            [["Overview, Reports, Transactions", "Super Admin, Branch Manager, Accountant"],
             ["Ticket Counter", "Super Admin, Branch Manager, Reception"],
             ["Gate Scanner, Play Sessions",
              "Super Admin, Branch Manager, Reception, Gate Operator"],
             ["Party Bookings",
              "Super Admin, Branch Manager, Party Manager. Reception can view bookings "
              "and take payments only."],
             ["Party Setup", "Super Admin, Branch Manager, Party Manager"],
             ["Point of Sale",
              "Super Admin, Branch Manager, Reception, Café Staff, Retail Staff"],
             ["Products &amp; Stock",
              "Super Admin, Branch Manager. Café Staff and Retail Staff for stock entries only."],
             ["Families",
              "Super Admin, Branch Manager, Reception, Party Manager. Accountant read-only."],
             ["Team &amp; Roles, Passes &amp; Waivers, Messages, Audit Log",
              "Super Admin, Branch Manager"],
             ["Live Floor, Quick Check-in, Kiosk Requests, Checked Out Today, "
              "Events &amp; Birthdays, Hour Packages, My Bills",
              "Super Admin, Branch Manager, Reception"],
             ["Daily Play Summary, Visit History, Cancelled Bills, Gifts &amp; Socks",
              "Super Admin, Branch Manager"],
             ["Monthly Play Report, Frequent Visitors, Kiosk Tablets, Settings",
              "Super Admin only"]],
            [3.0, 3.0],
        ),
        callout("important",
                "Money going back out, and anything that bends a rule, needs a manager: "
                "refunds and voids, cancelling a play-zone session, discounts above the "
                "reception limit, reprinting a wristband without a reason, and manual "
                "check-ins at the gate are for the Branch Manager or Super Admin. Party "
                "changes and cancellations are also open to the Party Manager. The system "
                "records who did each one."),
        callout("note",
                "A Branch Manager can add <b>Reception, Gate Operator, Party Manager, Café "
                "Staff, Retail Staff and Accountant</b> accounts for their branch — never "
                "another manager. Branch Manager accounts are added by the Super Admin."),
    ]


def section_3():
    return [
        h1("3.  Before you start"),
        *rule(),
        h2("What you need"),
        *bullets([
            "A computer, tablet or phone with internet. Google Chrome works best (and is "
            "needed for camera scanning at the gate).",
            "Your <b>email</b> and <b>password</b>, created for you in <b>Team &amp; "
            "Roles</b> by your Branch Manager or the Super Admin.",
        ]),
        callout("important",
                "There is no “Forgot password” link. If you forget your password, ask your "
                "Branch Manager or the Super Admin to set a new one for you in <b>Team &amp; "
                "Roles</b>. Never share your login — every ticket, bill and refund records "
                "the name of the person who made it."),

        h2("Signing in on the web"),
        *steps([
            f"Open <b>{SITE}/login</b>.",
            "Type your email and password. Tap the eye icon if you want to check what you typed.",
            "Press <b>Login</b>. You land on your role’s home page (see section 2).",
        ]),
        p("If you see <i>“Invalid email or password”</i>, check for a typo or an extra "
          "space. If you see <i>“This account has been deactivated”</i>, ask your Branch "
          "Manager or the Super Admin to switch your account back on."),
        callout("note",
                "After <b>10 wrong passwords in 15 minutes</b> for the same email from the "
                "same device, sign-in pauses and the page says how long to wait. Wait, then "
                "try again carefully — or ask for a password reset."),
        callout("tip",
                "One browser holds one login at a time: signing in as someone else replaces "
                "the login in every tab. For two people on one computer, use a second Chrome "
                "profile."),

        h2("Changing your own password"),
        *steps([
            "Press the <b>key icon</b> at the bottom of the menu, next to your name.",
            "Type your <b>Current Password</b>, then the <b>New Password</b> twice. It must "
            "be at least 6 characters.",
            "Press <b>Change Password</b>.",
        ]),
        callout("tip",
                "Changing your password signs your account out on every other device it is "
                "signed in on — useful if you think someone knows it. The device you are "
                "using stays signed in. When a manager resets your password, or disables "
                "your account, you are signed out on every device."),

        h2("Signing out"),
        p("Press the <b>logout</b> arrow at the bottom of the menu (web) or <b>Logout</b> "
          "in the app’s menu. You stay signed in until you sign out — the system does not "
          "sign you out at the end of a shift — so always sign out on a shared machine."),
    ]


def section_4():
    return [
        h1("4.  Finding your way around"),
        *rule(),
        *table(
            ["Menu group", "Screens"],
            [["Overview", "Overview, Reports, Transactions"],
             ["Gate &amp; Play", "Ticket Counter, Gate Scanner, Play Sessions, Live Floor, "
              "Quick Check-in, Kiosk Requests, Checked Out Today"],
             ["Parties", "Party Bookings, Party Setup, Events &amp; Birthdays"],
             ["Café &amp; Retail", "Point of Sale, Products &amp; Stock"],
             ["Customers", "Families, Frequent Visitors"],
             ["Back Office", "Daily Play Summary, Monthly Play Report, Cancelled Bills, "
              "Visit History, Hour Packages, Gifts &amp; Socks"],
             ["Administration", "Team &amp; Roles, Passes &amp; Waivers, Messages, Audit Log, "
              "Kiosk Tablets, Settings, My Bills"],
             ["At the bottom", "<b>User Manual</b> (this document); your name and role; the "
              "<b>key icon</b> to change your password; the <b>logout</b> arrow."]],
            [1.3, 4.7],
        ),

        h2("A family’s visit at a glance"),
        p("With a play pass and a wristband — and, below it, a quick 30 or 60-minute "
          "visit on the original play-zone counter:"),
        *flow_strip(["Ticket Counter<br/>+ take payment", "Waiver<br/>signed",
                     "Gate scan<br/>in", "Play, café,<br/>shop", "Gate scan<br/>out"]),
        *flow_strip(["Quick<br/>Check-in", "Kid plays<br/>(Live Floor)", "Check out",
                     "Hand over<br/>the receipt"]),

        h2("Renamed screens"),
        p("Some screens have new names in the menu. A few pages may still show the old "
          "name at the top of the page — they are the same screens."),
        *table(
            ["Old name", "Name in the menu now"],
            [["Register Kid, Currently Playing", "Quick Check-in, Live Floor"],
             ["Today’s Checked Out, Check-in Requests, Tablets",
              "Checked Out Today, Kiosk Requests, Kiosk Tablets"],
             ["Events, Packages, Inventory", "Events &amp; Birthdays, Hour Packages, Gifts &amp; Socks"],
             ["Daily Summary, Monthly Report", "Daily Play Summary, Monthly Play Report"],
             ["Platform History, My History", "Visit History, My Bills"],
             ["Frequent Customers, Customers", "Frequent Visitors, Families"],
             ["Dashboard; Staff, Managers", "Overview; Team &amp; Roles"]],
            [2.6, 3.4],
        ),
    ]


def section_5():
    return [
        h1("5.  Ticket Counter — selling play passes"),
        *rule(),
        p("The Ticket Counter sells walk-in play passes. One payment covers the family; "
          "every kid gets their own QR ticket and wristband, and the play time starts when "
          "the kid is first scanned in at the gate — not when the ticket is bought. "
          "<b>Who:</b> Reception, Branch Manager, Super Admin.", S_LEAD),

        h2("Sell passes to a family"),
        *steps([
            "In <b>1 · Find the family</b>, type the parent’s 10-digit mobile number and "
            "press <b>Find</b>. A returning family comes up with their kids ticked. For a "
            "new number, type the parent’s name (email is optional, for the e-ticket).",
            "Tick the kids who are playing; to add one, type the name and press <b>Add "
            "kid</b>. A kid with an open ticket today shows <b>has ticket</b> and cannot be "
            "sold a second one.",
            "Check the waiver box (section 6): green <b>Waiver signed</b> is ready; yellow "
            "<b>Waiver needed before entry</b> shows a QR code for the parent. You can still "
            "sell — the gate checks the waiver at entry.",
            "In <b>2 · Choose the pass</b>, tap the pass. Each one shows the price per kid "
            "(GST included) and the play time. A pass with a minimum number of kids (a group "
            "pass) says <b>Needs ... kids</b> until enough kids are ticked.",
            "In <b>3 · Discount &amp; payment</b>, add a discount only if one applies (see "
            "below), then choose <b>Cash</b>, <b>UPI</b> or <b>Card</b> under <b>Paid via</b>.",
            "Read the total in the <b>Order summary</b> (it shows the CGST and SGST split) to "
            "the parent, take the money, and press the big green button — for example "
            "<i>Take [amount] by UPI &amp; issue 2 tickets</i>.",
        ]),

        h2("Discounts"),
        *bullets([
            "Choose a percentage (<b>%</b>) or a fixed rupee amount, type the value and a "
            "<b>Reason for discount</b>. A discount without a reason is refused.",
            "Reception can give up to the limit shown next to <b>Discount</b> — <b>10%</b> "
            "unless a manager has changed it. More needs a Branch Manager or Super Admin. "
            "Every discount is recorded in the Audit Log.",
        ]),

        h2("Tickets and wristbands"),
        p("After payment the screen shows one ticket per kid, each with a QR code, a "
          "ticket number (<b>TKT-FKM-…</b>) and a band code (<b>FM-…</b>). Then:"),
        *bullets([
            "<b>Print tickets</b> opens an A4 page with one ticket per kid (QR code, barcode, "
            "ticket number, pass, valid-until time). Print it or “Save as PDF”.",
            "<b>Print wristbands</b> opens the preview of the 25 × 254 mm thermal band (kid’s "
            "name, pass, valid-until time, band code, QR code, masked parent mobile). Choose "
            "<b>Standard</b> or <b>Compact</b> and press <b>Print</b>. <b>Send to wristband "
            "printer</b> is simulated in this version. <b>Next sale</b> clears the screen.",
        ]),
        callout("important",
                "Reprinting a wristband needs a <b>reason</b> (for example “Band torn”) from "
                "Reception; managers can reprint without one. Every reprint is recorded in the "
                "Audit Log."),
        p("<b>Today’s ticket sales</b>, under the sale, lists every sale today with who sold "
          "it and a <b>Print</b> link. Kids with a ticket also appear on the <b>Live "
          "Floor</b> and in <b>Play Sessions</b>."),
    ]


def section_6():
    return [
        h1("6.  Safety waivers, and Passes &amp; Waivers setup"),
        *rule(),
        p("Before a kid goes through the gate, a parent must have signed the current safety "
          "waiver. It takes about a minute on the parent’s own phone, and one signature "
          "covers the whole family for every visit until it runs out — a year, unless a "
          "manager changes it.", S_LEAD),

        h2("How a parent signs"),
        *steps([
            "The parent scans the QR code in the yellow waiver box at the Ticket Counter; the "
            "waiver opens on their phone with the mobile number filled in. (They can also "
            f"sign at home at <b>{HOST}/waiver</b>.)",
            "They fill in their name, each child (<b>+ Add another child</b>), an emergency "
            "contact who is someone else and, if they want, medical conditions or allergies.",
            "They read the waiver, tick the two boxes, sign with a finger and tap <b>Sign "
            "waiver</b>. At the counter press <b>Check again</b> — the box turns green (it also "
            "checks by itself every few seconds).",
        ]),
        callout("tip",
                "No phone? Press <b>Sign at counter</b>: the waiver opens in a new tab, marked "
                "as signed at the counter, for the parent to fill in on the counter screen."),

        h2("Things to know"),
        *bullets([
            "A waiver is matched by the parent’s mobile number and covers the whole family. "
            "The gate does not check each child’s name.",
            "When a manager publishes a new waiver version, every family signs again before "
            "their next entry; until then the gate shows <b>NO WAIVER</b>.",
            "Medical notes, the emergency contact and the signature are for managers only, "
            "and each time a manager opens them it is recorded in the Audit Log.",
        ]),

        h2("Passes &amp; Waivers — Branch Manager and Super Admin"),
        p("<b>Administration › Passes &amp; Waivers</b> decides what the counter sells and "
          "what the gate checks. It has four tabs:"),
        *table(
            ["Tab", "What you do there"],
            [["Play passes",
              "<b>Add pass</b> or edit one: name, short description, play time (minutes), "
              "price per kid including GST, GST rate, minimum kids, colour for tickets and "
              "bands, order on the counter, and <b>On sale</b>. A new price applies to the "
              "next sale. A pass taken off sale disappears from the counter and the public "
              "site; tickets already sold are not affected."],
             ["Waiver versions",
              "<b>Publish new version</b>: a title and the waiver text. Once published, every "
              "family must sign it before their next entry. Earlier signatures stay linked to "
              "the version the parent saw."],
             ["Signed waivers",
              "Search by parent, child or mobile and open a record: who signed, when, which "
              "version, where, valid until, the signature, emergency contact and medical notes."],
             ["Gate rules",
              "Signed waiver required for entry (switched off, the counter says waivers are "
              "not required); days a waiver is valid; hours an unused ticket stays valid; "
              "re-entry allowed, and re-entries per ticket; play arena capacity; and the most "
              "Reception can discount without a manager (%). Changes are recorded in the "
              "Audit Log."]],
            [1.3, 4.7],
        ),
    ]


def section_7():
    return [
        h1("7.  Gate Scanner and Play Sessions"),
        *rule(),
        p("The Gate Scanner lets kids in and out with one scan. The server checks every "
          "scan, so a wristband cannot be passed to a friend, and a made-up or copied code "
          "is refused.", S_LEAD),
        p("<b>Who:</b> Gate Operator, Reception, Branch Manager, Super Admin."),

        h2("Scanning"),
        *steps([
            "Open <b>Gate Scanner</b>. The cursor stays in the scan box, so a USB barcode "
            "scanner works straight away.",
            "Scan the wristband or the ticket’s QR code — or type the band code "
            "(<b>FM-…</b>) or the ticket number (<b>TKT-FKM-…</b>) and press <b>Enter</b> "
            "(or <b>Check</b>).",
            "Read the big coloured result. Green means go. Anything else means stop and "
            "read the message.",
        ]),
        *bullets([
            "<b>Direction</b>: leave it on <b>Auto</b> and the system works out entry or exit "
            "by itself. Choose <b>Entry</b> or <b>Exit</b> to force one way.",
            "<b>Use camera</b> scans a QR code with the computer’s or tablet’s camera — hold "
            "the code inside the frame. It needs Chrome or Edge; a USB scanner or a typed code "
            "always works. <b>Stop camera</b> turns it off.",
            "<b>Gate mode</b> hides the menu for a dedicated gate screen. <b>Sound</b> turns "
            "the beep on or off.",
            "The same code read again within about 2.5 seconds is ignored, because scanners "
            "often read twice. Wait 3 seconds before scanning the same code on purpose.",
            "On Auto, a kid scanned again within 2 minutes of coming in counts as a double "
            "scan (<b>ALREADY USED</b>), not as an exit. To let a kid straight back out, "
            "choose <b>Exit</b>.",
        ]),

        h2("What the result means"),
        *table(
            ["Result", "What it means", "What to do"],
            [["VALID", "First entry. The kid’s play time starts now.", "Let them in."],
             ["RE-ENTRY", "Back in after going out, within the re-entry rules. It shows which "
              "re-entry this is, for example 1 of 2.", "Let them in."],
             ["EXIT", "Scanned out. The message says if the kid overstayed, and warns if the "
              "family has an <b>unpaid café tab</b>.",
              "If there is a tab, collect it at the Point of Sale before they leave."],
             ["ALREADY USED", "Already inside (a double scan), or re-entry is not allowed or "
              "the re-entry limit is reached.", "Check the kid. Scan Exit first if they really "
              "came out."],
             ["NO WAIVER", "The family has not signed the current waiver.",
              "The parent signs at /waiver or at the counter; then scan again."],
             ["EXPIRED", "Not used in time, the play time is over, or a re-entry on a later day.",
              "Send the family to the Ticket Counter."],
             ["VOID", "The ticket was cancelled.", "Send the family to a manager."],
             ["NOT INSIDE", "An exit scan for a kid who is not inside.",
              "Check the right band was scanned."],
             ["INVALID", "The code is not recognised — mistyped, made up or not ours.",
              "Check the code, or sell a ticket."]],
            [1.15, 2.85, 2.0],
        ),
        p("Re-entry is allowed only on the day of the first entry, only while play time is "
          "left, and up to the number of re-entries set in Gate rules (2 unless a manager "
          "changes it)."),

        h2("Inside now and recent scans"),
        p("The right of the screen shows <b>Inside now</b> against the play arena capacity, "
          "with a meter, plus <b>Entries today</b> and <b>Refused today</b>. <b>Recent "
          "scans</b> lists every scan with its result and time, refusals included. The "
          "<b>Play sessions</b> button opens the full list."),

        h2("Play Sessions — who is inside"),
        p("Play Sessions lists every ticket for the day with a live countdown. Use it to "
          "answer “is this kid inside?”, “how long has she got?” and “who has overstayed?”."),
        *bullets([
            "Tiles: <b>Inside now</b>, <b>Tickets</b>, <b>Not entered</b>, <b>Overstaying</b> "
            "and <b>Exited</b>.",
            "Each row: the child (with a re-entry tag if they have been out and back), parent "
            "and mobile, ticket number and band code, pass, entry time, expected exit, time "
            "left counting down, and status.",
            "<b>Find a kid</b>: type the child’s or parent’s name, the mobile number, the "
            "ticket number or the band code in <b>Search</b>. Filter by <b>Status</b> (Inside "
            "now, Not entered, Active, Expired, Exited, Void), or change the <b>Date</b>.",
            "<b>Overstays</b>: a kid still inside after their play time ends shows a red "
            "<b>Overstay · inside</b> status and is counted under Overstaying. The exit scan "
            "says how many minutes over.",
            "<b>CSV</b> downloads the list.",
        ]),
        h3("Manage a ticket"),
        p("Press <b>Manage</b> on a row to see the QR code, the ticket’s details and its "
          "full scan history, and to reprint the <b>Wristband</b> or the <b>Ticket</b>. A "
          "Branch Manager or Super Admin also sees:"),
        *bullets([
            "<b>Manual check-in</b> / <b>Manual check-out</b> — for when the scanner is down. "
            "Give a reason; the same entry rules still apply (waiver, validity, re-entry). It "
            "is marked as a manual scan and recorded in the Audit Log.",
            "<b>Void ticket</b> — for a ticket that is not in use, for example the family left "
            "before going in. Give a reason and the refund amount (up to the ticket price); "
            "the refund appears in Transactions.",
        ]),
    ]


def section_8():
    return [
        h1("8.  Birthday parties — Party Bookings and Party Setup"),
        *rule(),
        p("Parents book and pay for a party online, at any hour, without calling. The "
          "party desk sees each booking straight away, takes balances, and handles changes "
          "and cancellations.", S_LEAD),

        h2("How a parent books online"),
        p(f"Parents open <b>{HOST}/party/book</b> (or <b>Book a party</b> on the public site) "
          "on their phone. The portal walks them through nine short screens, each ending "
          "with <b>Continue</b>. In short:"),
        *steps([
            "Pick a date (green days have free slots), a time slot and a party room. Closed, "
            "fully booked and already-taken choices cannot be picked.",
            "Choose a package (prices include GST; weekend prices apply on Saturdays and "
            "Sundays) and the number of kids and adults, within the package and room limits. "
            "Kids beyond those included are charged extra.",
            "Pick one theme and any extras (some are charged per kid).",
            "Enter the parent’s name, mobile and email, and the birthday child’s name and age.",
            "Review and pay. Every choice has a <b>Change</b> link. The parent pays the "
            "<b>deposit</b> (30% unless changed in Party Setup) or the <b>full amount</b>.",
        ]),
        p("While the parent pays, the slot is held for them (15 minutes unless changed) and "
          "released automatically if they do not finish. Two parents can never book the "
          "same room at the same time. Afterwards the parent sees a confirmation page with "
          "the booking number (<b>PTY-FKM-…</b>), the status — for example <b>Confirmed · "
          "deposit paid</b> — <b>Pay balance online</b> and <b>Add to calendar</b>. Its link "
          "works without a login."),
        callout("important",
                "Online payments currently go through a <b>simulated test gateway</b>: the "
                "checkout page says <i>“TEST MODE · SIMULATED PAYMENT GATEWAY · NO REAL MONEY "
                "IS CHARGED”</i> and has a <b>Simulate a failed payment</b> button. No real "
                "money moves until a real payment account is connected."),

        h2("Party Bookings — the staff screen"),
        p("<b>Who:</b> Party Manager, Branch Manager, Super Admin. Reception can open bookings "
          "and record payments only."),
        *table(
            ["Tab", "What it shows"],
            [["Day board",
              "Rooms down the side, time slots across, for one day (arrows, date box or "
              "<b>Today</b>). Each booking shows the child, package, kids and what is due, "
              "coloured by status; tiles total the day. Click a booking to open it, or a free "
              "cell to book that slot."],
             ["All bookings",
              "Filter by dates and status (Upcoming, Pending payment, Partially paid, "
              "Confirmed, Completed, Cancelled, Refunded, Expired holds); search by name, "
              "mobile, child or booking number. <b>CSV</b> downloads it."],
             ["Needs attention",
              "Bookings the system has flagged — for example a payment that arrived after the "
              "slot had gone to someone else, or a payment for a cancelled booking. Reschedule "
              "or refund, then press <b>Mark resolved</b>."]],
            [1.3, 4.7],
        ),
        h3("Inside a booking"),
        p("A booking opens on the right with its details, the payments, and Total / Paid / "
          "Balance with the GST. The buttons depend on its status and your role: Reception "
          "records payments; changes and cancellations are for the Party Manager, Branch "
          "Manager and Super Admin."),
        *table(
            ["Button", "What it does"],
            [["Record payment",
              "Take all or part of the balance: amount, Cash, UPI or Card, and an optional "
              "reference. At a zero balance the booking is Confirmed (paid in full)."],
             ["Reschedule", "Move the party to another free date, slot or room."],
             ["Modify", "Change the package, guests, theme, extras or notes; the price and "
              "balance are worked out again."],
             ["Mark completed", "After the party."],
             ["Resend confirmation", "Sends the confirmation again (see Messages)."],
             ["Customer page", "The parent’s own booking page, to share with them."],
             ["Cancel / refund",
              "A reason, the refund amount and how it is refunded. The screen suggests the "
              "refund from the policy: everything paid back if cancelled early enough (the "
              "free-cancellation days); after that, the deposit is kept. The slot is freed "
              "and the parent is told."]],
            [1.4, 4.6],
        ),
        h3("Book at the desk"),
        *steps([
            "Press <b>New booking</b>, or click a free cell on the Day board.",
            "Choose the date, slot, room, package, guests, theme and extras, then the "
            "parent’s and birthday child’s details.",
            "Enter the <b>Payment now</b> amount and how it was paid. Leave it at 0 to hold "
            "the slot unpaid for 24 hours; a part payment makes the booking Partially paid.",
        ]),

        h2("Party Setup"),
        p("<b>Who:</b> Party Manager, Branch Manager, Super Admin. Everything the booking "
          "portal offers is set here; <b>Preview portal</b> opens it."),
        *table(
            ["Tab", "What you set"],
            [["Packages", "Weekday and weekend price, kids included and maximum, price per "
              "extra kid, duration, GST, inclusions, “most popular”, active."],
             ["Themes", "Name, price, GST, description. Inactive themes are hidden online "
              "but kept on existing bookings."],
             ["Extras", "Optional add-ons, charged flat or per kid."],
             ["Rooms", "One party per room per slot; maximum kids and guests."],
             ["Time slots", "Start and end time, and the weekdays each slot is offered."],
             ["Closed dates", "Close a date for all rooms or one, with a reason. Bookings "
              "already on that date are not cancelled — you are told how many. <b>Reopen</b> "
              "undoes it."],
             ["Rules", "Deposit (%), slot hold while paying (minutes), minimum notice and "
              "booking window (days), free cancellation (days before), party hours."]],
            [1.3, 4.7],
        ),
    ]


def section_9():
    return [
        h1("9.  Café and shop — Point of Sale and Products &amp; Stock"),
        *rule(),
        p("One till for the café and the shop. A sale can be linked to a family, so food "
          "and toys land on the same family account as the play tickets — paid now, or put "
          "on a tab and paid once on the way out.", S_LEAD),
        p("<b>Who:</b> Café Staff, Retail Staff, Reception, Branch Manager, Super Admin. "
          "Café Staff open in <b>Café</b> mode and Retail Staff in <b>Retail</b> mode; switch "
          "with Café / Retail / All at the top."),

        h2("Make a sale"),
        *steps([
            "Tap products in the grid. Narrow it with the category chips, or type in the "
            "search box — a name, or scan a product barcode.",
            "If you can, link the family (below), so the sale is on their account.",
            "Check the bill on the right. Each line has + and - buttons and its own discount; "
            "<b>Bill discount</b> applies to the whole bill. A discount needs a reason, and "
            "staff are held to the discount limit.",
            "Press <b>Pay</b>. Choose <b>Cash</b> (type the cash received and the change is "
            "worked out), <b>UPI</b> or <b>Card</b> — or tick <b>Split across payment "
            "methods</b>, where the parts must add up to the total.",
            "Press <b>Confirm payment</b>, then <b>Receipt</b> for the 80 mm receipt with the "
            "GST table, or <b>New sale</b>.",
        ]),
        *bullets([
            "The till will not sell more than is in stock. It says how many are left.",
            "With a family linked, you can tick <b>Send receipt to the family’s WhatsApp</b>.",
            "<b>Today’s sales</b> at the top lists the day’s orders with a <b>Receipt</b> "
            "button to print one again.",
        ]),

        h2("Link a family, a playing kid or a party"),
        p("Press <b>Link family / wristband</b>, or just type or scan into the search box: the "
          "parent’s mobile number, a ticket number (TKT-FKM-…), a band code (FM-…), the kid’s "
          "wristband QR, or a party booking number. The family appears on the bill with their "
          "kids, how many are playing and any open tab. Tap a playing kid, or today’s party, "
          "to link the sale to it. On a family’s profile, <b>Open POS</b> opens the till with "
          "the family already linked."),

        h2("Tabs — pay once on the way out"),
        *steps([
            "With a family or a playing kid linked, press <b>Add to tab</b> instead of Pay. "
            "The order is saved as owed and no payment is taken. Without a linked family a "
            "tab is refused.",
            "When the family leaves, press <b>Open tabs</b> at the top (or the tab tag on the "
            "linked family), choose the family and press <b>Collect payment</b>.",
            "Take the payment as usual. The tab is closed and the money appears in Transactions.",
        ]),
        callout("tip",
                "If a family with an open tab is scanned out at the gate, the gate warns the "
                "staff with the amount owed. A tab counts as <b>owed</b>, not as revenue, "
                "until it is settled."),

        h2("Refunds and voids — managers only"),
        p("In <b>Today’s sales</b>, a Branch Manager or Super Admin sees <b>Refund</b> on a "
          "paid order and <b>Void</b> on an unpaid tab order. A refund can be for some items "
          "only: choose how many of each, how the money goes back (Cash, UPI or Card), "
          "whether the items go back into stock, and a reason. A void cancels an unpaid tab "
          "order and puts the items back in stock. Café and Retail Staff cannot refund — call "
          "a manager."),

        h2("Products &amp; Stock"),
        p("The Branch Manager and Super Admin manage products and prices. Café Staff and "
          "Retail Staff record stock coming in and stock adjustments, but cannot add products "
          "or change prices."),
        *table(
            ["Tab", "What it is for"],
            [["Products",
              "Every product with its category, SKU and barcode, price, GST, stock and status; "
              "search by name, SKU or barcode. <b>Add product</b> or <b>Edit</b>: name, "
              "category, icon, SKU, barcode (scan it into the box), selling price including "
              "GST, GST rate, cost price, low-stock alert level, opening stock, <b>Track "
              "stock</b> and <b>On sale</b>. A duplicate SKU or barcode is refused; a product "
              "taken off sale disappears from the till."],
             ["Stock movements", "Every change to stock — sale, purchase, adjustment, refund, "
              "void — with the stock after it, the reference or note, and who did it."],
             ["Low stock", "Products at or below their alert level, each with a <b>Stock "
              "in</b> button. The Overview’s alerts list them too."],
             ["Categories", "The café and shop categories (the chips on the till). Managers "
              "add and edit them."],
             ["Inventory report", "Quantity, cost and stock value (at cost and at selling "
              "price) for each product. <b>Download CSV</b>."]],
            [1.3, 4.7],
        ),
        h3("Record stock"),
        *steps([
            "Press <b>Stock in</b> at the top of the page, or on a product’s row.",
            "For goods received, choose <b>Purchase / stock in</b>: the product, quantity "
            "received, unit cost and (optional) the supplier bill number.",
            "To correct the count, choose <b>Adjustment</b>: type the change (+ to add, - to "
            "remove) and a reason such as damaged, expired or count correction.",
            "Save. The entry appears under Stock movements.",
        ]),
    ]


def section_10():
    return [
        h1("10.  Families"),
        *rule(),
        p("Every family has one record, matched by the parent’s mobile number — the same "
          "record whether they bought tickets at the counter, signed the waiver, booked a "
          "party online or ate at the café.", S_LEAD),
        p("<b>Who:</b> Reception, Party Manager, Branch Manager, Super Admin. The Accountant "
          "can read family records but not change them."),

        h2("Find a family"),
        p("Search by name, mobile number, a kid’s name, a ticket number, a wristband band "
          "code or a booking number. Each family is a card: the parent and mobile, the "
          "children with their ages, how much they have spent here and any open café tab. "
          "The counts at the top show how many families and children are listed, and how "
          "many have an open tab; <b>Open café tab</b> shows only those. Click a card to "
          "open the family."),

        h2("A family’s profile"),
        *bullets([
            "At the top: lifetime spend, open café tab, party balance due, visits, and "
            "whether a waiver is on file.",
            "<b>Today’s combined bill</b>: everything the family has had today — play "
            "tickets, café and shop items — with one total, and what is still owed on a tab.",
            "<b>Family ledger</b>: every payment and refund, each counted once, with a "
            "<b>CSV</b> download.",
            "Tabs for tickets and visits, parties, café and retail, and waivers.",
            "<b>Sell tickets</b> opens the Ticket Counter, and <b>Open POS</b> opens the till, "
            "with this family already looked up.",
        ]),
    ]


def section_11():
    return [
        h1("11.  Overview, Transactions and Reports"),
        *rule(),
        p("The owner’s and the accountant’s view of the whole venue — tickets, parties, "
          "café, shop, hour packages and events together.", S_LEAD),
        p("<b>Who:</b> Super Admin, Branch Manager, Accountant."),

        h2("Overview"),
        p("Shows today unless you pick another date at the top. The refresh button reloads "
          "it, and it also updates by itself about every 30 seconds."),
        *table(
            ["Tile", "What it counts"],
            [["Revenue", "Money actually taken, from every part of the venue."],
             ["Tickets sold", "Play tickets sold."],
             ["Inside now", "Kids on the floor, with a meter against the play arena capacity."],
             ["Parties", "Parties on the day."],
             ["Café sales, Retail sales", "Café and shop takings, GST included."],
             ["Pending payments", "Owed but not yet paid: party balances and open café tabs. "
              "A tab is not revenue until it is settled."],
             ["Refunds", "Money given back."]],
            [1.6, 4.4],
        ),
        p("Below the tiles: <b>Revenue — last 14 days</b> by module (with the week and month "
          "to date), <b>Alerts</b> with links (low stock, open tabs, bookings awaiting "
          "payment), <b>Today by module</b>, <b>Gate entries by hour</b>, <b>Upcoming "
          "parties</b> and <b>Recent transactions</b>."),

        h2("Transactions — one ledger"),
        p("<b>Ledger</b> lists every payment and refund from every part of the venue. Filter "
          "by dates (From / To), <b>Module</b> (play tickets, parties, café, retail, packages, "
          "events), <b>Method</b> (cash, UPI, card, online) and <b>Type</b> (payments or "
          "refunds), or search by reference, name or mobile. The tiles give Net, Taken, "
          "Refunded and the split by method. <b>CSV</b> downloads the lines."),
        h3("Daily cash reconciliation — counting the drawer"),
        *steps([
            "Open <b>Transactions</b> and the <b>Daily cash reconciliation</b> tab. Pick the "
            "date (today to start with).",
            "The <b>Expected</b> column shows what the system recorded for each payment method.",
            "Count the drawer and type the <b>Counted</b> amount for each method. The "
            "<b>Variance</b> shows at once — green when it matches, red when it does not.",
            "Add a note if something is off (for example “Rs. 20 short — change given "
            "wrongly”) and press <b>Save count</b>.",
        ]),
        p("Saved counts are listed for the day with the name and time, and recorded in the "
          "Audit Log."),

        h2("Reports"),
        p("Choose <b>Today</b>, <b>7 days</b>, <b>30 days</b> or <b>This month</b>, or pick "
          "From and To dates. The tiles show net revenue, play tickets, parties, café, retail "
          "and refunds for the period, and the tabs break it down:"),
        *table(
            ["Tab", "What it shows"],
            [["Revenue", "Revenue by day and by module, as a chart and a daily table."],
             ["Tickets &amp; entries", "Tickets sold, pass popularity, gate entries by hour, "
              "and active sessions now."],
             ["Parties", "Bookings by status and package; popular themes and extras."],
             ["Café &amp; retail", "What sold, and the takings, in the café and the shop."],
             ["Inventory", "Stock on hand, reorder levels, and stock value."],
             ["Payments &amp; refunds", "Takings by payment method, and the refunds."],
             ["Customers", "Top-spending families, linked to their profiles."]],
            [1.6, 4.4],
        ),
        p("Every tab has a <b>CSV</b> button for Excel or Google Sheets."),
        callout("tip",
                "For any one day, the net on Transactions, the Overview revenue and the "
                "Reports net revenue should be the same figure. If they are not, tell your "
                "manager."),
    ]


def section_12():
    return [
        h1("12.  Quick Check-in — the play-zone counter"),
        *rule(),
        p("Quick Check-in is the original play-zone counter: a quick 30 or 60-minute "
          "session paid at the desk, without a QR ticket or wristband. It is one screen with "
          "three or four steps, and it only shows the step you are on. (To sell a pass with "
          "a QR ticket and wristband, use the Ticket Counter, section 5.)", S_LEAD),

        h2("Step 1 — Ask for the parent’s mobile number"),
        *steps([
            "Open <b>Quick Check-in</b>.",
            "Type the parent’s <b>10-digit mobile number</b> (their main or alternate "
            "number). Suggestions appear as you type.",
            "If the family is already in the system, tap their name in the suggestions. "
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
        p("The kid’s details come first and are all required. The parent’s name is "
          "optional — the family is identified by the mobile number."),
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
            "Choose <b>Play Time</b>: <b>30 Minutes</b> or <b>60 Minutes</b>. With two or "
            "more kids, each kid can have their own plan — it is still one bill.",
            "Choose <b>Payment Method</b>: <b>Cash</b>, <b>UPI</b> or <b>Cash + UPI</b>. For "
            "Cash + UPI, type the cash part and the UPI part fills itself in.",
            "If the family wants socks, add the number of pairs (and a size for each if you "
            "like). If a kid has hour-package time left, you can tick <b>Use package hours</b>.",
            "Add a <b>Note</b> if there is anything to record. This is optional.",
            "Read the total back to the parent, take the money, and press <b>CHECK IN</b>.",
        ]),
        callout("note",
                "The total is worked out by the system — the plan price for each kid, plus "
                "any socks. There is no box to type an amount into, so a bill can never be "
                "typed down to a different figure. If a price is wrong, the Super Admin "
                "fixes it in <b>Settings</b>."),
        callout("tip",
                "Family not ready to pay yet? Press <b>Hold for 30 Minutes</b>. The "
                "registration waits under <b>Held Entries</b> at the top of Quick Check-in, "
                "for everyone at the counter, for 30 minutes."),

        h2("Step 4 — The confirmation"),
        p("A <b>Checked In</b> card shows the parent, the check-in time, the duration, the "
          "kids, the amount paid and the payment method. Press <b>Done</b> and the screen is "
          "ready for the next family."),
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
              "The kid is physically in one place."],
             ["Each kid gets their own bill number",
              "Brothers and sisters get separate receipts, so one can be refunded without "
              "touching the other."],
             ["Only 30 or 60 minutes",
              "Quick Check-in has just two plans. Passes of other lengths are sold at the "
              "Ticket Counter."]],
            [2.1, 3.9],
        ),
    ]


def section_13():
    return [
        h1("13.  Live Floor — while the kids are playing"),
        *rule(),
        p("<b>Live Floor</b> shows every kid on the play-zone floor right now, including "
          "kids with a ticket from the Ticket Counter, with the time left counting down. It "
          "refreshes by itself every few seconds — you never need to reload it.", S_LEAD),

        h2("Finding one kid quickly"),
        p("Use the <b>Search</b> box at the top. It matches the kid’s name, the parent’s "
          "name, the mobile number or the bill number. The list narrows as you type."),

        h2("Extend play time (+30 minutes)"),
        p("The parent wants a little longer. Reception, the Manager or the Super Admin can "
          "do this."),
        *steps([
            "Find the kid on the <b>Live Floor</b> and press <b>Extend +30min</b>.",
            "Check the <b>Extension Fee</b> shown and take the money.",
            "Choose how it was paid. This can be different from the original payment. (If "
            "the extra time comes out of the kid’s hour package, there is nothing to pay.)",
            "Press <b>Confirm Extension</b>. The time left jumps up by 30 minutes.",
        ]),
        callout("important",
                "An extension is <b>once only</b>, and <b>only on a 30-minute plan</b> "
                "(it becomes a 60-minute session). A 60-minute plan cannot be extended, "
                "and an already-extended session cannot be extended a second time. For more "
                "time than that, check the kid out and do a fresh check-in."),
        p("<b>Add Socks</b> on a kid’s row adds pairs of socks to their bill while they play."),

        h2("Check a kid out"),
        *steps([
            "Find the kid on the <b>Live Floor</b> and press <b>Checkout</b>.",
            "Answer <b>Give a return gift?</b> Press <b>No</b>, or press <b>Yes</b>, type "
            "which gift was given and press <b>Confirm</b>. Either way the kid is checked "
            "out. <b>Cancel</b> leaves them playing.",
            "The <b>Checkout Complete</b> card shows the real play time, the base amount, any "
            "extension and socks, the total, and the return gift.",
            "Press <b>View Receipt</b> to open the PDF, then print or share it. <b>Send on "
            "WhatsApp</b> appears when receipts are not sent automatically and the family "
            "has a number on file.",
        ]),
        callout("important",
                "Kids who came in on a <b>gate ticket or wristband</b> show <b>Exits at gate</b> "
                "instead of Checkout. Scan their ticket or wristband out at the <b>Gate</b>: that "
                "checks them out, and the gate screen asks <b>Give a return gift?</b> (press "
                "<b>No</b> or the gift handed over). A manager can still check them out on the "
                "Live Floor if a band is lost or the scanner is down."),
        callout("note",
                "The return gift answer is printed on the receipt and shown in <b>Checked Out "
                "Today</b> and <b>Visit History</b>. Visits from before this question existed "
                "show a dash, because nobody was asked."),
        callout("tip",
                "If two people press Checkout at the same moment, only the first one counts — "
                "the second sees <i>“Already checked out”</i>. The visit is never billed twice. "
                "Just open the receipt from <b>Checked Out Today</b>."),
        p("If the Super Admin has switched on <b>Automatic Check-out</b> in Settings, a kid "
          "nobody checked out is checked out by the system once their play time and a grace "
          "period have passed. That check-out shows an <b>Auto</b> badge."),

        h2("Cancel &amp; Refund — Manager and Super Admin only"),
        p("Use this when a kid cannot finish their session: they are hurt, they are upset, "
          "there is an emergency, or the parent asks to leave. The <b>Cancel/Refund</b> "
          "button shows while the kid still has time left. Reception cannot do this — call "
          "a manager."),
        *steps([
            "Find the kid on the <b>Live Floor</b> and press <b>Cancel/Refund</b>.",
            "Choose a <b>Reason</b>: Kid injured, Kid crying, Emergency, Parent request, "
            "or Other.",
            "For <b>Emergency</b> or <b>Other</b>, type a short detail (up to 50 characters). "
            "This is optional but it makes the report far more useful.",
            "Type the <b>Refund Amount</b>. Give back all of it, or only part of it.",
            "Press <b>Confirm Cancellation</b>.",
        ]),
        *table(
            ["What happens next", ""],
            [["The kid leaves the Live Floor",
              "The session is closed as cancelled. It can never be checked out."],
             ["The parent is sent a WhatsApp message",
              "It names the kid, the reason and the refund amount. The Cancelled Bills "
              "screen shows <b>Sent</b> or <b>Failed</b> — if it says Failed, tell the "
              "parent yourself."],
             ["A refund slip is created",
              "Open it from <b>Cancelled Bills</b> › <b>Refund Slip</b>. This is the "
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


def section_14():
    return [
        h1("14.  Receipts and refund slips"),
        *rule(),
        p("Every finished sale ends in a document. Which one depends on what was sold and "
          "how it ended.", S_LEAD),
        *table(
            ["The sale was...", "The document is...", "Where to get it"],
            [["A play-zone visit, checked out", "<b>Receipt</b> — number starts <b>RCPT-</b>",
              "The Checkout Complete card, <b>Checked Out Today</b>, <b>Visit History</b> "
              "or <b>My Bills</b>"],
             ["A play-zone visit, cancelled", "<b>Refund slip</b> — number starts <b>RFND-</b>",
              "<b>Cancelled Bills</b> › the <b>Refund Slip</b> button on that row"],
             ["Play passes from the Ticket Counter",
              "<b>Tickets</b> and <b>wristbands</b> — numbers start <b>TKT-</b>",
              "<b>Print tickets</b> / <b>Print wristbands</b> after the sale, or "
              "<b>Play Sessions</b> › <b>Manage</b>"],
             ["Café or shop items", "<b>Receipt</b> (80 mm) — number starts <b>INV-</b>",
              "<b>Receipt</b> after paying, or <b>Today’s sales</b> on the Point of Sale"]],
            [1.7, 1.9, 2.4],
        ),
        p("They open in a browser tab — use the browser’s print or download button. In the "
          "app, play-zone receipts open in the built-in viewer, with buttons to share or save."),

        h2("What is on a play-zone receipt"),
        *bullets([
            "The Funkey Monkey name and logo.",
            "The receipt number, the date and the time.",
            "The kid’s name, the parent’s name and mobile number.",
            "The real play time, the base amount, the extension fee and any extras, and the total.",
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
              "Nothing is lost. Find the visit in <b>Checked Out Today</b> (today) or "
              "<b>Visit History</b> (any day) and open it again. It can be reprinted "
              "any number of times."],
             ["Two kids came together — one receipt or two?",
              "Two. Each kid has their own bill number and their own receipt."]],
            [2.2, 3.8],
        ),
    ]


def section_15():
    return [
        h1("15.  Play-zone lists and reports"),
        *rule(),
        p("These screens cover the play-zone counter (Quick Check-in and the Live Floor). "
          "For the whole venue — tickets, parties, café and shop together — use Overview, "
          "Transactions and Reports (section 11).", S_LEAD),

        h2("Checked Out Today and My Bills — Reception, Manager, Super Admin"),
        p("<b>Checked Out Today</b>: everyone who has finished and left today, newest first "
          "— kid, parent, check-in and check-out time, duration, amount paid, payment method "
          "and return gift — with a <b>Receipt</b> button and a <b>WhatsApp</b> button to "
          "send the receipt by hand. <b>My Bills</b>: only the visits <b>you</b> checked in, "
          "each with a <b>Receipt</b> button."),

        h2("Daily Play Summary — Manager and Super Admin"),
        p("The play-zone closing screen: the day from midnight to midnight, Indian time, "
          "for the whole branch."),
        *table(
            ["Section", "What it tells you"],
            [["Today’s Summary",
              "Total Kids, Active Kids (still inside), Completed Visits, Average Bill Value, "
              "and the time of the first and last bill."],
             ["Daily Income Report",
              "<b>Cash Collection</b>, <b>UPI Collection</b> and <b>Total Collection</b>, and "
              "how many kids paid by Cash, UPI, or Cash + UPI."],
             ["Cancellations Today",
              "How many bills were cancelled and how much was refunded."]],
            [1.5, 4.5],
        ),

        h2("Visit History — Manager and Super Admin"),
        p("Every past play-zone bill. Filter by <b>date range</b> (From / To) and by "
          "<b>Staff</b> member, and search by kid, parent, mobile number or bill number. Each "
          "row has a <b>Receipt</b> button, so this is where you reprint an old receipt."),

        h2("Cancelled Bills — Manager and Super Admin"),
        p("Every cancellation: date, time, bill number, mobile, kid, who cancelled it, the "
          "reason, the refund, whether the parent’s WhatsApp message went through, and a "
          "<b>Refund Slip</b> button. Leave the date empty for every day, or pick one day."),

        h2("Monthly Play Report — Super Admin"),
        p("Pick a <b>Month</b> and a <b>Year</b>: the number of bills and the collection, "
          "split into <b>Cash Collection</b> and <b>UPI Collection</b>; the month’s "
          "cancellations and refunds; and a <b>By Manager</b> breakdown of who cancelled and "
          "refunded what."),

        h2("Frequent Visitors — Super Admin"),
        p("Your regulars, ranked: kid name, mobile number, total visits, last visit and "
          "total spending — your list for a membership offer or a birthday campaign."),

        h2("Exporting to Excel"),
        p("Checked Out Today (for managers), Visit History, Cancelled Bills, Daily Play "
          "Summary and Frequent Visitors have an <b>Export CSV</b> button. It downloads the "
          "rows you can currently see — filters and searches included — as a file that "
          "opens in Excel or Google Sheets. Narrow the list <i>first</i>, then export."),
    ]


def section_16():
    return [
        h1("16.  Kiosk, Hour Packages, Events and Gifts &amp; Socks"),
        *rule(),
        p("Smaller screens that belong to the play-zone counter.", S_LEAD),

        h2("Kiosk Requests — Reception, Manager, Super Admin"),
        p(f"Parents can register themselves on the tablet at the entrance "
          f"(<b>{HOST}/kiosk</b>) and ask to be checked in. Nobody is checked in until the "
          "family has paid. Each request appears on <b>Kiosk Requests</b>, with a count on "
          "the menu:"),
        *steps([
            "Find the family’s request: it shows the parent, mobile, kids and play time, "
            "and the amount to collect.",
            "Take the payment, then press <b>Approve</b>.",
            "Choose how the payment was received and press <b>Paid · Check In</b>. The kids "
            "are checked in and their play time starts now. A request that will not go "
            "ahead can be rejected instead.",
        ]),

        h2("Kiosk Tablets — Super Admin"),
        p(f"Creates the tablet accounts. Open <b>{HOST}/kiosk</b> in the tablet’s browser and "
          "sign in once with a tablet account; it stays signed in. To sign a tablet out, set "
          "its account Inactive here. A tablet account cannot be used on the staff login page."),

        h2("Hour Packages — Reception, Manager, Super Admin"),
        p("Prepaid play hours for a kid. <b>Sell Package</b> finds the family by mobile, "
          "picks the kid and the package, takes the payment and gives a receipt (with "
          "<b>Send on WhatsApp</b>). Later, at Quick Check-in, the kid’s play time can come "
          "out of the package. <b>Purchase History</b> lists every package sold. Managers "
          "add, edit and delete the package plans (hours, price and validity)."),

        h2("Events &amp; Birthdays — Reception, Manager, Super Admin"),
        p("Event bookings taken at the counter, outside the online party system, each with "
          "a receipt. For parties with rooms and time slots booked online, use Party "
          "Bookings (section 8). The <b>Birthday Party</b> tab has three views:"),
        *bullets([
            "<b>Party bookings</b>: one card per booking with the date, the child and the age "
            "they are turning, the start time, the contact, the amount and how it was paid, "
            "the receipt and whether the invitation card was sent. <b>Upcoming</b>, <b>Past</b> "
            "or <b>All</b>, and a search. The buttons on each card: Receipt, Send receipt, "
            "Card (the invitation), Send / Resend card, Edit and Delete.",
            "<b>Children’s birthdays</b>: birthdays today, in the next 15 days and this month, "
            "by month, with a CSV download.",
            "<b>Wishes sent</b> (Manager, Super Admin): the birthday wishes sent on WhatsApp.",
        ]),
        h3("Booking a birthday party"),
        p("<b>Book Birthday Party</b> asks for the child’s name (Party for), the date, the "
          "amount, the child’s new age, the start time, the contact name and number, how it "
          "was paid and the invitation card design. If anything needed is missing, the form "
          "names every missing field at once and outlines it in red. Without a contact "
          "number the booking can still be saved, but no invitation card can be sent; the "
          "form asks first."),

        h2("Gifts &amp; Socks — Manager and Super Admin"),
        p("The stock of return gifts and socks used at check-in and check-out: what is in "
          "stock, what is running low, and stock received. Add stock here when a delivery "
          "arrives."),
    ]


def section_17():
    return [
        h1("17.  Team &amp; Roles, Messages and Audit Log"),
        *rule(),
        p("Administration screens for the Branch Manager and the Super Admin. Passes &amp; "
          "Waivers is described in section 6, Settings in section 18.", S_LEAD),

        h2("Team &amp; Roles"),
        p("Everyone who can sign in — name, email, role, status and since when — and, at "
          "the bottom, <b>What each role can do</b>."),
        h3("Adding a team member"),
        *steps([
            "Press <b>Add team member</b>.",
            "Fill in <b>Full name</b>, <b>Email (used to sign in)</b>, the <b>Role</b> and a "
            "<b>Password</b> of at least 6 characters.",
            "Press <b>Save</b>. Tell the person their email and password; they can change "
            "the password themselves with the key icon.",
        ]),
        p("A Branch Manager can add Reception, Gate Operator, Party Manager, Café Staff, "
          "Retail Staff and Accountant accounts for their branch — never another manager. "
          "The Super Admin can also add Branch Managers. Kiosk tablet accounts are made in "
          "<b>Kiosk Tablets</b>."),
        h3("Editing an account"),
        *bullets([
            "<b>Edit</b> to rename someone, or to <b>reset a password</b>: type the new one in "
            "<b>New password</b>, or leave it blank to keep the current one. The Super Admin "
            "can also change the role.",
            "<b>Disable</b> switches an account off: they keep their history but can no "
            "longer sign in. <b>Enable</b> switches it back on.",
            "Resetting a password, or disabling an account, signs that person out on every device.",
        ]),
        callout("important",
                "You cannot disable someone while a kid they checked in is still playing. "
                "The system says so and refuses. Check that kid out first — otherwise "
                "there would be a child inside with nobody accountable able to sign in."),
        callout("note",
                "Every email address can only be used once across the whole system. "
                "Super Admin accounts cannot be created or edited from this screen."),

        h2("Messages"),
        p("Every message the system has sent to customers — ticket and party confirmations, "
          "waiver copies, receipts, refunds and reminders — with its status. Until a WhatsApp "
          "Business account is connected these WhatsApp messages are simulated: they are "
          "created and listed here, but not delivered. Email is delivered only once mail "
          "settings have been entered."),

        h2("Audit Log"),
        p("Who did what, and when: sales and payments, discounts, manual gate check-ins and "
          "check-outs, wristband reprints, refunds and voids, price and settings changes, cash "
          "counts, moves between branches, and managers viewing waiver medical details."),
        *bullets([
            "Entries are grouped by day (Today, Yesterday, then the date), newest first, each "
            "written as a sentence: who, what, and the details as small labels (amounts in Rs., "
            "before › after for changes).",
            "Filter by area — <b>Tickets &amp; gate</b>, <b>Parties</b>, <b>Café &amp; stock</b>, "
            "<b>Money</b>, <b>Team &amp; settings</b> — by person, or search any word.",
            "100 entries show at a time; <b>Show more</b> loads the next.",
        ]),
        p("Nothing in the Audit Log can be edited."),
    ]


def section_18():
    return [
        h1("18.  Settings — Super Admin"),
        *rule(),
        p("Settings holds the play-zone counter’s prices and switches. Other prices live "
          "with their own module: play passes in <b>Passes &amp; Waivers</b>, parties in "
          "<b>Party Setup</b>, café and shop items in <b>Products &amp; Stock</b>.", S_LEAD),

        h2("Pricing"),
        p("Four numbers control every amount the play-zone counter charges:"),
        *table(
            ["Setting", "What it does", "Default"],
            [["30-Minute Plan", "The price of one kid’s 30-minute session.", "Rs. 250"],
             ["60-Minute Plan", "The price of one kid’s 60-minute session.", "Rs. 300"],
             ["Extension Fee",
              "The one-time fee to turn a 30-minute session into a 60-minute one.", "Rs. 50"],
             ["Socks — per pair", "The price of one pair of socks added at check-in.", "Rs. 30"]],
            [1.5, 3.7, 0.8],
        ),
        p("Change a number and press <b>Save Pricing</b>. New prices apply to the next "
          "check-in. Receipts already issued keep the price that was charged at the time."),
        p("There is no weekday and weekend split, no per-hour billing and no overtime "
          "charge on the play-zone counter. Two flat plans, one extension fee and socks — "
          "that is the whole price list."),

        h2("The other switches"),
        *table(
            ["Setting", "What it does"],
            [["WhatsApp Receipts",
              "On: the receipt is sent to the parent on WhatsApp automatically at check-out. "
              "Off by default, because each message is charged. Reception can always send a "
              "receipt by hand from Checked Out Today."],
             ["WhatsApp Spending Limit",
              "A monthly limit on what WhatsApp messages may cost. Once it is reached, no "
              "WhatsApp message is sent — automatic or by hand — until next month or until "
              "the limit is raised."],
             ["Automatic Check-out",
              "On: a kid nobody checked out is checked out automatically once their play time "
              "and the grace period have passed. The bill is the plan price only."],
             ["Birthday Messages on WhatsApp",
              "Sends birthday wishes a set number of days before a kid’s birthday, using an "
              "approved WhatsApp template. <b>Send Test</b> sends one to a number you choose."]],
            [1.6, 4.4],
        ),
    ]


def section_19():
    return [
        h1("19.  Using the Android app"),
        *rule(),
        p("The Android app is for the play-zone counter: Quick Check-in, the kids playing, "
          "check-out, receipts and the play-zone lists. It uses the same login and the "
          "same data as the web console — only the layout is different, because it is "
          "built for a phone.", S_LEAD),
        callout("note",
                "The Ticket Counter, Gate Scanner, Party Bookings, Point of Sale, Overview and "
                "the other new screens are not in the app. Use the web console for them — it "
                "works in the browser on a phone or tablet too."),

        h2("Getting around"),
        p("Reception has tabs along the bottom for checking in, the kids playing, the kids "
          "checked out and your own bills. Managers also get a side menu with the day’s "
          "totals, the visit history and cancelled bills; the Super Admin’s side menu "
          "holds every play-zone screen. Open the side menu with the ≡ button at the top "
          "left. The three-dot menu at the top right holds the language choice and "
          "<b>Logout</b>."),

        h2("Language"),
        p("The app is available in <b>English</b>, <b>Hindi</b> and <b>Marathi</b>. Change "
          "it from the three-dot menu at any time, or on the login screen before you sign "
          "in. The choice is remembered on that phone; it does not change anything for "
          "anyone else, and it does not change what is printed on receipts."),

        h2("Checking a kid in on the app"),
        p("The same steps as Quick Check-in on the web, one per screen: <b>Find Parent</b> › "
          "<b>Play Time</b> › <b>Payment</b>. Use the back arrow to go back a step; what you "
          "have already typed is kept."),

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
    ]


def section_20():
    return [
        h1("20.  Rules the system will not let you break"),
        *rule(),
        p("These are deliberate. If one of them stops you, it is protecting the money or "
          "protecting a child — it is not a fault.", S_LEAD),
        *table(
            ["The system refuses to...", "Because", "Do this instead"],
            [["Let a kid in without a signed waiver",
              "The gate shows NO WAIVER until the family signs the current version.",
              "The parent signs at /waiver or at the counter."],
             ["Let one wristband in twice, or pass to a friend",
              "Each band belongs to one kid and is checked on every scan.",
              "Scan Exit first if the kid really came out."],
             ["Sell a second ticket to a kid with an open ticket today",
              "One kid, one open ticket.",
              "Use the ticket the kid already has."],
             ["Give a discount with no reason, or above your limit",
              "Every discount is explained and recorded.",
              "Add a reason; ask a manager for more."],
             ["Reprint a wristband without a reason (Reception)",
              "Stops spare bands being handed out.",
              "Type the reason, for example “Band torn”."],
             ["Sell more café or shop stock than there is",
              "The till only sells what is on the shelf.",
              "Do a Stock in first, or sell what is left."],
             ["Put an order on a tab with no family linked",
              "A tab must belong to someone.",
              "Link the family or a playing kid first."],
             ["Book a party room and slot that is already taken",
              "Two parties cannot share a room at the same time.",
              "Pick another slot or room."],
             ["Check in a kid who is already inside",
              "A kid can only be in one place.",
              "Check them out first."],
             ["Let you type a different amount",
              "Amounts come from the price lists, so a bill cannot be written down.",
              "A manager changes the price in setup."],
             ["Extend a 60-minute session, or extend twice",
              "An extension is a one-time 30-to-60 upgrade.",
              "Check out and do a new check-in."],
             ["Let Reception cancel and refund",
              "Money leaving the till needs a manager.",
              "Call the Manager or Super Admin."],
             ["Refund more than was paid",
              "The till cannot give back money it never took.",
              "Refund the full paid amount at most."],
             ["Cancel a session that is already checked out",
              "That sale is finished and invoiced.",
              "Cancel <i>before</i> checking out."],
             ["Bill the same visit twice",
              "Only the first Checkout counts, even on a double tap.",
              "Open the receipt from Checked Out Today."],
             ["Disable a staff member with a kid still playing",
              "Someone accountable must be able to sign in.",
              "Check that kid out first."],
             ["Reuse an email address",
              "The email is the login, so it must be unique.",
              "Use a different address."],
             ["Accept a made-up mobile number",
              "The number is how a family is found and messaged.",
              "Ask again for a real 10-digit number starting 6-9."]],
            [2.0, 2.3, 1.8],
        ),
    ]


def section_21():
    return [
        h1("21.  On-screen messages, and what to do"),
        *rule(),
        *table(
            ["On screen", "It means", "What to do"],
            [["Invalid email or password", "The login does not match.",
              "Check for a typo or a trailing space; reload and try again. Ask your manager "
              "to reset it."],
             ["This account has been deactivated", "The account is switched off.",
              "Ask your Branch Manager or the Super Admin to switch it back on."],
             ["Sign-in paused, with a time to wait",
              "10 wrong passwords in 15 minutes for this email on this device.",
              "Wait the time shown, then try again — or ask for a password reset."],
             ["This is a tablet account. Open /kiosk on the tablet...",
              "A kiosk tablet login was used on the staff login page.",
              "Use your own staff login."],
             ["Enter a valid 10-digit mobile number starting with 6-9",
              "The number is too short, or does not start 6-9.",
              "Ask the parent again."],
             ["Waiver needed before entry (Ticket Counter)",
              "The family has not signed the current waiver.",
              "Show the QR code, or press Sign at counter."],
             ["NO WAIVER, EXPIRED, ALREADY USED, VOID, NOT INSIDE, INVALID (gate)",
              "The gate refused the scan.",
              "See the table in section 7."],
             ["Unpaid café tab ... collect before leaving (gate exit)",
              "The family still owes for café or shop items.",
              "Settle the tab at the Point of Sale."],
             ["This band was already printed. A reprint needs a reason or a manager.",
              "Reception is reprinting a wristband.",
              "Type the reprint reason."],
             ["Only ... left in stock (Point of Sale)",
              "The bill asks for more than is in stock.",
              "Reduce the quantity, or do a Stock in."],
             ["Link a family or a playing kid before adding to a tab",
              "Add to tab was pressed with nobody linked.",
              "Link the family first."],
             ["<i>Kid</i> is already inside the play zone",
              "That kid has an open play-zone session.",
              "Find them on the Live Floor and check them out."],
             ["Already checked out", "Someone else finished this check-out.",
              "Nothing to do. Get the receipt from Checked Out Today."],
             ["This session was cancelled",
              "You are trying to check out a refunded session.",
              "Nothing to do. Its refund slip is in Cancelled Bills."],
             ["This session is not eligible for an extension",
              "It is a 60-minute plan, or it has already been extended.",
              "Check out and do a fresh check-in."],
             ["Refund cannot exceed the session amount",
              "The refund is larger than what was paid.",
              "Check the amount on the bill and enter that or less."],
             ["Kid under this staff is currently playing and cannot be disabled",
              "They checked in a kid who is still inside.",
              "Check that kid out, then disable the account."],
             ["An account with this email already exists",
              "That email is already in use.",
              "Use a different email address."],
             ["Parent Notified: <b>Failed</b> on a cancellation",
              "The WhatsApp message did not go through.",
              "Tell the parent yourself and hand over the refund slip."]],
            [2.2, 2.0, 1.9],
        ),
    ]


def section_22():
    return [
        h1("22.  Daily checklists"),
        *rule(),

        h2("Opening"),
        *bullets([
            "Sign in. Gate: open <b>Gate Scanner</b> (in <b>Gate mode</b> on a dedicated "
            "screen) and check that a test scan lands in the box.",
            "Open <b>Play Sessions</b> and the <b>Live Floor</b> — nobody should be inside. "
            "If a kid from yesterday is still listed, tell the Manager.",
            "Check the prices on the board match <b>Passes &amp; Waivers</b> (passes) and "
            "<b>Settings</b> (play-zone plans).",
            "Café and shop: check <b>Low stock</b> in Products &amp; Stock and do any Stock in.",
            "Party desk: open today’s <b>Day board</b> and the <b>Needs attention</b> tab.",
        ]),

        h2("During the day"),
        *bullets([
            "Keep the <b>Gate Scanner</b>, <b>Play Sessions</b> or <b>Live Floor</b> on screen. "
            "Watch the time left and the overstays.",
            "Take the money <i>before</i> issuing tickets or pressing CHECK IN.",
            "No signed waiver, no entry — show parents the QR code early, while they queue.",
            "Settle café tabs before families leave; the gate warns you at the exit scan.",
            "Refunds, voids and big discounts go through a Manager, every time.",
        ]),

        h2("Closing"),
        *bullets([
            "<b>Play Sessions</b> (Inside now) and the <b>Live Floor</b> must be empty. Scan "
            "out or check out anyone left.",
            "Point of Sale › <b>Open tabs</b>: settle or follow up every open tab.",
            "Count the drawer in <b>Transactions › Daily cash reconciliation</b> and press "
            "<b>Save count</b>.",
            "Play-zone counter: open <b>Daily Play Summary</b> and compare <b>Cash "
            "Collection</b> and <b>UPI Collection</b>.",
            "Check <b>Cancelled Bills</b> for the day and confirm every refund slip was handed over.",
            "<b>Log out</b> — especially on a shared machine.",
        ]),

        h2("Every month — Manager and Super Admin"),
        *bullets([
            "<b>Reports</b> › This month (or last month’s dates): download the CSVs the "
            "accountant needs.",
            "<b>Monthly Play Report</b> for the closed month (Super Admin): check "
            "<b>Cancellations &amp; Refunds</b> and the <b>By Manager</b> breakdown.",
            "<b>Products &amp; Stock</b> › Inventory report. Review <b>Team &amp; Roles</b> "
            "and disable anyone who has left.",
        ]),

        h2("Who to ask for help"),
        *steps([
            "<b>Your Branch Manager</b> — refunds, voids, a stuck session, a confusing bill, "
            "a discount above your limit, a password reset.",
            "<b>The Super Admin</b> — manager accounts, Settings, the Super Admin-only reports.",
            "<b>Technical support</b> — if the site or app itself is down. "
            "Contact: <b>[SUPPORT CONTACT — TO BE FILLED IN]</b>",
        ]),
    ]


def section_23():
    return [
        h1("23.  All Branches — the Super Admin's home"),
        *rule(),
        p("With more than one centre, the Super Admin sees every branch at a glance, opens "
          "any of them with full access, and moves work between them. Everyone else works "
          "in their own branch only.", S_LEAD),

        h2("Every branch at a glance"),
        p("After signing in, the Super Admin lands on <b>All Branches</b>. Each branch is a "
          "card with today’s takings, this month’s, who is inside now, parties today and "
          "coming up, the team, open enquiries, leads not yet replied to and alerts. "
          "<b>Open branch</b> goes into that branch with full access. <b>All Branches</b>, at "
          "the top of the menu, comes back here."),

        h2("Moving work to another branch"),
        *bullets([
            "<b>Party bookings</b>: an upcoming booking with a deposit or full payment can move "
            "to a free room and time at another branch. Pick the booking, the branch and the "
            "date, press <b>Show free times</b>, choose one and press <b>Move booking</b>. The "
            "family keeps the price they agreed, and money already paid stays in the books of "
            "the branch that took it. The package, theme and extras must exist at the new "
            "branch under the same names; if one does not, the screen says which to add in "
            "Party Setup there. A new invitation card is sent.",
            "<b>Products &amp; stock</b>: send a quantity of a product from one branch to "
            "another. It arrives as the same product (matched by SKU, barcode or name); if the "
            "other branch does not sell it yet, it is added there at the same price. Both "
            "branches’ stock history show a <b>Branch transfer</b>.",
            "<b>Staff accounts</b>: move a login to another branch. The person is signed out, "
            "and from their next sign-in sees only the new branch.",
            "<b>Enquiries &amp; leads</b>: sent to a branch from Birthday Enquiries and Meta AI "
            "Ads, which show the Super Admin every branch.",
        ]),
        callout("note",
                "Families are not moved: one family record is shared by every branch, and can "
                "be found at any of them. Every move is written to both branches’ Audit Logs."),
    ]


def section_24():
    return [
        h1("24.  Network passes — buy at one centre, play at any"),
        *rule(),
        p("Any pass can be sold as a <b>network pass</b>: for a small extra fee it can be used "
          "at any Funkey Monkey centre within 30 days, instead of only here, today.", S_LEAD),

        h2("Selling a network pass"),
        *steps([
            "On the Ticket Counter, find the family and choose the pass as usual.",
            "Tick <b>Sell as a network pass</b>. The network fee (per child) is added to the "
            "bill as its own line.",
            "Take the payment and issue the tickets. Each says <b>Network pass · use at any "
            "Funkey Monkey centre</b> with the last date. The parent gets the same on WhatsApp.",
        ]),
        p("Play does <b>not</b> start at the sale. If the child plays here today, press "
          "<b>Check in here now</b> on the ticket."),

        h2("Checking a child in on a network pass"),
        *steps([
            "On the Ticket Counter press <b>Network pass check-in</b>.",
            "Enter the parent’s mobile or the ticket number (TKT-…) and press <b>Find</b>. "
            "Every network pass of that family appears, whichever branch sold it, with where "
            "it was bought and how long it is valid.",
            "Press <b>Check in here</b>. Play starts now, at this branch. If this branch needs "
            "its own waiver signed first, the link to it appears there; once signed, press "
            "Check in again.",
        ]),
        p("At the gate, scanning the ticket or giving the parent’s mobile works the same way. "
          "If the number belongs to an ordinary ticket, or to a family with no network pass, "
          "the screen says so."),

        h2("Rules"),
        *bullets([
            "Valid for 30 days from the sale, at every centre.",
            "Once used at a branch, it can only be used there (exits and re-entries as for any "
            "ticket); never again at another branch, nor back where it was sold.",
            "The branch that sold it keeps the money, network fee included. The branch where it "
            "is used records Rs. 0 for it, and counts anything it sells on top (an extension, "
            "socks).",
            "A refund is made against the original sale, in the selling branch’s books.",
            "Children on a membership play free at their own branch, so they are not sold a "
            "network pass.",
        ]),
        callout("note",
                "The network fee is set per branch in <b>Waivers &amp; Rules › Network pass fee "
                "(Rs. per child)</b>, by a manager. The default is Rs. 100."),
    ]


def section_25():
    return [
        h1("25.  Birthday invitation cards"),
        *rule(),
        p("Every birthday booking gets a ready-made invitation card with the child’s name, "
          "sent to the family’s WhatsApp for them to forward to their guests.", S_LEAD),

        h2("When a card is sent"),
        *bullets([
            "<b>Party Bookings</b>: automatically when the deposit (or full payment) comes in. A "
            "new card is sent when the party is rescheduled, moved to another branch, or the "
            "child’s name changes.",
            "<b>Events &amp; Birthdays › Birthday Party</b>: when the booking is saved with a "
            "contact number, and again when the date, time, child or design changes.",
            "Staff can send it again at any time: <b>Send invitation</b> in the booking’s detail "
            "(Party Bookings), or <b>Send card</b> / <b>Resend card</b> on the booking card "
            "(Events).",
        ]),

        h2("What the card shows"),
        p("“You’re invited!”, the child’s name in large letters, the age they are turning, the "
          "date, the start and end time, the branch and room, the address, a cake with a "
          "candle for each year, and RSVP with the parent’s name and number."),

        h2("Three designs"),
        p("<b>Balloon Party</b>, <b>Jungle Safari</b> and <b>Starry Night</b>. Choose one in the "
          "booking’s detail (Party Bookings) or in the booking form (Events); small previews "
          "show each. The design chosen is kept with the booking."),

        h2("The card's link"),
        p("Each card has its own web page, which the family and their guests can open to see, "
          "save or share the card. It never leads to the family’s booking or payment page. If "
          "the party is cancelled, the page says so."),
        callout("important",
                "Cards reach WhatsApp only once an approved WhatsApp template named "
                "<b>party_invitation</b> (an image header, and two text fields: the parent’s name "
                "and the child’s name) is set up. Until then each card is recorded as sent "
                "(demo) and can be opened from the booking."),
    ]


def section_26():
    return [
        h1("26.  Play & nutrition report at check-out"),
        *rule(),
        p("An optional report for the parent at check-out: how the child is growing and how "
          "their daily habits compare with published guidance, with simple tips, sent to the "
          "parent’s WhatsApp as a one-page PDF.", S_LEAD),

        h2("Making a report"),
        *steps([
            "Check the child out on the Live Floor as usual.",
            "On <b>Checkout Complete</b> press <b>Play &amp; Nutrition Report</b> (or press "
            "<b>Done</b> to skip it).",
            "Ask the parent the questions they can answer. <b>Every question is optional</b>: "
            "boy or girl, age, height, weight, daily active play, screen time, sleep, fruit and "
            "vegetables, water, milk, and sugary drinks or junk food. What is on file (name, "
            "age, boy or girl, today’s play time, and a returning child’s last answers) is "
            "already filled in. At least one answer is needed.",
            "Collect the report fee and choose how it was paid (cash, UPI or card).",
            "Press <b>Collect &amp; send to parent</b>. The result shows how many habits are on "
            "track, each with a tip. <b>View / print PDF</b> opens the report at the counter.",
        ]),

        h2("What is checked, and against what"),
        *table(
            ["Answer", "Compared with"],
            [["Height, weight, age, boy or girl", "WHO growth standards (BMI-for-age, from 2 years)"],
             ["Daily active play", "WHO: 180 min (ages 1–4), 60 min (5–17)"],
             ["Screen time", "WHO (under 5) and the Indian Academy of Pediatrics (older)"],
             ["Sleep", "WHO (ages 1–4) and the recommended range for older children"],
             ["Milk", "ICMR-NIN: about 2 cups (500 ml) a day"],
             ["Fruit &amp; vegetables, water, junk food", "Widely given guidance (5 a day, plenty of water, treats occasional)"]],
            [2.4, 4.0],
        ),
        p("Only what was answered is checked. Height and weight without the age or boy/girl "
          "show the BMI as <b>Recorded</b>, without the healthy-range check. A second report "
          "for the same child shows how much they have grown since the last."),
        callout("important",
                "The report is general guidance for a healthy, active child, not a medical "
                "assessment, and says so on every page. For any concern about growth, weight or "
                "diet, the parent is advised to see their paediatrician."),
        callout("note",
                "The fee is set per branch in <b>Waivers &amp; Rules › Play &amp; nutrition report "
                "fee</b> (default Rs. 99; 0 makes it free). It is counted in the branch’s play "
                "takings. Reports reach WhatsApp once an approved template named "
                "<b>play_report</b> (a document header and the child’s name) is set up."),
    ]


def quick_card():
    """Deliberately sized to one printed page -- it is meant to be pinned up at
    the counter, so nothing here may spill onto a second sheet."""
    return [
        h1("27.  Quick reference — print this page"),
        *rule(space_after=6),

        h2("The loops"),
        *flow_strip(["Ticket Counter", "Waiver", "Gate scan in", "Play", "Gate scan out"]),
        *flow_strip(["Quick Check-in", "Live Floor", "Check out", "Receipt"]),

        h2("Must-remember"),
        *bullets([
            "Mobile number: <b>10 digits, starting 6-9</b>. Prices come from the system and "
            "include GST — amounts cannot be typed in.",
            "A ticket’s play time starts at the <b>gate</b>. <b>No signed waiver, no entry.</b> "
            "Wait <b>3 seconds</b> before scanning the same code again.",
            "Quick Check-in: <b>30 or 60 minutes</b>; extension <b>+30 min, once, on a "
            "30-minute plan only</b>. The receipt is created at <b>check-out</b>.",
            "Refunds, voids and cancellations: <b>Manager or Super Admin</b> (parties: Party "
            "Manager too). A refund can never be more than was paid.",
            "A tab is money owed — settle it before the family leaves.",
            "<b>Log out</b> when you leave the counter.",
        ]),

        h2("Where to find it"),
        *table(
            ["I need to...", "Go to"],
            [["Sell play passes, print wristbands", "Ticket Counter"],
             ["Scan kids in and out", "Gate Scanner"],
             ["See who is inside, time left, overstays", "Play Sessions, or Live Floor"],
             ["Do a quick 30 / 60-minute visit", "Quick Check-in"],
             ["Reprint a play-zone receipt", "Checked Out Today, or Visit History (Manager)"],
             ["Party booking, balance, reschedule", "Party Bookings"],
             ["Café or shop sale, tabs", "Point of Sale"],
             ["Stock in, low stock", "Products &amp; Stock"],
             ["Find a family and everything they bought", "Families"],
             ["Count the cash drawer", "Transactions › Daily cash reconciliation"],
             ["Change my password", "Key icon at the bottom of the menu"]],
            [2.6, 3.4],
        ),
        p(f"Funkey Monkey · Staff &amp; Admin User Manual · Version {MANUAL_VERSION} "
          f"· {SITE}/manual",
          ParagraphStyle("fkmEnd", parent=S_BODY, fontSize=8.5, textColor=MUTED,
                         alignment=TA_CENTER)),
    ]


SECTIONS = (
    section_1, section_2, section_3, section_4, section_5, section_6,
    section_7, section_8, section_9, section_10, section_11, section_12,
    section_13, section_14, section_15, section_16, section_17, section_18,
    section_19, section_20, section_21, section_22, section_23, section_24,
    section_25, section_26, quick_card,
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
        subject="How to use Funkey Monkey: gate ticketing, parties, café and retail POS, "
                "the play-zone counter and reports",
    )
    # multiBuild so the contents page can print real page numbers: the first
    # pass records where each heading landed, the second prints them.
    doc.multiBuild(build_story(), onFirstPage=draw_cover, onLaterPages=draw_page)
    print(f"Wrote {OUT_FILE} ({OUT_FILE.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
