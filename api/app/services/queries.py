"""Read side: summaries, time series and heatmaps for one store."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import IS_SQLITE
from ..models import Camera, DwellSample, Heatmap, MetricBucket, Store, Zone
from ..schemas.api import HeatmapOut, Point, Series, Stat, Summary
from ..schemas.edge import HEATMAP_COLS, HEATMAP_ROWS

# How one zone's minute values combine over a longer period. Zones are then summed.
_OVER_TIME = {"in": func.sum, "out": func.sum, "occupancy_avg": func.avg, "occupancy_peak": func.max}
LIVE_WINDOW = timedelta(minutes=10)


def _zones(store_id: str, kind: str | None = None, zone_id: str | None = None):
    q = select(Zone.id).join(Camera, Camera.id == Zone.camera_id).where(Camera.store_id == store_id)
    if kind:
        q = q.where(Zone.kind == kind)
    if zone_id:
        q = q.where(Zone.id == zone_id)
    return q


def _sum_in(db: Session, store_id: str, start: datetime, end: datetime) -> float:
    return float(db.scalar(
        select(func.coalesce(func.sum(MetricBucket.value), 0)).where(
            MetricBucket.zone_id.in_(_zones(store_id, "line")),
            MetricBucket.metric == "in",
            MetricBucket.bucket_start >= start,
            MetricBucket.bucket_start < end,
        )
    ))


def _avg_dwell(db: Session, store_id: str, kind: str, start: datetime, end: datetime) -> float | None:
    v = db.scalar(
        select(func.avg(DwellSample.seconds)).where(
            DwellSample.zone_id.in_(_zones(store_id, kind)),
            DwellSample.ended_at >= start,
            DwellSample.ended_at < end,
        )
    )
    return None if v is None else round(float(v), 1)


def _live(db: Session, store_id: str, kind: str, now: datetime) -> float | None:
    """Sum over zones of each zone's most recent occupancy, if it is recent enough."""
    latest = (
        select(
            MetricBucket.zone_id,
            MetricBucket.value,
            func.row_number()
            .over(partition_by=MetricBucket.zone_id, order_by=MetricBucket.bucket_start.desc())
            .label("rn"),
        )
        .where(
            MetricBucket.zone_id.in_(_zones(store_id, kind)),
            MetricBucket.metric == "occupancy_avg",
            MetricBucket.bucket_start >= now - LIVE_WINDOW,
            MetricBucket.bucket_start <= now,
        )
        .subquery()
    )
    v = db.scalar(select(func.sum(latest.c.value)).where(latest.c.rn == 1))
    return None if v is None else round(float(v), 1)


def summary(db: Session, store: Store, now: datetime | None = None) -> Summary:
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(store.timezone)
    day_start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    prev_start, prev_end = day_start - timedelta(days=1), now - timedelta(days=1)
    last = db.scalar(
        select(func.max(MetricBucket.bucket_start)).where(MetricBucket.zone_id.in_(_zones(store.id)))
    )
    return Summary(
        as_of=now,
        visitors_today=Stat(
            value=_sum_in(db, store.id, day_start, now),
            previous=_sum_in(db, store.id, prev_start, prev_end),
        ),
        occupancy_now=Stat(value=_live(db, store.id, "area", now)),
        avg_dwell_seconds=Stat(
            value=_avg_dwell(db, store.id, "area", day_start, now),
            previous=_avg_dwell(db, store.id, "area", prev_start, prev_end),
        ),
        queue_length_now=Stat(value=_live(db, store.id, "queue", now)),
        avg_wait_seconds=Stat(
            value=_avg_dwell(db, store.id, "queue", day_start, now),
            previous=_avg_dwell(db, store.id, "queue", prev_start, prev_end),
        ),
        last_data_at=last,
    )


def timeseries(
    db: Session, store: Store, metric: str, granularity: str,
    start: datetime, end: datetime, kind: str | None = None, zone_id: str | None = None,
) -> Series:
    zones = _zones(store.id, kind, zone_id)
    if IS_SQLITE:
        return _timeseries_in_python(db, store, metric, granularity, start, end, zones)
    if metric == "dwell_avg":
        t = func.date_trunc(granularity, DwellSample.ended_at, store.timezone).label("t")
        rows = db.execute(
            select(t, func.avg(DwellSample.seconds))
            .where(DwellSample.zone_id.in_(zones), DwellSample.ended_at >= start, DwellSample.ended_at < end)
            .group_by(t).order_by(t)
        ).all()
    else:
        t = func.date_trunc(granularity, MetricBucket.bucket_start, store.timezone).label("t")
        per_zone = (
            select(t, MetricBucket.zone_id, _OVER_TIME[metric](MetricBucket.value).label("v"))
            .where(
                MetricBucket.zone_id.in_(zones),
                MetricBucket.metric == metric,
                MetricBucket.bucket_start >= start,
                MetricBucket.bucket_start < end,
            )
            .group_by(t, MetricBucket.zone_id)
            .subquery()
        )
        rows = db.execute(
            select(per_zone.c.t, func.sum(per_zone.c.v)).group_by(per_zone.c.t).order_by(per_zone.c.t)
        ).all()
    return Series(
        metric=metric, granularity=granularity,
        points=[Point(t=r[0], value=None if r[1] is None else round(float(r[1]), 2)) for r in rows],
    )


_PY_OVER_TIME = {
    "in": sum, "out": sum, "occupancy_peak": max,
    "occupancy_avg": lambda v: sum(v) / len(v), "dwell_avg": lambda v: sum(v) / len(v),
}


def _local_bucket(ts: datetime, granularity: str, tz: ZoneInfo) -> datetime:
    local = ts.astimezone(tz).replace(second=0, microsecond=0)
    if granularity in ("hour", "day"):
        local = local.replace(minute=0)
    if granularity == "day":
        local = local.replace(hour=0)
    return local.astimezone(timezone.utc)


def _timeseries_in_python(db: Session, store: Store, metric: str, granularity: str,
                          start: datetime, end: datetime, zones) -> Series:
    """SQLite has no timezone-aware date_trunc, so the same grouping is done here:
    each zone is combined over time, then zones are summed (dwell is one average)."""
    if metric == "dwell_avg":
        rows = db.execute(
            select(DwellSample.ended_at, DwellSample.seconds).where(
                DwellSample.zone_id.in_(zones), DwellSample.ended_at >= start, DwellSample.ended_at < end)
        ).all()
        rows = [(ts, "all", v) for ts, v in rows]
    else:
        rows = db.execute(
            select(MetricBucket.bucket_start, MetricBucket.zone_id, MetricBucket.value).where(
                MetricBucket.zone_id.in_(zones), MetricBucket.metric == metric,
                MetricBucket.bucket_start >= start, MetricBucket.bucket_start < end)
        ).all()
    tz = ZoneInfo(store.timezone)
    groups: dict[datetime, dict[str, list[float]]] = {}
    for ts, zone, value in rows:
        groups.setdefault(_local_bucket(ts, granularity, tz), {}).setdefault(zone, []).append(value)
    combine = _PY_OVER_TIME[metric]
    return Series(
        metric=metric, granularity=granularity,
        points=[
            Point(t=t, value=round(sum(combine(v) for v in per_zone.values()), 2))
            for t, per_zone in sorted(groups.items())
        ],
    )


def heatmap(db: Session, camera: Camera, start: datetime, end: datetime) -> HeatmapOut:
    total = np.zeros((HEATMAP_ROWS, HEATMAP_COLS), dtype=np.int64)
    grids = db.scalars(
        select(Heatmap.grid).where(
            Heatmap.camera_id == camera.id, Heatmap.hour_start >= start, Heatmap.hour_start < end
        )
    )
    for grid in grids:
        total += np.asarray(grid, dtype=np.int64)
    return HeatmapOut(rows=HEATMAP_ROWS, cols=HEATMAP_COLS, grid=total.tolist(), max=int(total.max()))
