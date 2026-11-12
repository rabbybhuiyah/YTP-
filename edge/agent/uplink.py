"""Talks to the cloud: pulls configuration, pushes buffered metrics."""
from __future__ import annotations

import logging
import time

import httpx

from .buffer import Outbox
from .contract import EdgeConfig, MetricsBatch

log = logging.getLogger("uplink")


class Uplink:
    def __init__(self, api_url: str, token: str, client: httpx.Client | None = None):
        self._client = client or httpx.Client(
            base_url=api_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=20.0,
        )

    def fetch_config(self) -> EdgeConfig:
        r = self._client.get("/edge/v1/config")
        r.raise_for_status()
        return EdgeConfig.model_validate(r.json())

    def push(self, batch: MetricsBatch) -> None:
        r = self._client.post(
            "/edge/v1/metrics",
            content=batch.model_dump_json(),
            headers={"Content-Type": "application/json"},
        )
        r.raise_for_status()

    def drain(self, outbox: Outbox, max_attempts: int = 1, backoff: float = 2.0) -> int:
        """Send everything in the outbox. Rows are deleted only after a 2xx.

        Returns the number of batches delivered. Stops at the first batch that
        still fails after `max_attempts`; it stays queued for the next call.
        """
        sent = 0
        while True:
            rows = outbox.peek()
            if not rows:
                return sent
            for rid, batch in rows:
                for attempt in range(max_attempts):
                    try:
                        self.push(batch)
                        break
                    except httpx.HTTPError as exc:
                        log.warning("push failed (%s), attempt %d", exc, attempt + 1)
                        if attempt + 1 < max_attempts:
                            time.sleep(backoff * 2**attempt)
                else:
                    return sent
                outbox.ack([rid])
                sent += 1
