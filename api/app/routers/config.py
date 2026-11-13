"""Stores, cameras, zones and devices."""
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Camera, Device, Store, Zone
from ..schemas.api import (
    CameraIn, CameraOut, DeviceCreated, DeviceIn, DeviceOut, StoreIn, StoreOut, ZoneIn, ZoneOut,
)
from ..security import encrypt, new_token, token_hash
from ..services.tenancy import Ctx, camera_for, device_for, get_ctx, require_writer, store_for, zone_for

router = APIRouter(tags=["config"])


def rotate_point(x: float, y: float, turns: int) -> tuple[float, float]:
    """Where a normalised point lands after turning the picture clockwise `turns` x 90 degrees."""
    for _ in range(turns % 4):
        x, y = 1 - y, x
    return round(x, 6), round(y, 6)


def _camera_out(c: Camera) -> CameraOut:
    return CameraOut(
        id=c.id, store_id=c.store_id, name=c.name,
        has_stream_url=bool(c.rtsp_url_encrypted), has_reference_frame=c.reference_frame_at is not None,
        reference_frame_at=c.reference_frame_at, subject=c.subject, rotation=c.rotation,
    )


# Stores ---------------------------------------------------------------------

@router.get("/stores", response_model=list[StoreOut])
def list_stores(ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    return db.scalars(select(Store).where(Store.org_id == ctx.org_id).order_by(Store.name)).all()


@router.post("/stores", response_model=StoreOut, status_code=201)
def create_store(body: StoreIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    store = Store(org_id=ctx.org_id, name=body.name, timezone=body.timezone)
    db.add(store)
    db.commit()
    return store


@router.get("/stores/{store_id}", response_model=StoreOut)
def get_store(store_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    return store_for(db, ctx, store_id)


@router.patch("/stores/{store_id}", response_model=StoreOut)
def update_store(store_id: str, body: StoreIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    store = store_for(db, ctx, store_id)
    store.name, store.timezone = body.name, body.timezone
    db.commit()
    return store


@router.delete("/stores/{store_id}", status_code=204)
def delete_store(store_id: str, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    db.delete(store_for(db, ctx, store_id))
    db.commit()


# Cameras --------------------------------------------------------------------

@router.get("/stores/{store_id}/cameras", response_model=list[CameraOut])
def list_cameras(store_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    store = store_for(db, ctx, store_id)
    cams = db.scalars(select(Camera).where(Camera.store_id == store.id).order_by(Camera.name)).all()
    return [_camera_out(c) for c in cams]


@router.post("/stores/{store_id}/cameras", response_model=CameraOut, status_code=201)
def create_camera(store_id: str, body: CameraIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    store = store_for(db, ctx, store_id)
    camera = Camera(
        store_id=store.id, name=body.name,
        rtsp_url_encrypted=encrypt(body.rtsp_url) if body.rtsp_url else None,
        subject=body.subject or "people",
    )
    db.add(camera)
    db.commit()
    return _camera_out(camera)


@router.get("/cameras/{camera_id}", response_model=CameraOut)
def get_camera(camera_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    return _camera_out(camera_for(db, ctx, camera_id))


@router.patch("/cameras/{camera_id}", response_model=CameraOut)
def update_camera(camera_id: str, body: CameraIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    camera.name = body.name
    if body.subject is not None:
        camera.subject = body.subject
    if body.rotation is not None and body.rotation != camera.rotation:
        # Zones were drawn on the old picture: turn them with it so they stay on the same spots.
        turns = ((body.rotation - camera.rotation) % 360) // 90
        for zone in db.scalars(select(Zone).where(Zone.camera_id == camera.id)):
            zone.points = [list(rotate_point(x, y, turns)) for x, y in zone.points]
        camera.rotation = body.rotation
    if body.rtsp_url is not None:  # omit to keep the stored URL, "" to clear it
        camera.rtsp_url_encrypted = encrypt(body.rtsp_url) if body.rtsp_url else None
    db.commit()
    return _camera_out(camera)


@router.delete("/cameras/{camera_id}", status_code=204)
def delete_camera(camera_id: str, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    db.delete(camera_for(db, ctx, camera_id))
    db.commit()


@router.get("/cameras/{camera_id}/reference-frame")
def reference_frame(camera_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    jpeg = db.scalar(select(Camera.reference_frame).where(Camera.id == camera.id))
    if not jpeg:
        raise HTTPException(status_code=404, detail="No reference frame yet")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000, immutable"})


# Zones ----------------------------------------------------------------------

@router.get("/cameras/{camera_id}/zones", response_model=list[ZoneOut])
def list_zones(camera_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    return db.scalars(select(Zone).where(Zone.camera_id == camera.id).order_by(Zone.created_at)).all()


@router.get("/stores/{store_id}/zones", response_model=list[ZoneOut])
def list_store_zones(store_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    store = store_for(db, ctx, store_id)
    return db.scalars(
        select(Zone).join(Camera, Camera.id == Zone.camera_id)
        .where(Camera.store_id == store.id).order_by(Zone.created_at)
    ).all()


@router.post("/cameras/{camera_id}/zones", response_model=ZoneOut, status_code=201)
def create_zone(camera_id: str, body: ZoneIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    zone = Zone(camera_id=camera.id, kind=body.kind, name=body.name,
                points=[list(p) for p in body.points], settings=body.settings)
    db.add(zone)
    db.commit()
    return zone


@router.patch("/zones/{zone_id}", response_model=ZoneOut)
def update_zone(zone_id: str, body: ZoneIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    zone = zone_for(db, ctx, zone_id)
    if body.kind != zone.kind:
        raise HTTPException(status_code=422, detail="A zone's kind cannot change; delete it and draw a new one")
    zone.name, zone.points, zone.settings = body.name, [list(p) for p in body.points], body.settings
    db.commit()
    return zone


@router.delete("/zones/{zone_id}", status_code=204)
def delete_zone(zone_id: str, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    db.delete(zone_for(db, ctx, zone_id))
    db.commit()


# Devices --------------------------------------------------------------------

@router.get("/stores/{store_id}/devices", response_model=list[DeviceOut])
def list_devices(store_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    store = store_for(db, ctx, store_id)
    return db.scalars(select(Device).where(Device.store_id == store.id).order_by(Device.name)).all()


@router.post("/stores/{store_id}/devices", response_model=DeviceCreated, status_code=201)
def create_device(store_id: str, body: DeviceIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    store = store_for(db, ctx, store_id)
    token = new_token("rvd")
    device = Device(store_id=store.id, name=body.name, token_hash=token_hash(token))
    db.add(device)
    db.commit()
    return DeviceCreated(id=device.id, store_id=device.store_id, name=device.name,
                         last_seen_at=None, token=token)


@router.delete("/devices/{device_id}", status_code=204)
def delete_device(device_id: str, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    db.delete(device_for(db, ctx, device_id))
    db.commit()
