"""Draw the slide model (what *we think* the slide looks like) with issues overlaid.

This is a debugging view, not a faithful renderer: pictures and charts are drawn as labelled
boxes, text is drawn from our own line layout. If this picture disagrees with PowerPoint /
LibreOffice, the text-layout estimate is wrong, which is exactly what you want to see.
For ground truth, `render_with_libreoffice` converts the real .pptx.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile

from PIL import Image, ImageDraw

from .detect import IssueKind, Report, detect
from .model import Kind, Slide
from .textlayout import get_font

SCALE = 1.5  # px per pt
COLORS = {IssueKind.TEXT_OVERLAP: (220, 30, 30), IssueKind.TEXT_OBJECT_OVERLAP: (235, 110, 0),
          IssueKind.TEXT_OVERFLOW: (180, 0, 180), IssueKind.OFF_SLIDE: (0, 90, 220),
          IssueKind.FONT_TOO_SMALL: (0, 150, 120)}
PAD = 40  # px of canvas around the slide so off-slide content stays visible


def _xy(x, y):
    return (PAD + x * SCALE, PAD + y * SCALE)


def render_slide(slide: Slide, report: Report | None = None, title: str | None = None) -> Image.Image:
    report = report or detect(slide)
    W, H = int(slide.width * SCALE + 2 * PAD), int(slide.height * SCALE + 2 * PAD + 30)
    img = Image.new("RGB", (W, H), (236, 236, 236))
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([_xy(0, 0), _xy(slide.width, slide.height)], fill="white", outline=(90, 90, 90), width=2)

    for el in sorted(slide.elements, key=lambda e: e.z):
        x0, y0 = _xy(el.rect.x, el.rect.y)
        x1, y1 = _xy(el.rect.right, el.rect.bottom)
        if el.kind in (Kind.PICTURE, Kind.CHART, Kind.TABLE):
            d.rectangle([x0, y0, x1, y1], fill=(205, 210, 220), outline=(120, 120, 140), width=2)
            d.text((x0 + 6, y0 + 4), f"{el.kind.value}: {el.name}", fill=(70, 70, 90),
                   font=get_font("Liberation Sans", 1.1))
        elif el.kind == Kind.SHAPE or el.filled:
            d.rectangle([x0, y0, x1, y1], fill=(225, 232, 245) if el.filled else None,
                        outline=(160, 170, 190))
        if el.has_text:
            d.rectangle([x0, y0, x1, y1], outline=(150, 150, 150, 160), width=1)
            for ln in report.layouts[el.id].lines:
                p = el.paragraphs[ln.paragraph]
                f = get_font(p.font, p.size_pt * SCALE / 10, p.bold)
                lx, ly = _xy(ln.rect.x, ln.rect.y)
                d.text((lx, ly + (ln.rect.h - p.size_pt) * SCALE * 0.5), ln.text, fill=(25, 25, 25), font=f)
                if p.bullet and ln.rect.x > el.rect.x and ln is next(
                        l2 for l2 in report.layouts[el.id].lines if l2.paragraph == ln.paragraph):
                    d.text((lx - p.size_pt * SCALE * 0.9, ly + (ln.rect.h - p.size_pt) * SCALE * 0.5), "•",
                           fill=(25, 25, 25), font=f)
        if el.locked:
            d.text((x1 - 14, y0 + 2), "L", fill=(120, 0, 0), font=get_font("Liberation Sans", 1.0, True))

    label_font = get_font("Liberation Sans", 1.2, True)
    for n, iss in enumerate(report.issues, 1):
        c = COLORS[iss.kind]
        r = iss.region
        d.rectangle([_xy(r.x, r.y), _xy(r.right, r.bottom)], fill=(*c, 50), outline=(*c, 255), width=3)
        bx, by = _xy(r.right, r.y)
        d.ellipse([bx - 11, by - 11, bx + 11, by + 11], fill=(*c, 255))
        d.text((bx - 4 - (3 if n > 9 else 0), by - 8), str(n), fill="white", font=label_font)

    cap = title or f"slide {slide.index + 1}"
    cap += f"   |   issues: {len(report.issues)}   severity: {report.score:.2f}"
    d.text((PAD, H - 34), cap, fill=(30, 30, 30), font=get_font("Liberation Sans", 1.4, True))
    return img


def side_by_side(before: Image.Image, after: Image.Image) -> Image.Image:
    out = Image.new("RGB", (before.width + after.width + 20, max(before.height, after.height)), (255, 255, 255))
    out.paste(before, (0, 0))
    out.paste(after, (before.width + 20, 0))
    return out


def render_with_libreoffice(pptx_path: str, out_dir: str, dpi: int = 80) -> list[str]:
    """Ground-truth render via LibreOffice (headless) + pdftoppm. Returns PNG paths."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice or not shutil.which("pdftoppm"):
        raise RuntimeError("needs LibreOffice (soffice) and poppler (pdftoppm) on PATH")
    os.makedirs(out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, pptx_path],
                       check=True, capture_output=True, timeout=180)
        pdf = os.path.join(tmp, os.path.splitext(os.path.basename(pptx_path))[0] + ".pdf")
        stem = os.path.join(out_dir, os.path.splitext(os.path.basename(pptx_path))[0])
        subprocess.run(["pdftoppm", "-png", "-r", str(dpi), pdf, stem], check=True, timeout=180)
    return sorted(glob.glob(stem + "-*.png"))
