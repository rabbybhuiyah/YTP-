"""Runs one worker thread per camera and restarts them when the configuration changes."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from .contract import CameraConfig, EdgeConfig

log = logging.getLogger("supervisor")

Work = Callable[[CameraConfig, threading.Event], None]


class Supervisor:
    def __init__(self, work: Work, fetch: Callable[[], EdgeConfig] | None = None, join_timeout: float = 15.0):
        self._work = work
        self._fetch = fetch
        self._join_timeout = join_timeout
        self._config: EdgeConfig | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self, config: EdgeConfig) -> None:
        self._config = config
        self._stop = threading.Event()
        self._threads = [
            threading.Thread(target=self._work, args=(c, self._stop), daemon=True, name=f"camera-{c.name}")
            for c in config.cameras
        ]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        """Asks the workers to finish; each flushes its open minute before returning."""
        self._stop.set()
        for t in self._threads:
            t.join(self._join_timeout)
            if t.is_alive():
                log.warning("%s did not stop in time", t.name)
        self._threads = []

    def alive(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def poll(self) -> bool:
        """Fetches the configuration; restarts the workers if it changed. True if restarted."""
        if self._fetch is None:
            return False
        try:
            new = self._fetch()
        except Exception as exc:  # the cloud being unreachable must not stop counting
            log.warning("could not refresh configuration: %s", exc)
            return False
        if new == self._config:
            return False
        log.info("configuration changed, restarting cameras")
        self.stop()
        self.start(new)
        return True
