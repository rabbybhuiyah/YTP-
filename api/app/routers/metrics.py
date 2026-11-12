from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..schemas.api import Granularity, HeatmapOut, Series, SeriesMetric, Summary
from ..schemas.edge import ZoneKind
from ..services import queries
from ..services.tenancy import Ctx, camera_for, get_ctx, store_for, zone_for

router = APIRouter(tags=["metrics"])
MAX_POINTS = 5000
_STEP = {"minute": 60, "hour": 3600, "day": 86400}


def _range(start: datetime | None, end: datetime | None, default: timedelta) -> tuple[datetime, datetime]:
    end = end or datetime.now(timezone.utc)
    start = start or end - default
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(status_code=422, detail="from and to must include a UTC offset")
    if start >= end:
        raise HTTPException(status_code=422, detail="from must be before to")
    return start, end


@router.get("/stores/{store_id}/summary", response_model=Summary)
def summary(store_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    return queries.summary(db, store_for(db, ctx, store_id))


@router.get("/stores/{store_id}/timeseries", response_model=Series)
def timeseries(
    store_id: str,
    metric: SeriesMetric,
    granularity: Granularity = "hour",
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    kind: ZoneKind | None = None,
    zone_id: str | None = None,
    ctx: Ctx = Depends(get_ctx),
    db: Session = Depends(get_db),
):
    store = store_for(db, ctx, store_id)
    if zone_id:
        zone_for(db, ctx, zone_id)
    start, end = _range(start, end, timedelta(days=1))
    if (end - start).total_seconds() / _STEP[granularity] > MAX_POINTS:
        raise HTTPException(status_code=422, detail="Range too long for this granularity")
    return queries.timeseries(db, store, metric, granularity, start, end, kind, zone_id)


@router.get("/cameras/{camera_id}/heatmap", response_model=HeatmapOut)
def heatmap(
    camera_id: str,
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    ctx: Ctx = Depends(get_ctx),
    db: Session = Depends(get_db),
):
    camera = camera_for(db, ctx, camera_id)
    start, end = _range(start, end, timedelta(days=1))
    return queries.heatmap(db, camera, start, end)
