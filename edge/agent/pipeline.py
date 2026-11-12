"""One camera: frames → detections → tracks → metric batches."""
from __future__ import annotations

import base64
import logging
import time
from collections.abc import Iterable, Iterator

import cv2
import numpy as np

from .aggregator import CameraAggregator
from .contract import CameraConfig, MetricsBatch, ReferenceFrame
from .detector import Detector
from .tracker import PersonTracker

log = logging.getLogger("pipeline")


def reference_frame(camera_id: str, frame: np.ndarray, boxes: np.ndarray, max_width: int = 960) -> ReferenceFrame:
    """A still for drawing zones on, with every detected person blurred."""
    still = frame.copy()
    h, w = still.shape[:2]
    for x1, y1, x2, y2 in boxes[:, :4].astype(int):
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
        if x2 > x1 and y2 > y1:
            k = max(15, ((x2 - x1) // 2) | 1)
            still[y1:y2, x1:x2] = cv2.GaussianBlur(still[y1:y2, x1:x2], (k, k), 0)
    if w > max_width:
        still = cv2.resize(still, (max_width, int(h * max_width / w)))
    ok, jpeg = cv2.imencode(".jpg", still, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise RuntimeError("could not encode reference frame")
    return ReferenceFrame(camera_id=camera_id, jpeg_base64=base64.b64encode(jpeg.tobytes()).decode())


def run_camera(
    camera: CameraConfig,
    frames: Iterable[tuple[np.ndarray, float]],
    detector: Detector,
    fps: float,
    frame_every: float = 300.0,
    hub=None,
) -> Iterator[MetricsBatch]:
    """Yields a batch each time a minute closes, and a final one when frames end.

    A blurred still for drawing zones is sent with the first frame and then every
    `frame_every` seconds, so the dashboard follows a camera that was moved.
    """
    aggregator = CameraAggregator(camera)
    tracker = PersonTracker(frame_rate=fps)
    last_ts: float | None = None
    last_still: float | None = None
    rate, last_detect = 0.0, 0.0
    for frame, ts in frames:
        h, w = frame.shape[:2]
        if last_ts is None:
            log.info("first frame from %s: %dx%d", camera.name, w, h)
        boxes = detector.detect(frame)
        if last_ts is None:
            log.info("first detection on %s: %d people", camera.name, len(boxes))
        tracks = tracker.update(boxes, w, h)
        batch = aggregator.update(tracks, ts)
        if hub is not None:
            now = time.monotonic()
            rate = 0.9 * rate + 0.1 * (1.0 / (now - last_detect)) if last_detect else 0.0
            last_detect = now
            hub.publish_detection(camera.id, camera.name, tracks, aggregator.live_state(), rate)
        if last_still is None or ts - last_still >= frame_every:
            batch.reference_frames.append(reference_frame(camera.id, frame, boxes))
            last_still = ts
        last_ts = ts
        if not batch.is_empty():
            yield batch
    if last_ts is not None:
        final = aggregator.flush(last_ts)
        if not final.is_empty():
            yield final
