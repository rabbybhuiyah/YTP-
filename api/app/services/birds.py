"""Bird rankings: who is the most naughty and who is the calmest."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Bird, BirdMinute, Camera, Store, Zone
from ..schemas.api import BirdHour, BirdOut, BirdReport, BirdStats

HUE_BINS, SAT_BINS = 12, 3
MIN_MINUTES = 10.0  # a bird must be seen this long in the period to be ranked


def colour(profile: list[float]) -> str:
    """The bird's main colour (mirrors agent/birds.py swatch)."""
    p = np.asarray(profile, dtype=np.float64)
    if p.size != HUE_BINS * SAT_BINS + 3:
        return "#9a9a9a"
    coloured = p[: HUE_BINS * SAT_BINS].reshape(HUE_BINS, SAT_BINS).sum(axis=1)
    grey = p[HUE_BINS * SAT_BINS:]
    if coloured.sum() < grey.max():
        return ["#333333", "#9a9a9a", "#eeeeee"][int(grey.argmax())]
    return f"hsl({(int(coloured.argmax()) + 0.5) * 360 / HUE_BINS:.0f}, 70%, 50%)"


def bird_out(b: Bird) -> BirdOut:
    return BirdOut(id=b.id, camera_id=b.camera_id, name=b.name, colour=colour(b.profile))


def report(db: Session, camera: Camera, start: datetime, end: datetime) -> BirdReport:
    store = db.get(Store, camera.store_id)
    tz = ZoneInfo(store.timezone)
    birds = db.scalars(select(Bird).where(Bird.camera_id == camera.id).order_by(Bird.created_at)).all()
    zone_names = dict(db.execute(select(Zone.id, Zone.name).where(Zone.camera_id == camera.id)).all())
    rows = db.scalars(
        select(BirdMinute).where(
            BirdMinute.camera_id == camera.id, BirdMinute.minute_start >= start, BirdMinute.minute_start < end)
    ).all()

    per: dict[str, dict] = {b.id: {"seen": 0.0, "active": 0.0, "rest": 0.0, "dist": 0.0, "bursts": 0,
                                   "chases": 0, "chased": 0, "zones": {}, "hours": {}} for b in birds}
    for r in rows:
        a = per.get(r.bird_id)
        if a is None:
            continue
        a["seen"] += r.seen_s
        a["active"] += r.active_s
        a["rest"] += r.rest_s
        a["dist"] += r.distance
        a["bursts"] += r.bursts
        a["chases"] += r.chases
        a["chased"] += r.chased
        for zid, sec in (r.zones or {}).items():
            name = zone_names.get(zid)
            if name:
                a["zones"][name] = a["zones"].get(name, 0.0) + sec
        hour = r.minute_start.astimezone(tz).replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        h = a["hours"].setdefault(hour, [0.0, 0.0, 0])
        h[0] += r.seen_s
        h[1] += r.active_s
        h[2] += r.bursts

    stats: list[BirdStats] = []
    for b in birds:
        a = per[b.id]
        hours_seen = a["seen"] / 3600
        def rate(x: float) -> float:
            return round(x / hours_seen, 1) if hours_seen else 0.0
        stats.append(BirdStats(
            bird=bird_out(b),
            seen_minutes=round(a["seen"] / 60, 1),
            active_pct=round(100 * a["active"] / a["seen"], 1) if a["seen"] else 0.0,
            rest_pct=round(100 * a["rest"] / a["seen"], 1) if a["seen"] else 0.0,
            bursts_per_hour=rate(a["bursts"]), chases_per_hour=rate(a["chases"]),
            chased_per_hour=rate(a["chased"]), distance_per_hour=rate(a["dist"]),
            naughty_score=0.0, calm_score=0.0,
            zones={k: round(100 * v / a["seen"], 1) for k, v in sorted(a["zones"].items(), key=lambda kv: -kv[1])} if a["seen"] else {},
            hours=[BirdHour(t=t, active_pct=round(100 * act / seen, 1) if seen else 0.0, bursts=n)
                   for t, (seen, act, n) in sorted(a["hours"].items())],
        ))

    # Scores compare birds with each other in this period: each part is scaled so
    # the bird with the most of it gets 1. Naughty = bursts, chases (counted double)
    # and time spent active. Calm = time resting, less how often it gets into chases.
    ranked = [s for s in stats if s.seen_minutes >= MIN_MINUTES]
    if ranked:
        def top(attr: str) -> float:
            return max(getattr(s, attr) for s in ranked) or 1.0
        mb, mc, ma = top("bursts_per_hour"), top("chases_per_hour"), top("active_pct")
        for s in ranked:
            naughty = (s.bursts_per_hour / mb + 2 * s.chases_per_hour / mc + s.active_pct / ma) / 4
            s.naughty_score = round(100 * naughty, 1)
            s.calm_score = round(max(0.0, s.rest_pct - 100 * (s.chases_per_hour / mc) * 0.25), 1)
    stats.sort(key=lambda s: (s.seen_minutes >= MIN_MINUTES, s.naughty_score), reverse=True)
    most_naughty = max(ranked, key=lambda s: s.naughty_score).bird.id if len(ranked) >= 1 else None
    most_calm = max(ranked, key=lambda s: s.calm_score).bird.id if len(ranked) >= 1 else None
    return BirdReport(start=start, end=end, birds=stats, most_naughty=most_naughty, most_calm=most_calm,
                      min_minutes=MIN_MINUTES)
