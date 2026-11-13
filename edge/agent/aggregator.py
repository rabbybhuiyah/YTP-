"""Turns per-frame tracks into one-minute buckets for one camera."""
from __future__ import annotations

from datetime import datetime, timezone

from .contract import Bucket, CameraConfig, DwellSample, Heatmap, MetricsBatch
from .geometry import Track
from .metrics.footfall import FootfallCounter
from .metrics.heatmap import HeatmapAccumulator
from .metrics.occupancy import ZoneOccupancy
from .metrics.queue import QueueMonitor

MINUTE = 60
HOUR = 3600


def _dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)


class CameraAggregator:
    """Feed it tracks with timestamps; it returns a batch whenever a minute closes."""

    def __init__(self, camera: CameraConfig):
        self.camera = camera
        self._lines: dict[str, FootfallCounter] = {}
        self._zones: dict[str, ZoneOccupancy] = {}
        for z in camera.zones:
            if z.kind == "line" and len(z.points) >= 2:
                self._lines[z.id] = FootfallCounter(z.points[0], z.points[1])
            elif z.kind == "area" and len(z.points) >= 3:
                self._zones[z.id] = ZoneOccupancy(
                    list(z.points), min_presence=float(z.settings.get("min_presence", 1.0))
                )
            elif z.kind == "queue" and len(z.points) >= 3:
                self._zones[z.id] = QueueMonitor(
                    list(z.points), min_presence=float(z.settings.get("min_presence", 3.0))
                )
        self._heatmap = HeatmapAccumulator()
        self._now: dict[str, int] = {k: 0 for k in self._zones}  # latest occupancy per zone
        self._total_in = {k: 0 for k in self._lines}  # since this camera started
        self._total_out = {k: 0 for k in self._lines}
        self._minute: int | None = None
        self._hour: int | None = None
        self._reset_minute()

    def _reset_minute(self) -> None:
        self._in = {k: 0 for k in self._lines}
        self._out = {k: 0 for k in self._lines}
        self._occ_sum = {k: 0 for k in self._zones}
        self._occ_peak = {k: 0 for k in self._zones}
        self._frames = 0
        self._dwell: list[DwellSample] = []

    def update(self, tracks: list[Track], ts: float) -> MetricsBatch:
        batch = MetricsBatch()
        minute = int(ts // MINUTE) * MINUTE
        hour = int(ts // HOUR) * HOUR
        if self._minute is None:
            self._minute, self._hour = minute, hour
        if minute != self._minute:
            self._close_minute(batch)
            self._minute = minute
        if hour != self._hour:
            self._close_hour(batch)
            self._hour = hour

        for zid, counter in self._lines.items():
            i, o = counter.update(tracks, ts)
            self._in[zid] += i
            self._total_in[zid] += i
            self._total_out[zid] += o
            self._out[zid] += o
        for zid, zone in self._zones.items():
            count, ended = zone.update(tracks, ts)
            self._occ_sum[zid] += count
            self._now[zid] = count
            self._occ_peak[zid] = max(self._occ_peak[zid], count)
            self._dwell.extend(
                DwellSample(zone_id=zid, ended_at=_dt(ts), seconds=round(s, 2)) for s in ended
            )
        self._heatmap.update(tracks)
        self._frames += 1
        return batch

    def live_state(self) -> dict:
        """What is happening right now, for the live view (not sent to the cloud)."""
        zones = {}
        for z in self.camera.zones:
            if z.id in self._lines:
                zones[z.id] = {"kind": z.kind, "name": z.name, "in_minute": self._in[z.id],
                               "out_minute": self._out[z.id], "in_total": self._total_in[z.id],
                               "out_total": self._total_out[z.id]}
            elif z.id in self._zones:
                zones[z.id] = {"kind": z.kind, "name": z.name, "now": self._now[z.id]}
        return {"zones": zones}

    def flush(self, ts: float) -> MetricsBatch:
        """Close everything that is open; call at end of stream or shutdown."""
        batch = MetricsBatch()
        for zid, zone in self._zones.items():
            self._dwell.extend(
                DwellSample(zone_id=zid, ended_at=_dt(ts), seconds=round(s, 2))
                for s in zone.flush()
            )
        if self._minute is not None:
            self._close_minute(batch)
            self._close_hour(batch)
        return batch

    def _close_minute(self, batch: MetricsBatch) -> None:
        start = _dt(self._minute)
        cam = self.camera.id

        def add(zone_id: str, metric: str, value: float) -> None:
            batch.buckets.append(
                Bucket(camera_id=cam, zone_id=zone_id, metric=metric, bucket_start=start, value=value)
            )

        for zid in self._lines:
            add(zid, "in", self._in[zid])
            add(zid, "out", self._out[zid])
        for zid in self._zones:
            avg = self._occ_sum[zid] / self._frames if self._frames else 0.0
            add(zid, "occupancy_avg", round(avg, 3))
            add(zid, "occupancy_peak", self._occ_peak[zid])
        batch.dwell_samples.extend(self._dwell)
        self._reset_minute()
        # The hour so far, every minute, so the dashboard's heatmap is live. The
        # cloud replaces the stored grid for this hour, so resending is harmless.
        if not self._heatmap.is_empty():
            batch.heatmaps.append(
                Heatmap(camera_id=cam, hour_start=_dt(self._hour), grid=self._heatmap.snapshot())
            )

    def _close_hour(self, batch: MetricsBatch) -> None:
        """Called right after _close_minute, which has already sent the hour's final grid."""
        self._heatmap.take()
