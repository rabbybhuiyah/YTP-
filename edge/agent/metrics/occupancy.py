"""Zone occupancy and dwell time."""
from __future__ import annotations

from dataclasses import dataclass

from ..geometry import Point, Track, point_in_polygon


@dataclass
class _Visit:
    entered: float
    last_seen: float


class ZoneOccupancy:
    """Tracks who is inside a polygon and for how long.

    `min_presence` is how long a track must be inside before it counts towards
    occupancy and before its visit is reported as a dwell sample; it filters
    people who merely clip the zone. `grace` bridges short detection dropouts
    so one flickering track is not reported as several visits.
    """

    def __init__(self, polygon: list[Point], min_presence: float = 1.0, grace: float = 2.0):
        self.polygon = polygon
        self.min_presence = min_presence
        self.grace = grace
        self._visits: dict[int, _Visit] = {}

    def update(self, tracks: list[Track], ts: float) -> tuple[int, list[float]]:
        """Returns (current occupancy, dwell seconds of visits that just ended)."""
        for t in tracks:
            if point_in_polygon((t.x, t.y), self.polygon):
                visit = self._visits.get(t.id)
                if visit is None:
                    self._visits[t.id] = _Visit(entered=ts, last_seen=ts)
                else:
                    visit.last_seen = ts
        ended: list[float] = []
        for tid in [k for k, v in self._visits.items() if ts - v.last_seen > self.grace]:
            ended.extend(self._close(tid))
        count = sum(
            1
            for v in self._visits.values()
            if v.last_seen == ts and ts - v.entered >= self.min_presence
        )
        return count, ended

    def flush(self) -> list[float]:
        """Close every open visit (end of stream)."""
        ended: list[float] = []
        for tid in list(self._visits):
            ended.extend(self._close(tid))
        return ended

    def _close(self, tid: int) -> list[float]:
        v = self._visits.pop(tid)
        dwell = v.last_seen - v.entered
        return [dwell] if dwell >= self.min_presence else []
