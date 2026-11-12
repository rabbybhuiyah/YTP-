"""Heatmap: where foot points fall on a coarse grid."""
from __future__ import annotations

import numpy as np

from ..contract import HEATMAP_COLS, HEATMAP_ROWS
from ..geometry import Track


class HeatmapAccumulator:
    def __init__(self, rows: int = HEATMAP_ROWS, cols: int = HEATMAP_COLS):
        self.rows, self.cols = rows, cols
        self.grid = np.zeros((rows, cols), dtype=np.int64)

    def update(self, tracks: list[Track]) -> None:
        for t in tracks:
            if 0.0 <= t.x <= 1.0 and 0.0 <= t.y <= 1.0:
                r = min(int(t.y * self.rows), self.rows - 1)
                c = min(int(t.x * self.cols), self.cols - 1)
                self.grid[r, c] += 1

    def snapshot(self) -> list[list[int]]:
        return self.grid.tolist()

    def take(self) -> list[list[int]]:
        out = self.grid.tolist()
        self.grid[:] = 0
        return out

    def is_empty(self) -> bool:
        return not self.grid.any()
