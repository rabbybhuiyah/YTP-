"""Sound report: calls and loudness over time, and what is unusual for the hour."""
from __future__ import annotations

import math
import statistics
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AudioMinute, Camera, Store
from ..schemas.api import SoundEvent, SoundPoint, SoundReport

BASELINE_DAYS = 7
MIN_BASELINE_MINUTES = 60 * 3  # need about three days of the same hour before judging "unusual"


def _hour(ts: datetime, tz: ZoneInfo) -> datetime:
    return ts.astimezone(tz).replace(minute=0, second=0, microsecond=0)


def report(db: Session, camera: Camera, start: datetime, end: datetime) -> SoundReport:
    tz = ZoneInfo(db.get(Store, camera.store_id).timezone)
    history_start = start - timedelta(days=BASELINE_DAYS)
    rows = db.scalars(
        select(AudioMinute).where(AudioMinute.camera_id == camera.id, AudioMinute.minute_start >= history_start,
                                  AudioMinute.minute_start < end).order_by(AudioMinute.minute_start)
    ).all()
    recent = [r for r in rows if r.minute_start >= start]
    past = [r for r in rows if r.minute_start < start]

    hours: dict[datetime, list[AudioMinute]] = {}
    for r in recent:
        hours.setdefault(_hour(r.minute_start, tz), []).append(r)
    points = [
        SoundPoint(t=h.astimezone(timezone.utc), calls=sum(m.calls for m in ms),
                   level_avg_db=round(10 * math.log10(sum(10 ** (m.level_avg_db / 10) for m in ms) / len(ms)), 1),
                   level_peak_db=max(m.level_peak_db for m in ms))
        for h, ms in sorted(hours.items())
    ]

    # "Usual" per hour of the day, from the days before the period
    by_hour: dict[int, list[AudioMinute]] = {}
    for r in past:
        by_hour.setdefault(r.minute_start.astimezone(tz).hour, []).append(r)
    baseline = {}
    for hod, ms in by_hour.items():
        if len(ms) < MIN_BASELINE_MINUTES:
            continue
        calls = [m.calls for m in ms]
        med = statistics.median(calls)
        mad = statistics.median([abs(c - med) for c in calls]) or 1.0
        peaks = [m.level_peak_db for m in ms]
        baseline[hod] = (med, mad, statistics.median(peaks))

    unusual: list[SoundEvent] = []

    def add(kind: str, s: datetime, e: datetime, detail: str) -> None:
        if unusual and unusual[-1].kind == kind and s - unusual[-1].end <= timedelta(minutes=2):
            unusual[-1].end = e  # merge with the previous one
            return
        unusual.append(SoundEvent(start=s, end=e, kind=kind, detail=detail))

    for r in recent:
        b = baseline.get(r.minute_start.astimezone(tz).hour)
        if b is None:
            continue
        med, mad, peak = b
        end_m = r.minute_start + timedelta(minutes=1)
        if r.calls >= max(med + 6 * mad, med * 3, 10):
            add("noisy", r.minute_start, end_m, f"{r.calls} calls in a minute; usually about {med:g} at this hour")
        elif r.level_peak_db >= peak + 15:
            add("loud", r.minute_start, end_m, f"a sound {r.level_peak_db - peak:.0f} dB louder than usual at this hour")

    # Unusually quiet: 30+ minutes without calls at an hour that is usually lively
    run: list[AudioMinute] = []
    for r in recent + [None]:
        b = baseline.get(r.minute_start.astimezone(tz).hour) if r is not None else None
        if r is not None and r.calls == 0 and b is not None and b[0] >= 2:
            run.append(r)
            continue
        if len(run) >= 30:
            add("quiet", run[0].minute_start, run[-1].minute_start + timedelta(minutes=1),
                f"no calls for {len(run)} minutes at a time of day that is usually lively")
        run = []
    unusual.sort(key=lambda e: e.start)

    days = len({r.minute_start.astimezone(tz).date() for r in past})
    return SoundReport(start=start, end=end, has_sound=bool(recent), calls=sum(r.calls for r in recent),
                       loud_minutes=round(sum(r.loud_s for r in recent) / 60, 1), hours=points,
                       unusual=unusual, baseline_days=days)
