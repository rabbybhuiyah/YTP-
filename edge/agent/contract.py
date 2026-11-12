"""Wire contract between the edge agent and the cloud API.

Mirrors api/app/schemas/edge.py. Zone points are normalised to 0..1 of the
frame so they survive a change of camera resolution.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ZoneKind = Literal["line", "area", "queue"]

HEATMAP_ROWS = 36
HEATMAP_COLS = 64


class ZoneConfig(BaseModel):
    id: str
    kind: ZoneKind
    name: str
    points: list[tuple[float, float]]
    settings: dict = Field(default_factory=dict)


class CameraConfig(BaseModel):
    id: str
    name: str
    source: str | None = None
    zones: list[ZoneConfig] = Field(default_factory=list)


class EdgeConfig(BaseModel):
    store_id: str
    timezone: str = "UTC"
    cameras: list[CameraConfig] = Field(default_factory=list)


class Bucket(BaseModel):
    camera_id: str
    zone_id: str
    metric: str  # in | out | occupancy_avg | occupancy_peak
    bucket_start: datetime
    value: float


class DwellSample(BaseModel):
    zone_id: str
    ended_at: datetime
    seconds: float


class Heatmap(BaseModel):
    camera_id: str
    hour_start: datetime
    grid: list[list[int]]


class ReferenceFrame(BaseModel):
    camera_id: str
    jpeg_base64: str


class MetricsBatch(BaseModel):
    # Lets the cloud recognise a retried upload and not apply it twice.
    batch_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    buckets: list[Bucket] = Field(default_factory=list)
    dwell_samples: list[DwellSample] = Field(default_factory=list)
    heatmaps: list[Heatmap] = Field(default_factory=list)
    reference_frames: list[ReferenceFrame] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.buckets or self.dwell_samples or self.heatmaps or self.reference_frames)
