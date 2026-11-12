import http.client
import json
import threading
import time

import numpy as np
import pytest

from agent.aggregator import CameraAggregator
from agent.contract import CameraConfig, ZoneConfig
from agent.geometry import Track
from agent.live import LiveHub, LiveServer
from agent.sources import LatestFrameReader


class FakeCapture:
    """A camera that delivers frames numbered 1, 2, 3... at `fps`, then stops."""

    def __init__(self, fps=100, count=50):
        self.n, self.fps, self.count = 0, fps, count

    def isOpened(self):
        return True

    def read(self):
        if self.n >= self.count:
            return False, None
        time.sleep(1 / self.fps)
        self.n += 1
        return True, np.full((4, 4, 3), self.n, dtype=np.uint8)

    def release(self):
        pass


def test_reader_skips_to_the_newest_frame_when_the_consumer_is_slow():
    stop = threading.Event()
    seen_by_live_view = []
    reader = LatestFrameReader("rtsp://x", stop, on_frame=lambda f: seen_by_live_view.append(int(f[0, 0, 0])),
                               reconnect_delay=60, opener=lambda s: FakeCapture())
    got = []
    for frame, _ts in reader.frames(target_fps=0):
        got.append(int(frame[0, 0, 0]))
        time.sleep(0.1)  # a slow detector: ten camera frames arrive meanwhile
        if len(got) == 4:
            break
    stop.set()
    assert all(b - a >= 5 for a, b in zip(got, got[1:])), got  # jumped ahead, no backlog
    assert seen_by_live_view[:5] == [1, 2, 3, 4, 5]  # the live view still sees every frame


def test_live_state_reports_now_and_totals():
    cam = CameraConfig(id="c", name="Cam", zones=[
        ZoneConfig(id="door", kind="line", name="Door", points=[(0.1, 0.5), (0.9, 0.5)]),
        ZoneConfig(id="area", kind="area", name="Area", points=[(0.4, 0.4), (0.6, 0.4), (0.6, 0.6), (0.4, 0.6)]),
    ])
    agg = CameraAggregator(cam)
    t0 = 1_700_000_040.0
    for i in range(10):
        agg.update([Track(1, 0.5, 0.5), Track(2, 0.3, 0.4 if i < 5 else 0.6)], t0 + i * 0.2)
    state = agg.live_state()["zones"]
    assert state["area"] == {"kind": "area", "name": "Area", "now": 1}
    assert state["door"]["in_minute"] == 1 and state["door"]["in_total"] == 1 and state["door"]["out_total"] == 0


@pytest.fixture
def server():
    hub = LiveHub()
    srv = LiveServer(hub, 0, ["http://localhost:3000"]).start()
    yield hub, srv.port
    srv.stop()


def test_mjpeg_stream_sends_annotated_jpegs(server):
    hub, port = server
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    hub.publish_frame("cam", frame)
    hub.publish_detection("cam", "Cam", [Track(7, 0.5, 0.9, box=(0.4, 0.2, 0.6, 0.9))], {"zones": {}}, 8.0)

    def feed():
        for _ in range(20):
            time.sleep(0.05)
            hub.publish_frame("cam", frame)

    threading.Thread(target=feed, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/cameras/cam/live.mjpg")
    r = conn.getresponse()
    assert r.status == 200 and r.getheader("Content-Type").startswith("multipart/x-mixed-replace")
    head = r.read(400)
    assert b"Content-Type: image/jpeg" in head and b"\xff\xd8" in head
    conn.close()

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/cameras/unknown/live.mjpg")
    assert conn.getresponse().status == 404


def test_annotation_draws_the_box():
    hub = LiveHub()
    import cv2

    frame = np.zeros((100, 200, 3), dtype=np.uint8)
    jpeg = hub.annotate(frame, [Track(1, 0.5, 0.9, box=(0.25, 0.2, 0.75, 0.9))])
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert img[50, 50].max() > 100 and img[50, 100].max() < 40  # edge drawn, inside left empty
    assert frame.max() == 0  # the camera frame itself is not modified


def test_events_stream_counts_with_cors_for_the_dashboard_only(server):
    hub, port = server
    hub.publish_detection("cam", "Cam", [Track(1, 0.5, 0.5)], {"zones": {"z": {"kind": "area", "name": "A", "now": 1}}}, 9.5)
    for origin, allowed in (("http://localhost:3000", True), ("https://evil.example", False)):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/events", headers={"Origin": origin})
        r = conn.getresponse()
        assert r.getheader("Content-Type") == "text/event-stream"
        assert (r.getheader("Access-Control-Allow-Origin") == origin) is allowed
        line = r.fp.readline().decode()
        conn.close()
        data = json.loads(line[len("data: "):])
        assert data["cameras"]["cam"]["people"] == 1
        assert data["cameras"]["cam"]["zones"]["z"]["now"] == 1


def test_live_server_listens_on_localhost_only(server):
    _hub, port = server
    import socket

    other = [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
             if not a[4][0].startswith("127.")]
    for ip in other[:1]:
        with pytest.raises(OSError):
            socket.create_connection((ip, port), timeout=1).close()
