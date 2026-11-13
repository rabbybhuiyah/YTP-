import http.client
import threading
import time

import av
import numpy as np
import pytest

from agent.audio import RATE, AudioMonitor, AudioReader, level_db
from agent.live import LiveHub, LiveServer

CHIRPS = [2.0, 4.0, 6.0, 8.5, 11.0]  # seconds


def noisy_clip(seconds=13.0, chirps=CHIRPS, rate=RATE, seed=1):
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 150, int(seconds * rate))  # quiet background hiss
    t = np.arange(int(0.15 * rate)) / rate
    chirp = 9000 * np.sin(2 * np.pi * (3000 + 4000 * t) * t) * np.hanning(t.size)
    for c in chirps:
        i = int(c * rate)
        x[i:i + chirp.size] += chirp
    return np.clip(x, -32767, 32767).astype(np.int16)


def test_level_db():
    assert level_db(np.zeros(1600, dtype=np.int16)) == -90.0
    full = np.full(1600, 32767, dtype=np.int16)
    assert abs(level_db(full)) < 0.01


def test_monitor_counts_each_chirp_once_and_closes_minutes():
    m = AudioMonitor("cam")
    t0 = 1_700_000_040.0 + 50  # 10 s before a minute boundary
    closed = []
    samples = noisy_clip()
    for i in range(0, samples.size, 1000):  # arrives in small pieces
        closed += m.feed(samples[i:i + 1000], t0 + i / RATE)
    closed += m.flush()
    assert [c.calls for c in closed] == [4, 1]  # chirps at 2, 4, 6, 8.5 s, then 11 s after the boundary
    assert closed[0].minute_start.timestamp() == 1_700_000_040.0
    first = closed[0]
    assert first.floor_db < -40 and first.level_peak_db > -20 and 0.2 <= first.loud_s <= 1.5


def test_monitor_ignores_a_steady_loud_background():
    m = AudioMonitor("cam")
    rng = np.random.default_rng(2)
    loud_fan = rng.normal(0, 4000, RATE * 20).astype(np.int16)  # constant noise, no calls
    m.feed(loud_fan, 1_700_000_040.0)
    assert m.flush()[0].calls <= 1


def make_video_with_sound(path):
    out = av.open(str(path), "w")
    v = out.add_stream("mpeg4", rate=10)
    v.width, v.height, v.pix_fmt = 64, 48, "yuv420p"
    a = out.add_stream("aac", rate=44100)
    a.layout = "mono"
    sound = noisy_clip(rate=44100)
    for i in range(130):
        frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), 100, np.uint8), format="rgb24")
        for p in v.encode(frame):
            out.mux(p)
    step = 1024
    for i in range(0, sound.size - step, step):
        af = av.AudioFrame.from_ndarray(sound[i:i + step].reshape(1, -1), format="s16", layout="mono")
        af.sample_rate = 44100
        af.pts = i
        for p in a.encode(af):
            out.mux(p)
    for s in (v, a):
        for p in s.encode():
            out.mux(p)
    out.close()


def test_reader_decodes_the_sound_track_of_a_video(tmp_path):
    path = tmp_path / "cage.mp4"
    make_video_with_sound(path)
    minutes, pcm, states = [], [], []
    stop = threading.Event()
    r = AudioReader("cam", str(path), stop, on_minutes=minutes.extend, on_pcm=pcm.append, on_state=states.append).start()
    r.join(30)
    assert r.has_audio is True
    assert sum(m.calls for m in minutes) == 5
    assert sum(len(b) for b in pcm) // 2 == pytest.approx(13 * RATE, rel=0.05)
    assert states and "level_db" in states[-1]


def test_reader_reports_a_video_without_sound(tmp_path):
    path = tmp_path / "silent.mp4"
    out = av.open(str(path), "w")
    v = out.add_stream("mpeg4", rate=10)
    v.width, v.height, v.pix_fmt = 64, 48, "yuv420p"
    for _ in range(5):
        for p in v.encode(av.VideoFrame.from_ndarray(np.zeros((48, 64, 3), np.uint8), format="rgb24")):
            out.mux(p)
    for p in v.encode():
        out.mux(p)
    out.close()
    r = AudioReader("cam", str(path), threading.Event(), on_minutes=lambda m: None).start()
    r.join(10)
    assert r.has_audio is False


def test_live_sound_stream(tmp_path):
    hub = LiveHub()
    srv = LiveServer(hub, 0, ["http://localhost:3000"]).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/cameras/cam/audio.pcm")
        assert conn.getresponse().status == 404  # no sound yet
        hub.publish_audio_state("cam", {"level_db": -40.0})

        def feed():
            for _ in range(20):
                time.sleep(0.05)
                hub.publish_pcm("cam", b"\x01\x00" * 800)

        threading.Thread(target=feed, daemon=True).start()
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/cameras/cam/audio.pcm", headers={"Origin": "http://localhost:3000"})
        r = conn.getresponse()
        assert r.status == 200 and r.getheader("X-Sample-Rate") == "16000"
        assert r.getheader("Access-Control-Allow-Origin") == "http://localhost:3000"
        assert r.read(1600) == b"\x01\x00" * 800
        conn.close()
    finally:
        srv.stop()
