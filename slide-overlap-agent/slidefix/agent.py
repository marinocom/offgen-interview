"""The repair agent: a verify-in-the-loop controller around the detector.

    observe:  report = detect(slide)
    propose:  candidates = rules(worst issues)  [+ LLM planner when rules run out]
    guard:    drop candidates that break hard constraints (locked, off-slide, font floor)
    simulate: apply each candidate to a COPY, re-run detect, score = severity_after + cost
    act:      commit the best candidate only if it strictly improves the objective
    repeat until clean, out of budget, or stuck -> escalate to a human with the trace

The detector is the reward function and the verifier at the same time. Nothing is ever
committed because a model *says* it is better; it is committed because the measurement says so.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import policy
from .actions import Action, ReplaceText, violation
from .detect import Report, detect
from .model import Deck, Slide


@dataclass
class Step:
    slide: int
    target: str                  # issue being addressed
    action: str                  # human-readable description
    action_json: dict
    source: str                  # rule | llm
    score_before: float
    score_after: float
    cost: float
    considered: int
    rejected: dict[str, int] = field(default_factory=dict)  # constraint -> count
    needs_review: bool = False


@dataclass
class SlideOutcome:
    slide: int
    initial_score: float
    final_score: float
    steps: list[Step]
    unresolved: list[str]
    escalated: bool


@dataclass
class AgentResult:
    deck: Deck
    outcomes: list[SlideOutcome]


@dataclass
class Candidate:
    action: Action
    slide_after: Slide
    new_slides: list[Slide]
    severity_after: float
    cost: float
    desc: str

    @property
    def objective(self) -> float:
        return self.severity_after + self.cost


class FixAgent:
    def __init__(self, planner=None, max_steps: int = 10, focus: int = 3,
                 accept_severity: float = 0.0, verbose: bool = False):
        self.planner = planner          # optional: anything with .propose(slide, report) -> [Action]
        self.max_steps = max_steps
        self.focus = focus              # how many of the worst issues to generate fixes for per step
        self.accept_severity = accept_severity
        self.verbose = verbose

    # ------------------------------------------------------------------ core loop
    def _simulate(self, slide: Slide, action: Action) -> Candidate:
        probe = slide.clone()
        cost = action.cost(probe)
        desc = action.describe(probe)
        new = action.apply(probe)
        sev = detect(probe).score + sum(detect(s).score for s in new)
        return Candidate(action, probe, new, sev, cost, desc)

    def _best(self, slide: Slide, actions: list[Action], step: Step) -> Candidate | None:
        best = None
        for a in actions:
            why = violation(slide, a)
            if why:
                step.rejected[why] = step.rejected.get(why, 0) + 1
                continue
            step.considered += 1
            c = self._simulate(slide, a)
            if best is None or c.objective < best.objective - 1e-9:
                best = c
        return best

    def fix_slide(self, slide: Slide, queue: list[Slide]) -> tuple[Slide, SlideOutcome]:
        report: Report = detect(slide)
        initial = report.score
        steps: list[Step] = []
        escalated = False

        for _ in range(self.max_steps):
            if report.score <= self.accept_severity:
                break
            worst = report.issues[: self.focus]
            step = Step(slide.index, worst[0].message, "", {}, "rule", report.score, report.score, 0.0, 0)
            actions = [a for iss in worst for a in policy.propose(slide, iss, report)]
            best = self._best(slide, actions, step)

            improves = best is not None and best.objective < report.score - 1e-3
            if not improves and self.planner is not None:
                escalated = True
                llm_actions = self.planner.propose(slide, report)
                best_llm = self._best(slide, llm_actions, step)
                if best_llm is not None and best_llm.objective < report.score - 1e-3:
                    best, improves = best_llm, True
            if not improves:
                break

            slide = best.slide_after
            queue.extend(best.new_slides)
            step.action = best.desc
            step.action_json = best.action.to_dict()
            step.source = best.action.source
            step.score_after = round(best.severity_after, 3)
            step.cost = round(best.cost, 3)
            step.needs_review = isinstance(best.action, ReplaceText) or best.action.source == "llm"
            steps.append(step)
            if self.verbose:
                print(f"  slide {slide.index + 1}: {step.action}  [{step.score_before:.2f} -> {step.score_after:.2f}]")
            report = detect(slide)

        return slide, SlideOutcome(slide.index, round(initial, 3), round(report.score, 3), steps,
                                   [i.message for i in report.issues], escalated)

    def run(self, deck: Deck) -> AgentResult:
        out_slides, outcomes = [], []
        for s in deck.slides:
            queue = [s.clone()]
            while queue:
                current = queue.pop(0)
                fixed, outcome = self.fix_slide(current, queue)
                out_slides.append(fixed)
                outcomes.append(outcome)
        for i, s in enumerate(out_slides):
            s.index = i
        for i, o in enumerate(outcomes):
            o.slide = i
        return AgentResult(Deck(out_slides, deck.width, deck.height, deck.source_path), outcomes)
