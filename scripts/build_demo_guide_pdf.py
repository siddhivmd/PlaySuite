"""Builds docs/FUNKEY_MONKEY_DEMO_GUIDE.pdf from docs/FUNKEY_MONKEY_DEMO_GUIDE.md.

    python scripts/build_demo_guide_pdf.py

Same Markdown converter as the test plan (build_test_plan_pdf.py), on portrait
A4, with the step-by-step screenshots from docs/demo-guide/.
"""
import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import Image, SimpleDocTemplate, Spacer

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_test_plan_pdf as md  # noqa: E402

SRC = md.ROOT / "docs" / "FUNKEY_MONKEY_DEMO_GUIDE.md"
OUT = md.ROOT / "docs" / "FUNKEY_MONKEY_DEMO_GUIDE.pdf"


def _page(canvas, doc):
    canvas.saveState()
    w, h = A4
    canvas.setFillColor(md.BRAND)
    canvas.rect(0, h - 6, w, 6, stroke=0, fill=1)
    canvas.setFont(md.BODY, 8)
    canvas.setFillColor(md.MUTED)
    canvas.drawString(15 * mm, 8 * mm, "Funkey Monkey · Demo Guide · https://funkeymonkey.idyllictechnology.com")
    canvas.drawRightString(w - 15 * mm, 8 * mm, f"Page {doc.page}")
    canvas.restoreState()


def main():
    width = A4[0] - 30 * mm
    md.IMG_BASE[0] = md.ROOT / "docs"
    md.IMG_MAX_H[0] = 112 * mm
    md.SECTION_BREAK[0] = 170 * mm   # a new part starts on a fresh page unless there's plenty of room
    md.STEP_BREAK[0] = 175 * mm      # keep a step's instructions, screenshot and talking point together
    doc = SimpleDocTemplate(str(OUT), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=14 * mm, bottomMargin=16 * mm, title="Funkey Monkey — Demo Guide",
                            author="Funkey Monkey", subject="Step-by-step client demo of the Funkey Monkey system")
    story = []
    if md.LOGO.exists():
        img = Image(str(md.LOGO), width=62 * mm, height=62 * mm * 300 / 812)
        img.hAlign = "LEFT"
        story += [img, Spacer(1, 10)]
    story += md.parse(SRC.read_text(encoding="utf-8"), width)
    doc.build(story, onFirstPage=_page, onLaterPages=_page)
    print(f"Wrote {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    sys.exit(main())
