"""Endpoints called by edge devices, authenticated with a device token."""
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Camera, Device, Store, Zone
from ..schemas.edge import CameraConfig, EdgeConfig, IngestResult, MetricsBatch, ZoneConfig
from ..security import decrypt
from ..services.ingest import apply_batch
from ..services.vision import analyse_if_due
from ..services.tenancy import get_device

router = APIRouter(prefix="/edge/v1", tags=["edge"])


@router.get("/config", response_model=EdgeConfig)
def config(device: Device = Depends(get_device), db: Session = Depends(get_db)):
    store = db.get(Store, device.store_id)
    cameras = db.scalars(select(Camera).where(Camera.store_id == store.id).order_by(Camera.name)).all()
    zones = db.scalars(
        select(Zone).where(Zone.camera_id.in_([c.id for c in cameras])).order_by(Zone.created_at)
    ).all()
    device.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    return EdgeConfig(
        store_id=store.id,
        timezone=store.timezone,
        cameras=[
            CameraConfig(
                id=c.id, name=c.name,
                source=decrypt(c.rtsp_url_encrypted) if c.rtsp_url_encrypted else None,
                zones=[
                    ZoneConfig(id=z.id, kind=z.kind, name=z.name, points=z.points, settings=z.settings)
                    for z in zones if z.camera_id == c.id
                ],
            )
            for c in cameras
        ],
    )


@router.post("/metrics", response_model=IngestResult)
def metrics(
    batch: MetricsBatch, background: BackgroundTasks,
    device: Device = Depends(get_device), db: Session = Depends(get_db),
):
    new_stills, result = apply_batch(db, device, batch)
    for camera_id in new_stills:  # after the response, so the device is not kept waiting
        background.add_task(analyse_if_due, camera_id)
    return result
