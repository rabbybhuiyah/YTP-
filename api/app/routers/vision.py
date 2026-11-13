"""Google Cloud Vision scene description for a camera's still image."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import VisionSetting
from ..schemas.api import VisionIn, VisionLatest, VisionOut
from ..services import vision
from ..services.tenancy import Ctx, camera_for, get_ctx, require_writer

router = APIRouter(tags=["vision"])


def _out(db: Session, camera_id: str) -> VisionOut:
    last = vision.latest(db, camera_id)
    return VisionOut(
        configured=vision.get_annotator() is not None,
        enabled=vision.is_enabled(db, camera_id),
        interval_minutes=settings.vision_interval_minutes,
        latest=None if last is None else VisionLatest(
            analysed_at=last.analysed_at, labels=last.labels, objects=last.objects, error=last.error),
    )


@router.get("/cameras/{camera_id}/vision", response_model=VisionOut)
def get_vision(camera_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    return _out(db, camera_for(db, ctx, camera_id).id)


@router.put("/cameras/{camera_id}/vision", response_model=VisionOut)
def set_vision(camera_id: str, body: VisionIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    setting = db.get(VisionSetting, camera.id) or VisionSetting(camera_id=camera.id)
    setting.enabled = body.enabled
    db.add(setting)
    db.commit()
    return _out(db, camera.id)


@router.post("/cameras/{camera_id}/vision/analyse", response_model=VisionOut)
def analyse_now(camera_id: str, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    annotator = vision.get_annotator()
    if annotator is None:
        raise HTTPException(status_code=409, detail="Google Vision is not set up: no API key on the server")
    if not vision.is_enabled(db, camera.id):
        raise HTTPException(status_code=409, detail="Turn on scene description for this camera first")
    try:
        vision.analyse(db, camera, annotator)
    except ValueError:
        raise HTTPException(status_code=409, detail="This camera has no still image yet")
    return _out(db, camera.id)
