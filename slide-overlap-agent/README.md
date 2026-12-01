# slidefix: detecting and repairing text overlaps on slides

A small, working prototype for the question: *how would you structure the logic to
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