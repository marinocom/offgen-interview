"""Live demo: build the sample deck, detect, repair, and show the agent's reasoning trace.

    python demo.py            # offline: a scripted stand-in plays the LLM planner
    python demo.py --llm      # real Claude planner (needs `pip install anthropic` + API key)
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "samples"))

import make_samples  # noqa: E402
from slidefix.agent import FixAgent  # noqa: E402
from slidefix.detect import detect  # noqa: E402
from slidefix.parse import load_deck  # noqa: E402
from slidefix.planner import ScriptedPlanner  # noqa: E402
from slidefix.render import render_slide, side_by_side  # noqa: E402
from slidefix.writer import save_deck  # noqa: E402


def offline_planner():
    """Stands in for Claude so the escalation path can be shown without network access.
    It returns what a good answer looks like: a shorter caption that keeps every fact."""
    def answer(slide_json):
        fixes = []
        for el in slide_json["elements"]:
            if el["name"] == "Source caption":
                fixes.append({"rationale": "caption cannot grow or shrink further; shorten wording, keep facts",
                              "actions": [{"type": "replace_text", "element_id": el["id"], "texts": [
                                  "Source: internal sizing model (Q2 2026); 34 bank/insurer interviews in DE, AT; "
                                  "desk research; excl. CH, LI"]}]})
        return {"fixes": fixes}
    return ScriptedPlanner(answer)


def main():
    use_llm = "--llm" in sys.argv
    out = os.path.join(HERE, "out")
    os.makedirs(os.path.join(out, "before_after"), exist_ok=True)
    path = make_samples.build(os.path.join(HERE, "samples", "broken_deck.pptx"))
    deck = load_deck(path)

    print("=" * 78, "\n1) DETECT\n" + "=" * 78)
    for s in deck.slides:
        r = detect(s)
        print(f"slide {s.index + 1}: severity {r.score:.2f}")
        for i in r.issues:
            print(f"   [{i.severity:.2f}] {i.kind.value:<20} {i.message}")

    print("=" * 78, "\n2) REPAIR (propose -> guard -> simulate -> commit if better)\n" + "=" * 78)
    if use_llm:
        from slidefix.planner import ClaudePlanner
        planner = ClaudePlanner()
    else:
        planner = offline_planner()
    res = FixAgent(planner=planner).run(deck)
    for o in res.outcomes:
        print(f"\nslide {o.slide + 1}: {o.initial_score:.2f} -> {o.final_score:.2f}"
              + ("   (escalated to planner)" if o.escalated else ""))
        for st in o.steps:
            rej = f", rejected: {st.rejected}" if st.rejected else ""
            flag = "  << human review" if st.needs_review else ""
            print(f"   [{st.source}] {st.action}")
            print(f"         objective {st.score_before:.2f} -> {st.score_after:.2f} (+cost {st.cost:.2f}); "
                  f"{st.considered} candidates simulated{rej}{flag}")
        for u in o.unresolved:
            print(f"   UNRESOLVED -> human: {u}")

    fixed = os.path.join(out, "broken_deck_fixed.pptx")
    save_deck(res.deck, path, fixed)
    originals = {s.source_index: s for s in deck.slides}
    for s in res.deck.slides:
        after = render_slide(s, title=f"after (slide {s.index + 1})")
        src = originals.get(s.source_index)
        img = side_by_side(render_slide(src, title=f"before (slide {src.index + 1})"), after) if src else after
        img.save(os.path.join(out, "before_after", f"slide{s.index + 1:02d}.png"))
    with open(os.path.join(out, "trace.json"), "w") as f:
        json.dump([o.__dict__ | {"steps": [st.__dict__ for st in o.steps]} for o in res.outcomes], f,
                  indent=2, ensure_ascii=False, default=str)
    print(f"\nwrote {fixed}, out/before_after/*.png, out/trace.json")


if __name__ == "__main__":
    main()
