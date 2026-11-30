"""Estimate where text actually lands on a slide.

The key idea: a shape's box is NOT where its text is. Text boxes are often much larger than
their text (so box-vs-box overlap gives false positives), and text can spill out of its box
(so box-vs-box misses real overlaps). We therefore lay the text out ourselves:

  1. resolve a real font file for the family (Calibri -> metric-compatible Carlito, etc.)
  2. greedy word-wrap each paragraph into the box's inner width (box minus insets)
  3. stack lines with PowerPoint-like single spacing (~1.2 em) and apply the vertical anchor
  4. return one rectangle per *line*, sized to the measured ink width

Detection then compares line rectangles ("ink"), not shape boxes.

Known approximations (all deliberately visible here, and calibratable against a real renderer):
  * line height = 1.2 x font size, no paragraph spacing, no kerning/ligatures
  * alignment: left/center/right (justified treated as left)
  * bullets add a fixed hanging indent; mixed-size runs use the paragraph's largest size
  * no hyphenation; an unbreakable word wider than the box overflows to the right
"""
from __future__ import annotations

import functools
import os
import shutil
import subprocess
from dataclasses import dataclass

from PIL import ImageFont

from .geometry import Rect, union_all
from .model import Element

LINE_SPACING = 1.2          # PowerPoint "single" spacing is ~1.2 em for most Latin fonts
BULLET_INDENT_EM = 1.1      # hanging indent for bulleted paragraphs
LEVEL_INDENT_PT = 22.0      # extra indent per outline level

# Metric-compatible substitutes so measurements match Office fonts closely.
FONT_ALIASES = {
    "calibri": ["Carlito", "Calibri"],
    "arial": ["Liberation Sans", "Arial", "Helvetica"],
    "helvetica": ["Liberation Sans", "Helvetica", "Arial"],
    "times new roman": ["Liberation Serif", "Times New Roman"],
    "cambria": ["Caladea", "Cambria"],
}
SEARCH_DIRS = ["/usr/share/fonts", "/Library/Fonts", "/System/Library/Fonts",
               os.path.expanduser("~/Library/Fonts"), "C:/Windows/Fonts"]


@functools.lru_cache(maxsize=None)
def _font_path(family: str, bold: bool) -> str | None:
    candidates = FONT_ALIASES.get(family.lower(), [family])
    if shutil.which("fc-match"):
        for cand in candidates:
            pattern = f"{cand}:bold" if bold else cand
            try:
                out = subprocess.run(["fc-match", "-f", "%{file}", pattern],
                                     capture_output=True, text=True, timeout=5).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                out = ""
            if out and os.path.exists(out):
                return out
    # No fontconfig (e.g. plain macOS): look for a file whose name matches the family.
    wanted = [c.lower().replace(" ", "") for c in candidates]
    for d in SEARCH_DIRS:
        for root, _, files in os.walk(d) if os.path.isdir(d) else []:
            for f in files:
                stem = os.path.splitext(f)[0].lower().replace(" ", "").replace("-", "")
                if f.lower().endswith((".ttf", ".otf", ".ttc")) and any(stem.startswith(w) for w in wanted):
                    if bold == ("bold" in stem):
                        return os.path.join(root, f)
    return None


@functools.lru_cache(maxsize=4096)
def get_font(family: str, size_pt: float, bold: bool = False):
    """A PIL font at `size_pt`. We measure at 1 px == 1 pt, so lengths come back in points.

    We load at 10x and divide, because PIL rounds sizes to whole pixels.
    """
    path = _font_path(family, bold)
    try:
        if path:
            return ImageFont.truetype(path, max(1, round(size_pt * 10)))
        return ImageFont.load_default(size=max(1, round(size_pt * 10)))
    except Exception:  # noqa: BLE001 - very old Pillow without FreeType
        return None


def text_width(text: str, family: str, size_pt: float, bold: bool = False) -> float:
    font = get_font(family, size_pt, bold)
    if font is None:  # crude fallback: average Latin glyph ~0.5 em
        return 0.5 * size_pt * len(text)
    return font.getlength(text) / 10.0


@dataclass
class Line:
    text: str
    rect: Rect          # slide coordinates, width = measured ink width
    paragraph: int
    size_pt: float


@dataclass
class TextLayout:
    lines: list[Line]
    frame: Rect          # the box the text is laid out in (grown if autofit == shape)
    inner: Rect          # frame minus insets
    content: Rect | None  # union of line rects
    needed_height: float

    @property
    def overflow_bottom(self) -> float:
        return 0.0 if self.content is None else max(0.0, self.content.bottom - self.frame.bottom)

    @property
    def overflow_top(self) -> float:
        return 0.0 if self.content is None else max(0.0, self.frame.y - self.content.y)

    @property
    def overflow_right(self) -> float:
        return 0.0 if self.content is None else max(0.0, self.content.right - self.frame.right)

    @property
    def overflows(self) -> bool:
        return max(self.overflow_bottom, self.overflow_top, self.overflow_right) > 0.5


def _wrap(text: str, width: float, family: str, size: float, bold: bool) -> list[str]:
    """Greedy word wrap. Optimal (Knuth-Plass) wrapping is not what PowerPoint does either."""
    words = text.split()
    if not words:
        return [""]
    lines, current = [], words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if text_width(trial, family, size, bold) <= width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def layout_text(el: Element) -> TextLayout:
    l, t, r, b = el.insets
    frame = el.rect
    inner = frame.inset(l, t, r, b)
    placed: list[tuple[str, float, float, float, int]] = []  # text, x, width, size, para
    total_h = 0.0

    for pi, p in enumerate(el.paragraphs):
        indent = p.level * LEVEL_INDENT_PT + (BULLET_INDENT_EM * p.size_pt if p.bullet else 0.0)
        avail = max(inner.w - indent, 1.0)
        rows = _wrap(p.text, avail, p.font, p.size_pt, p.bold) if el.wrap else [p.text]
        for row in rows:
            w = text_width(row, p.font, p.size_pt, p.bold)
            x = inner.x + indent
            if p.align == "center":
                x += (avail - w) / 2
            elif p.align == "right":
                x += avail - w
            placed.append((row, x, w, p.size_pt, pi))
            total_h += p.size_pt * LINE_SPACING

    # autofit="shape": PowerPoint grows the box to fit the text (downwards).
    if el.autofit == "shape" and total_h > inner.h:
        frame = Rect(frame.x, frame.y, frame.w, total_h + t + b)
        inner = frame.inset(l, t, r, b)

    if el.anchor == "middle":
        y = inner.y + (inner.h - total_h) / 2
    elif el.anchor == "bottom":
        y = inner.bottom - total_h
    else:
        y = inner.y

    lines = []
    for text, x, w, size, pi in placed:
        h = size * LINE_SPACING
        if text.strip():
            lines.append(Line(text, Rect(x, y, w, h), pi, size))
        y += h
    return TextLayout(lines, frame, inner, union_all([ln.rect for ln in lines]), total_h)


def fits(el: Element) -> bool:
    return not layout_text(el).overflows
