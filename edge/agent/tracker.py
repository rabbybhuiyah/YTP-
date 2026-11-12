"""ByteTrack wrapper: detections in, normalised foot-point tracks out."""
from __future__ import annotations

import numpy as np
import supervision as sv
from trackers import ByteTrackTracker

from .geometry import Track


class PersonTracker:
    def __init__(self, frame_rate: float = 5.0):
        # Thresholds are lower than the library defaults: store cameras see small,
        # partly occluded people, and the detector's scores for them sit around 0.5.
        self._tracker = ByteTrackTracker(
            frame_rate=frame_rate,
            lost_track_buffer=int(frame_rate * 3),
            track_activation_threshold=0.5,
            high_conf_det_threshold=0.5,
        )

    def update(self, boxes: np.ndarray, frame_w: int, frame_h: int) -> list[Track]:
        if len(boxes) == 0:
            detections = sv.Detections.empty()
        else:
            detections = sv.Detections(
                xyxy=boxes[:, :4].astype(np.float32),
                confidence=boxes[:, 4].astype(np.float32),
                class_id=np.zeros(len(boxes), dtype=int),
            )
        tracked = self._tracker.update(detections)
        tracks: list[Track] = []
        if tracked.tracker_id is None:
            return tracks
        for (x1, y1, x2, y2), tid in zip(tracked.xyxy, tracked.tracker_id):
            if tid < 0:  # not yet confirmed
                continue
            tracks.append(Track(
                id=int(tid), x=float((x1 + x2) / 2 / frame_w), y=float(y2 / frame_h),
                box=(float(x1 / frame_w), float(y1 / frame_h), float(x2 / frame_w), float(y2 / frame_h)),
            ))
        return tracks
