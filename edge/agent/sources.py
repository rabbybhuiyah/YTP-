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


def video_duration(path: str) -> float:
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    cap.release()
    return frames / fps if frames > 0 else 0.0


def _stopped(stop: threading.Event | None) -> bool:
    return stop is not None and stop.is_set()


def file_frames(
    path: str, target_fps: float, start_ts: float, stop: threading.Event | None = None
) -> Iterator[tuple[np.ndarray, float]]:
    """Yields (frame, timestamp) at roughly `target_fps`, timestamps from video time."""
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video: {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, round(fps / target_fps))
    index = 0
    try:
        while not _stopped(stop):
            ok = cap.grab()
            if not ok:
                return
            if index % step == 0:
                ok, frame = cap.retrieve()
                if ok:
                    yield frame, start_ts + index / fps
            index += 1
    finally:
        cap.release()


def live_frames(
    source: str, target_fps: float, stop: threading.Event | None = None, reconnect_delay: float = 5.0
) -> Iterator[tuple[np.ndarray, float]]:
    """Yields (frame, wall-clock timestamp) from a stream or webcam, reconnecting until stopped."""
    interval = 1.0 / target_fps

    def wait(seconds: float) -> None:
        if stop is not None:
            stop.wait(seconds)
        else:
            time.sleep(seconds)

    while not _stopped(stop):
        log.info("opening %s (opencv %s)", redact(source), cv2.__version__)
        cap = open_capture(source)
        if not cap.isOpened():
            log.warning("cannot open %s, retrying in %.0fs", redact(source), reconnect_delay)
            cap.release()
            wait(reconnect_delay)
            continue
        log.info("reading from %s", redact(source))
        last = 0.0
        try:
            while not _stopped(stop):
                if not cap.grab():
                    log.warning("%s stopped sending frames, reconnecting", redact(source))
                    break
                now = time.time()
                if now - last >= interval:
                    ok, frame = cap.retrieve()
                    if ok:
                        last = now
                        yield frame, now
        finally:
            cap.release()
        if not _stopped(stop):
            wait(reconnect_delay)
