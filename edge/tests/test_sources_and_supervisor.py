import threading
import time

import pytest

from agent.contract import CameraConfig, EdgeConfig, ZoneConfig
from agent.sources import is_live, parse_source, redact
from agent.supervisor import Supervisor


@pytest.mark.parametrize("source,expected", [
    ("webcam:0", ("webcam", 0)),
    ("WEBCAM:2", ("webcam", 2)),
    ("webcam:", ("webcam", 0)),
    ("1", ("webcam", 1)),
    ("rtsp://user:pw@10.0.0.5/stream", ("stream", "rtsp://user:pw@10.0.0.5/stream")),
    ("http://cam.local/video", ("stream", "http://cam.local/video")),
    ("samples/store.mp4", ("file", "samples/store.mp4")),
    (r"C:\clips\store.mp4", ("file", r"C:\clips\store.mp4")),
])
def test_parse_source(source, expected):
    assert parse_source(source) == expected
    assert is_live(source) == (expected[0] != "file")


def test_parse_source_rejects_bad_webcam():
    with pytest.raises(ValueError):
        parse_source("webcam:front")


def config(points):
    return EdgeConfig(store_id="s", cameras=[CameraConfig(id="c", name="Cam", source="webcam:0", zones=[
        ZoneConfig(id="z", kind="line", name="Door", points=points)])])


class Recorder:
    def __init__(self):
        self.started, self.stopped = [], []

    def work(self, camera, stop: threading.Event):
        self.started.append(camera.zones[0].points)
        stop.wait(5)
        self.stopped.append(camera.zones[0].points)


def test_supervisor_restarts_cameras_only_when_config_changes():
    a, b = config([(0.1, 0.5), (0.9, 0.5)]), config([(0.1, 0.6), (0.9, 0.6)])
    served = [a, b, b]
    rec = Recorder()
    sup = Supervisor(rec.work, fetch=lambda: served.pop(0))
    sup.start(a)
    time.sleep(0.05)
    assert sup.poll() is False          # same config: nothing happens
    assert len(rec.started) == 1 and rec.stopped == []
    assert sup.poll() is True           # zone moved: old worker stops, new one starts
    time.sleep(0.05)
    assert rec.stopped == [a.cameras[0].zones[0].points]
    assert rec.started[-1] == b.cameras[0].zones[0].points
    assert sup.poll() is False
    sup.stop()
    assert not sup.alive() and len(rec.stopped) == 2


def test_supervisor_keeps_running_when_cloud_is_unreachable():
    rec = Recorder()

    def fetch():
        raise ConnectionError("offline")

    sup = Supervisor(rec.work, fetch=fetch)
    sup.start(config([(0.1, 0.5), (0.9, 0.5)]))
    time.sleep(0.05)
    assert sup.poll() is False and sup.alive()
    sup.stop()


def test_passwords_are_kept_out_of_logs():
    assert redact("rtsp://admin:S3cret%21@192.168.1.50:554/cam/realmonitor?channel=1") == \
        "rtsp://admin:***@192.168.1.50:554/cam/realmonitor?channel=1"
    assert redact("webcam:0") == "webcam:0"
    assert redact("rtsp://192.168.1.50/stream") == "rtsp://192.168.1.50/stream"


def test_still_image_is_sent_at_start_and_then_every_interval():
    import numpy as np

    from agent.pipeline import run_camera

    class NoPeople:
        def detect(self, frame):
            return np.zeros((0, 5), dtype=np.float32)

    frame = np.full((90, 160, 3), 128, dtype=np.uint8)
    frames = ((frame, 1_700_000_000.0 + i) for i in range(0, 700, 10))  # 700 s, a frame every 10 s
    batches = list(run_camera(CameraConfig(id="c", name="Cam"), frames, NoPeople(), fps=0.1, frame_every=300))
    stills = [r for b in batches for r in b.reference_frames]
    assert len(stills) == 3  # at 0 s, 300 s and 600 s


def test_rotation_turns_frames_clockwise():
    import numpy as np

    from agent.sources import rotator

    frame = np.zeros((2, 3), dtype=np.uint8)
    frame[0, 0] = 255  # top-left corner
    assert rotator(0) is None
    assert rotator(180)(frame)[1, 2] == 255          # ends up bottom-right
    turned = rotator(90)(frame)
    assert turned.shape == (3, 2) and turned[0, 1] == 255  # quarter turn clockwise: top-right


def test_reader_applies_the_rotation_before_everything_else():
    import numpy as np

    from agent.sources import LatestFrameReader, rotator

    class OneFrame:
        def __init__(self):
            self.sent = False

        def isOpened(self):
            return True

        def read(self):
            if self.sent:
                return False, None
            self.sent = True
            f = np.zeros((2, 3, 3), dtype=np.uint8)
            f[0, 0] = 255
            return True, f

        def release(self):
            pass

    stop = threading.Event()
    seen_live = []
    reader = LatestFrameReader("rtsp://x", stop, on_frame=seen_live.append, reconnect_delay=60,
                               opener=lambda s: OneFrame(), transform=rotator(180))
    frame, _ = next(reader.frames(target_fps=0))
    stop.set()
    assert frame[1, 2, 0] == 255 and seen_live[0][1, 2, 0] == 255
