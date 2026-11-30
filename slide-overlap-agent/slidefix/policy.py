"""Rule-based candidate generation: for each issue, which edits are worth trying?

The policy is deliberately generous: it proposes several plausible fixes and lets the agent's
simulate-and-score step pick. That keeps the rules simple (no need to know in advance which fix
is best) and makes adding a new fixer a one-function change.
"""
from __future__ import annotations

import copy

from .actions import Action, Composite, ScaleText, SetRect, SplitSlide
from .detect import MAX_SHRINK, MIN_FONT_PT, Issue, IssueKind, Report
from .geometry import Rect
from .model import Element, Kind, Role, Slide
from .textlayout import fits, layout_text

GAP = 6.0        # pt of breathing room we leave between elements
MARGIN = 18.0    # pt from the slide edge for repositioned elements


def extent(el: Element, report: Report) -> Rect:
    lay = report.layouts.get(el.id)
    if lay is not None and lay.content is not None:
        return lay.frame.union(lay.content)
    return el.rect


def fit_scale(el: Element) -> float | None:
    """Largest font scale (>= the role's floor) at which the text fits its box."""
    floor = MIN_FONT_PT[el.role] / min(p.size_pt for p in el.paragraphs)
    budget = (el.base_size_pt or 0) * MAX_SHRINK[el.role] / max(p.size_pt for p in el.paragraphs)
    lo = max(floor, budget, 0.3)
    if lo >= 1.0:
        return None
    probe = copy.deepcopy(el)

    def ok(s: float) -> bool:
        for p, orig in zip(probe.paragraphs, el.paragraphs):
            p.size_pt = round(orig.size_pt * s * 2) / 2
        return fits(probe)

    if not ok(lo):
        return None
    hi = 1.0
    for _ in range(12):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ok(mid) else (lo, mid)
    return round(lo - 0.005, 3) if lo < 0.995 else None


def _xoverlap(a: Rect, b: Rect) -> bool:
    return min(a.right, b.right) - max(a.x, b.x) > 1.0


def free_bottom(slide: Slide, el: Element, report: Report) -> float:
    """How far down `el` can grow before hitting something below it (or the slide margin)."""
    limit = slide.height - MARGIN
    for o in slide.elements:
        if o.id == el.id:
            continue
        r = extent(o, report)
        if _xoverlap(r, el.rect) and r.y > el.rect.y + 4:
            limit = min(limit, r.y - GAP)
    return limit


def free_right(slide: Slide, el: Element, report: Report) -> float:
    limit = slide.width - MARGIN
    for o in slide.elements:
        if o.id == el.id:
            continue
        r = extent(o, report)
        if min(r.bottom, el.rect.bottom) - max(r.y, el.rect.y) > 1 and r.x > el.rect.x + 4:
            limit = min(limit, r.x - GAP)
    return limit


# ------------------------------------------------------------------ per-issue proposals
def _fix_overflow(slide, el: Element, report) -> list[Action]:
    out: list[Action] = []
    lay = report.layouts[el.id]
    r = el.rect
    need_h = lay.needed_height + el.insets[1] + el.insets[3] + 2
    # (a) grow the box into free space below
    bottom = free_bottom(slide, el, report)
    if bottom > r.bottom + 1:
        new_h = min(need_h, bottom - r.y)
        out.append(SetRect(el.id, Rect(r.x, r.y, r.w, new_h), label="grow box down",
                           reason="use free space below"))
        if new_h < need_h:  # (b) grow as far as possible, then shrink the rest
            grown = copy.deepcopy(el)
            grown.rect = Rect(r.x, r.y, r.w, new_h)
            s = fit_scale(grown)
            if s:
                out.append(Composite(el.id, steps=[SetRect(el.id, grown.rect, label="grow box down"),
                                                   ScaleText(el.id, s)], reason="grow, then shrink"))
    # (c) if the text is anchored at the bottom/middle and spills upwards, grow upwards
    if lay.overflow_top > 0.5:
        top = max(MARGIN, r.y - lay.overflow_top - 2)
        out.append(SetRect(el.id, Rect(r.x, top, r.w, r.bottom - top), label="grow box up"))
    # (d) widen into free space to the right (fewer wrapped lines)
    right = free_right(slide, el, report)
    if right > r.right + 10:
        out.append(SetRect(el.id, Rect(r.x, r.y, right - r.x, r.h), label="widen box"))
    # (e) shrink text to fit (bounded by the readability floor)
    s = fit_scale(el)
    if s:
        out.append(ScaleText(el.id, s, reason="shrink to fit"))
    # (f) last resort for long bodies: split onto a continuation slide
    if el.role == Role.BODY and len(el.paragraphs) >= 4:
        probe = copy.deepcopy(el)
        keep = len(el.paragraphs) - 1
        while keep > 1:
            probe.paragraphs = el.paragraphs[:keep]
            if fits(probe):
                break
            keep -= 1
        # Prefer a balanced split (9 + 9 reads better than 13 + 5) when both halves fit.
        half = (len(el.paragraphs) + 1) // 2
        out.append(SplitSlide(el.id, keep=min(keep, half), reason="content does not fit one slide"))
    return out


def _separate(slide, mover: Element, other: Element, report) -> list[Action]:
    """Translate `mover` so its visual extent clears `other` (4 directions), staying on-slide."""
    out = []
    em, eo = extent(mover, report), extent(other, report)
    dx_off = mover.rect.x - em.x   # offset between box and ink extent
    dy_off = mover.rect.y - em.y
    r = mover.rect
    targets = {
        "move up": (r.x, eo.y - GAP - em.h + dy_off),
        "move down": (r.x, eo.bottom + GAP + dy_off),
        "move left": (eo.x - GAP - em.w + dx_off, r.y),
        "move right": (eo.right + GAP + dx_off, r.y),
    }
    for label, (x, y) in targets.items():
        nr = Rect(x, y, r.w, r.h)
        if slide.bounds.contains(nr, tol=0.5):
            out.append(SetRect(mover.id, nr, label=label, reason=f"clear '{other.name}'"))
    return out


def _shrink_away(slide, text_el: Element, other: Element, report) -> list[Action]:
    """Narrow or shorten a text box so it ends before `other`, then fit the text into it."""
    out = []
    r, eo = text_el.rect, extent(other, report)
    boxes = []
    if eo.x > r.x + 40:
        boxes.append(("narrow box", Rect(r.x, r.y, eo.x - GAP - r.x, r.h)))
    if eo.y > r.y + 20:
        boxes.append(("shorten box", Rect(r.x, r.y, r.w, eo.y - GAP - r.y)))
    for label, nr in boxes:
        if nr.w < 40 or nr.h < 12:
            continue
        probe = copy.deepcopy(text_el)
        probe.rect = nr
        step = SetRect(text_el.id, nr, label=label, reason=f"stay clear of '{other.name}'")
        if fits(probe):
            out.append(step)
        else:
            s = fit_scale(probe)
            if s:
                out.append(Composite(text_el.id, steps=[step, ScaleText(text_el.id, s)],
                                     reason=f"{label}, then fit text"))
            else:
                out.append(step)  # leaves an overflow the next step can split/handle
    return out


def _fix_overlap(slide, issue: Issue, report) -> list[Action]:
    a, b = (slide.get(i) for i in issue.element_ids)
    out: list[Action] = []
    for el in (a, b):  # if a box overflows, the overflow is usually the root cause
        lay = report.layouts.get(el.id)
        if lay is not None and lay.overflows:
            out += _fix_overflow(slide, el, report)
    for mover, other in ((a, b), (b, a)):
        out += _separate(slide, mover, other, report)
        if mover.has_text:
            out += _shrink_away(slide, mover, other, report)
    return out


def _fix_off_slide(slide, el: Element, report) -> list[Action]:
    e = extent(el, report)
    r = el.rect
    dx = (MARGIN - e.x) if e.x < 0 else (slide.width - MARGIN - e.right) if e.right > slide.width else 0
    dy = (MARGIN - e.y) if e.y < 0 else (slide.height - MARGIN - e.bottom) if e.bottom > slide.height else 0
    out: list[Action] = []
    nr = r.translate(dx, dy)
    if slide.bounds.contains(nr, tol=0.5):
        out.append(SetRect(el.id, nr, label="move onto slide"))
    if el.has_text:
        lay = report.layouts[el.id]
        if lay.overflows:
            out += _fix_overflow(slide, el, report)
    return out


def _fix_small_font(slide, el: Element) -> list[Action]:
    floor = MIN_FONT_PT[el.role]
    smallest = min(p.size_pt for p in el.paragraphs)
    return [ScaleText(el.id, round(floor / smallest + 0.005, 3), reason="restore readable size")]


def propose(slide: Slide, issue: Issue, report: Report) -> list[Action]:
    if issue.kind == IssueKind.TEXT_OVERFLOW:
        return _fix_overflow(slide, slide.get(issue.element_ids[0]), report)
    if issue.kind in (IssueKind.TEXT_OVERLAP, IssueKind.TEXT_OBJECT_OVERLAP):
        return _fix_overlap(slide, issue, report)
    if issue.kind == IssueKind.OFF_SLIDE:
        return _fix_off_slide(slide, slide.get(issue.element_ids[0]), report)
    if issue.kind == IssueKind.FONT_TOO_SMALL:
        return _fix_small_font(slide, slide.get(issue.element_ids[0]))
    return []
