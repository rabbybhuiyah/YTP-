"""SQLite outbox: batches wait here until the cloud acknowledges them."""
from __future__ import annotations

import sqlite3
import threading

from .contract import MetricsBatch


class Outbox:
    def __init__(self, path: str = "outbox.sqlite"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT NOT NULL)"
            )

    def put(self, batch: MetricsBatch) -> None:
        if batch.is_empty():
            return
        with self._lock, self._db:
            self._db.execute("INSERT INTO outbox (payload) VALUES (?)", (batch.model_dump_json(),))

    def peek(self, limit: int = 20) -> list[tuple[int, MetricsBatch]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, payload FROM outbox ORDER BY id LIMIT ?", (limit,)
            ).fetchall()
        return [(rid, MetricsBatch.model_validate_json(p)) for rid, p in rows]

    def ack(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock, self._db:
            self._db.executemany("DELETE FROM outbox WHERE id = ?", [(i,) for i in ids])

    def pending(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
