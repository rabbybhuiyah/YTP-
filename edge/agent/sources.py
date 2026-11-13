"""Frame sources: a recorded file, a network stream (RTSP/HTTP) or a local webcam.

A source is a string:
    webcam:0 or 0        the computer's first camera (1, 2, ... for others)
    rtsp://... http://   a network stream
    anything else        a path to a recorded video file
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections.abc import Iterator

import cv2
import numpy as np

log = logging.getLogger("sources")


def parse_source(source: str) -> tuple[str, str | int]:
    """Returns ("webcam", index), ("stream", url) or ("file", path)."""
    s = source.strip()
    if s.lower().startswith("webcam:"):
        s = s[7:].strip() or "0"
        if not s.isdigit():
            raise ValueError(f"webcam source needs a number, got {source!r}")
        return "webcam", int(s)
    if s.isdigit():
        return "webcam", int(s)
    if "://" in s:
        return "stream", s
    return "file", s


def redact(source: str) -> str:
    """The source with any password removed, for log messages."""
    return re.sub(r"(://[^:/@]*):[^@/]*@", r"\1:***@", source)


def is_live(source: str) -> bool:
    return parse_source(source)[0] != "file"


def open_capture(source: str) -> cv2.VideoCapture:
    kind, target = parse_source(source)
    if kind == "webcam" and sys.platform == "win32":
        # DirectShow opens in about a second; the default (Media Foundation) can take 10+.
        return cv2.VideoCapture(target, cv2.CAP_DSHOW)
    if kind == "stream":
        # RTSP over TCP: UDP loses packets on Wi-Fi cameras and gives smeared frames.
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
    return cv2.VideoCapture(target)


_ROTATIONS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


def rotator(degrees: int):
    """A function that turns a frame clockwise by `degrees`, or None for no rotation."""
    code = _ROTATIONS.get(degrees % 360)
    return None if code is None else (lambda frame: cv2.rotate(frame, code))


def video_duration(path: str) -> float:
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    cap.release()
    return frames / fps if frames > 0 else 0.0


def _stopped(stop: threading.Event | None) -> bool:
    return stop is not None and stop.is_set()


def file_frames(
    path: str, target_fps: float, start_ts: float, stop: threading.Event | None = None,
    on_frame=None, realtime: bool = False, transform=None,
) -> Iterator[tuple[np.ndarray, float]]:
    """Yields (frame, timestamp) at roughly `target_fps`, timestamps from video time."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video: {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, round(fps / target_fps))
    index = 0
    started = time.time()
    try:
        while not _stopped(stop):
            ok = cap.grab()
            if not ok:
                return
            if index % step == 0:
                ok, frame = cap.retrieve()
                if ok:
                    if transform is not None:
                        frame = transform(frame)
                    if on_frame is not None:
                        on_frame(frame)
                    if realtime:  # play at the video's own speed, for a live-looking demo
                        due = started + index / fps
                        if due > time.time():
                            time.sleep(due - time.time())
                    yield frame, start_ts + index / fps
            index += 1
    finally:
        cap.release()


class LatestFrameReader:
    """Reads a live source on its own thread and keeps only the newest frame.

    Reading in the consumer's loop lets frames queue up in the decoder while
    the detector is busy, so analysis drifts behind real time. Here the reader
    keeps up with the camera, and the consumer always gets the newest frame.
    """

    def __init__(self, source: str, stop: threading.Event, on_frame=None,
                 reconnect_delay: float = 5.0, opener=None, transform=None):
        self._source = source
        self._stop = stop
        self._on_frame = on_frame  # called with every frame, e.g. for the live view
        self._reconnect_delay = reconnect_delay
        self._opener = opener or open_capture
        self._transform = transform  # e.g. rotation, applied once per frame
        self._cond = threading.Condition()
        self._frame: np.ndarray | None = None
        self._ts = 0.0
        self._seq = 0
        self.dropped = 0
        self._seq_taken = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"reader-{redact(source)}")
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            log.info("opening %s (opencv %s)", redact(self._source), cv2.__version__)
            cap = self._opener(self._source)
            if not cap.isOpened():
                log.warning("cannot open %s, retrying in %.0fs", redact(self._source), self._reconnect_delay)
                cap.release()
                self._stop.wait(self._reconnect_delay)
                continue
            log.info("reading from %s", redact(self._source))
            try:
                while not self._stop.is_set():
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        log.warning("%s stopped sending frames, reconnecting", redact(self._source))
                        break
                    if self._transform is not None:
                        frame = self._transform(frame)
                    with self._cond:
                        if self._frame is not None and self._seq_taken < self._seq:
                            self.dropped += 1
                        self._frame, self._ts, self._seq = frame, time.time(), self._seq + 1
                        self._cond.notify_all()
                    if self._on_frame is not None:
                        self._on_frame(frame)
            finally:
                cap.release()
            if not self._stop.is_set():
                self._stop.wait(self._reconnect_delay)
        with self._cond:
            self._cond.notify_all()

    def frames(self, target_fps: float) -> Iterator[tuple[np.ndarray, float]]:
        """Yields the newest frame, at most `target_fps` times a second (0 = as fast as possible)."""
        interval = 1.0 / target_fps if target_fps > 0 else 0.0
        last = 0.0
        while not self._stop.is_set():
            wait = interval - (time.time() - last)
            if wait > 0:
                self._stop.wait(wait)
            with self._cond:
                self._cond.wait_for(lambda: self._seq > self._seq_taken or self._stop.is_set(), timeout=1.0)
                if self._stop.is_set() or self._seq <= self._seq_taken:
                    continue
                frame, ts, self._seq_taken = self._frame, self._ts, self._seq
            last = time.time()
            yield frame, ts


def live_frames(
    source: str, target_fps: float, stop: threading.Event | None = None, on_frame=None, transform=None,
) -> Iterator[tuple[np.ndarray, float]]:
    """Yields (frame, wall-clock timestamp) from a stream or webcam until stopped,
    always the newest frame available."""
    reader = LatestFrameReader(source, stop or threading.Event(), on_frame=on_frame, transform=transform)
    yield from reader.frames(target_fps)
