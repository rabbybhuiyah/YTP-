"""Live view served by the agent on this computer only.

    GET /health
    GET /cameras/{camera_id}/live.mjpg   annotated live video (MJPEG, plays in an <img>)
    GET /events                          live counts for every camera (server-sent events)

Bound to 127.0.0.1, so it is reachable only from the computer the agent runs on.
Browsers may read /events only from the dashboard origins given at start-up.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

from .geometry import Track

log = logging.getLogger("live")
BOUNDARY = "frame"


@dataclass
class _Camera:
    name: str = ""
    frame: np.ndarray | None = None
    frame_seq: int = 0
    tracks: list[Track] = field(default_factory=list)
    state: dict = field(default_factory=dict)
    state_seq: int = 0
    updated: float = 0.0
    detect_fps: float = 0.0


class LiveHub:
    """The newest frame, tracks and counts per camera, shared between threads."""

    def __init__(self, max_width: int = 960, jpeg_quality: int = 75):
        self._cams: dict[str, _Camera] = {}
        self._cond = threading.Condition()
        self.max_width = max_width
        self.jpeg_quality = jpeg_quality

    def _cam(self, camera_id: str) -> _Camera:
        return self._cams.setdefault(camera_id, _Camera())

    def publish_frame(self, camera_id: str, frame: np.ndarray) -> None:
        """Called for every frame the camera delivers (full frame rate)."""
        with self._cond:
            cam = self._cam(camera_id)
            cam.frame = frame
            cam.frame_seq += 1
            self._cond.notify_all()

    def publish_detection(self, camera_id: str, name: str, tracks: list[Track], state: dict, detect_fps: float) -> None:
        """Called after each detection (detector rate)."""
        with self._cond:
            cam = self._cam(camera_id)
            cam.name, cam.tracks, cam.state, cam.detect_fps = name, tracks, state, detect_fps
            cam.state_seq += 1
            cam.updated = time.time()
            self._cond.notify_all()

    def forget(self, camera_id: str) -> None:
        with self._cond:
            self._cams.pop(camera_id, None)
            self._cond.notify_all()

    def wait_frame(self, camera_id: str, after_seq: int, timeout: float = 5.0):
        """Returns (seq, frame, tracks) once a frame newer than after_seq exists, else None."""
        with self._cond:
            end = time.time() + timeout
            while True:
                cam = self._cams.get(camera_id)
                if cam is not None and cam.frame is not None and cam.frame_seq > after_seq:
                    return cam.frame_seq, cam.frame, list(cam.tracks)
                left = end - time.time()
                if left <= 0:
                    return None
                self._cond.wait(left)

    def snapshot(self) -> tuple[int, dict]:
        with self._cond:
            seq = sum(c.state_seq for c in self._cams.values())
            return seq, {
                cid: {"name": c.name, "people": len(c.tracks), "detect_fps": round(c.detect_fps, 1),
                      "updated": c.updated, **c.state}
                for cid, c in self._cams.items()
            }

    def wait_state(self, after_seq: int, timeout: float = 5.0) -> tuple[int, dict]:
        with self._cond:
            self._cond.wait_for(lambda: sum(c.state_seq for c in self._cams.values()) != after_seq, timeout)
        return self.snapshot()

    def annotate(self, frame: np.ndarray, tracks: list[Track]) -> bytes:
        """Draws each person's box and ID and encodes a JPEG."""
        img = frame
        h, w = img.shape[:2]
        if w > self.max_width:
            img = cv2.resize(img, (self.max_width, int(h * self.max_width / w)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
        else:
            img = img.copy()
        thick = max(2, w // 400)
        for t in tracks:
            if t.box is None:
                continue
            x1, y1, x2, y2 = (int(t.box[0] * w), int(t.box[1] * h), int(t.box[2] * w), int(t.box[3] * h))
            cv2.rectangle(img, (x1, y1), (x2, y2), (80, 220, 80), thick)
            label = t.label or f"#{t.id}"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(img, (x1, max(0, y1 - th - 6)), (x1 + tw + 6, y1), (80, 220, 80), -1)
            cv2.putText(img, label, (x1 + 3, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        ok, jpeg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
        if not ok:
            raise RuntimeError("could not encode live frame")
        return jpeg.tobytes()


class _Handler(BaseHTTPRequestHandler):
    hub: LiveHub
    origins: set[str]
    max_fps: float
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet: the dashboard polls
        log.debug(fmt, *args)

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin and origin in self.origins:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            if path == "/health":
                self._json(200, {"ok": True})
            elif path == "/events":
                self._events()
            elif path.startswith("/cameras/") and path.endswith("/live.mjpg"):
                self._mjpeg(path[len("/cameras/"):-len("/live.mjpg")])
            else:
                self._json(404, {"detail": "Not found"})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the viewer closed the page

    def _mjpeg(self, camera_id: str) -> None:
        if self.hub.wait_frame(camera_id, 0, timeout=0.5) is None:
            self._json(404, {"detail": "No live video for this camera (yet)"})
            return
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        seq, min_gap, last = 0, 1.0 / self.max_fps, 0.0
        while True:
            got = self.hub.wait_frame(camera_id, seq, timeout=10)
            if got is None:
                return  # camera stopped
            seq, frame, tracks = got
            wait = min_gap - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.time()
            jpeg = self.hub.annotate(frame, tracks)
            self.wfile.write(
                f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode()
                + jpeg + b"\r\n"
            )
            self.wfile.flush()

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self._cors()
        self.end_headers()
        seq = -1
        while True:
            seq, state = self.hub.wait_state(seq, timeout=5)
            # at most ~5 updates a second per viewer; a heartbeat when nothing changes
            self.wfile.write(f"data: {json.dumps({'time': time.time(), 'cameras': state})}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.2)


class LiveServer:
    def __init__(self, hub: LiveHub, port: int, origins: list[str], max_fps: float = 15.0, host: str = "127.0.0.1"):
        handler = type("Handler", (_Handler,), {"hub": hub, "origins": set(origins), "max_fps": max_fps})
        self._server = ThreadingHTTPServer((host, port), handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="live-server")

    def start(self) -> "LiveServer":
        self._thread.start()
        log.info("live view on http://127.0.0.1:%d", self.port)
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
