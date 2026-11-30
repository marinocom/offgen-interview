"""Build sample decks with known, seeded defects (and a few traps for false positives).

    python samples/make_samples.py            -> samples/broken_deck.pptx

Each slide's notes say what is wrong with it, so you can check the detector against intent.
Slide 2 mirrors Figure 2 of the OnBrand-Bench proposal.
"""
from __future__ import annotations

import os
import sys

from lxml import etree
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
from pptx.oxml.ns import qn
from pptx.util import Pt

HERE = os.path.dirname(os.path.abspath(__file__))
GREY = RGBColor(0x59, 0x59, 0x59)


def logo_png() -> str:
    path = os.path.join(HERE, "assets", "logo.png")
    if not os.path.exists(path):
        img = Image.new("RGB", (400, 120), (50, 50, 50))
        d = ImageDraw.Draw(img)
        try:
            f = ImageFont.truetype("DejaVuSans-Bold.ttf", 56)
        except OSError:
            f = ImageFont.load_default()
        d.text((110, 25), "LOGO", fill="white", font=f)
        img.save(path)
    return path


def textbox(slide, name, x, y, w, h, paras, size=18, bullets=False, anchor=None, fill=None, bold=False):
    tb = slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
    tb.name = name
    tf = tb.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    if anchor:
        tf.vertical_anchor = anchor
    for i, text in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        r = p.add_run()
        r.text = text
        r.font.size = Pt(size)
        r.font.name = "Calibri"
        r.font.bold = bold
        if bullets:
            pPr = p._p.get_or_add_pPr()
            pPr.set("marL", str(int(Pt(size * 1.1))))
            pPr.set("indent", str(-int(Pt(size * 1.1))))
            bu = etree.SubElement(pPr, qn("a:buChar"))
            bu.set("char", "•")
    if fill:
        tb.fill.solid()
        tb.fill.fore_color.rgb = fill
    return tb


def lock(shape):
    """Offgen-style locked element: <a:spLocks noMove="1" noResize="1"/>."""
    tag = "p:cNvPicPr" if shape.shape_type == 13 else "p:cNvSpPr"
    nv = shape._element.find(".//" + qn(tag))
    locks = etree.SubElement(nv, qn("a:picLocks" if tag == "p:cNvPicPr" else "a:spLocks"))
    locks.set("noMove", "1")
    locks.set("noResize", "1")


def chart(slide, x, y, w, h, name="Revenue chart"):
    data = CategoryChartData()
    data.categories = ["2024", "2025", "2026", "2027"]
    data.add_series("Revenue", (4.1, 6.3, 5.2, 9.8))
    gf = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(x), Pt(y), Pt(w), Pt(h), data)
    gf.name = name
    gf.chart.has_legend = False
    return gf


def title(slide, text, x=40, y=28, w=880, h=64):
    t = slide.shapes.title          # placeholder: size inherited from the master (44pt)
    t.text = text
    t.left, t.top, t.width, t.height = Pt(x), Pt(y), Pt(w), Pt(h)
    return t


def brand(slide, logo_x=820, logo_y=488, lock_logo=True, lock_footer=True):
    f = textbox(slide, "Footer", 40, 498, 300, 22, ["Confidential  |  Client Co."], size=11)
    if lock_footer:
        lock(f)
    pic = slide.shapes.add_picture(logo_png(), Pt(logo_x), Pt(logo_y), Pt(100), Pt(30))
    pic.name = "Logo"
    if lock_logo:
        lock(pic)


def notes(slide, text):
    slide.notes_slide.notes_text_frame.text = text


def build(path):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(960), Pt(540)   # 16:9, 13.33 x 7.5 in
    title_only = prs.slide_layouts[5]
    blank = prs.slide_layouts[6]

    # 1. Clean reference (Figure 2a): must produce ZERO issues.
    s = prs.slides.add_slide(title_only)
    title(s, "Q3 market entry: DACH region")
    textbox(s, "Body", 40, 120, 470, 200, ["Three segments growing above 20%", "Pilot with two banks in Q1",
                                           "Break-even expected in 18 months"], size=20, bullets=True)
    chart(s, 540, 110, 380, 300)
    brand(s)
    notes(s, "Clean reference. Expected: no issues.")

    # 2. Generated slide with seeded defects (Figure 2b).
    s = prs.slides.add_slide(title_only)
    title(s, "Q3 market entry: DACH region")
    textbox(s, "Body", 40, 120, 560, 170, [
        "Three segments growing above 20%", "Pilot with two banks in Q1", "Break-even expected in 18 months",
        "Regulatory review adds 6 to 8 weeks to every market entry plan",
        "Partner shortlist attached in the appendix for review"], size=20, bullets=True)
    chart(s, 540, 110, 380, 300)
    textbox(s, "Source label", 500, 300, 110, 48, ["Source:", "Q2 data"], size=14, fill=RGBColor(0xDD, 0xDD, 0xDD))
    brand(s, logo_x=150, logo_y=494, lock_logo=False)
    notes(s, "Body overflows into the chart; the source label sits on chart and text; logo covers the footer.")

    # 3. Long title (inherited 44pt, centre-anchored) collides with the subtitle.
    s = prs.slides.add_slide(title_only)
    title(s, "Why regulatory timelines, partner availability and pricing pressure make a phased DACH entry the safest option")
    textbox(s, "Subtitle", 40, 100, 880, 30, ["Recommendation for the steering committee, 14 November"], size=18)
    textbox(s, "Body", 40, 150, 880, 300, ["Phase 1: Germany (banks), Q1 2027", "Phase 2: Austria (insurers), Q3 2027",
                                           "Phase 3: Switzerland, subject to FINMA review"], size=20, bullets=True)
    brand(s)
    notes(s, "Title wraps to 3 lines at 44pt, spills out of its box above and below; collides with subtitle.")

    # 4. Too much content: 18 bullets run off the bottom of the slide (needs a split).
    s = prs.slides.add_slide(title_only)
    title(s, "Workstreams and owners")
    textbox(s, "Body", 40, 110, 880, 370, [f"Workstream {i}: {t} (owner: {o})" for i, (t, o) in enumerate(zip([
        "regulatory mapping per country and product line", "partner due diligence and scoring",
        "pricing benchmark against three local incumbents", "IT integration and data residency",
        "sales enablement and pitch material", "legal entity set-up and tax review",
        "hiring plan for the Munich and Vienna teams", "customer pilot design with two banks",
        "marketing launch and event calendar", "risk register and mitigation owners",
        "budget tracking and monthly steering reports", "post-launch review after six months",
        "change management for the client's regional teams", "data protection impact assessment",
        "vendor contract review", "customer support model", "board communication plan", "exit criteria"],
        ["Legal", "M&A", "Pricing", "IT", "Sales", "Finance", "HR", "Product", "Marketing", "Risk", "PMO",
         "Strategy", "HR", "DPO", "Procurement", "Operations", "CEO office", "Strategy"]), 1)],
        size=22, bullets=True)
    brand(s)
    notes(s, "18 workstreams: the body needs far more height than the slide has; shrinking within the brand budget is not enough.")

    # 5. Traps: box overlap without ink overlap, callout on a filled shape, shape with own text.
    s = prs.slides.add_slide(title_only)
    title(s, "Three things to remember")
    textbox(s, "Left note", 40, 130, 600, 120, ["Short note"], size=20)        # box is wide, text is short
    textbox(s, "Right note", 480, 130, 440, 120, ["Second note"], size=20, anchor=MSO_ANCHOR.BOTTOM)
    bar = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(40), Pt(290), Pt(880), Pt(90))
    bar.name = "Callout background"
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(0xE8, 0xEE, 0xF8)
    bar.line.fill.background()
    textbox(s, "Callout text", 60, 305, 840, 60, ["Key takeaway: start with banks, insurers follow in phase 2"], size=22, bold=True)
    pill = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Pt(40), Pt(400), Pt(220), Pt(50))
    pill.name = "Pill"
    pill.text_frame.text = "Decision needed"
    brand(s)
    notes(s, "No real defects. Box-level overlap exists (Left/Right note), but the text does not touch. Expected: no issues.")

    # 6. Translation: German text is ~30% longer and pushes into the takeaway banner.
    s = prs.slides.add_slide(title_only)
    title(s, "Markteintritt DACH: Optionen im Vergleich")
    textbox(s, "Left column", 40, 110, 420, 200, [
        "Option A: Direkter Markteintritt mit eigener Vertriebsorganisation",
        "Höhere Anfangsinvestitionen, aber volle Kontrolle über Preisgestaltung und Kundenbeziehungen",
        "Regulatorische Genehmigung dauert voraussichtlich sechs bis acht Monate",
        "Erfordert lokale Rechtseinheit und zusätzliches Personal"], size=22, bullets=True)
    textbox(s, "Right column", 500, 110, 420, 200, [
        "Option B: Partnerschaft", "Schneller, geringere Marge", "Abhängigkeit vom Partner"], size=22, bullets=True)
    textbox(s, "Takeaway banner", 40, 330, 880, 60, ["Empfehlung: Option A für Deutschland, Option B für Österreich"],
            size=20, bold=True, fill=RGBColor(0xE8, 0xEE, 0xF8), anchor=MSO_ANCHOR.MIDDLE)
    brand(s)
    notes(s, "Left column overflows into the banner (translated text runs longer than its box).")

    # 7. Hard case for the rules: a caption boxed in by chart, logo and footer.
    s = prs.slides.add_slide(title_only)
    title(s, "Market size by segment")
    chart(s, 40, 100, 880, 350, name="Segment chart")
    textbox(s, "Source caption", 40, 456, 480, 20, [
        "Source: internal market sizing model, Q2 2026 refresh, based on structured interviews with 34 regional banks "
        "and insurers in Germany and Austria, desk research and analyst reports; excludes Switzerland and "
        "Liechtenstein pending regulatory review"],
        size=10)
    textbox(s, "Footer", 40, 498, 300, 22, ["Confidential  |  Client Co."], size=11)
    lock(list(s.shapes)[-1])
    pic = s.shapes.add_picture(logo_png(), Pt(530), Pt(456), Pt(100), Pt(30))
    pic.name = "Logo"
    lock(pic)
    textbox(s, "Slide number", 860, 498, 60, 22, ["7"], size=11)
    notes(s, "Caption needs 2 lines; no room to grow, can't shrink below 9pt. Needs shorter wording (LLM planner).")

    prs.save(path)
    return path


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "broken_deck.pptx")
    print("wrote", build(out))
