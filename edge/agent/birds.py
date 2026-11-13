"""Bird mode: recognise each bird by its colours and measure how it behaves.

Per bird and per minute: time seen, time active vs resting, distance moved (in
body lengths, so near and far birds compare fairly), bursts (sudden darting or
flapping), chases (rushing at another bird) and time spent in each drawn area.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

from .contract import BirdMinute, BirdProfile, ZoneConfig
from .geometry import Track, point_in_polygon

HUE_BINS, SAT_BINS, GREY_BINS = 12, 3, 3
PROFILE_SIZE = HUE_BINS * SAT_BINS + GREY_BINS

# Thresholds in body lengths per second. Tuned for small cage birds (budgies,
# lovebirds, finches); larger birds move fewer body lengths for the same effort.
ACTIVE_SPEED = 0.5
BURST_SPEED = 4.0
CHASE_SPEED = 2.0
CHASE_DISTANCE = 3.0   # body lengths between the two birds
BURST_COOLDOWN = 1.0   # seconds before the same bird can burst again
CHASE_COOLDOWN = 3.0
MAX_GAP = 1.0          # longer gaps between frames are not counted as movement
PANIC_WINDOW = 2.0      # seconds in which most birds burst at once
PANIC_COOLDOWN = 30.0
FIGHT_CHASES = 3        # chases between the same two birds within FIGHT_WINDOW
FIGHT_WINDOW = 60.0
FIGHT_COOLDOWN = 60.0
MATCH_THRESHOLD = 0.45  # colour distance above which a track is "unknown"
STICKINESS = 0.1        # a track keeps its bird unless another fits clearly better


def colour_profile(frame: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray | None:
    """A normalised colour histogram of the inner part of a bird's box.

    Hue x saturation for coloured pixels, plus three brightness bins for grey,
    white and black feathers. The border is trimmed to leave out cage wire and
    background as far as possible.
    """
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = (x2 - x1) * w, (y2 - y1) * h
    px1, px2 = int(x1 * w + bw * 0.15), int(x2 * w - bw * 0.15)
    py1, py2 = int(y1 * h + bh * 0.15), int(y2 * h - bh * 0.15)
    px1, py1, px2, py2 = max(0, px1), max(0, py1), min(w, px2), min(h, py2)
    if px2 - px1 < 4 or py2 - py1 < 4:
        return None
    hsv = cv2.cvtColor(frame[py1:py2, px1:px2], cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(np.int32)
    hue, sat, val = hsv[:, 0], hsv[:, 1], hsv[:, 2]
    coloured = (sat > 60) & (val > 50)
    hist = np.zeros(PROFILE_SIZE, dtype=np.float64)
    hb = np.minimum(hue[coloured] * HUE_BINS // 180, HUE_BINS - 1)
    sb = np.minimum((sat[coloured] - 60) * SAT_BINS // 196, SAT_BINS - 1)
    np.add.at(hist, hb * SAT_BINS + sb, 1)
    gb = np.minimum(val[~coloured] * GREY_BINS // 256, GREY_BINS - 1)
    np.add.at(hist, HUE_BINS * SAT_BINS + gb, 1)
    total = hist.sum()
    return hist / total if total else None


def distance(p: np.ndarray, q: np.ndarray) -> float:
    """Hellinger distance between two profiles: 0 identical, 1 nothing in common."""
    return float(math.sqrt(max(0.0, 1.0 - float(np.sum(np.sqrt(p * q))))))


def swatch(profile: list[float] | np.ndarray) -> str:
    """The bird's main colour as a CSS colour, for the dashboard."""
    p = np.asarray(profile, dtype=np.float64)
    coloured = p[: HUE_BINS * SAT_BINS].reshape(HUE_BINS, SAT_BINS).sum(axis=1)
    grey = p[HUE_BINS * SAT_BINS:]
    if coloured.sum() < grey.max():
        return ["#333333", "#9a9a9a", "#eeeeee"][int(grey.argmax())]
    hue = (int(coloured.argmax()) + 0.5) * 360 / HUE_BINS
    return f"hsl({hue:.0f}, 70%, 50%)"


class BirdIdentifier:
    """Matches tracks to the birds you named, by colour."""

    def __init__(self, birds: list[BirdProfile]):
        self.birds = [b for b in birds if len(b.profile) == PROFILE_SIZE]
        self._profiles = [np.asarray(b.profile, dtype=np.float64) for b in self.birds]
        self._track_profile: dict[int, np.ndarray] = {}
        self._track_bird: dict[int, str] = {}

    def update(self, frame: np.ndarray, tracks: list[Track]) -> dict[int, tuple[str | None, np.ndarray | None]]:
        """Returns {track id: (bird id or None, the track's colour profile)}."""
        for t in tracks:
            if t.box is None:
                continue
            p = colour_profile(frame, t.box)
            if p is None:
                continue
            old = self._track_profile.get(t.id)
            self._track_profile[t.id] = p if old is None else 0.8 * old + 0.2 * p  # smooth over frames
        live = {t.id for t in tracks}
        for tid in [k for k in self._track_profile if k not in live]:
            self._track_profile.pop(tid, None)
            self._track_bird.pop(tid, None)

        result: dict[int, tuple[str | None, np.ndarray | None]] = {t.id: (None, self._track_profile.get(t.id)) for t in tracks}
        ids = [t.id for t in tracks if t.id in self._track_profile]
        if not ids or not self.birds:
            return result
        cost = np.array([[distance(self._track_profile[tid], bp) for bp in self._profiles] for tid in ids])
        for i, tid in enumerate(ids):
            current = self._track_bird.get(tid)
            for j, b in enumerate(self.birds):
                if b.id == current:
                    cost[i, j] -= STICKINESS
        rows, cols = linear_sum_assignment(cost)  # each bird to at most one track
        assigned = {}
        for i, j in zip(rows, cols):
            if cost[i, j] < MATCH_THRESHOLD:
                assigned[ids[i]] = self.birds[j].id
        for tid in ids:
            if tid in assigned:
                self._track_bird[tid] = assigned[tid]
            else:
                self._track_bird.pop(tid, None)
            result[tid] = (assigned.get(tid), self._track_profile[tid])
        return result


@dataclass
class _Minute:
    seen_s: float = 0.0
    active_s: float = 0.0
    rest_s: float = 0.0
    distance: float = 0.0
    bursts: int = 0
    chases: int = 0
    chased: int = 0
    zones: dict[str, float] = field(default_factory=dict)


@dataclass
class _State:
    x: float
    y: float
    ts: float
    size: float
    speed: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    last_burst: float = -1e9


class BirdActivity:
    """Per-bird behaviour, closed into one-minute records."""

    def __init__(self, camera_id: str, zones: list[ZoneConfig]):
        self.camera_id = camera_id
        self.zones = [z for z in zones if z.kind in ("area", "queue") and len(z.points) >= 3]
        self._state: dict[str, _State] = {}
        self._minute: dict[str, _Minute] = {}
        self._minute_start: int | None = None
        self._last_chase: dict[tuple[str, str], float] = {}
        self.today: dict[str, _Minute] = {}  # since the agent started, for the live view
        self.events: list[tuple[str, str]] = []  # (kind, detail) not yet collected
        self._last_panic = -1e9
        self._pair_chases: dict[frozenset, list[float]] = {}
        self._last_fight: dict[frozenset, float] = {}
        self.names: dict[str, str] = {}

    def update(self, birds: dict[str, Track], ts: float) -> list[BirdMinute]:
        """`birds` maps bird id -> its track in this frame. Returns minutes that closed."""
        closed: list[BirdMinute] = []
        minute = int(ts // 60) * 60
        if self._minute_start is None:
            self._minute_start = minute
        elif minute != self._minute_start:
            closed = self._close()
            self._minute_start = minute

        for bird_id, t in birds.items():
            if t.box is None:
                continue
            cx, cy = (t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2
            size = max(1e-3, math.hypot(t.box[2] - t.box[0], t.box[3] - t.box[1]))
            st = self._state.get(bird_id)
            m = self._minute.setdefault(bird_id, _Minute())
            total = self.today.setdefault(bird_id, _Minute())
            if st is not None and 0 < ts - st.ts <= MAX_GAP:
                dt = ts - st.ts
                body = 0.7 * st.size + 0.3 * size
                moved = math.hypot(cx - st.x, cy - st.y) / body
                speed = moved / dt
                for acc in (m, total):
                    acc.seen_s += dt
                    acc.distance += moved
                    if speed > ACTIVE_SPEED:
                        acc.active_s += dt
                    else:
                        acc.rest_s += dt
                    for z in self.zones:
                        if point_in_polygon((t.x, t.y), list(z.points)):
                            acc.zones[z.id] = acc.zones.get(z.id, 0.0) + dt
                if speed > BURST_SPEED and ts - st.last_burst > BURST_COOLDOWN:
                    m.bursts += 1
                    total.bursts += 1
                    st.last_burst = ts
                st.vx, st.vy = (cx - st.x) / dt / body, (cy - st.y) / dt / body
                st.speed, st.x, st.y, st.ts, st.size = speed, cx, cy, ts, body
            else:
                self._state[bird_id] = _State(x=cx, y=cy, ts=ts, size=size, last_burst=st.last_burst if st else -1e9)
        self._chases(birds, ts)
        self._panic(birds, ts)
        return closed

    def take_events(self) -> list[tuple[str, str]]:
        out, self.events = self.events, []
        return out

    def _panic(self, birds: dict[str, Track], ts: float) -> None:
        here = [b for b in birds if b in self._state]
        if len(here) < 2 or ts - self._last_panic < PANIC_COOLDOWN:
            return
        bursting = [b for b in here if ts - self._state[b].last_burst <= PANIC_WINDOW]
        if len(bursting) >= max(2, math.ceil(0.6 * len(here))):
            self._last_panic = ts
            self.events.append(("panic", f"{len(bursting)} of {len(here)} birds darting or flapping at once"))
    def _chases(self, birds: dict[str, Track], ts: float) -> None:
        here = [b for b in birds if b in self._state and self._state[b].ts == ts]
        for a in here:
            sa = self._state[a]
            if sa.speed < CHASE_SPEED:
                continue
            for b in here:
                if a == b:
                    continue
                sb = self._state[b]
                dx, dy = sb.x - sa.x, sb.y - sa.y
                gap = math.hypot(dx, dy) / ((sa.size + sb.size) / 2)
                if gap > CHASE_DISTANCE or gap == 0:
                    continue
                toward = (sa.vx * dx + sa.vy * dy) / (math.hypot(sa.vx, sa.vy) * math.hypot(dx, dy) + 1e-9)
                if toward > 0.7 and ts - self._last_chase.get((a, b), -1e9) > CHASE_COOLDOWN:
                    self._last_chase[(a, b)] = ts
                    pair = frozenset((a, b))
                    recent = [t for t in self._pair_chases.get(pair, []) if ts - t <= FIGHT_WINDOW] + [ts]
                    self._pair_chases[pair] = recent
                    if len(recent) >= FIGHT_CHASES and ts - self._last_fight.get(pair, -1e9) > FIGHT_COOLDOWN:
                        self._last_fight[pair] = ts
                        who = " and ".join(self.names.get(x, "a bird") for x in sorted(pair))
                        self.events.append(("fight", f"{who} chased each other {len(recent)} times in a minute"))
                    for acc_a, acc_b in ((self._minute.setdefault(a, _Minute()), self._minute.setdefault(b, _Minute())),
                                         (self.today.setdefault(a, _Minute()), self.today.setdefault(b, _Minute()))):
                        acc_a.chases += 1
                        acc_b.chased += 1

    def _close(self) -> list[BirdMinute]:
        start = datetime.fromtimestamp(self._minute_start, tz=timezone.utc)
        out = [
            BirdMinute(bird_id=b, camera_id=self.camera_id, minute_start=start,
                       seen_s=round(m.seen_s, 2), active_s=round(m.active_s, 2), rest_s=round(m.rest_s, 2),
                       distance=round(m.distance, 2), bursts=m.bursts, chases=m.chases, chased=m.chased,
                       zones={k: round(v, 2) for k, v in m.zones.items()})
            for b, m in self._minute.items() if m.seen_s > 0 or m.chases or m.chased
        ]
        self._minute = {}
        return out

    def flush(self) -> list[BirdMinute]:
        return self._close() if self._minute_start is not None else []

    def live(self, bird_id: str) -> dict:
        st, t = self._state.get(bird_id), self.today.get(bird_id, _Minute())
        return {
            "speed": round(st.speed, 2) if st else 0.0,
            "active": bool(st and st.speed > ACTIVE_SPEED),
            "seen_s": round(t.seen_s), "active_s": round(t.active_s),
            "bursts": t.bursts, "chases": t.chases, "chased": t.chased,
        }
