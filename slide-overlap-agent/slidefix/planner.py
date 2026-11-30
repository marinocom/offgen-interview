"""Optional LLM planner for the cases the rules can't solve.

When to call it: only when no rule-based candidate improves the slide (the agent escalates).
Typical cases: the only real fix is to *shorten the wording*, or to re-arrange several
elements at once.

How it's constrained:
  * the model sees a compact JSON description of the slide (ids, roles, boxes, font sizes,
    locked flags, measured text heights) plus the detector's issues, not a screenshot. (A
    rendered image could be added as a second input for visual judgement.)
  * it must answer in a JSON schema of the same typed actions the rules use
    (structured outputs), so its output can be validated, guarded and simulated like any
    other candidate. If it proposes something illegal or useless, the agent just drops it.
"""
from __future__ import annotations

import json
import os

from .actions import Action, Composite, ReplaceText, ScaleText, SetRect, SplitSlide
from .detect import MIN_FONT_PT, Report
from .geometry import Rect
from .model import Slide

MODEL = os.environ.get("SLIDEFIX_MODEL", "claude-opus-5-5")

SYSTEM = """You fix layout defects on presentation slides produced by an AI deck generator.
You get the slide as JSON (units: points; origin top-left) and the defects a deterministic
checker found. Propose up to 3 alternative fixes. Each fix is a list of edit actions applied in order.
Rules: never touch elements with "locked": true. Keep fonts at or above "min_font_pt".
Prefer the smallest change that removes the defects. Only rewrite text when layout edits
cannot work, and then keep the meaning, numbers and named entities exactly. Every proposal
is re-checked by the deterministic checker, so explain briefly what each fix is meant to achieve."""

ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "fixes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rationale": {"type": "string"},
                    "actions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {"type": "string", "enum": ["set_rect", "scale_text", "replace_text", "split_slide"]},
                                "element_id": {"type": "integer"},
                                "rect": {"type": "array", "items": {"type": "number"},
                                         "description": "[x, y, w, h] for set_rect"},
                                "scale": {"type": "number", "description": "font multiplier for scale_text"},
                                "texts": {"type": "array", "items": {"type": "string"},
                                          "description": "one string per paragraph for replace_text"},
                                "keep": {"type": "integer", "description": "paragraphs to keep for split_slide"},
                            },
                            "required": ["type", "element_id"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["rationale", "actions"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["fixes"],
    "additionalProperties": False,
}


def slide_to_json(slide: Slide, report: Report) -> dict:
    els = []
    for e in slide.elements:
        d = {"id": e.id, "name": e.name, "kind": e.kind.value, "role": e.role.value,
             "rect": [round(v, 1) for v in (e.rect.x, e.rect.y, e.rect.w, e.rect.h)],
             "z": e.z, "locked": e.locked or not e.editable}
        if e.has_text:
            lay = report.layouts[e.id]
            d["paragraphs"] = [{"text": p.text, "size_pt": p.size_pt, "bullet": p.bullet} for p in e.paragraphs]
            d["text_height_needed"] = round(lay.needed_height, 1)
            d["text_height_available"] = round(lay.inner.h, 1)
            d["min_font_pt"] = MIN_FONT_PT[e.role]
        els.append(d)
    return {
        "slide": {"width": slide.width, "height": slide.height},
        "elements": els,
        "issues": [{"kind": i.kind.value, "elements": list(i.element_ids), "severity": i.severity,
                    "message": i.message} for i in report.issues],
    }


def parse_actions(payload: dict) -> list[Action]:
    out: list[Action] = []
    for fix in payload.get("fixes", []):
        steps: list[Action] = []
        for a in fix.get("actions", []):
            t, eid = a.get("type"), a.get("element_id")
            try:
                if t == "set_rect":
                    steps.append(SetRect(eid, Rect(*a["rect"]), label="llm move/resize", source="llm"))
                elif t == "scale_text":
                    steps.append(ScaleText(eid, float(a["scale"]), source="llm"))
                elif t == "replace_text":
                    steps.append(ReplaceText(eid, list(a["texts"]), source="llm"))
                elif t == "split_slide":
                    steps.append(SplitSlide(eid, int(a["keep"]), source="llm"))
            except (KeyError, TypeError, ValueError):
                continue  # malformed action: drop it, the rest may still be useful
        if len(steps) == 1:
            steps[0].reason = fix.get("rationale", "")
            out.append(steps[0])
        elif steps:
            out.append(Composite(steps[0].element_id, steps=steps, source="llm",
                                 reason=fix.get("rationale", "")))
    return out


class ClaudePlanner:
    """Asks Claude for candidate fixes. Requires `pip install anthropic` and credentials
    (ANTHROPIC_API_KEY or `ant auth login`)."""

    def __init__(self, model: str = MODEL, effort: str = "medium"):
        import anthropic  # imported lazily: the rest of slidefix has no API dependency
        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.last_raw: str | None = None

    def propose(self, slide: Slide, report: Report) -> list[Action]:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM,
            messages=[{"role": "user", "content": json.dumps(slide_to_json(slide, report))}],
            output_config={"effort": self.effort,
                           "format": {"type": "json_schema", "schema": ACTION_SCHEMA}},
            # On a policy decline the API retries on a fallback model inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason in ("refusal", "max_tokens"):
            return []
        text = next((b.text for b in response.content if b.type == "text"), "")
        self.last_raw = text
        try:
            return parse_actions(json.loads(text))
        except json.JSONDecodeError:
            return []


class ScriptedPlanner:
    """Offline stand-in with the same interface: returns canned JSON. Used in tests and for
    demoing the escalation path without network access."""

    def __init__(self, payload_fn):
        self.payload_fn = payload_fn
        self.calls = 0

    def propose(self, slide: Slide, report: Report) -> list[Action]:
        self.calls += 1
        return parse_actions(self.payload_fn(slide_to_json(slide, report)))
