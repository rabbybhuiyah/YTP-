"""Birds of a camera: naming, profiles and the behaviour report."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Bird
from ..schemas.api import BirdIn, BirdOut, BirdReport, BirdUpdate, SoundReport
from ..services import birds as bird_service
from ..services import sound as sound_service
from ..services.tenancy import Ctx, bird_for, camera_for, get_ctx, require_writer

router = APIRouter(tags=["birds"])
MAX_BIRDS = 20


@router.get("/cameras/{camera_id}/birds", response_model=list[BirdOut])
def list_birds(camera_id: str, ctx: Ctx = Depends(get_ctx), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    birds = db.scalars(select(Bird).where(Bird.camera_id == camera.id).order_by(Bird.created_at)).all()
    return [bird_service.bird_out(b) for b in birds]


@router.post("/cameras/{camera_id}/birds", response_model=BirdOut, status_code=201)
def add_bird(camera_id: str, body: BirdIn, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    camera = camera_for(db, ctx, camera_id)
    existing = db.scalars(select(Bird).where(Bird.camera_id == camera.id)).all()
    if len(existing) >= MAX_BIRDS:
        raise HTTPException(status_code=409, detail=f"A camera can have at most {MAX_BIRDS} birds")
    if any(b.name.lower() == body.name.strip().lower() for b in existing):
        raise HTTPException(status_code=409, detail=f"There is already a bird called {body.name.strip()}")
    bird = Bird(camera_id=camera.id, name=body.name.strip(), profile=body.profile)
    db.add(bird)
    db.commit()
    return bird_service.bird_out(bird)


@router.patch("/birds/{bird_id}", response_model=BirdOut)
def update_bird(bird_id: str, body: BirdUpdate, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    bird = bird_for(db, ctx, bird_id)
    if body.name is not None:
        bird.name = body.name.strip()
    if body.profile is not None:
        bird.profile = body.profile
    db.commit()
    return bird_service.bird_out(bird)


@router.delete("/birds/{bird_id}", status_code=204)
def delete_bird(bird_id: str, ctx: Ctx = Depends(require_writer), db: Session = Depends(get_db)):
    db.delete(bird_for(db, ctx, bird_id))
    db.commit()


@router.get("/cameras/{camera_id}/birds/report", response_model=BirdReport)
def bird_report(
    camera_id: str,
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    ctx: Ctx = Depends(get_ctx),
    db: Session = Depends(get_db),
):
    camera = camera_for(db, ctx, camera_id)
    end = end or datetime.now(timezone.utc)
    start = start or end - timedelta(days=1)
    if start.tzinfo is None or end.tzinfo is None or start >= end or end - start > timedelta(days=93):
        raise HTTPException(status_code=422, detail="from/to must include a UTC offset, from < to, at most 93 days")
    return bird_service.report(db, camera, start, end)


@router.get("/cameras/{camera_id}/sound/report", response_model=SoundReport)
def sound_report(
    camera_id: str,
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    ctx: Ctx = Depends(get_ctx),
    db: Session = Depends(get_db),
):
    camera = camera_for(db, ctx, camera_id)
    end = end or datetime.now(timezone.utc)
    start = start or end - timedelta(days=1)
    if start.tzinfo is None or end.tzinfo is None or start >= end or end - start > timedelta(days=31):
        raise HTTPException(status_code=422, detail="from/to must include a UTC offset, from < to, at most 31 days")
    return sound_service.report(db, camera, start, end)
