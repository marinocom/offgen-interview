"""Axis-aligned rectangles in points (1 pt = 1/72 in = 12700 EMU).

Everything in slidefix works in points: it's the unit fonts are specified in, so text
measurement and layout geometry share one coordinate system.
"""
from __future__ import annotations

from dataclasses import dataclass

EMU_PER_PT = 12700
EPS = 0.5  # pt. Edges that touch or overlap by less than this are not an overlap.


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def area(self) -> float:
        return max(self.w, 0.0) * max(self.h, 0.0)

    def intersection(self, other: "Rect") -> "Rect | None":
        x0, y0 = max(self.x, other.x), max(self.y, other.y)
        x1, y1 = min(self.right, other.right), min(self.bottom, other.bottom)
        if x1 - x0 <= EPS or y1 - y0 <= EPS:
            return None
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def union(self, other: "Rect") -> "Rect":
        x0, y0 = min(self.x, other.x), min(self.y, other.y)
        x1, y1 = max(self.right, other.right), max(self.bottom, other.bottom)
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def contains(self, other: "Rect", tol: float = EPS) -> bool:
        return (other.x >= self.x - tol and other.y >= self.y - tol
                and other.right <= self.right + tol and other.bottom <= self.bottom + tol)

    def translate(self, dx: float, dy: float) -> "Rect":
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def inset(self, left: float, top: float, right: float, bottom: float) -> "Rect":
        return Rect(self.x + left, self.y + top, max(self.w - left - right, 0.0),
                    max(self.h - top - bottom, 0.0))

    def area_outside(self, bounds: "Rect") -> float:
        inter = self.intersection(bounds)
        return self.area - (inter.area if inter else 0.0)

    def __repr__(self) -> str:  # compact, for logs and traces
        return f"Rect({self.x:.0f},{self.y:.0f} {self.w:.0f}x{self.h:.0f})"


def union_all(rects: list[Rect]) -> Rect | None:
    out = None
    for r in rects:
        out = r if out is None else out.union(r)
    return out
