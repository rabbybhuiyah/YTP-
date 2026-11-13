import http.client
import json
import time

import numpy as np
import pytest

from agent.audio import RATE, AudioMonitor, AudioReader
from agent.calls import AnswerSettings, Answerer, Call, CallLibrary, PatternWatcher, find_patterns
from agent.language import assign, features, learn, read_wav
from agent.live import LiveHub, LiveServer

rng = np.random.default_rng(0)


def tone(f0, f1, dur, n_syl=1, noise=0.0, pad=0.3):
    out = []
    for _ in range(n_syl):
        t = np.arange(int(dur * RATE)) / RATE
        f = np.linspace(f0, f1, t.size) * rng.uniform(0.95, 1.05)
        burst = np.sin(2 * np.pi * np.cumsum(f) / RATE) * 12000 + rng.normal(0, noise, t.size)
        out += [burst * np.hanning(t.size), np.zeros(int(0.05 * RATE))]
    x = np.concatenate([np.zeros(int(pad * RATE))] + out + [np.zeros(int(pad * RATE))])
    return np.clip(x + rng.normal(0, 100, x.size), -32767, 32767).astype(np.int16)


KINDS = {0: lambda: tone(2500, 5000, 0.12), 1: lambda: tone(1500, 1400, 0.08, 3), 2: lambda: tone(3000, 2800, 0.4, noise=9000)}


def test_vocabulary_separates_kinds_of_sound():
    samples, truth = [], []
    for k, make in KINDS.items():
        for _ in range(10):
            samples.append(make())
            truth.append(k)
    model = learn([features(s) for s in samples])
    assert len(model["centroids"]) == 3
    groups = {}
    for t, label in zip(truth, model["labels"]):
        groups.setdefault(label, set()).add(t)
    assert all(len(v) == 1 for v in groups.values())  # no type mixes two kinds
    assert assign(model, features(KINDS[0]())) == model["labels"][0]
    assert learn([features(KINDS[0]()) for _ in range(5)]) is None  # too few to learn from


def test_monitor_reports_each_call_and_ignores_our_own_playback():
    seen = []
    playing = {"now": False}
    m = AudioMonitor("cam", muted=lambda: playing["now"], on_call=lambda s, e, p: seen.append((round(s, 1), round(e, 1))))
    quiet = rng.normal(0, 100, RATE * 2).astype(np.int16)
    m.feed(quiet, 0.0)
    m.feed(tone(2500, 5000, 0.2, pad=0.0), 2.0)
    m.feed(quiet, 2.25)
    playing["now"] = True
    m.feed(tone(2500, 5000, 0.2, pad=0.0), 4.25)  # the camera speaker playing a recording
    m.feed(quiet, 4.5)
    assert len(seen) == 1 and seen[0][0] == 2.0


def test_reader_cuts_a_clip_around_each_call():
    clips = []
    r = AudioReader("cam", "x.mp4", stop=None, on_minutes=lambda m: None,
                    on_clip=lambda s, start, peak: clips.append((s.size / RATE, start)))
    t0 = 1000.0
    stream = np.concatenate([rng.normal(0, 100, RATE * 2).astype(np.int16), tone(2500, 5000, 0.2, pad=0.0),
                             rng.normal(0, 100, RATE * 2).astype(np.int16)])
    for i in range(0, stream.size, 800):
        r._handle(stream[i:i + 800], t0 + i / RATE)
    assert len(clips) == 1
    seconds, start = clips[0]
    assert 0.6 <= seconds <= 1.0 and abs(start - (t0 + 2.0 - 0.3)) < 0.15  # the call plus 0.3 s each side
    assert r.recent(10.0).size == pytest.approx(stream.size, abs=800)


def fill(lib, camera="cam", per_kind=8, t0=1_700_000_000.0):
    t = t0
    for _ in range(per_kind):
        for k, make in KINDS.items():
            lib.save(camera, make(), t, -20.0, manual=True, context={"moving": ["Mango"] if k == 2 else []})
            t += 30
    return t


def test_library_learns_keeps_names_and_follows_reply_rules(tmp_path):
    lib = CallLibrary(tmp_path)
    fill(lib)
    v = lib.relearn("cam")
    assert len(v["types"]) == 3 and lib.list("cam")[0].type is not None
    squawk = next(t for t in v["types"] if any("Mango" in h for h in t["hints"]))
    lib.set_type("cam", squawk["id"], name="Mango's squawk", reply="none")
    fill(lib, t0=1_700_100_000.0)  # more recordings, then learn again
    v2 = lib.relearn("cam")
    assert any(t["name"] == "Mango's squawk" and t["reply"] == "none" for t in v2["types"])
    named = next(t for t in v2["types"] if t["name"] == "Mango's squawk")
    assert lib.reply_for("cam", named["id"]) is None  # "don't reply"
    other = next(t for t in v2["types"] if t["id"] != named["id"])
    reply = lib.reply_for("cam", other["id"])
    assert reply is not None and reply.type == other["id"]  # same kind of sound
    lib.set_type("cam", other["id"], reply=str(named["id"]))
    assert lib.reply_for("cam", other["id"]).type == named["id"]  # answer with another type
    with pytest.raises(ValueError):
        lib.set_type("cam", other["id"], reply="99")


def test_recording_limits(tmp_path):
    lib = CallLibrary(tmp_path)
    s = KINDS[0]()
    first = lib.save("cam", s, time.time(), -20.0)
    assert first is not None and lib.save("cam", s, time.time(), -20.0) is None  # within 2 s
    kept = lib.keep(first.id, True)
    assert kept.kept and lib.list("cam")[0].feat
    assert read_wav(lib.wav(first.id)).size == s.size
    lib.delete(first.id)
    assert lib.list("cam") == []


def calls_of(types_and_gaps, t0=1_700_000_000.0):
    out, t = [], t0
    for i, (k, gap) in enumerate(types_and_gaps):
        t += gap
        out.append(Call(id=f"{i:012x}", camera_id="cam", time=t, seconds=0.3, peak_db=-20, type=k))
    return out


def test_patterns_found_and_recognised_live(tmp_path):
    seq = []
    for _ in range(5):
        seq += [(0, 60), (1, 0.8), (0, 0.8)]   # A B A, a minute apart
    seq += [(2, 60), (1, 0.8)]                 # C B once
    patterns = find_patterns(calls_of(seq))
    assert patterns[0]["sequence"] == [0, 1, 0] and patterns[0]["count"] == 5
    assert all(p["sequence"] != [0, 1] for p in patterns)  # only ever part of A B A

    lib = CallLibrary(tmp_path)
    lib._vocab_path().write_text(json.dumps({"cam": {"types": [], "patterns": patterns}}))
    w = PatternWatcher(lib)
    assert w.heard("cam", 0, 100.0) is None
    assert w.heard("cam", 1, 100.8) is None
    assert w.heard("cam", 0, 101.6)["sequence"] == [0, 1, 0]
    assert w.heard("cam", 1, 200.0) is None  # after a long pause a new phrase starts


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_answerer_waits_for_a_pause_and_respects_limits(tmp_path):
    lib = CallLibrary(tmp_path)
    fill(lib)
    v = lib.relearn("cam")
    lib.set_answer_settings(AnswerSettings(enabled=True, delay_s=1.5, min_interval_min=2, max_per_hour=10))
    played = []
    clock = FakeClock()
    a = Answerer(lib, play=lambda cam, wav, why: played.append(why), clock=clock, sleep=clock.sleep)
    s = lib.answer_settings()
    t = v["types"][0]["id"]
    a._last_heard["cam"] = 0.0
    assert a._maybe_answer("cam", 0.0, s, t) is True and "answering sound type" in played[0]
    a._last_heard["cam"] = clock.t
    assert a._maybe_answer("cam", clock.t, s, t) is False  # within 2 minutes
    clock.t += 300
    a._last_heard["cam"] = 999.0  # another sound came in meanwhile: wait for the next pause
    assert a._maybe_answer("cam", clock.t, s, t) is False
    a._last_heard["cam"] = clock.t
    assert a._maybe_answer("cam", clock.t, s, None) is False  # unknown sound: no reply
    assert len(played) == 1


def test_language_endpoints(tmp_path):
    lib = CallLibrary(tmp_path)
    fill(lib)
    hub = LiveHub()
    hub.calls, hub.answerer, hub.watcher = lib, Answerer(lib, play=lambda *a: None), PatternWatcher(lib)
    srv = LiveServer(hub, 0, ["http://localhost:3000"]).start()
    try:
        def call(method, path, body=None, origin="http://localhost:3000"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers={"Origin": origin})
            r = conn.getresponse()
            return r.status, r.getheader("Content-Type"), r.read()

        status, _, body = call("POST", "/language/cam/learn", {})
        assert status == 200 and json.loads(body)["types"] == 3
        status, _, body = call("GET", "/language/cam")
        info = json.loads(body)
        assert info["recordings"] == 24 and len(info["types"]) == 3 and len(info["recent"]) == 24
        rid = info["recent"][0]["id"]
        assert call("GET", f"/recordings/{rid}.wav")[1] == "audio/wav"
        status, ctype, png = call("GET", f"/recordings/{rid}.png")
        assert ctype == "image/png" and png[:4] == b"\x89PNG"
        assert call("PUT", "/language/cam/types/0", {"name": "Hello chirp"}, origin="https://evil.example")[0] == 403
        assert json.loads(call("PUT", "/language/cam/types/0", {"name": "Hello chirp"})[2])["name"] == "Hello chirp"
        assert call("PUT", "/language/cam/types/0", {"reply": "banana"})[0] == 422
        assert json.loads(call("POST", f"/recordings/{rid}/keep", {"kept": True})[2])["kept"] is True
        assert json.loads(call("PUT", "/answer", {"enabled": True, "delay_s": 0.1, "min_interval_min": 2, "max_per_hour": 99})[2]) == \
            {"enabled": True, "delay_s": 0.5, "min_interval_min": 2.0, "max_per_hour": 60}
        assert call("POST", "/cameras/cam/record-now", {})[0] == 409  # no live sound in this test
        assert call("DELETE", f"/recordings/{rid}")[0] == 200
        assert call("GET", f"/recordings/{rid}.wav")[0] == 404
    finally:
        srv.stop()
