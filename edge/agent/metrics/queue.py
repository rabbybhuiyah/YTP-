"""Queue monitoring: a zone where only people who stay count."""
from __future__ import annotations

from ..geometry import Point
from .occupancy import ZoneOccupancy


class QueueMonitor(ZoneOccupancy):
    """Occupancy is the queue length; dwell samples are wait times.

    Someone walking through the checkout area is not queuing, so a track only
    counts once it has stayed `min_presence` seconds (default 3).
    """

    def __init__(self, polygon: list[Point], min_presence: float = 3.0, grace: float = 2.0):
        super().__init__(polygon, min_presence=min_presence, grace=grace)
