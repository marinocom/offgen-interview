"""The slide model: a renderer-independent description of what is on a slide.

Why a separate model instead of working on python-pptx objects directly?
  * The agent needs to simulate many candidate fixes cheaply: deep-copy a model, mutate, re-check.
  * Detection logic becomes testable without .pptx files.
  * The same model could be produced from Offgen's own generation JSON / SDK, a PDF, or HTML,
    so detection and fixing don't depend on how the slide was produced.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import Enum

from .geometry import Rect


class Kind(str, Enum):
    TEXT = "text"        # anything that renders text (textbox, placeholder, autoshape with text)
    PICTURE = "picture"
    CHART = "chart"
    TABLE = "table"
    SHAPE = "shape"      # autoshape without text (rectangles, lines, decorations)


class Role(str, Enum):
    TITLE = "title"
    BODY = "body"
    CAPTION = "caption"  # source lines, labels, small annotations
    FOOTER = "footer"
    LOGO = "logo"
    OTHER = "other"


@dataclass
class Paragraph:
    text: str
    size_pt: float          # resolved font size (after inheritance + autofit scale)
    font: str = "Calibri"
    bold: bool = False
    level: int = 0
    bullet: bool = False
    align: str = "left"     # left | center | right


@dataclass
class Element:
    id: int                         # shape_id in the .pptx (unique per slide)
    name: str
    kind: Kind
    rect: Rect                      # the shape's box as stored in the file
    role: Role = Role.OTHER
    z: int = 0                      # paint order: higher = drawn on top
    paragraphs: list[Paragraph] = field(default_factory=list)
    insets: tuple[float, float, float, float] = (7.2, 3.6, 7.2, 3.6)  # l, t, r, b (pt)
    anchor: str = "top"             # vertical anchor: top | middle | bottom
    wrap: bool = True
    autofit: str = "none"           # none | shape (box grows) | normal (shrink text)
    filled: bool = False            # has a visible fill -> can act as a background for text
    locked: bool = False            # brand-locked (no move/resize), e.g. logo, footer
    editable: bool = True           # False for things we can't write back (inside groups)
    base_size_pt: float | None = None  # largest font size as authored (for the shrink budget)

    def __post_init__(self):
        if self.base_size_pt is None and self.paragraphs:
            self.base_size_pt = max(p.size_pt for p in self.paragraphs)

    @property
    def has_text(self) -> bool:
        return self.kind == Kind.TEXT and any(p.text.strip() for p in self.paragraphs)

    def text_preview(self, n: int = 60) -> str:
        t = " / ".join(p.text for p in self.paragraphs if p.text.strip())
        return t if len(t) <= n else t[: n - 1] + "…"


@dataclass
class Slide:
    index: int                      # position in the deck (0-based)
    width: float
    height: float
    elements: list[Element]
    source_index: int | None = None  # index in the original file; None = created by the agent
    continuation_of: int | None = None

    @property
    def bounds(self) -> Rect:
        return Rect(0, 0, self.width, self.height)

    def get(self, element_id: int) -> Element:
        for e in self.elements:
            if e.id == element_id:
                return e
        raise KeyError(element_id)

    def clone(self) -> "Slide":
        return copy.deepcopy(self)


@dataclass
class Deck:
    slides: list[Slide]
    width: float
    height: float
    source_path: str | None = None
