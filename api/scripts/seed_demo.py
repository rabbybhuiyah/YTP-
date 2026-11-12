"""Creates a demo organisation with SYNTHETIC history so the dashboard has something to show.

The numbers are generated, not measured. Run from api/:
    python -m scripts.seed_demo [--days 7]

Prints the login and a device token; point the edge agent at the token to add
real measurements from a video on top.
"""
from __future__ import annotations

import argparse
import math
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import delete, insert, select

from app.db import IS_SQLITE, SessionLocal, init_db
from app.models import (
    Camera, Device, DwellSample, Heatmap, Membership, MetricBucket, Organization, Store, User, Zone, new_id,
)
from app.security import hash_password, new_token, token_hash

EMAIL, PASSWORD = "demo@retail-vision.dev", "demo-password"
ZONES = [
    ("line", "Entrance line", [[0.05, 0.5], [0.95, 0.5]]),
    ("area", "Promo display", [[0.3, 0.3], [0.7, 0.3], [0.7, 0.7], [0.3, 0.7]]),
    ("queue", "Checkout queue", [[0.05, 0.6], [0.45, 0.6], [0.45, 0.95], [0.05, 0.95]]),
]


def traffic(local: datetime) -> float:
    """Expected entries per minute: closed at night, lunch and early-evening peaks."""
    h = local.hour + local.minute / 60
    if h < 9 or h >= 21:
        return 0.0
    lunch = math.exp(-((h - 12.5) ** 2) / 3)
    evening = math.exp(-((h - 18) ** 2) / 4)
    weekend = 1.35 if local.weekday() >= 5 else 1.0
    return (0.6 + 2.6 * lunch + 3.2 * evening) * weekend


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--timezone", default="Asia/Singapore")
    args = ap.parse_args()
    rnd = random.Random(7)
    tz = ZoneInfo(args.timezone)

    if IS_SQLITE:
        init_db()
    with SessionLocal() as db:
        old = db.scalar(select(User).where(User.email == EMAIL))
        if old:
            org_ids = db.scalars(select(Membership.org_id).where(Membership.user_id == old.id)).all()
            db.execute(delete(Organization).where(Organization.id.in_(org_ids)))
            db.delete(old)
            db.flush()

        org = Organization(name="Demo Retail Co")
        user = User(email=EMAIL, password_hash=hash_password(PASSWORD))
        db.add_all([org, user])
        db.flush()
        db.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
        store = Store(org_id=org.id, name="Orchard Road flagship", timezone=args.timezone)
        db.add(store)
        db.flush()
        camera = Camera(store_id=store.id, name="Entrance")
        db.add(camera)
        db.flush()
        zones = {}
        for kind, name, points in ZONES:
            zones[kind] = Zone(camera_id=camera.id, kind=kind, name=name, points=points, settings={})
            db.add(zones[kind])
        token = new_token("rvd")
        db.add(Device(store_id=store.id, name="Store mini-PC", token_hash=token_hash(token)))
        db.flush()

        end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        t = end - timedelta(days=args.days)
        buckets, dwell, heat = [], [], {}
        inside = queue = 0.0
        while t < end:
            rate = traffic(t.astimezone(tz))
            ins = sum(rnd.random() < rate / 6 for _ in range(6)) if rate else 0
            outs = sum(rnd.random() < rate / 6 for _ in range(6)) if rate else 0
            inside += (rate * 1.6 - inside) * 0.15 + rnd.uniform(-0.4, 0.4)
            queue += (rate * 0.9 - queue) * 0.2 + rnd.uniform(-0.3, 0.3)
            inside, queue = max(0.0, inside), max(0.0, queue)
            if rate:
                for z, metric, v in (
                    (zones["line"], "in", ins), (zones["line"], "out", outs),
                    (zones["area"], "occupancy_avg", round(inside, 2)),
                    (zones["area"], "occupancy_peak", math.ceil(inside + 0.5)),
                    (zones["queue"], "occupancy_avg", round(queue, 2)),
                    (zones["queue"], "occupancy_peak", math.ceil(queue + 0.5)),
                ):
                    buckets.append(dict(id=new_id(), camera_id=camera.id, zone_id=z.id, metric=metric,
                                        bucket_start=t, value=v))
                for _ in range(ins):
                    if rnd.random() < 0.5:
                        dwell.append(dict(id=new_id(), zone_id=zones["area"].id, ended_at=t,
                                          seconds=round(rnd.lognormvariate(3.3, 0.6), 1)))
                    if rnd.random() < 0.4:
                        wait = rnd.lognormvariate(3.6, 0.4) * (1 + queue / 4)
                        dwell.append(dict(id=new_id(), zone_id=zones["queue"].id, ended_at=t,
                                          seconds=round(wait, 1)))
                grid = heat.setdefault(t.replace(minute=0), [[0] * 64 for _ in range(36)])
                for _ in range(int(inside * 3) + ins * 4):
                    cx, cy = rnd.choice([(0.5, 0.5, ), (0.25, 0.78), (0.5, 0.2), (0.8, 0.6)])
                    x, y = rnd.gauss(cx, 0.09), rnd.gauss(cy, 0.08)
                    if 0 <= x < 1 and 0 <= y < 1:
                        grid[int(y * 36)][int(x * 64)] += 1
            t += timedelta(minutes=1)

        for i in range(0, len(buckets), 1000):
            db.execute(insert(MetricBucket).values(buckets[i:i + 1000]))
        for i in range(0, len(dwell), 1000):
            db.execute(insert(DwellSample).values(dwell[i:i + 1000]))
        for hour, grid in heat.items():
            db.add(Heatmap(camera_id=camera.id, hour_start=hour, grid=grid))
        db.commit()
        print(f"login:        {EMAIL} / {PASSWORD}")
        print(f"store:        {store.id}")
        print(f"camera:       {camera.id}")
        print(f"device token: {token}")
        print(f"synthetic rows: {len(buckets)} buckets, {len(dwell)} dwell samples, {len(heat)} heatmap hours")


if __name__ == "__main__":
    main()
