"""Detect layout defects and score them.

Design choices
--------------
* Compare *ink*, not boxes. Each text element is laid out into line rectangles
  (textlayout.py). Two text boxes whose empty areas overlap are fine; two lines of text that
  overlap are not.
* Every issue carries a severity in [0, 1]. The agent optimises the sum of severities, so the
  scores must be comparable across issue types: "how much does this hurt a reader?"
      severity = base[kind] x role_weight x f(overlap fraction)
  The weights are hand-set priors today. With labelled reviewer data they are exactly the
  thing to fit (that's the link to the OnBrand-Bench proposal).
* Encode design intent so we don't flag it: text placed fully inside a filled shape that is
  drawn underneath it (a callout, a label on a coloured bar) is a container, not an overlap.
* Readability is an issue type too (font below a floor). That way the agent's own fixes are
  checked by the same detector: shrinking a title to 6pt "fixes" the overlap but is penalised.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .geometry import Rect
from .model import Element, Kind, Role, Slide
from .textlayout import TextLayout, layout_text


class IssueKind(str, Enum):
    TEXT_OVERLAP = "text_overlap"            # text ink over other text ink
    TEXT_OBJECT_OVERLAP = "text_object_overlap"  # text ink over a picture/chart/table/shape
    TEXT_OVERFLOW = "text_overflow"          # text spills out of its own box
    OFF_SLIDE = "off_slide"                  # anything (box or ink) beyond the slide edge
    FONT_TOO_SMALL = "font_too_small"        # readability floor


BASE = {
    IssueKind.TEXT_OVERLAP: 1.0,
    IssueKind.TEXT_OBJECT_OVERLAP: 0.8,
    IssueKind.OFF_SLIDE: 0.7,
    IssueKind.TEXT_OVERFLOW: 0.4,   # overflow alone may be invisible; it's often the *cause*
    IssueKind.FONT_TOO_SMALL: 0.5,
}
ROLE_WEIGHT = {Role.TITLE: 1.0, Role.BODY: 0.9, Role.CAPTION: 0.7, Role.LOGO: 0.8,
               Role.FOOTER: 0.6, Role.OTHER: 0.7}
# Brand type-scale tolerance: how far below its authored size text may be shrunk. Shrinking a
# title from 44 to 28pt is normal; shrinking body text by 30% breaks the deck's visual rhythm.
MAX_SHRINK = {Role.TITLE: 0.6, Role.BODY: 0.85, Role.CAPTION: 0.9, Role.FOOTER: 1.0,
              Role.LOGO: 1.0, Role.OTHER: 0.85}
MIN_FONT_PT = {Role.TITLE: 20.0, Role.BODY: 12.0, Role.CAPTION: 9.0, Role.FOOTER: 8.0,
               Role.LOGO: 8.0, Role.OTHER: 10.0}


@dataclass
class Issue:
    kind: IssueKind
    element_ids: tuple[int, ...]
    severity: float
    region: Rect
    message: str
    metrics: dict = field(default_factory=dict)

    def key(self) -> tuple:
        return (self.kind, tuple(sorted(self.element_ids)))


@dataclass
class Report:
    slide_index: int
    issues: list[Issue]
    layouts: dict[int, TextLayout]

    @property
    def score(self) -> float:
        return sum(i.severity for i in self.issues)


def _ink_rects(lay: TextLayout) -> list[Rect]:
    return [ln.rect for ln in lay.lines]


def _ink_overlap(a: list[Rect], b: list[Rect]) -> tuple[float, Rect | None]:
    area, region = 0.0, None
    for ra in a:
        for rb in b:
            inter = ra.intersection(rb)
            if inter:
                area += inter.area
                region = inter if region is None else region.union(inter)
    return area, region


def _visual_extent(el: Element, lay: TextLayout | None) -> Rect:
    if lay is not None and lay.content is not None:
        return lay.frame.union(lay.content)
    return el.rect


def _is_container(obj: Element, text_el: Element) -> bool:
    """A filled shape drawn below the text that fully contains its box = intentional backdrop."""
    return (obj.kind in (Kind.SHAPE, Kind.TEXT) and obj.filled and obj.z < text_el.z
            and obj.rect.contains(text_el.rect, tol=2.0))


def detect(slide: Slide) -> Report:
    layouts = {e.id: layout_text(e) for e in slide.elements if e.has_text}
    issues: list[Issue] = []
    bounds = slide.bounds

    # 1. per-element checks -------------------------------------------------------------
    for el in slide.elements:
        lay = layouts.get(el.id)
        w = ROLE_WEIGHT[el.role]

        if lay is not None and lay.overflows and lay.content is not None:
            spill = lay.content.area_outside(lay.frame)
            frac = min(1.0, spill / max(lay.content.area, 1.0))
            sev = BASE[IssueKind.TEXT_OVERFLOW] * w * (0.3 + 0.7 * frac)
            issues.append(Issue(IssueKind.TEXT_OVERFLOW, (el.id,), sev, lay.content,
                                f"'{el.name}' text needs {lay.needed_height:.0f}pt, box has {lay.inner.h:.0f}pt",
                                {"needed_h": lay.needed_height, "available_h": lay.inner.h,
                                 "spill_fraction": frac}))

        ext = _visual_extent(el, lay)
        outside = ext.area_outside(bounds)
        if outside > 1.0:
            frac = min(1.0, outside / max(ext.area, 1.0))
            issues.append(Issue(IssueKind.OFF_SLIDE, (el.id,),
                                BASE[IssueKind.OFF_SLIDE] * w * (0.3 + 0.7 * frac), ext,
                                f"'{el.name}' is {frac:.0%} outside the slide", {"outside_fraction": frac}))

        if lay is not None:
            smallest = min(p.size_pt for p in el.paragraphs if p.text.strip())
            floor = MIN_FONT_PT[el.role]
            if smallest < floor - 0.01:
                gap = (floor - smallest) / floor
                issues.append(Issue(IssueKind.FONT_TOO_SMALL, (el.id,),
                                    BASE[IssueKind.FONT_TOO_SMALL] * (0.3 + 0.7 * min(1.0, gap * 3)),
                                    el.rect, f"'{el.name}' uses {smallest:.1f}pt (< {floor:.0f}pt)",
                                    {"size": smallest, "floor": floor}))

    # 2. pairwise checks (O(n^2) is fine for < 100 shapes; use an R-tree beyond that) ----------
    els = slide.elements
    for i, a in enumerate(els):
        for b in els[i + 1:]:
            la, lb = layouts.get(a.id), layouts.get(b.id)
            if la is None and lb is None:
                continue  # object/object overlap is a layout choice, not a text defect
            w = max(ROLE_WEIGHT[a.role], ROLE_WEIGHT[b.role])

            if la is not None and lb is not None:
                if _is_container(a, b) or _is_container(b, a):
                    continue
                ia, ib = _ink_rects(la), _ink_rects(lb)
                area, region = _ink_overlap(ia, ib)
                if region is None:
                    continue
                frac = area / max(min(sum(r.area for r in ia), sum(r.area for r in ib)), 1.0)
                sev = BASE[IssueKind.TEXT_OVERLAP] * w * (0.5 + 0.5 * min(1.0, frac * 4))
                issues.append(Issue(IssueKind.TEXT_OVERLAP, (a.id, b.id), sev, region,
                                    f"text of '{a.name}' collides with text of '{b.name}'",
                                    {"overlap_fraction": frac}))
            else:
                text_el, obj = (a, b) if la is not None else (b, a)
                lay = la if la is not None else lb
                if _is_container(obj, text_el):
                    continue
                if obj.kind == Kind.SHAPE and not obj.filled:
                    continue  # outline-only decorations (lines, frames)
                area, region = _ink_overlap(_ink_rects(lay), [obj.rect])
                if region is None:
                    continue
                ink_area = sum(r.area for r in _ink_rects(lay))
                frac = area / max(ink_area, 1.0)
                sev = BASE[IssueKind.TEXT_OBJECT_OVERLAP] * w * (0.4 + 0.6 * min(1.0, frac * 4))
                issues.append(Issue(IssueKind.TEXT_OBJECT_OVERLAP, (text_el.id, obj.id), sev, region,
                                    f"text of '{text_el.name}' runs over {obj.kind.value} '{obj.name}'",
                                    {"overlap_fraction": frac}))

    for iss in issues:
        iss.severity = round(min(1.0, iss.severity), 3)
    issues.sort(key=lambda x: -x.severity)
    return Report(slide.index, issues, layouts)
