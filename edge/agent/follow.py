"""Auto-follow: turn a pan/tilt camera so the birds stay near the middle of the picture.

Uses ONVIF if the camera offers PTZ over it, else the Dahua/IMOU web API. While
the camera moves, the picture shifts, so the caller pauses per-bird activity,
area times and the heatmap (see `paused`).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .geometry import Track
from .ptz import DahuaHttp, Onvif, PtzError
from .speaker import CameraLogin

log = logging.getLogger("follow")

DEAD_ZONE = 0.12        # no movement while the target is this close to the middle (fraction of the picture)
MIN_SPEED, MAX_SPEED = 0.15, 0.6
LOST_AFTER = 2.0        # stop when the target has not been seen for this long
COMMAND_GAP = 0.25      # at most four commands a second
SETTLE = 1.0            # seconds after a move before the picture is trusted again


@dataclass
class FollowSettings:
    enabled: bool = False
    target: str | None = None   # a bird id, or None for "all birds"
    reverse: bool = False       # for cameras whose own image flip swaps the directions


class Controller:
    """Whichever way this camera can be steered, found on first use."""

    def __init__(self, login: CameraLogin):
        self.login = login
        self.method: str | None = None
        self._impl = None

    def _connect(self):
        if self._impl is not None:
            return self._impl
        errors = []
        try:
            onvif = Onvif(self.login.host, self.login.user, self.login.password, self.login.port)
            onvif.connect()
            if onvif.ptz_url:
                self._impl, self.method = onvif, "onvif"
                return onvif
            errors.append("ONVIF: no pan/tilt service")
        except Exception as exc:  # noqa: BLE001 (any failure means: try the next way)
            errors.append(f"ONVIF: {exc}")
        try:
            dahua = DahuaHttp(self.login.host, self.login.user, self.login.password, self.login.port)
            dahua.device_type()
            self._impl, self.method = dahua, "dahua"
            return dahua
        except Exception as exc:  # noqa: BLE001
            errors.append(f"web API: {exc}")
        raise PtzError("this camera cannot be steered from this computer (" + "; ".join(errors) + ")")

    def move(self, pan: float, tilt: float) -> None:
        self._connect().move(pan, tilt)

    def stop(self) -> None:
        if self._impl is not None:
            self._impl.stop()


class Follower:
    """Decides, frame by frame, how the camera should move."""

    def __init__(self, controller: Controller, rotation: int = 0, clock=time.monotonic):
        self.controller = controller
        self.rotation = rotation % 360
        self.settings = FollowSettings()
        self.clock = clock
        self.error: str | None = None
        self._moving = False
        self._last_command = -1e9
        self._last_seen = -1e9
        self._settled_at = -1e9
        self._last_velocity = (0.0, 0.0)
        self._lock = threading.Lock()

    @property
    def moving(self) -> bool:
        return self._moving

    def paused(self) -> bool:
        """True while the picture is shifting: measurements should be skipped."""
        return self._moving or self.clock() < self._settled_at

    def _camera_velocity(self, dx: float, dy: float) -> tuple[float, float]:
        """Picture offset (right/down positive) -> camera pan/tilt (right/up positive)."""
        x, y = dx, dy
        for _ in range(self.rotation // 90):  # undo our clockwise picture rotation
            x, y = y, -x
        pan, tilt = x, -y
        if self.settings.reverse:
            pan, tilt = -pan, -tilt
        return pan, tilt

    def update(self, tracks: list[Track], bird_of: dict[int, str | None] | None = None) -> None:
        with self._lock:
            if not self.settings.enabled:
                self._halt()
                return
            boxes = [t.box for t in tracks if t.box is not None and
                     (self.settings.target is None or (bird_of or {}).get(t.id) == self.settings.target)]
            now = self.clock()
            if not boxes:
                if now - self._last_seen > LOST_AFTER:
                    self._halt()
                return
            self._last_seen = now
            # the middle of everything we follow
            x1 = min(b[0] for b in boxes); y1 = min(b[1] for b in boxes)
            x2 = max(b[2] for b in boxes); y2 = max(b[3] for b in boxes)
            dx, dy = (x1 + x2) / 2 - 0.5, (y1 + y2) / 2 - 0.5
            if abs(dx) < DEAD_ZONE and abs(dy) < DEAD_ZONE:
                self._halt()
                return

            def speed(d: float) -> float:
                if abs(d) < DEAD_ZONE:
                    return 0.0
                s = MIN_SPEED + (MAX_SPEED - MIN_SPEED) * min(1.0, (abs(d) - DEAD_ZONE) / (0.5 - DEAD_ZONE))
                return s if d > 0 else -s

            velocity = self._camera_velocity(speed(dx), speed(dy))
            if now - self._last_command < COMMAND_GAP or (
                    self._moving and all(abs(a - b) < 0.1 for a, b in zip(velocity, self._last_velocity))):
                return
            try:
                self.controller.move(*velocity)
                self._moving, self._last_velocity, self._last_command, self.error = True, velocity, now, None
            except Exception as exc:  # noqa: BLE001
                self.error = str(exc)
                log.warning("follow: %s", exc)
                self.settings.enabled = False  # do not keep hammering a camera that refuses
                self._moving = False

    def _halt(self) -> None:
        if not self._moving:
            return
        try:
            self.controller.stop()
        except Exception as exc:  # noqa: BLE001
            self.error = str(exc)
        self._moving = False
        self._last_velocity = (0.0, 0.0)
        self._settled_at = self.clock() + SETTLE

    def manual(self, pan: float, tilt: float) -> None:
        """A move requested from the dashboard's arrows (in picture directions)."""
        with self._lock:
            if pan == 0 and tilt == 0:
                self._moving = True  # make sure a stop is sent
                self._halt()
                return
            velocity = self._camera_velocity(pan, -tilt)
            self.controller.move(*velocity)
            self._moving, self._last_velocity = True, velocity

    def state(self) -> dict:
        return {**asdict(self.settings), "moving": self._moving, "paused": self.paused(),
                "method": self.controller.method, "error": self.error}


class FollowStore:
    """Follow settings per camera, kept next to the sound settings."""

    def __init__(self, folder):
        self.path = Path(folder) / "follow.json"
        Path(folder).mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, FollowSettings]:
        try:
            return {k: FollowSettings(**v) for k, v in json.loads(self.path.read_text()).items()}
        except (FileNotFoundError, ValueError, TypeError):
            return {}

    def save(self, camera_id: str, settings: FollowSettings) -> None:
        all_ = self.load()
        all_[camera_id] = settings
        self.path.write_text(json.dumps({k: asdict(v) for k, v in all_.items()}))
