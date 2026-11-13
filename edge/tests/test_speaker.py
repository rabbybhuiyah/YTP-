import hashlib
import http.client
import io
import json
import re
import socket
import threading
import time

import av
import numpy as np
import pytest

from agent.birds import BirdActivity
from agent.geometry import Track
from agent.live import LiveHub, LiveServer
from agent.ptz import probe_speaker
from agent.speaker import (
    CameraLogin, DahuaSpeaker, SoundLibrary, SpeakerError, Speakers, decode_alaw, encode_alaw, to_alaw,
)

PASSWORD = "L2#safe:code@1"


def test_alaw_follows_g711():
    # ITU-T G.711 reference values (truncating encoder, as in the ITU/Sun reference code)
    pcm = np.array([0, -1, 32767, -32768, 100, -100, 1000, -1000, 4096, -4096], dtype=np.int16)
    assert list(encode_alaw(pcm)) == [0xD5, 0x55, 0xAA, 0x2A, 0xD3, 0x53, 0xFA, 0x7A, 0x85, 0x05]
    # every level decodes back within one quantisation step (A-law is lossy by design)
    x = np.arange(-32768, 32767, 7, dtype=np.int32).astype(np.int16)
    err = np.abs(decode_alaw(encode_alaw(x)).astype(int) - x)
    step = np.maximum(16, 2 ** (np.floor(np.log2(np.maximum(np.abs(x.astype(int)), 1))) - 4))
    assert np.all(err <= step)
    # and the camera hears the same as with FFmpeg's encoder, which rounds instead of truncating
    ctx = av.CodecContext.create("pcm_alaw", "w")
    ctx.sample_rate, ctx.layout, ctx.format = 8000, "mono", "s16"
    frame = av.AudioFrame.from_ndarray(x[:8000].reshape(1, -1), format="s16", layout="mono")
    frame.sample_rate = 8000
    ref = b"".join(bytes(p) for p in ctx.encode(frame))
    diff = np.abs(decode_alaw(ref).astype(int) - decode_alaw(encode_alaw(x[:8000])).astype(int))
    assert np.all(diff <= 2 * step[:8000])


def browser_recording(seconds=1.5):
    """What a browser's MediaRecorder sends: WebM with Opus."""
    buf = io.BytesIO()
    out = av.open(buf, "w", format="webm")
    s = out.add_stream("libopus", rate=48000)
    s.layout = "mono"
    t = np.arange(int(seconds * 48000)) / 48000
    pcm = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    for i in range(0, pcm.size, 960):
        f = av.AudioFrame.from_ndarray(pcm[i:i + 960].reshape(1, -1), format="s16", layout="mono")
        f.sample_rate, f.pts = 48000, i
        for p in s.encode(f):
            out.mux(p)
    for p in s.encode():
        out.mux(p)
    out.close()
    return buf.getvalue()


def test_browser_recording_is_converted_for_the_camera():
    alaw = to_alaw(browser_recording(1.5), max_seconds=30)
    assert abs(len(alaw) / 8000 - 1.5) < 0.1
    assert np.abs(decode_alaw(alaw)).max() > 20000  # quiet input is brought up to an audible level
    assert len(to_alaw(browser_recording(3), max_seconds=1)) == 8000  # cut to the limit
    with pytest.raises(SpeakerError):
        to_alaw(b"not sound at all", 10)


def test_camera_login_comes_from_the_rtsp_address():
    login = CameraLogin.from_source("rtsp://admin:L2%23safe%3Acode%401@192.168.0.109:554/cam/realmonitor?channel=1")
    assert (login.host, login.port, login.user, login.password) == ("192.168.0.109", 80, "admin", PASSWORD)
    assert CameraLogin.from_source("webcam:0") is None and CameraLogin.from_source(None) is None


class FakeCamera:
    """Answers like an IMOU/Dahua camera's audio.cgi with digest auth (qop=auth)."""

    def __init__(self, password=PASSWORD, status=200, has_speaker=True):
        self.password, self.status, self.has_speaker = password, status, has_speaker
        self.received = b""
        self.started = self.finished = None
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\r\n\r\n" not in data:
                    data += conn.recv(4096)
                head, body = data.split(b"\r\n\r\n", 1)
                head = head.decode()
                if not self.has_speaker:
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                    continue
                auth = re.search(r"(?im)^Authorization: (.*)$", head)
                if not auth:
                    conn.sendall(b'HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Digest realm="Login to cam", '
                                 b'qop="auth", nonce="n0nce", opaque="op"\r\nContent-Length: 0\r\n\r\n')
                    continue
                f = dict(re.findall(r'(\w+)="?([^",]*)"?', auth.group(1)))
                h = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
                expect = h(f"{h('admin:Login to cam:' + self.password)}:n0nce:{f['nc']}:{f['cnonce']}:auth:"
                           f"{h('POST:' + f['uri'])}")
                if f.get("response") != expect or f.get("opaque") != "op":
                    conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
                    continue
                assert "Content-Type: Audio/G.711A" in head
                length = int(re.search(r"Content-Length: (\d+)", head).group(1))
                self.started = time.monotonic()
                while len(body) < length:
                    body += conn.recv(4096)
                self.finished = time.monotonic()
                self.received = body
                conn.sendall(f"HTTP/1.1 {self.status} OK\r\nContent-Length: 0\r\n\r\n".encode())

    def login(self, password=PASSWORD):
        return CameraLogin("127.0.0.1", self.port, "admin", password)


def test_sound_reaches_the_camera_at_real_time_speed():
    cam = FakeCamera()
    alaw = encode_alaw((np.sin(np.linspace(0, 500, 12000)) * 9000).astype(np.int16))  # 1.5 s
    DahuaSpeaker(cam.login()).play(alaw)
    assert cam.received == alaw
    assert 1.0 < cam.finished - cam.started < 1.6  # paced, not dumped at once


def test_wrong_password_and_missing_speaker_are_explained():
    with pytest.raises(SpeakerError, match="password"):
        DahuaSpeaker(FakeCamera().login(password="wrong")).play(b"\xd5" * 800)
    with pytest.raises(SpeakerError, match="does not accept sound"):
        DahuaSpeaker(FakeCamera(has_speaker=False).login()).play(b"\xd5" * 800)


def test_library_and_automatic_response(tmp_path):
    lib = SoundLibrary(tmp_path)
    sound = lib.add("Calm whistle", browser_recording(1.0))
    assert [s.name for s in lib.list()] == ["Calm whistle"] and abs(sound.seconds - 1.0) < 0.1
    speakers = Speakers(lib)
    played = []
    speakers.play_async = lambda cam, alaw, why: played.append((cam, len(alaw), why))  # type: ignore[method-assign]
    speakers.configure("cam", "rtsp://admin:x@10.0.0.2/stream")
    assert speakers.on_bird_event("cam", "panic", "x") is False  # off by default
    with pytest.raises(SpeakerError):
        lib.set_auto_response(type(lib.auto_response())(enabled=True))  # needs a sound
    s = lib.auto_response()
    s.enabled, s.sound_id, s.on_fight, s.min_interval_min = True, sound.id, False, 10
    lib.set_auto_response(s)
    assert speakers.on_bird_event("cam", "fight", "x") is False  # fights not chosen
    assert speakers.on_bird_event("cam", "panic", "x") is True
    assert speakers.on_bird_event("cam", "panic", "x") is False  # at most once per 10 minutes
    assert played == [("cam", len(lib.get(sound.id)), "automatic response to panic")]
    lib.delete(sound.id)
    assert lib.list() == [] and lib.auto_response().enabled is False
    with pytest.raises(SpeakerError):
        lib.get("../../etc/passwd")


def test_only_the_dashboard_may_use_the_speaker(tmp_path):
    hub = LiveHub()
    hub.speakers = Speakers(SoundLibrary(tmp_path))
    srv = LiveServer(hub, 0, ["http://localhost:3000"]).start()
    rec = browser_recording(0.5)
    try:
        def call(method, path, body=None, origin=None):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            headers = {"Origin": origin} if origin else {}
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            return r.status, r.read()

        assert call("POST", "/sounds?name=Hi", rec, origin="https://evil.example")[0] == 403
        assert call("POST", "/sounds?name=Hi", rec)[0] == 403  # no origin: not the dashboard either
        status, body = call("POST", "/sounds?name=Hi", rec, origin="http://localhost:3000")
        assert status == 201 and json.loads(body)["name"] == "Hi"
        assert call("OPTIONS", "/sounds", origin="http://localhost:3000")[0] == 204
        assert call("OPTIONS", "/sounds", origin="https://evil.example")[0] == 403
        sound_id = json.loads(body)["id"]
        status, body = call("POST", "/cameras/cam/play", json.dumps({"sound": "nope"}).encode(), origin="http://localhost:3000")
        assert status == 409 and b"no such sound" in body
        status, body = call("POST", "/cameras/cam/play", json.dumps({"sound": sound_id}).encode(), origin="http://localhost:3000")
        assert status == 409 and b"speaker" in body  # this camera has no network speaker configured
        assert len(json.loads(call("GET", "/sounds")[1])["sounds"]) == 1
    finally:
        srv.stop()


def box(x, y, s=0.1):
    return Track(1, x, y + s / 2, box=(x - s / 2, y - s / 2, x + s / 2, y + s / 2))


def test_panic_when_most_birds_burst_together():
    act = BirdActivity("cam", [])
    t0 = 1_700_000_040.0
    pos = {"a": 0.2, "b": 0.5, "c": 0.8}
    for i in range(6):
        ts = t0 + i * 0.2
        if i >= 3:  # birds a and b dart at once; c stays
            pos["a"] += 0.12
            pos["b"] -= 0.12
        act.update({k: box(x, 0.5 if k != "c" else 0.2) for k, x in pos.items()}, ts)
    events = act.take_events()
    assert [e[0] for e in events] == ["panic"] and "2 of 3" in events[0][1]
    assert act.take_events() == []


def test_fight_after_three_chases_between_the_same_birds():
    act = BirdActivity("cam", [])
    act.names = {"kiwi": "Kiwi", "mango": "Mango"}
    t0 = 1_700_000_040.0
    for chase in range(3):  # kiwi rushes at mango three times, 10 s apart
        for i in range(6):
            ts = t0 + chase * 10 + i * 0.2
            act.update({"kiwi": box(0.2 + i * 0.06, 0.5), "mango": box(0.65, 0.5)}, ts)
    kinds = [e for e in act.take_events() if e[0] == "fight"]
    assert len(kinds) == 1 and "Kiwi and Mango" in kinds[0][1]


def test_probe_checks_the_speaker_with_silence():
    cam = FakeCamera()
    out = probe_speaker("127.0.0.1", "admin", PASSWORD, cam.port)
    assert out[0].startswith("Speaker: YES") and cam.received == b"\xd5" * 2000
    out = probe_speaker("127.0.0.1", "admin", PASSWORD, FakeCamera(has_speaker=False).port)
    assert out[-1] == "RESULT: the speaker cannot be used this way"
