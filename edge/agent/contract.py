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


class BirdProfile(BaseModel):
    id: str
    name: str
    profile: list[float] = Field(default_factory=list)  # colour histogram, see agent/birds.py


class CameraConfig(BaseModel):
    id: str
    name: str
    source: str | None = None
    subject: Literal["people", "birds"] = "people"
    rotation: Literal[0, 90, 180, 270] = 0  # degrees clockwise, applied to every frame
    zones: list[ZoneConfig] = Field(default_factory=list)
    birds: list[BirdProfile] = Field(default_factory=list)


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


class BirdMinute(BaseModel):
    bird_id: str
    camera_id: str
    minute_start: datetime
    seen_s: float
    active_s: float
    rest_s: float
    distance: float  # body lengths
    bursts: int
    chases: int
    chased: int
    zones: dict[str, float] = Field(default_factory=dict)  # zone id -> seconds


class AudioMinute(BaseModel):
    camera_id: str
    minute_start: datetime
    level_avg_db: float   # dB relative to full scale; quieter is more negative
    level_peak_db: float
    floor_db: float       # background level
    loud_s: float         # seconds well above the background
    calls: int            # chirps/squawks: jumps well above the background


class MetricsBatch(BaseModel):
    # Lets the cloud recognise a retried upload and not apply it twice.
    batch_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    buckets: list[Bucket] = Field(default_factory=list)
    dwell_samples: list[DwellSample] = Field(default_factory=list)
    heatmaps: list[Heatmap] = Field(default_factory=list)
    reference_frames: list[ReferenceFrame] = Field(default_factory=list)
    bird_minutes: list[BirdMinute] = Field(default_factory=list)
    audio_minutes: list[AudioMinute] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.buckets or self.dwell_samples or self.heatmaps or self.reference_frames
                    or self.bird_minutes or self.audio_minutes)
