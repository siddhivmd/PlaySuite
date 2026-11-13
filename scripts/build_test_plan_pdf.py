"""Builds docs/FUNKEY_MONKEY_TEST_PLAN.pdf from docs/FUNKEY_MONKEY_TEST_PLAN.md.

    python scripts/build_test_plan_pdf.py

A small Markdown-to-ReportLab converter for the subset our docs use:
headings, paragraphs, bullet and numbered lists, tables, code blocks,
blockquotes (call-out boxes), images (``![caption](path)`` - several on one
line sit side by side) and inline bold / italic / code / links. The test plan
is landscape A4 so its tables stay readable, with an empty Result column left
for ticking by hand. ``build_demo_guide_pdf.py`` reuses this in portrait.
"""
import re
import sys
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    CondPageBreak, Image, KeepTogether, LongTable, PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle,
)

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "FUNKEY_MONKEY_TEST_PLAN.md"
OUT = ROOT / "docs" / "FUNKEY_MONKEY_TEST_PLAN.pdf"
LOGO = ROOT / "app" / "static" / "images" / "fm-logo.png"

BRAND = colors.HexColor("#0E7C66")
BRAND_SOFT = colors.HexColor("#E2F3EE")
INK = colors.HexColor("#1A2230")
MUTED = colors.HexColor("#5B6576")
LINE = colors.HexColor("#D7DDE3")
BANANA = colors.HexColor("#F5B301")


def _fonts():
    """Segoe UI (has the rupee sign) + Segoe UI Symbol (ticks); Helvetica
    fallback when not on Windows."""
    fonts = Path("C:/Windows/Fonts")
    try:
        pdfmetrics.registerFont(TTFont("Body", str(fonts / "segoeui.ttf")))
        pdfmetrics.registerFont(TTFont("Body-Bold", str(fonts / "segoeuib.ttf")))
        pdfmetrics.registerFont(TTFont("Sym", str(fonts / "seguisym.ttf")))
        pdfmetrics.registerFont(TTFont("Mono", str(fonts / "consola.ttf")))
        pdfmetrics.registerFont(TTFont("Body-Italic", str(fonts / "segoeuii.ttf")))
        pdfmetrics.registerFont(TTFont("Body-BoldItalic", str(fonts / "segoeuiz.ttf")))
        pdfmetrics.registerFontFamily("Body", normal="Body", bold="Body-Bold", italic="Body-Italic",
                                      boldItalic="Body-BoldItalic")
        return "Body", "Body-Bold", "Mono", True
    except Exception:  # noqa: BLE001
        return "Helvetica", "Helvetica-Bold", "Courier", False


BODY, BOLD, MONO, HAS_SYM = _fonts()

ST = {
    "title": ParagraphStyle("title", fontName=BOLD, fontSize=26, leading=31, textColor=INK, spaceAfter=6),
    "subtitle": ParagraphStyle("subtitle", fontName=BODY, fontSize=12, leading=16, textColor=MUTED, spaceAfter=14),
    "h2": ParagraphStyle("h2", fontName=BOLD, fontSize=16, leading=20, textColor=BRAND, spaceBefore=10, spaceAfter=6),
    "h3": ParagraphStyle("h3", fontName=BOLD, fontSize=12.5, leading=16, textColor=INK, spaceBefore=8, spaceAfter=4),
    "p": ParagraphStyle("p", fontName=BODY, fontSize=9.5, leading=13.5, textColor=INK, spaceAfter=5, alignment=TA_LEFT),
    "li": ParagraphStyle("li", fontName=BODY, fontSize=9.5, leading=13.5, textColor=INK, leftIndent=14, bulletIndent=4, spaceAfter=2),
    "cell": ParagraphStyle("cell", fontName=BODY, fontSize=8.3, leading=11, textColor=INK),
    "head": ParagraphStyle("head", fontName=BOLD, fontSize=8.3, leading=11, textColor=colors.white),
    "caption": ParagraphStyle("caption", fontName=BODY, fontSize=7.8, leading=10, textColor=MUTED, alignment=1),
    "quote": ParagraphStyle("quote", fontName=BODY, fontSize=9.3, leading=13.2, textColor=INK, spaceAfter=3),
    "where": ParagraphStyle("where", fontName=BODY, fontSize=9.3, leading=13, textColor=INK, backColor=BRAND_SOFT,
                            borderPadding=(4, 6, 4, 6), spaceBefore=4, spaceAfter=8, leftIndent=6, rightIndent=6),
    "code": ParagraphStyle("code", fontName=MONO, fontSize=8.3, leading=11, textColor=INK, backColor=colors.HexColor("#F4F6F8"),
                           borderPadding=6, leftIndent=6, rightIndent=6, spaceBefore=4, spaceAfter=8),
}

# Status symbols: drawn from Segoe UI Symbol when available, words otherwise.
SYMBOLS = {"✅": ("✅", "Pass"), "❌": ("❌", "Fail"), "⚠": ("⚠", "Remarks"), "⏭": ("⏭", "Not run"),
           "✓": ("✓", "Yes")}


def inline(text):
    """Markdown inline → ReportLab paragraph markup."""
    text = text.replace("️", "")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r"`([^`]+)`", lambda m: f'<font name="{MONO}">{m.group(1)}</font>', text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![*\w])\*(?=\S)([^*]+?)(?<=\S)\*(?![*\w])", r"<i>\1</i>", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<font color="#0E7C66">\1</font>', text)
    colours = {"✅": "#15803D", "✓": "#15803D", "❌": "#B91C1C", "⚠": "#B45309"}
    for ch, (glyph, word) in SYMBOLS.items():
        sym = f'<font name="Sym" color="{colours.get(ch, "#5B6576")}">{glyph}</font>'
        text = text.replace(ch, sym if HAS_SYM else word)
    return text


def _col_widths(rows, total):
    n = len(rows[0])
    lengths = [max(len(r[i]) if i < len(r) else 0 for r in rows) for i in range(n)]
    header = [h.strip().lower() for h in rows[0]]
    weights = []
    for i, length in enumerate(lengths):
        w = min(max(length, 4), 70)
        if header[i] in ("result", "signed"):
            w = 9
        if header[i] == "id":
            w = 11
        if header[i] == "pri":
            w = 6
        if header[i] == "time":
            w = 8
        if header[i] == "role":
            w = min(max(w, 11), 13)
        weights.append(w)
    s = sum(weights)
    return [total * w / s for w in weights]


def table(rows, width):
    header, body = rows[0], rows[1:]
    data = [[Paragraph(inline(c), ST["head"]) for c in header]]
    for r in body:
        r = (r + [""] * len(header))[:len(header)]
        data.append([Paragraph(inline(c), ST["cell"]) for c in r])
    t = LongTable(data, colWidths=_col_widths(rows, width), repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), BRAND),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]
    for i in range(1, len(data)):
        if i % 2 == 0:
            style.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#F8FAF9")))
    hdr = [h.strip().lower() for h in header]
    if "result" in hdr:
        c = hdr.index("result")
        style.append(("BACKGROUND", (c, 1), (c, -1), colors.HexColor("#FFFBEA")))
    t.setStyle(TableStyle(style))
    return t


class FramedImage(Image):
    """A screenshot with a thin grey frame so white pages don't blend in."""

    def draw(self):
        super().draw()
        x, y = getattr(self, "_offs_x", 0), getattr(self, "_offs_y", 0)
        self.canv.setStrokeColor(LINE)
        self.canv.setLineWidth(0.6)
        self.canv.rect(x, y, self.drawWidth, self.drawHeight, stroke=1, fill=0)


IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
IMG_BASE = [ROOT / "docs"]      # image paths are relative to this folder
IMG_MAX_H = [120 * mm]          # tallest a single image may be
SECTION_BREAK = [None]          # None: every "## N." section starts a new page; else min space needed
STEP_BREAK = [None]             # min space needed before a "### Step" heading (None: no break)


def image_row(images, width):
    """One image (landscape: full width), or several side by side, each with a caption."""
    from PIL import Image as PILImage
    n = len(images)
    gap = 4 * mm
    cell_w = (width - gap * (n - 1)) / n
    max_h = IMG_MAX_H[0] if n == 1 else IMG_MAX_H[0] * 1.15
    pics, caps = [], []
    for caption, path in images:
        f = IMG_BASE[0] / path
        w_px, h_px = PILImage.open(f).size
        w = cell_w if (n > 1 or w_px >= h_px) else min(cell_w, 95 * mm)
        h = w * h_px / w_px
        if h > max_h:
            h = max_h
            w = h * w_px / h_px
        pics.append(FramedImage(str(f), width=w, height=h))
        caps.append(Paragraph(inline(caption), ST["caption"]))
    widths = [cell_w + (gap if k < n - 1 else 0) for k in range(n)]
    t = Table([pics, caps], colWidths=widths)
    style = [
        ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, 0), "BOTTOM"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]
    for k in range(n - 1):
        style.append(("RIGHTPADDING", (k, 0), (k, -1), gap))
    t.setStyle(TableStyle(style))
    return KeepTogether([Spacer(1, 3), t, Spacer(1, 8)])


def callout(paras, width):
    """A '> ' blockquote: tinted box with a coloured bar on the left."""
    body = [Paragraph(inline(p), ST["quote"]) for p in paras]
    t = Table([[body]], colWidths=[width])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FFF8E1")),
        ("LINEBEFORE", (0, 0), (0, -1), 3, BANANA),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def parse(md, width):
    story = []
    lines = md.splitlines()
    i = 0
    first_h1 = True
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            buf = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            story.append(Preformatted("\n".join(buf), ST["code"]))
            i += 1
            continue
        if s.startswith("!["):
            story.append(image_row(IMG_RE.findall(s), width))
            i += 1
            continue
        if s.startswith(">"):
            paras, buf = [], []
            while i < len(lines) and lines[i].strip().startswith(">"):
                t = lines[i].strip()[1:].strip()
                if t:
                    buf.append(t)
                elif buf:
                    paras.append(" ".join(buf))
                    buf = []
                i += 1
            if buf:
                paras.append(" ".join(buf))
            story.append(callout(paras, width))
            story.append(Spacer(1, 6))
            continue
        if s.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            story.append(table(rows, width))
            story.append(Spacer(1, 8))
            continue
        if s.startswith("# "):
            if first_h1:
                first_h1 = False
                story.append(Paragraph(inline(s[2:]), ST["title"]))
            else:
                story.append(Paragraph(inline(s[2:]), ST["h2"]))
        elif s.startswith("## "):
            title = s[3:]
            if story and re.match(r"\d+\.", title) and not title.startswith("1."):
                story.append(CondPageBreak(SECTION_BREAK[0]) if SECTION_BREAK[0] else PageBreak())
            story.append(Paragraph(inline(title), ST["h2"]))
        elif s.startswith("### "):
            if STEP_BREAK[0] and s[4:].startswith("Step"):
                story.append(CondPageBreak(STEP_BREAK[0]))
            story.append(Paragraph(inline(s[4:]), ST["h3"]))
        elif re.match(r"^[*-] ", s) or re.match(r"^\d+\. ", s):
            if re.match(r"^[*-] ", s):
                bullet, rest = "•", s[2:]
            else:
                bullet, rest = s.split(" ", 1)
            # Continuation lines of the same item are indented in the source.
            while (i + 1 < len(lines) and lines[i + 1].startswith("  ") and lines[i + 1].strip()
                   and not re.match(r"^([*-] |\d+\. )", lines[i + 1].strip())):
                i += 1
                rest += " " + lines[i].strip()
            story.append(Paragraph(inline(rest), ST["li"], bulletText=bullet))
        elif s in ("---", ""):
            if s == "---":
                story.append(Spacer(1, 4))
        else:
            # Join wrapped paragraph lines.
            buf = [s]
            while i + 1 < len(lines) and lines[i + 1].strip() and not re.match(
                    r"^(#|\||```|[*-] |\d+\. |---)", lines[i + 1].strip()):
                i += 1
                buf.append(lines[i].strip())
            text = " ".join(buf)
            story.append(Paragraph(inline(text), ST["where"] if text.startswith("**Where:**") else ST["p"]))
        i += 1
    return story


def _page(canvas, doc):
    canvas.saveState()
    w, h = landscape(A4)
    canvas.setFillColor(BRAND)
    canvas.rect(0, h - 6, w, 6, stroke=0, fill=1)
    canvas.setFont(BODY, 8)
    canvas.setFillColor(MUTED)
    canvas.drawString(15 * mm, 8 * mm, "Funkey Monkey · Test Plan · https://funkeymonkey.idyllictechnology.com")
    canvas.drawRightString(w - 15 * mm, 8 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _cover(canvas, doc):
    _page(canvas, doc)


def main():
    md = SRC.read_text(encoding="utf-8")
    page_w, _ = landscape(A4)
    width = page_w - 30 * mm
    doc = SimpleDocTemplate(str(OUT), pagesize=landscape(A4), leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=14 * mm, bottomMargin=16 * mm, title="Funkey Monkey — Test Plan",
                            author="Funkey Monkey", subject="Test plan for the Funkey Monkey demo build")
    story = []
    if LOGO.exists():
        img = Image(str(LOGO), width=62 * mm, height=62 * mm * 300 / 812)
        img.hAlign = "LEFT"
        story += [img, Spacer(1, 10)]
    story += parse(md, width)
    doc.build(story, onFirstPage=_cover, onLaterPages=_page)
    print(f"Wrote {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
