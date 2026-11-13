from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, ForeignKey, Index, LargeBinary, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import TypeDecorator
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class UTCDateTime(TypeDecorator):
    """A timestamp that is always timezone-aware UTC in Python.

    PostgreSQL stores it as timestamptz. SQLite has no timezones, so values are
    converted to UTC on the way in and labelled UTC on the way out.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and dialect.name == "sqlite":
            if value.tzinfo is None:
                raise ValueError("naive datetime given for a UTC column")
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


Json = JSON().with_variant(JSONB(), "postgresql")


def new_id() -> str:
    return str(uuid.uuid4())


def pk() -> Mapped[str]:
    return mapped_column(String(36), primary_key=True, default=new_id)


def fk(target: str, **kw) -> Mapped[str]:
    return mapped_column(String(36), ForeignKey(target, ondelete="CASCADE"), index=True, **kw)


def created() -> Mapped[datetime]:
    return mapped_column(UTCDateTime, server_default=func.now())


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[str] = pk()
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = created()


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = pk()
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = created()


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "org_id"),)
    id: Mapped[str] = pk()
    user_id: Mapped[str] = fk("users.id")
    org_id: Mapped[str] = fk("organizations.id")
    role: Mapped[str] = mapped_column(String(20))  # owner | admin | viewer


class UserSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = fk("users.id")
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Store(Base):
    __tablename__ = "stores"
    id: Mapped[str] = pk()
    org_id: Mapped[str] = fk("organizations.id")
    name: Mapped[str] = mapped_column(String(200))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    created_at: Mapped[datetime] = created()


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[str] = pk()
    store_id: Mapped[str] = fk("stores.id")
    name: Mapped[str] = mapped_column(String(200))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = created()


class Camera(Base):
    __tablename__ = "cameras"
    id: Mapped[str] = pk()
    store_id: Mapped[str] = fk("stores.id")
    name: Mapped[str] = mapped_column(String(200))
    rtsp_url_encrypted: Mapped[str | None] = mapped_column(String(2000))
    reference_frame: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    reference_frame_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # What the camera watches: "people" (counting, queues) or "birds" (per-bird behaviour)
    subject: Mapped[str] = mapped_column(String(10), default="people", server_default="people")
    # Degrees clockwise the picture is turned before analysis (e.g. 180 for a ceiling mount)
    rotation: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = created()


class Zone(Base):
    __tablename__ = "zones"
    id: Mapped[str] = pk()
    camera_id: Mapped[str] = fk("cameras.id")
    kind: Mapped[str] = mapped_column(String(10))  # line | area | queue
    name: Mapped[str] = mapped_column(String(200))
    points: Mapped[list] = mapped_column(Json)
    settings: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = created()


class MetricBucket(Base):
    __tablename__ = "metric_buckets"
    __table_args__ = (
        UniqueConstraint("zone_id", "metric", "bucket_start", name="uq_metric_bucket"),
        Index("ix_metric_buckets_camera_time", "camera_id", "bucket_start"),
    )
    id: Mapped[str] = pk()
    camera_id: Mapped[str] = mapped_column(String(36), ForeignKey("cameras.id", ondelete="CASCADE"))
    zone_id: Mapped[str] = mapped_column(String(36), ForeignKey("zones.id", ondelete="CASCADE"))
    metric: Mapped[str] = mapped_column(String(30))
    bucket_start: Mapped[datetime] = mapped_column(UTCDateTime)
    value: Mapped[float] = mapped_column(Float)


class DwellSample(Base):
    __tablename__ = "dwell_samples"
    __table_args__ = (Index("ix_dwell_zone_time", "zone_id", "ended_at"),)
    id: Mapped[str] = pk()
    zone_id: Mapped[str] = mapped_column(String(36), ForeignKey("zones.id", ondelete="CASCADE"))
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime)
    seconds: Mapped[float] = mapped_column(Float)


class Heatmap(Base):
    __tablename__ = "heatmaps"
    __table_args__ = (UniqueConstraint("camera_id", "hour_start", name="uq_heatmap"),)
    id: Mapped[str] = pk()
    camera_id: Mapped[str] = fk("cameras.id")
    hour_start: Mapped[datetime] = mapped_column(UTCDateTime)
    grid: Mapped[list] = mapped_column(Json)


class IngestedBatch(Base):
    """Batches already applied, so a retried upload does not duplicate dwell samples."""

    __tablename__ = "ingested_batches"
    device_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    batch_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    received_at: Mapped[datetime] = created()


class VisionSetting(Base):
    """Per-camera switch for Google Cloud Vision scene description (off unless turned on)."""

    __tablename__ = "vision_settings"
    camera_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("cameras.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class VisionResult(Base):
    __tablename__ = "vision_results"
    __table_args__ = (Index("ix_vision_results_camera_time", "camera_id", "analysed_at"),)
    id: Mapped[str] = pk()
    camera_id: Mapped[str] = mapped_column(String(36), ForeignKey("cameras.id", ondelete="CASCADE"))
    analysed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    labels: Mapped[list] = mapped_column(Json, default=list)   # [{"name", "score"}]
    objects: Mapped[list] = mapped_column(Json, default=list)  # [{"name", "score", "box": [x1, y1, x2, y2]}]
    error: Mapped[str | None] = mapped_column(String(500))


class Bird(Base):
    """A bird the owner named; recognised by its colour profile."""

    __tablename__ = "birds"
    id: Mapped[str] = pk()
    camera_id: Mapped[str] = fk("cameras.id")
    name: Mapped[str] = mapped_column(String(100))
    profile: Mapped[list] = mapped_column(Json)  # colour histogram from the agent
    created_at: Mapped[datetime] = created()


class BirdMinute(Base):
    __tablename__ = "bird_minutes"
    __table_args__ = (UniqueConstraint("bird_id", "minute_start", name="uq_bird_minute"),)
    id: Mapped[str] = pk()
    bird_id: Mapped[str] = fk("birds.id")
    camera_id: Mapped[str] = fk("cameras.id")
    minute_start: Mapped[datetime] = mapped_column(UTCDateTime)
    seen_s: Mapped[float] = mapped_column(Float)
    active_s: Mapped[float] = mapped_column(Float)
    rest_s: Mapped[float] = mapped_column(Float)
    distance: Mapped[float] = mapped_column(Float)  # body lengths
    bursts: Mapped[int] = mapped_column(Integer)
    chases: Mapped[int] = mapped_column(Integer)
    chased: Mapped[int] = mapped_column(Integer)
    zones: Mapped[dict] = mapped_column(Json, default=dict)  # zone id -> seconds


class AudioMinute(Base):
    """One minute of sound from a camera's microphone."""

    __tablename__ = "audio_minutes"
    __table_args__ = (UniqueConstraint("camera_id", "minute_start", name="uq_audio_minute"),)
    id: Mapped[str] = pk()
    camera_id: Mapped[str] = fk("cameras.id")
    minute_start: Mapped[datetime] = mapped_column(UTCDateTime)
    level_avg_db: Mapped[float] = mapped_column(Float)
    level_peak_db: Mapped[float] = mapped_column(Float)
    floor_db: Mapped[float] = mapped_column(Float)
    loud_s: Mapped[float] = mapped_column(Float)
    calls: Mapped[int] = mapped_column(Integer)
