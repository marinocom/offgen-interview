"""Command line entry point.

    python -m slidefix check  deck.pptx            # list issues per slide
    python -m slidefix fix    deck.pptx -o out/    # repair, write fixed deck + report + renders
    python -m slidefix render deck.pptx -o out/    # debug renders (model view) with issues
Add --llm to `fix` to let Claude propose fixes when the rules get stuck.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict

from .agent import FixAgent
from .detect import detect
from .parse import load_deck
from .render import render_slide, render_with_libreoffice, side_by_side
from .writer import save_deck


def cmd_check(args) -> int:
    deck = load_deck(args.deck)
    total = 0
    out = []
    for s in deck.slides:
        r = detect(s)
        total += len(r.issues)
        out.append({"slide": s.index + 1, "severity": round(r.score, 3),
                    "issues": [{"kind": i.kind.value, "elements": [s.get(e).name for e in i.element_ids],
                                "severity": i.severity, "message": i.message} for i in r.issues]})
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        for s in out:
            flag = "OK " if not s["issues"] else "!! "
            print(f"{flag}slide {s['slide']}: {len(s['issues'])} issue(s), severity {s['severity']:.2f}")
            for i in s["issues"]:
                print(f"     [{i['severity']:.2f}] {i['kind']:<20} {i['message']}")
    return 1 if total else 0


def cmd_render(args) -> int:
    deck = load_deck(args.deck)
    os.makedirs(args.out, exist_ok=True)
    for s in deck.slides:
        p = os.path.join(args.out, f"slide{s.index + 1:02d}.png")
        render_slide(s).save(p)
        print("wrote", p)
    return 0


def cmd_fix(args) -> int:
    deck = load_deck(args.deck)
    planner = None
    if args.llm:
        from .planner import ClaudePlanner
        planner = ClaudePlanner()
    agent = FixAgent(planner=planner, max_steps=args.max_steps, verbose=True)
    result = agent.run(deck)

    os.makedirs(args.out, exist_ok=True)
    stem = os.path.splitext(os.path.basename(args.deck))[0]
    fixed_path = os.path.join(args.out, f"{stem}_fixed.pptx")
    save_deck(result.deck, args.deck, fixed_path)

    report = {"input": args.deck, "output": fixed_path,
              "slides": [asdict(o) for o in result.outcomes]}
    with open(os.path.join(args.out, "report.json"), "w") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)

    if not args.no_render:
        rd = os.path.join(args.out, "before_after")
        os.makedirs(rd, exist_ok=True)
        originals = {s.source_index: s for s in deck.slides}
        for s, o in zip(result.deck.slides, result.outcomes):
            src = originals.get(s.source_index if s.source_index is not None else -1)
            after = render_slide(s, title=f"after (slide {s.index + 1})")
            if src is not None:
                before = render_slide(src, title=f"before (slide {src.index + 1})")
                img = side_by_side(before, after)
            else:
                img = after
            img.save(os.path.join(rd, f"slide{s.index + 1:02d}.png"))

    print(f"\nwrote {fixed_path}")
    unresolved = [o for o in result.outcomes if o.unresolved]
    for o in result.outcomes:
        mark = "ok " if not o.unresolved else "!! "
        print(f"{mark}slide {o.slide + 1}: severity {o.initial_score:.2f} -> {o.final_score:.2f} "
              f"in {len(o.steps)} step(s){'  [escalated]' if o.escalated else ''}")
        for u in o.unresolved:
            print(f"      needs a human: {u}")
    if args.libreoffice:
        for p in (args.deck, fixed_path):
            print("rendered", render_with_libreoffice(p, os.path.join(args.out, "libreoffice")))
    return 1 if unresolved else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="slidefix", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("deck")
    c.add_argument("--json", action="store_true")
    c.set_defaults(fn=cmd_check)
    r = sub.add_parser("render")
    r.add_argument("deck")
    r.add_argument("-o", "--out", default="out/render")
    r.set_defaults(fn=cmd_render)
    f = sub.add_parser("fix")
    f.add_argument("deck")
    f.add_argument("-o", "--out", default="out")
    f.add_argument("--llm", action="store_true", help="escalate to Claude when rules get stuck")
    f.add_argument("--max-steps", type=int, default=10)
    f.add_argument("--no-render", action="store_true")
    f.add_argument("--libreoffice", action="store_true", help="also render real slides via LibreOffice")
    f.set_defaults(fn=cmd_fix)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
