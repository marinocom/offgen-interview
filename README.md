# slidefix: detecting and repairing text overlaps on slides

A small, working prototype for the question Robin asked: *how would you structure the logic to
detect text overlaps on slides, and how would you use it to build an agent that recognises and
resolves them?*

It reads a real `.pptx`, works out where the text actually lands, finds overlaps, overflow and
off-slide content, scores how bad each one is, and then runs an agent that proposes fixes,
simulates them, checks the result with the same detector, and writes a repaired `.pptx`.

```
python -m pip install -r requirements.txt
python demo.py                     # build sample deck -> detect -> repair -> trace + renders in out/
python -m pytest -q                # 17 tests
python -m slidefix check samples/broken_deck.pptx
python -m slidefix fix   samples/broken_deck.pptx -o out --libreoffice   # + real renders
python -m slidefix fix   my_deck.pptx -o out --llm                       # Claude for hard cases
```

![before/after, rendered by LibreOffice](docs/before_after_libreoffice.png)

## The pipeline

```
 .pptx ──parse──▶ Slide model ──textlayout──▶ line boxes ("ink") ──detect──▶ Issues + severity
                                                                                  │
          ┌──────────────────────────── agent loop ───────────────────────────────┘
          ▼
   propose (rules; LLM if stuck) ─▶ guard (hard constraints) ─▶ simulate on a copy ─▶ re-detect
          ▲                                                                           │
          └────────── commit the best candidate only if the score really improves ◀──┘
                                                                                  │
                                                   writer: edit the original .pptx in place
```

| module | what it does |
|---|---|
| `model.py` | Renderer-independent slide model: elements with box, role, z-order, paragraphs, insets, anchor, autofit, lock flags. |
| `parse.py` | `.pptx` to model. Resolves **inherited** font size, alignment, insets and anchor (run → paragraph → shape → layout → master). |
| `textlayout.py` | Measures text with real font metrics (Calibri → metric-compatible Carlito), wraps into the box, applies anchor and alignment, returns one rectangle per line. |
| `detect.py` | Issue types with severity in [0,1]: text–text overlap, text–object overlap, overflow, off-slide, font below the readability floor. |
| `actions.py` | Typed edits (`SetRect`, `ScaleText`, `SplitSlide`, `ReplaceText`, `Composite`), each with a cost, plus the hard constraint checker. |
| `policy.py` | Rules that propose candidate fixes per issue type. |
| `agent.py` | The propose → guard → simulate → commit loop, with escalation and a full trace. |
| `planner.py` | Optional Claude planner. It returns the same typed actions as JSON (structured outputs). |
| `writer.py` | Writes changes back into the original file (geometry, sizes, text, continuation slides). |
| `render.py` | A debug view of what the model *thinks* the slide looks like, with issues drawn on top, plus a LibreOffice ground-truth render. |

## Design decisions (and why)

**1. Compare ink, not boxes.** The obvious approach, intersecting shape bounding boxes, fails in
both directions. Text boxes are usually much larger than their text, so box overlap gives false
positives (slide 5 in the sample deck has two heavily overlapping boxes whose text never touches).
And text spills out of its box, so box overlap misses real collisions (slide 3: a 3-line title in
a 1-line box runs into the subtitle). So the detector lays the text out itself and compares
line rectangles.

**2. Getting the effective style right is most of the work.** In OOXML a placeholder's font size
is usually not in the slide at all. It comes from the layout, the master, or the master's
`txStyles`. A checker that falls back to "18pt" measures the wrong text. `parse.py` walks the
inheritance chain explicitly. The same applies to alignment: a centred title puts its ink in a
different place than a left-aligned one.

**3. Severity is one comparable number.** `severity = base[kind] × role_weight × f(overlap fraction)`.
Text on text is worse than text on a chart, and a title collision is worse than a footer one.
These are hand-set priors today. With reviewer labels they are exactly what you would fit, which is
the bridge to the OnBrand-Bench proposal: the detector becomes a calibrated judge.

**4. Encode design intent so it doesn't get flagged.** Text that sits fully inside a filled shape
drawn underneath it is a callout, not a collision. Outline-only shapes are decoration. Each of
these exceptions is one explicit, testable rule.

**5. The detector is the agent's verifier and its reward.** The agent never commits a change
because something *claims* it helps. It applies the change to a copy, re-runs detection, and keeps
it only if `severity_after + cost(action) < severity_before`. The cost term makes it prefer the
gentlest fix (move 20pt before shrink 10% before split the slide).

**6. Hard constraints sit outside the optimiser.** Brand-locked elements (`<a:spLocks noMove>`,
like Offgen's lockable elements) never move. Fonts never drop below a readability floor or more
than a role-specific shrink budget (titles may shrink to 60%, body text only to 85%). These are
checked *before* simulation, and the LLM's proposals go through the same check. The trace records
what was rejected and why.

**7. Rules first, LLM only when stuck.** Rules are fast, deterministic and cheap, and they solve most
cases. When no rule improves the slide, the agent escalates to the planner. The planner sees the slide as compact JSON (ids, roles,
boxes, measured text heights, issues) and must answer with the same typed actions in a JSON
schema. Its most useful extra ability is *rewording* (slide 7: a source line that can't grow or
shrink). Text rewrites are always flagged `needs_review`, because they change content, not just
layout. If nothing works, the slide is reported as unresolved for a human, with the reason.

**8. Edit the original file; don't regenerate it.** The writer patches geometry, sizes and text in
place, so themes, animations, notes and alt text survive. Continuation slides are cloned from the
source slide, so they keep the same layout, title, footer and logo.

## What the sample deck covers

`samples/make_samples.py` builds 7 slides with seeded defects. Each slide's speaker notes say
what's wrong with it.

| slide | defect | what the agent does |
|---|---|---|
| 1 | none (clean reference, Figure 2a of the proposal) | nothing, 0 issues |
| 2 | Figure 2b: body runs into the chart, source label on the chart, logo covers footer | moves the label, narrows the body (text reflows), moves the logo; the locked footer is left alone |
| 3 | long title at an inherited 44pt overflows above the slide and into the subtitle | shrinks the title to 27pt (within the title budget) |
| 4 | 18 bullets, far more than fits | the shrink budget isn't enough, so it splits into two balanced slides with "(cont.)" |
| 5 | traps: box overlap without ink overlap, callout on a filled shape | nothing, 0 issues (false-positive guard) |
| 6 | German translation runs longer and pushes into the takeaway banner | shrinks 22pt to 19pt |
| 7 | caption boxed in by chart, locked logo and footer | rules fail, so it escalates: the planner rewrites the caption, the result is verified and flagged for review |

## Known limitations (honest list)

* **Text metrics are an estimate.** Greedy wrap, 1.2 line height, no paragraph spacing or kerning.
  It matches LibreOffice well on these decks (see the image above), but the right next step is to
  *calibrate it*: render many slides, measure the real ink boxes, and fit or learn corrections.
  That also tells you how far to trust each detection.
* No rotation, tables' inner text, chart-internal labels, text-on-image contrast, or
  group-internal edits (groups are parsed but treated as read-only).
* The agent is greedy with one-step lookahead. Beam search over 2–3 steps would find combinations
  like "move A *and* shrink B" that only pay off together.
* There's no notion of the template's *intended* slots yet. On slide 2 the logo moves up to clear the
  footer when it really belongs in its template slot bottom-right. Using the layout as a prior
  ("restore to slot") is the obvious brand-aware extension.
* Structural, rule-based detection can't judge things like balance, hierarchy or "looks
  off-brand". That's where a VLM judge on the rendered slide comes in, as in the proposal.
* The Claude planner request was checked against the SDK signature but not run against the live
  API in this environment (no key here). `demo.py` uses an offline stand-in with the same interface.
