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
    subject: Literal["people", "birds"] | None = None  # omit to keep the current one
    rotation: Literal[0, 90, 180, 270] | None = None    # omit to keep the current one


class CameraOut(BaseModel):
    id: str
    store_id: str
    name: str
    has_stream_url: bool
    has_reference_frame: bool
    reference_frame_at: datetime | None = None
    subject: str = "people"
    rotation: int = 0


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


def _histogram(v: list[float] | None) -> list[float] | None:
    if v is not None and (any(x < 0 for x in v) or not 0.98 <= sum(v) <= 1.02):
        raise ValueError("profile must be a colour histogram that sums to 1")
    return v


class BirdIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    profile: list[float] = Field(min_length=39, max_length=39)
    _profile = field_validator("profile")(_histogram)


class BirdUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    profile: list[float] | None = Field(default=None, min_length=39, max_length=39)
    _profile = field_validator("profile")(_histogram)


class BirdOut(BaseModel):
    id: str
    camera_id: str
    name: str
    colour: str  # CSS colour of the bird's main feathers


class BirdHour(BaseModel):
    t: datetime
    active_pct: float
    bursts: int


class BirdStats(BaseModel):
    bird: BirdOut
    seen_minutes: float
    active_pct: float      # share of seen time spent moving
    rest_pct: float
    bursts_per_hour: float
    chases_per_hour: float
    chased_per_hour: float
    distance_per_hour: float  # body lengths
    naughty_score: float   # 0..100, relative to the other birds in the period
    calm_score: float      # 0..100
    zones: dict[str, float]  # zone name -> share of seen time, %
    hours: list[BirdHour]


class BirdReport(BaseModel):
    start: datetime
    end: datetime
    birds: list[BirdStats]  # most naughty first
    most_naughty: str | None
    most_calm: str | None
    min_minutes: float


class SoundPoint(BaseModel):
    t: datetime
    calls: int
    level_avg_db: float
    level_peak_db: float


class SoundEvent(BaseModel):
    start: datetime
    end: datetime
    kind: Literal["noisy", "loud", "quiet"]
    detail: str


class SoundReport(BaseModel):
    start: datetime
    end: datetime
    has_sound: bool
    calls: int
    loud_minutes: float
    hours: list[SoundPoint]
    unusual: list[SoundEvent]
    baseline_days: int  # days of history the "usual" is based on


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
