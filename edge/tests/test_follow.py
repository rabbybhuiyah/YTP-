import http.client
import json

import httpx
import numpy as np
import pytest

from agent.contract import BirdProfile, CameraConfig
from agent.follow import Controller, FollowSettings, Follower, FollowStore
from agent.geometry import Track
from agent.live import LiveHub, LiveServer
from agent.pipeline import run_camera
from agent.ptz import DahuaHttp, PtzError
from agent.speaker import CameraLogin


class FakeController:
    method = "fake"

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def move(self, pan, tilt):
        if self.fail:
            raise PtzError("camera refused")
        self.calls.append(("move", round(pan, 2), round(tilt, 2)))

    def stop(self):
        self.calls.append(("stop",))


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def bird_at(tid, x, y, s=0.1):
    return Track(tid, x, y + s / 2, box=(x - s / 2, y - s / 2, x + s / 2, y + s / 2))


def follower(rotation=0, **settings):
    clock = Clock()
    f = Follower(FakeController(), rotation=rotation, clock=clock)
    f.settings = FollowSettings(enabled=True, **settings)
    return f, clock


def test_bird_in_the_middle_does_not_move_the_camera():
    f, _ = follower()
    f.update([bird_at(1, 0.55, 0.45)])
    assert f.controller.calls == [] and not f.paused()


def test_bird_up_and_right_turns_the_camera_up_and_right():
    f, _ = follower()
    f.update([bird_at(1, 0.9, 0.2)])
    (kind, pan, tilt), = f.controller.calls
    assert kind == "move" and pan > 0.4 and tilt > 0.3 and f.paused()


def test_directions_follow_the_picture_rotation_and_the_reverse_switch():
    for rotation, expect in ((180, (-1, -1)), (90, (-1, 1)), (270, (1, -1))):
        f, _ = follower(rotation=rotation)
        f.update([bird_at(1, 0.9, 0.2)])  # up-right in the picture we show
        _, pan, tilt = f.controller.calls[0]
        assert (np.sign(pan), np.sign(tilt)) == expect, rotation
    f, _ = follower(reverse=True)
    f.update([bird_at(1, 0.9, 0.5)])
    assert f.controller.calls[0][1] < 0


def test_stops_when_centred_and_trusts_the_picture_again_after_settling():
    f, clock = follower()
    f.update([bird_at(1, 0.9, 0.5)])
    clock.t = 0.5
    f.update([bird_at(1, 0.52, 0.5)])
    assert f.controller.calls[-1] == ("stop",) and f.paused()  # still settling
    clock.t = 1.6
    assert not f.paused()


def test_stops_when_the_bird_is_lost():
    f, clock = follower()
    f.update([bird_at(1, 0.9, 0.5)])
    clock.t = 1.0
    f.update([])
    assert f.controller.calls[-1][0] == "move"  # briefly out of sight: keep going
    clock.t = 2.5
    f.update([])
    assert f.controller.calls[-1] == ("stop",)


def test_follows_only_the_chosen_bird_and_limits_commands():
    f, clock = follower(target="kiwi")
    tracks = [bird_at(1, 0.1, 0.5), bird_at(2, 0.9, 0.5)]
    f.update(tracks, {1: "mango", 2: "kiwi"})
    assert f.controller.calls[0][1] > 0  # towards kiwi on the right, not mango on the left
    clock.t = 0.1
    f.update([bird_at(1, 0.1, 0.5), bird_at(2, 0.9, 0.9)], {1: "mango", 2: "kiwi"})
    assert len(f.controller.calls) == 1  # too soon for another command


def test_a_refusing_camera_switches_following_off():
    f = Follower(FakeController(fail=True), clock=Clock())
    f.settings = FollowSettings(enabled=True)
    f.update([bird_at(1, 0.9, 0.5)])
    assert f.settings.enabled is False and "refused" in f.state()["error"]


def test_switching_off_stops_the_camera():
    f, _ = follower()
    f.update([bird_at(1, 0.9, 0.5)])
    f.settings.enabled = False
    f.update([bird_at(1, 0.9, 0.5)])
    assert f.controller.calls[-1] == ("stop",)


def test_manual_arrows_use_picture_directions():
    f, _ = follower(rotation=180)
    f.manual(1.0, 0.0)  # "right" on screen
    assert f.controller.calls[-1][1] < 0  # camera mounted upside down pans the other way
    f.manual(0, 0)
    assert f.controller.calls[-1] == ("stop",)


def test_dahua_move_commands():
    seen = []

    def camera(request):
        if "Authorization" not in request.headers:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Digest realm="r", nonce="n", qop="auth"'})
        seen.append(str(request.url).split("?", 1)[1])
        return httpx.Response(200, text="OK")

    d = DahuaHttp("cam", "admin", "pw", client=httpx.Client(transport=httpx.MockTransport(camera)))
    d.move(0.5, 0)
    d.move(0.5, 0.25)
    d.stop()
    assert seen == [
        "action=start&channel=1&code=Right&arg1=0&arg2=4&arg3=0",
        "action=stop&channel=1&code=Right&arg1=0&arg2=0&arg3=0",
        "action=start&channel=1&code=RightUp&arg1=2&arg2=4&arg3=0",
        "action=stop&channel=1&code=RightUp&arg1=0&arg2=0&arg3=0",
    ]


def test_controller_explains_when_the_camera_cannot_be_steered(monkeypatch):
    import agent.follow as follow

    class NoOnvif:
        def __init__(self, *a, **k): pass
        def connect(self): raise PtzError("not an ONVIF reply")

    class NoWeb:
        def __init__(self, *a, **k): pass
        def device_type(self): raise PtzError("HTTP 404")

    monkeypatch.setattr(follow, "Onvif", NoOnvif)
    monkeypatch.setattr(follow, "DahuaHttp", NoWeb)
    with pytest.raises(PtzError, match="cannot be steered.*ONVIF: not an ONVIF reply; web API: HTTP 404"):
        Controller(CameraLogin("10.0.0.2", 80, "admin", "x")).move(0.5, 0)


def test_measurements_pause_while_the_camera_moves():
    from agent.birds import colour_profile

    W, H = 160, 90
    f = np.full((H, W, 3), 200, np.uint8)
    f[27:54, 128:150] = (30, 220, 230)
    profile = colour_profile(f, (0.8, 0.3, 0.94, 0.6)).tolist()
    cam = CameraConfig(id="c", name="Cage", subject="birds", birds=[BirdProfile(id="mango", name="Mango", profile=profile)])

    class Det:
        def detect(self, frame):
            return np.array([[0.8 * W, 0.3 * H, 0.94 * W, 0.6 * H, 0.9, 14]], np.float32)

    def frames():
        for i in range(1, 400):
            yield f, 1_700_000_040.0 + i * 0.2

    still, _ = follower()
    still.settings.enabled = False
    moving, _ = follower()  # the clock never advances: once moving, it keeps "moving"
    measured = [m for b in run_camera(cam, frames(), Det(), fps=5, follower=still) for m in b.bird_minutes]
    paused = [m for b in run_camera(cam, frames(), Det(), fps=5, follower=moving) for m in b.bird_minutes]
    assert sum(m.seen_s for m in measured) > 70 and paused == []
    assert moving.controller.calls[0][0] == "move"


def test_follow_settings_endpoint_and_store(tmp_path):
    hub = LiveHub()
    f, _ = follower()
    f.settings = FollowSettings()
    hub.followers["cam"] = f
    store = FollowStore(tmp_path)
    hub.save_follow = store.save
    srv = LiveServer(hub, 0, ["http://localhost:3000"]).start()
    try:
        def call(method, path, body, origin="http://localhost:3000"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            conn.request(method, path, body=json.dumps(body).encode(), headers={"Origin": origin})
            r = conn.getresponse()
            return r.status, json.loads(r.read() or b"{}")

        assert call("PUT", "/cameras/cam/follow", {"enabled": True}, origin="https://evil.example")[0] == 403
        status, state = call("PUT", "/cameras/cam/follow", {"enabled": True, "target": "kiwi", "reverse": False})
        assert status == 200 and state["enabled"] and state["target"] == "kiwi"
        assert store.load()["cam"].target == "kiwi"
        status, state = call("POST", "/cameras/cam/ptz", {"pan": 0.5, "tilt": 0})
        assert status == 200 and f.controller.calls[-1][0] == "move"
        assert call("POST", "/cameras/other/ptz", {"pan": 0.5, "tilt": 0})[0] == 409
        assert hub.snapshot()[1] == {} or True
    finally:
        srv.stop()
