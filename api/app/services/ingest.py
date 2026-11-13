"""Applies a batch from an edge device. Safe to call twice with the same batch."""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..db import IS_SQLITE
from ..models import AudioMinute, Bird, BirdMinute, Camera, Device, DwellSample, Heatmap, IngestedBatch, MetricBucket, Zone, new_id
from ..schemas.edge import HEATMAP_COLS, HEATMAP_ROWS, IngestResult, MetricsBatch

MAX_FRAME_BYTES = 2_000_000
CHUNK = 1000  # rows per statement; SQLite limits the number of bound values

# Both dialects support INSERT ... ON CONFLICT with the same clauses.
insert = sqlite_insert if IS_SQLITE else pg_insert


def _chunks(rows: list[dict]):
    for i in range(0, len(rows), CHUNK):
        yield rows[i:i + CHUNK]


def _valid_grid(grid: list[list[int]]) -> bool:
    return len(grid) == HEATMAP_ROWS and all(
        len(row) == HEATMAP_COLS and all(v >= 0 for v in row) for row in grid
    )


def apply_batch(db: Session, device: Device, batch: MetricsBatch) -> tuple[list[str], IngestResult]:
    """Returns the ids of cameras that got a new still, and the counts applied."""
    # Everything is checked against the device's own store: a device can never
    # write to another store's cameras or zones, whatever ids it sends.
    camera_ids = set(db.scalars(select(Camera.id).where(Camera.store_id == device.store_id)))
    zone_camera = dict(
        db.execute(
            select(Zone.id, Zone.camera_id)
            .join(Camera, Camera.id == Zone.camera_id)
            .where(Camera.store_id == device.store_id)
        ).all()
    )
    skipped = 0

    first_time = (
        db.execute(
            insert(IngestedBatch)
            .values(device_id=device.id, batch_id=batch.batch_id)
            .on_conflict_do_nothing()
            .returning(IngestedBatch.batch_id)
        ).first()
        is not None
    )

    rows = {}
    for b in batch.buckets:
        cam = zone_camera.get(b.zone_id)
        if cam is None:  # zone deleted since the device last fetched its config
            skipped += 1
            continue
        rows[(b.zone_id, b.metric, b.bucket_start)] = dict(
            id=new_id(), camera_id=cam, zone_id=b.zone_id, metric=b.metric,
            bucket_start=b.bucket_start, value=b.value,
        )
    for chunk in _chunks(list(rows.values())):
        stmt = insert(MetricBucket).values(chunk)
        db.execute(stmt.on_conflict_do_update(
            index_elements=["zone_id", "metric", "bucket_start"], set_={"value": stmt.excluded.value}
        ))

    dwell = 0
    if first_time:
        samples = [
            dict(id=new_id(), zone_id=d.zone_id, ended_at=d.ended_at, seconds=d.seconds)
            for d in batch.dwell_samples
            if d.zone_id in zone_camera
        ]
        skipped += len(batch.dwell_samples) - len(samples)
        for chunk in _chunks(samples):
            db.execute(insert(DwellSample).values(chunk))
        dwell = len(samples)

    heatmaps = 0
    for h in batch.heatmaps:
        if h.camera_id not in camera_ids or not _valid_grid(h.grid):
            skipped += 1
            continue
        stmt = insert(Heatmap).values(
            id=new_id(), camera_id=h.camera_id, hour_start=h.hour_start, grid=h.grid
        )
        db.execute(stmt.on_conflict_do_update(index_elements=["camera_id", "hour_start"], set_={"grid": stmt.excluded.grid}))
        heatmaps += 1

    bird_camera = dict(
        db.execute(
            select(Bird.id, Bird.camera_id).join(Camera, Camera.id == Bird.camera_id)
            .where(Camera.store_id == device.store_id)
        ).all()
    )
    bird_rows = {}
    for m in batch.bird_minutes:
        cam = bird_camera.get(m.bird_id)
        if cam is None:  # bird deleted, or not in this device's store
            skipped += 1
            continue
        zones = {k: v for k, v in m.zones.items() if zone_camera.get(k) == cam}
        bird_rows[(m.bird_id, m.minute_start)] = dict(
            id=new_id(), bird_id=m.bird_id, camera_id=cam, minute_start=m.minute_start,
            seen_s=m.seen_s, active_s=m.active_s, rest_s=m.rest_s, distance=m.distance,
            bursts=m.bursts, chases=m.chases, chased=m.chased, zones=zones,
        )
    for chunk in _chunks(list(bird_rows.values())):
        stmt = insert(BirdMinute).values(chunk)
        db.execute(stmt.on_conflict_do_update(
            index_elements=["bird_id", "minute_start"],
            set_={k: getattr(stmt.excluded, k) for k in
                  ("seen_s", "active_s", "rest_s", "distance", "bursts", "chases", "chased", "zones")},
        ))

    audio_rows = {}
    for a in batch.audio_minutes:
        if a.camera_id not in camera_ids:
            skipped += 1
            continue
        audio_rows[(a.camera_id, a.minute_start)] = dict(
            id=new_id(), camera_id=a.camera_id, minute_start=a.minute_start, level_avg_db=a.level_avg_db,
            level_peak_db=a.level_peak_db, floor_db=a.floor_db, loud_s=a.loud_s, calls=a.calls,
        )
    for chunk in _chunks(list(audio_rows.values())):
        stmt = insert(AudioMinute).values(chunk)
        db.execute(stmt.on_conflict_do_update(
            index_elements=["camera_id", "minute_start"],
            set_={k: getattr(stmt.excluded, k) for k in ("level_avg_db", "level_peak_db", "floor_db", "loud_s", "calls")},
        ))

    now = datetime.now(timezone.utc)
    new_stills: list[str] = []
    for f in batch.reference_frames:
        try:
            jpeg = base64.b64decode(f.jpeg_base64, validate=True)
        except (binascii.Error, ValueError):
            skipped += 1
            continue
        if f.camera_id not in camera_ids or not jpeg.startswith(b"\xff\xd8") or len(jpeg) > MAX_FRAME_BYTES:
            skipped += 1
            continue
        camera = db.get(Camera, f.camera_id)
        camera.reference_frame = jpeg
        camera.reference_frame_at = now
        new_stills.append(camera.id)

    device.last_seen_at = now
    db.commit()
    return new_stills, IngestResult(
        duplicate=not first_time, buckets=len(rows), dwell_samples=dwell,
        heatmaps=heatmaps, bird_minutes=len(bird_rows), audio_minutes=len(audio_rows), skipped=skipped,
    )
