from __future__ import annotations

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from .edge import ZoneKind


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Signup(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    org_name: str = Field(min_length=1, max_length=200)


class Login(BaseModel):
    email: EmailStr
    password: str


class Me(BaseModel):
    user_id: str
    email: str
    org_id: str
    org_name: str
    role: str


def _check_tz(v: str) -> str:
    try:
        ZoneInfo(v)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("unknown timezone") from exc
    return v


class StoreIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    timezone: str = "UTC"
    _tz = field_validator("timezone")(_check_tz)


class StoreOut(ORM):
    id: str
    name: str
    timezone: str


class CameraIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    rtsp_url: str | None = Field(default=None, max_length=1000)


class CameraOut(BaseModel):
    id: str
    store_id: str
    name: str
    has_stream_url: bool
    has_reference_frame: bool
    reference_frame_at: datetime | None = None


class ZoneIn(BaseModel):
    kind: ZoneKind
    name: str = Field(min_length=1, max_length=200)
    points: list[tuple[float, float]]
    settings: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _shape(self) -> "ZoneIn":
        need = 2 if self.kind == "line" else 3
        if self.kind == "line" and len(self.points) != 2:
            raise ValueError("a line needs exactly 2 points")
        if len(self.points) < need or len(self.points) > 50:
            raise ValueError(f"a {self.kind} zone needs between {need} and 50 points")
        if any(not (0 <= x <= 1 and 0 <= y <= 1) for x, y in self.points):
            raise ValueError("points must be normalised to 0..1")
        return self


class ZoneOut(ORM):
    id: str
    camera_id: str
    kind: str
    name: str
    points: list[tuple[float, float]]
    settings: dict


class DeviceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class DeviceOut(ORM):
    id: str
    store_id: str
    name: str
    last_seen_at: datetime | None


class DeviceCreated(DeviceOut):
    token: str  # shown once


class VisionObject(BaseModel):
    name: str
    score: float
    box: tuple[float, float, float, float]


class VisionLabel(BaseModel):
    name: str
    score: float


class VisionLatest(BaseModel):
    analysed_at: datetime
    labels: list[VisionLabel]
    objects: list[VisionObject]
    error: str | None


class VisionOut(BaseModel):
    configured: bool  # an API key is set on the server
    enabled: bool
    interval_minutes: float
    latest: VisionLatest | None


class VisionIn(BaseModel):
    enabled: bool


class Stat(BaseModel):
    value: float | None
    previous: float | None = None


class Summary(BaseModel):
    as_of: datetime
    visitors_today: Stat
    occupancy_now: Stat
    avg_dwell_seconds: Stat
    queue_length_now: Stat
    avg_wait_seconds: Stat
    last_data_at: datetime | None


class Point(BaseModel):
    t: datetime
    value: float | None


SeriesMetric = Literal["in", "out", "occupancy_avg", "occupancy_peak", "dwell_avg"]
Granularity = Literal["minute", "hour", "day"]


class Series(BaseModel):
    metric: SeriesMetric
    granularity: Granularity
    points: list[Point]


class HeatmapOut(BaseModel):
    rows: int
    cols: int
    grid: list[list[int]]
    max: int
