"""Scene description with Google Cloud Vision.

Only the blurred stills the edge agent already sends are analysed, at most once
per camera every `vision_interval_minutes`, and only for cameras where it was
switched on. Without GOOGLE_VISION_API_KEY nothing is sent to Google.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import SessionLocal
from ..models import Camera, VisionResult, VisionSetting

log = logging.getLogger("vision")
MAX_LABELS = 10
MAX_OBJECTS = 20


class Annotator(Protocol):
    def annotate(self, jpeg: bytes) -> tuple[list[dict], list[dict]]:
        """Returns (labels, objects) for one image."""
        ...


class GoogleAnnotator:
    def __init__(self, api_key: str):
        from google.cloud import vision

        self._vision = vision
        self._client = vision.ImageAnnotatorClient(client_options={"api_key": api_key})

    def annotate(self, jpeg: bytes) -> tuple[list[dict], list[dict]]:
        v = self._vision
        response = self._client.annotate_image({
            "image": {"content": jpeg},
            "features": [
                {"type_": v.Feature.Type.LABEL_DETECTION, "max_results": MAX_LABELS},
                {"type_": v.Feature.Type.OBJECT_LOCALIZATION, "max_results": MAX_OBJECTS},
            ],
        })
        if response.error.message:
            raise RuntimeError(response.error.message)
        labels = [{"name": a.description, "score": round(a.score, 3)} for a in response.label_annotations]
        objects = []
        for o in response.localized_object_annotations:
            xs = [p.x for p in o.bounding_poly.normalized_vertices]
            ys = [p.y for p in o.bounding_poly.normalized_vertices]
            if xs and ys:
                objects.append({"name": o.name, "score": round(o.score, 3),
                                "box": [round(min(xs), 4), round(min(ys), 4), round(max(xs), 4), round(max(ys), 4)]})
        return labels, objects


_annotator: Annotator | None = None


def get_annotator() -> Annotator | None:
    """The process-wide annotator, or None when no API key is configured."""
    global _annotator
    if _annotator is None and settings.google_vision_api_key:
        _annotator = GoogleAnnotator(settings.google_vision_api_key)
    return _annotator


def set_annotator(annotator: Annotator | None) -> None:
    """For tests."""
    global _annotator
    _annotator = annotator


def is_enabled(db: Session, camera_id: str) -> bool:
    setting = db.get(VisionSetting, camera_id)
    return bool(setting and setting.enabled)


def latest(db: Session, camera_id: str) -> VisionResult | None:
    return db.scalar(
        select(VisionResult).where(VisionResult.camera_id == camera_id)
        .order_by(VisionResult.analysed_at.desc()).limit(1)
    )


def analyse(db: Session, camera: Camera, annotator: Annotator) -> VisionResult:
    """Analyses the camera's current still and stores the result (or the error)."""
    jpeg = db.scalar(select(Camera.reference_frame).where(Camera.id == camera.id))
    if not jpeg:
        raise ValueError("no still image yet")
    result = VisionResult(camera_id=camera.id, analysed_at=datetime.now(timezone.utc), labels=[], objects=[])
    try:
        result.labels, result.objects = annotator.annotate(jpeg)
    except Exception as exc:  # stored and shown in the dashboard (bad key, billing off, quota...)
        log.warning("Google Vision failed for camera %s: %s", camera.id, exc)
        result.error = str(exc)[:500]
    db.add(result)
    db.commit()
    return result


def analyse_if_due(camera_id: str) -> None:
    """Runs after an upload with a new still. Opens its own session (background task)."""
    annotator = get_annotator()
    if annotator is None:
        return
    with SessionLocal() as db:
        if not is_enabled(db, camera_id):
            return
        last = latest(db, camera_id)
        due = timedelta(minutes=settings.vision_interval_minutes)
        if last is not None and datetime.now(timezone.utc) - last.analysed_at < due:
            return
        camera = db.get(Camera, camera_id)
        if camera is not None:
            analyse(db, camera, annotator)
