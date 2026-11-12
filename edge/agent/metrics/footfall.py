"""Footfall: signed crossings of a counting line."""
from __future__ import annotations

from ..geometry import Point, Track, cross, segments_intersect


class FootfallCounter:
    """Counts tracks crossing the segment a→b.

    Standing at `a` and looking towards `b`, a track moving from the left side
    to the right side counts as "in"; the opposite direction counts as "out".
    Image y grows downwards, so for a line drawn left-to-right across a doorway
    "in" means moving down the image. Swap the two points to flip direction.
    """

    def __init__(self, a: Point, b: Point, stale_after: float = 5.0):
        self.a, self.b = a, b
        self.stale_after = stale_after
        self._last: dict[int, tuple[Point, float]] = {}

    def update(self, tracks: list[Track], ts: float) -> tuple[int, int]:
        ins = outs = 0
        for t in tracks:
            cur = (t.x, t.y)
            prev = self._last.get(t.id)
            if prev is not None and segments_intersect(prev[0], cur, self.a, self.b):
                # In image coordinates (y down) a positive cross product means
                # the point is on the right-hand side of a→b.
                if cross(self.a, self.b, cur) > 0:
                    ins += 1
                else:
                    outs += 1
            self._last[t.id] = (cur, ts)
        for tid in [k for k, (_, seen) in self._last.items() if ts - seen > self.stale_after]:
            del self._last[tid]
        return ins, outs
