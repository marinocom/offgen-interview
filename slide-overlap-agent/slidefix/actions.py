"""Edit actions the agent can take, plus the hard constraints every action must respect.

Actions are small, typed and explainable ("move 'Source' 24pt down"). That matters for three
reasons: the agent can simulate them on a copy of the slide, a human can review the trace, and
an LLM can be asked to emit them as JSON instead of free-form edits.

Each action has a `cost`: a prior on how much it changes the author's design. The agent picks
the action that minimises   remaining severity + cost,  so it prefers the gentlest fix that works.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field

from .detect import MAX_SHRINK, MIN_FONT_PT
from .geometry import Rect
from .model import Element, Role, Slide


@dataclass
class Action:
    element_id: int
    source: str = field(default="rule", kw_only=True)   # "rule" | "llm"
    reason: str = field(default="", kw_only=True)

    def apply(self, slide: Slide) -> list[Slide]:
        """Mutate `slide` in place. Return any new slides created (only SplitSlide does)."""
        raise NotImplementedError

    def cost(self, slide: Slide) -> float:
        raise NotImplementedError

    def describe(self, slide: Slide) -> str:
        raise NotImplementedError

    def to_dict(self) -> dict:
        d = {"type": type(self).__name__, **{k: v for k, v in self.__dict__.items()}}
        if isinstance(d.get("rect"), Rect):
            r = d["rect"]
            d["rect"] = [round(r.x, 1), round(r.y, 1), round(r.w, 1), round(r.h, 1)]
        return d


@dataclass
class SetRect(Action):
    """Move and/or resize a box. Text reflows automatically on re-layout."""
    rect: Rect
    label: str = "move/resize"

    def apply(self, slide):
        slide.get(self.element_id).rect = self.rect
        return []

    def cost(self, slide):
        old = slide.get(self.element_id).rect
        diag = math.hypot(slide.width, slide.height)
        moved = math.hypot(self.rect.x - old.x, self.rect.y - old.y) / diag
        resized = abs(self.rect.area - old.area) / max(old.area, 1.0)
        return 0.02 + 1.5 * moved + 0.15 * resized

    def describe(self, slide):
        el = slide.get(self.element_id)
        return f"{self.label} '{el.name}': {el.rect} -> {self.rect}"


@dataclass
class ScaleText(Action):
    """Multiply every font size in the element (like PowerPoint's shrink-on-overflow)."""
    scale: float

    def apply(self, slide):
        for p in slide.get(self.element_id).paragraphs:
            p.size_pt = round(p.size_pt * self.scale * 2) / 2  # half-point steps
        return []

    def cost(self, slide):
        return 0.03 + 0.8 * abs(1.0 - self.scale)

    def describe(self, slide):
        el = slide.get(self.element_id)
        top = max(p.size_pt for p in el.paragraphs)
        return f"scale text of '{el.name}' x{self.scale:.2f} ({top:.1f}pt -> {round(top * self.scale * 2) / 2:.1f}pt)"


@dataclass
class ReplaceText(Action):
    """Rewrite paragraph texts (shorten). Only the LLM planner proposes this; it is always
    flagged for human review because it changes content, not just layout."""
    texts: list[str]

    def apply(self, slide):
        el = slide.get(self.element_id)
        for p, t in zip(el.paragraphs, self.texts):
            p.text = t
        return []

    def cost(self, slide):
        return 0.12  # cheap in layout terms; the real cost is the human review it triggers

    def describe(self, slide):
        return f"rewrite text of '{slide.get(self.element_id).name}' (needs human review)"


@dataclass
class SplitSlide(Action):
    """Keep the first `keep` paragraphs here; move the rest to a continuation slide that
    repeats the title (+ ' (cont.)') and the locked brand elements (footer, logo)."""
    keep: int

    def apply(self, slide):
        el = slide.get(self.element_id)
        rest = el.paragraphs[self.keep:]
        el.paragraphs = el.paragraphs[: self.keep]
        new = Slide(index=slide.index, width=slide.width, height=slide.height, elements=[],
                    source_index=None, continuation_of=slide.source_index)
        for other in slide.elements:
            if other.id == el.id:
                body = copy.deepcopy(other)
                body.paragraphs = copy.deepcopy(rest)
                new.elements.append(body)
            elif other.role == Role.TITLE:
                t = copy.deepcopy(other)
                if t.paragraphs and not t.paragraphs[0].text.endswith("(cont.)"):
                    t.paragraphs[0].text += " (cont.)"
                new.elements.append(t)
            elif other.role in (Role.FOOTER, Role.LOGO):
                new.elements.append(copy.deepcopy(other))
        return [new]

    def cost(self, slide):
        return 0.45  # adding a slide is a big change to the storyline

    def describe(self, slide):
        el = slide.get(self.element_id)
        return f"split slide: keep {self.keep}/{len(el.paragraphs)} paragraphs of '{el.name}', move rest to new slide"


@dataclass
class Composite(Action):
    steps: list[Action] = field(default_factory=list)

    def apply(self, slide):
        new = []
        for s in self.steps:
            new += s.apply(slide)
        return new

    def cost(self, slide):
        total, probe = 0.0, slide.clone()
        for s in self.steps:
            total += s.cost(probe)
            s.apply(probe)
        return total

    def describe(self, slide):
        probe, parts = slide.clone(), []
        for s in self.steps:
            parts.append(s.describe(probe))
            s.apply(probe)
        return " + ".join(parts)

    def to_dict(self):
        return {"type": "Composite", "source": self.source, "steps": [s.to_dict() for s in self.steps]}


# ------------------------------------------------------------------ hard constraints
SLIDE_MARGIN = 0.0


def _targets(a: Action) -> list[Action]:
    return a.steps if isinstance(a, Composite) else [a]


def violation(slide: Slide, action: Action) -> str | None:
    """Return why an action is forbidden, or None. Checked BEFORE simulation, for rule-based
    and LLM-proposed actions alike: the planner can suggest anything, the guard decides."""
    probe = slide.clone()
    for a in _targets(action):
        try:
            el: Element = probe.get(a.element_id)
        except KeyError:
            return f"unknown element {a.element_id}"
        if not el.editable:
            return f"'{el.name}' is inside a group (not editable in v1)"
        if isinstance(a, SetRect):
            if el.locked:
                return f"'{el.name}' is brand-locked"
            if not probe.bounds.contains(a.rect, tol=1.0):
                return "new box would leave the slide"
            if a.rect.w < 20 or a.rect.h < 8:
                return "box too small"
        if isinstance(a, ScaleText):
            if el.locked:
                return f"'{el.name}' is brand-locked"
            floor = MIN_FONT_PT[el.role]
            if a.scale < 1 and min(p.size_pt for p in el.paragraphs) * a.scale < floor - 0.01:
                return f"font would drop below {floor:.0f}pt"
            if a.scale < 1 and el.base_size_pt and (max(p.size_pt for p in el.paragraphs) * a.scale
                                                    < el.base_size_pt * MAX_SHRINK[el.role] - 0.26):
                return f"shrink budget for {el.role.value} text exceeded"
        if isinstance(a, ReplaceText) and len(a.texts) != len(el.paragraphs):
            return "paragraph count mismatch"
        if isinstance(a, SplitSlide) and not (1 <= a.keep < len(el.paragraphs)):
            return "nothing to split"
        a.apply(probe)
    return None
