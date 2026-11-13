"""Person detector. The rest of the agent only sees `Detector.detect`."""
from __future__ import annotations

from typing import Protocol

import logging

import cv2
import numpy as np

log = logging.getLogger("detector")


class Detector(Protocol):
    def detect(self, frame: np.ndarray) -> np.ndarray:
        """Returns an (N, 6) array: x1, y1, x2, y2 (pixels), score, COCO class id."""
        ...


# COCO class ids used by the agent
PERSON, BIRD, CAT, DOG = 0, 14, 15, 16


class YoloxDetector:
    """YOLOX (Apache-2.0) exported to ONNX, run with ONNX Runtime.

    Works with the official yolox_{nano,tiny,s,m}.onnx exports, which take a
    letterboxed BGR image with raw 0..255 values and return undecoded outputs.
    """

    def __init__(self, model_path: str, score_threshold: float = 0.25, nms_threshold: float = 0.45,
                 classes: tuple[int, ...] = (PERSON,)):
        import onnxruntime as ort

        providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                     if p in ort.get_available_providers()]
        log.info("loading detector %s (onnxruntime %s, %s)", model_path, ort.__version__, providers)
        self._session = ort.InferenceSession(model_path, providers=providers)
        log.info("detector loaded")
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        self._size = (int(inp.shape[2]), int(inp.shape[3]))  # h, w
        self.score_threshold = score_threshold
        self.nms_threshold = nms_threshold
        self.classes = np.asarray(classes, dtype=int)
        self._grids, self._strides = self._make_grids(self._size)

    @staticmethod
    def _make_grids(size: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
        grids, strides = [], []
        for stride in (8, 16, 32):
            h, w = size[0] // stride, size[1] // stride
            xv, yv = np.meshgrid(np.arange(w), np.arange(h))
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            strides.append(np.full((h * w, 1), stride))
        return np.concatenate(grids).astype(np.float32), np.concatenate(strides).astype(np.float32)

    def detect(self, frame: np.ndarray) -> np.ndarray:
        h, w = self._size
        ratio = min(h / frame.shape[0], w / frame.shape[1])
        resized = cv2.resize(
            frame, (int(frame.shape[1] * ratio), int(frame.shape[0] * ratio)),
            interpolation=cv2.INTER_LINEAR,
        )
        padded = np.full((h, w, 3), 114, dtype=np.uint8)
        padded[: resized.shape[0], : resized.shape[1]] = resized
        blob = padded.transpose(2, 0, 1)[None].astype(np.float32)

        out = self._session.run(None, {self._input_name: blob})[0][0]
        class_scores = out[:, 4:5] * out[:, 5 + self.classes]  # objectness x class probability
        best = class_scores.argmax(axis=1)
        scores = class_scores[np.arange(len(out)), best]
        keep = scores > self.score_threshold
        if not keep.any():
            return np.zeros((0, 6), dtype=np.float32)
        out, scores, cls = out[keep], scores[keep], self.classes[best[keep]]
        grids, strides = self._grids[keep], self._strides[keep]
        centers = (out[:, :2] + grids) * strides
        sizes = np.exp(out[:, 2:4]) * strides
        boxes = np.concatenate((centers - sizes / 2, centers + sizes / 2), axis=1) / ratio

        # Non-maximum suppression per class: shift each class far apart so boxes of
        # different classes never suppress each other.
        shifted = boxes + (cls[:, None] * 10_000.0)
        xywh = np.concatenate((shifted[:, :2], shifted[:, 2:] - shifted[:, :2]), axis=1)
        idx = cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), self.score_threshold, self.nms_threshold)
        idx = np.asarray(idx, dtype=int).reshape(-1)
        return np.concatenate((boxes[idx], scores[idx, None], cls[idx, None]), axis=1).astype(np.float32)
