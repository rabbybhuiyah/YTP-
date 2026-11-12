from datetime import datetime, timezone

import httpx

from agent.buffer import Outbox
from agent.contract import Bucket, MetricsBatch
from agent.uplink import Uplink


def batch(value: float) -> MetricsBatch:
    return MetricsBatch(buckets=[Bucket(
        camera_id="c", zone_id="z", metric="in",
        bucket_start=datetime(2026, 1, 1, tzinfo=timezone.utc), value=value,
    )])


def make_uplink(handler) -> Uplink:
    client = httpx.Client(base_url="http://cloud", transport=httpx.MockTransport(handler))
    return Uplink("http://cloud", "t", client=client)


def test_outbox_survives_reopen(tmp_path):
    path = str(tmp_path / "o.sqlite")
    Outbox(path).put(batch(1))
    assert Outbox(path).pending() == 1


def test_empty_batches_are_not_queued(tmp_path):
    box = Outbox(str(tmp_path / "o.sqlite"))
    box.put(MetricsBatch())
    assert box.pending() == 0


def test_failed_push_keeps_batches_and_later_drain_delivers_in_order(tmp_path):
    box = Outbox(str(tmp_path / "o.sqlite"))
    for v in (1, 2, 3):
        box.put(batch(v))
    online = {"up": False}
    received = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not online["up"]:
            return httpx.Response(503)
        received.append(MetricsBatch.model_validate_json(request.content).buckets[0].value)
        return httpx.Response(200, json={"ok": True})

    uplink = make_uplink(handler)
    assert uplink.drain(box) == 0
    assert box.pending() == 3
    online["up"] = True
    assert uplink.drain(box) == 3
    assert received == [1, 2, 3]
    assert box.pending() == 0
