from slidefix.agent import FixAgent
from slidefix.detect import MIN_FONT_PT, detect
from slidefix.parse import load_deck
from slidefix.planner import ScriptedPlanner
from slidefix.writer import save_deck


def test_agent_fixes_everything_the_rules_can(deck):
    res = FixAgent().run(deck)
    by_title = {}
    for s, o in zip(res.deck.slides, res.outcomes):
        title = next((e.paragraphs[0].text for e in s.elements if e.role.value == "title"), "")
        by_title[title] = o
    unresolved = [t for t, o in by_title.items() if o.unresolved]
    assert unresolved == ["Market size by segment"]   # the one that needs rewording
    assert len(res.deck.slides) == len(deck.slides) + 1   # one continuation slide


def test_guardrails_hold(deck):
    res = FixAgent().run(deck)
    for s in res.deck.slides:
        for e in s.elements:
            if e.has_text:
                assert min(p.size_pt for p in e.paragraphs) >= MIN_FONT_PT[e.role] - 0.01
            if e.locked:  # locked elements never move
                src = deck.slides[s.source_index if s.source_index is not None else s.continuation_of]
                assert src.get(e.id).rect == e.rect


def test_every_step_strictly_improves(deck):
    for o in FixAgent().run(deck).outcomes:
        for st in o.steps:
            assert st.score_after + st.cost < st.score_before


def test_escalates_to_planner_and_still_verifies(deck):
    slide = deck.slides[6]
    cap = next(e for e in slide.elements if e.name == "Source caption")

    bad = {"fixes": [{"rationale": "move the locked logo", "actions": [
        {"type": "set_rect", "element_id": next(e.id for e in slide.elements if e.name == "Logo"),
         "rect": [700, 446, 100, 30]}]}]}
    good = {"fixes": [{"rationale": "shorten the source line", "actions": [
        {"type": "replace_text", "element_id": cap.id,
         "texts": ["Source: internal market sizing model (Q2 2026), 34 bank and insurer interviews; excl. CH, LI"]}]}]}

    planner = ScriptedPlanner(lambda _: {"fixes": bad["fixes"] + good["fixes"]})
    agent = FixAgent(planner=planner)
    fixed, outcome = agent.fix_slide(slide.clone(), [])
    assert planner.calls == 1 and outcome.escalated
    assert outcome.final_score == 0
    step = outcome.steps[-1]
    assert step.source == "llm" and step.needs_review
    assert any("brand-locked" in k for k in step.rejected)   # the illegal proposal was dropped


def test_round_trip_written_deck_is_clean(deck, deck_path, tmp_path):
    res = FixAgent().run(deck)
    out = str(tmp_path / "fixed.pptx")
    save_deck(res.deck, deck_path, out)
    reloaded = load_deck(out)
    assert len(reloaded.slides) == len(res.deck.slides)
    residual = [round(detect(s).score, 3) for s in reloaded.slides]
    expected = [o.final_score for o in res.outcomes]
    assert residual == expected
    assert "(cont.)" in reloaded.slides[4].elements[0].paragraphs[0].text
