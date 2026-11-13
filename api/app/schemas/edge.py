"""Wire contract between the edge agent and the cloud API.

Keep in step with edge/agent/contract.py.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ZoneKind = Literal["line", "area", "queue"]
Metric = Literal["in", "out", "occupancy_avg", "occupancy_peak"]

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
    profile: list[float] = Field(default_factory=list)


class CameraConfig(BaseModel):
    id: str
    name: str
    source: str | None = None
    subject: Literal["people", "birds"] = "people"
    rotation: Literal[0, 90, 180, 270] = 0
    zones: list[ZoneConfig] = Field(default_factory=list)
    birds: list[BirdProfile] = Field(default_factory=list)


class EdgeConfig(BaseModel):
    store_id: str
    timezone: str = "UTC"
    cameras: list[CameraConfig] = Field(default_factory=list)


class Bucket(BaseModel):
    camera_id: str
    zone_id: str
    metric: Metric
    bucket_start: datetime
    value: float


class DwellSample(BaseModel):
    zone_id: str
    ended_at: datetime
    seconds: float = Field(ge=0)


class Heatmap(BaseModel):
    camera_id: str
    hour_start: datetime
    grid: list[list[int]]


class ReferenceFrame(BaseModel):
    camera_id: str
    jpeg_base64: str = Field(max_length=4_000_000)


class BirdMinute(BaseModel):
    bird_id: str
    camera_id: str
    minute_start: datetime
    seen_s: float = Field(ge=0, le=120)
    active_s: float = Field(ge=0, le=120)
    rest_s: float = Field(ge=0, le=120)
    distance: float = Field(ge=0)
    bursts: int = Field(ge=0)
    chases: int = Field(ge=0)
    chased: int = Field(ge=0)
    zones: dict[str, float] = Field(default_factory=dict)


class AudioMinute(BaseModel):
    camera_id: str
    minute_start: datetime
    level_avg_db: float = Field(ge=-120, le=10)
    level_peak_db: float = Field(ge=-120, le=10)
    floor_db: float = Field(ge=-120, le=10)
    loud_s: float = Field(ge=0, le=120)
    calls: int = Field(ge=0, le=10_000)


class MetricsBatch(BaseModel):
    batch_id: str = Field(min_length=8, max_length=36)
    buckets: list[Bucket] = Field(default_factory=list, max_length=20_000)
    dwell_samples: list[DwellSample] = Field(default_factory=list, max_length=20_000)
    heatmaps: list[Heatmap] = Field(default_factory=list, max_length=200)
    reference_frames: list[ReferenceFrame] = Field(default_factory=list, max_length=50)
    bird_minutes: list[BirdMinute] = Field(default_factory=list, max_length=20_000)
    audio_minutes: list[AudioMinute] = Field(default_factory=list, max_length=20_000)


class IngestResult(BaseModel):
    duplicate: bool
    buckets: int
    dwell_samples: int
    heatmaps: int
    bird_minutes: int = 0
    audio_minutes: int = 0
    skipped: int
