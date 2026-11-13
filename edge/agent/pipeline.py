"""One camera: frames → detections → tracks → metric batches."""
from __future__ import annotations

import base64
import logging
import time
from collections.abc import Iterable, Iterator

import cv2
import numpy as np

from dataclasses import replace

from .aggregator import CameraAggregator
from .birds import BirdActivity, BirdIdentifier
from .contract import CameraConfig, MetricsBatch, ReferenceFrame
from .detector import BIRD, CAT, DOG, PERSON, Detector
from .tracker import PersonTracker

log = logging.getLogger("pipeline")


def reference_frame(camera_id: str, frame: np.ndarray, boxes: np.ndarray, max_width: int = 960) -> ReferenceFrame:
    """A still for drawing zones on, with every detected person blurred."""
    still = frame.copy()
    h, w = still.shape[:2]
    people = boxes if boxes.shape[1] < 6 else boxes[boxes[:, 5] == 0]
    for x1, y1, x2, y2 in people[:, :4].astype(int):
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
    on_event=None,
    follower=None,
) -> Iterator[MetricsBatch]:
    """Yields a batch each time a minute closes, and a final one when frames end.

    A blurred still for drawing zones is sent with the first frame and then every
    `frame_every` seconds, so the dashboard follows a camera that was moved.
    """
    birds_mode = camera.subject == "birds"
    # In bird mode the people metrics are off; the aggregator still builds the heatmap.
    aggregator = CameraAggregator(camera.model_copy(update={"zones": []}) if birds_mode else camera)
    tracker = PersonTracker(frame_rate=fps)
    identifier = BirdIdentifier(camera.birds) if birds_mode else None
    activity = BirdActivity(camera.id, camera.zones) if birds_mode else None
    names = {b.id: b.name for b in camera.birds}
    if activity is not None:
        activity.names = names
    intruder_names = {PERSON: "person", CAT: "cat", DOG: "dog"}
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
        cls = boxes[:, 5] if boxes.shape[1] > 5 else None
        main = boxes if cls is None else boxes[cls == (BIRD if birds_mode else PERSON)]
        tracks = tracker.update(main, w, h)
        state = aggregator.live_state()
        # While a following camera turns, the picture shifts: keep watching, but do not measure.
        paused = follower is not None and follower.paused()
        if birds_mode:
            matches = identifier.update(frame, tracks)
            tracks = [replace(t, label=names.get(matches[t.id][0])) for t in tracks]
            by_bird = {matches[t.id][0]: t for t in tracks if matches[t.id][0]}
            if follower is not None:
                follower.update(tracks, {t.id: matches[t.id][0] for t in tracks})
            if paused:
                batch = MetricsBatch()
            else:
                batch = aggregator.update(tracks, ts)
                batch.bird_minutes.extend(activity.update(by_bird, ts))
            for kind, detail in activity.take_events():
                log.info("%s on %s: %s", kind, camera.name, detail)
                if on_event is not None:
                    on_event(kind, detail)
            intruders: dict[str, int] = {}
            if cls is not None:
                for c in boxes[cls != BIRD][:, 5].astype(int):
                    if c in intruder_names:
                        intruders[intruder_names[c]] = intruders.get(intruder_names[c], 0) + 1
            state = {
                **aggregator.live_state(),
                "birds": {b: {"name": names[b], **activity.live(b), "in_view": b in by_bird} for b in names},
                "tracks": [
                    {"id": t.id, "box": [round(v, 4) for v in t.box], "bird_id": matches[t.id][0], "name": t.label,
                     "profile": None if matches[t.id][1] is None else [round(float(v), 4) for v in matches[t.id][1]]}
                    for t in tracks if t.box is not None
                ],
                "intruders": intruders,
            }
        else:
            if follower is not None:
                follower.update(tracks)
            batch = MetricsBatch() if paused else aggregator.update(tracks, ts)
            state = aggregator.live_state()
        if hub is not None:
            now = time.monotonic()
            rate = 0.9 * rate + 0.1 * (1.0 / (now - last_detect)) if last_detect else 0.0
            last_detect = now
            hub.publish_detection(camera.id, camera.name, tracks, state, rate)
        if last_still is None or ts - last_still >= frame_every:
            batch.reference_frames.append(reference_frame(camera.id, frame, boxes))
            last_still = ts
        last_ts = ts
        if not batch.is_empty():
            yield batch
    if last_ts is not None:
        final = aggregator.flush(last_ts)
        if activity is not None:
            final.bird_minutes.extend(activity.flush())
        if not final.is_empty():
            yield final
