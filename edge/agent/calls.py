"""Recordings of the birds' vocalisations, their vocabulary, and talking back.

Each vocalisation the microphone hears is saved as a short WAV (at most 30 an
hour per camera; the newest 300 that were not kept are retained), described by
its sound features and sorted into a sound type (see language.py). The
vocabulary is relearned as recordings build up; names and replies you give a
type are kept. When the birds make a sound and then pause, the camera can
answer with the reply chosen for that type: the same kind of sound, another
type, or nothing.
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
import uuid
import wave
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .audio import RATE
from .language import MIN_CALLS, assign, features, learn, read_wav

log = logging.getLogger("calls")
MAX_PER_HOUR = 30
KEEP_UNKEPT = 300
MIN_GAP_S = 2.0
PHRASE_GAP_S = 3.0      # sounds closer together than this belong to one phrase
MIN_PATTERN_COUNT = 3   # a sequence must come back this often to be a pattern
MAX_PATTERNS = 10


@dataclass
class Call:
    id: str
    camera_id: str
    time: float       # unix time the recording starts
    seconds: float
    peak_db: float
    kept: bool = False
    manual: bool = False  # saved with "Record last 10 seconds"
    type: int | None = None       # sound type in the camera's vocabulary
    feat: list | None = None      # sound features (language.features)
    context: dict | None = None   # what was going on: moving birds, intruders


@dataclass
class AnswerSettings:
    enabled: bool = False
    delay_s: float = 1.5          # quiet time after their call before answering
    min_interval_min: float = 2.0
    max_per_hour: int = 10


class CallLibrary:
    def __init__(self, folder):
        self.folder = Path(folder) / "calls"
        self.folder.mkdir(parents=True, exist_ok=True)
        self._index = self.folder / "calls.json"
        self._settings = self.folder / "answer.json"
        self._lock = threading.Lock()
        self._saved: dict[str, list[float]] = {}

    # -- recordings
    def list(self, camera_id: str | None = None) -> list[Call]:
        try:
            calls = [Call(**c) for c in json.loads(self._index.read_text())]
        except (FileNotFoundError, ValueError, TypeError):
            calls = []
        return [c for c in calls if camera_id is None or c.camera_id == camera_id]

    def _write(self, calls: list[Call]) -> None:
        self._index.write_text(json.dumps([asdict(c) for c in calls]))

    def save(self, camera_id: str, samples: np.ndarray, start: float, peak_db: float, manual: bool = False,
             feat: np.ndarray | None = None, context: dict | None = None) -> Call | None:
        now = time.time()
        if feat is None:
            feat = features(samples)
        with self._lock:
            recent = [t for t in self._saved.get(camera_id, []) if now - t < 3600]
            if not manual and (len(recent) >= MAX_PER_HOUR or (recent and now - recent[-1] < MIN_GAP_S)):
                return None
            model = self.vocabulary(camera_id).get("model")
            call = Call(id=uuid.uuid4().hex[:12], camera_id=camera_id, time=round(start, 2),
                        seconds=round(samples.size / RATE, 2), peak_db=round(peak_db, 1), manual=manual,
                        type=assign(model, feat) if (model and feat is not None) else None,
                        feat=None if feat is None else [round(float(v), 4) for v in feat], context=context or {})
            with wave.open(str(self.folder / f"{call.id}.wav"), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(samples.astype("<i2").tobytes())
            self._saved[camera_id] = recent + [now]
            calls = self.list() + [call]
            unkept = [c for c in calls if not c.kept]
            for old in unkept[:-KEEP_UNKEPT] if len(unkept) > KEEP_UNKEPT else []:
                (self.folder / f"{old.id}.wav").unlink(missing_ok=True)
                calls.remove(old)
            self._write(calls)
        self._maybe_relearn(camera_id)
        return call

    # -- vocabulary
    def _vocab_path(self) -> Path:
        return self.folder / "vocabulary.json"

    def _vocabularies(self) -> dict:
        try:
            return json.loads(self._vocab_path().read_text())
        except (FileNotFoundError, ValueError):
            return {}

    def vocabulary(self, camera_id: str) -> dict:
        return self._vocabularies().get(camera_id, {})

    def _maybe_relearn(self, camera_id: str) -> None:
        v = self.vocabulary(camera_id)
        n = sum(1 for c in self.list(camera_id) if c.feat)
        if n >= MIN_CALLS and n - v.get("learned_from", 0) >= max(15, v.get("learned_from", 0) // 4):
            threading.Thread(target=self.relearn, args=(camera_id,), daemon=True, name="vocabulary").start()

    def relearn(self, camera_id: str) -> dict:
        """Regroups all recordings of this camera into sound types, keeping names and replies."""
        with self._lock:
            calls = [c for c in self.list() if c.camera_id == camera_id and c.feat]
            old = self.vocabulary(camera_id)
            model = learn([np.asarray(c.feat) for c in calls])
            if model is None:
                return old
            old_types = old.get("types", [])
            old_model = old.get("model")
            types = []
            for k, centre in enumerate(model["centroids"]):
                members = [c for c, label in zip(calls, model["labels"]) if label == k]
                # carry over the name/reply of the old type this one matches, if any
                carried = None
                if old_model:
                    z = np.asarray(centre)
                    d = [float(np.linalg.norm(np.asarray(oc) - z)) for oc in old_model["centroids"]]
                    j = int(np.argmin(d)) if d else None
                    if j is not None and d[j] <= old_model["radius"][j] and j < len(old_types):
                        carried = old_types[j]
                medoid = min(members, key=lambda c: float(np.linalg.norm(
                    (np.asarray(c.feat) - model["mean"]) / model["std"] - (np.asarray(centre)))))
                types.append({
                    "id": k,
                    "name": carried["name"] if carried else f"Sound {chr(65 + k)}",
                    "reply": carried["reply"] if carried else "same",
                    "count": len(members),
                    "example": medoid.id,
                    "hints": self._hints(members, calls),
                })
            for c, label in zip(calls, model["labels"]):
                c.type = int(label)
            others = [c for c in self.list() if c.camera_id != camera_id or not c.feat]
            self._write(others + calls)
            patterns = find_patterns(calls, self.events())
            all_v = self._vocabularies()
            all_v[camera_id] = {"model": model, "types": types, "patterns": patterns,
                                "learned_from": len(calls), "learned_at": time.time()}
            self._vocab_path().write_text(json.dumps(all_v))
            log.info("vocabulary for %s: %d sound types from %d recordings", camera_id, len(types), len(calls))
            return all_v[camera_id]

    def _hints(self, members: list[Call], everyone: list[Call]) -> list[str]:
        hints = []
        hours = [time.localtime(c.time).tm_hour for c in members]
        if hours:
            top = max(set(hours), key=hours.count)
            share = hours.count(top) / len(hours)
            if share >= 0.3:
                hints.append(f"most often around {top:02d}:00 ({share:.0%})")
        events = self.events()
        panics = [e["time"] for e in events if e["kind"] == "panic"]
        before = sum(1 for c in members if any(0 <= p - c.time <= 10 for p in panics))
        if before >= 3 and before / len(members) >= 0.3:
            hints.append(f"comes just before a panic {before / len(members):.0%} of the time — possibly an alarm call")
        intruder = sum(1 for c in members if (c.context or {}).get("intruders"))
        if intruder >= 3 and intruder / len(members) >= 0.3:
            hints.append(f"often while a cat, dog or person is near ({intruder / len(members):.0%})")
        moving = [n for c in members for n in (c.context or {}).get("moving", [])]
        if moving:
            name = max(set(moving), key=moving.count)
            share = moving.count(name) / len(members)
            if share >= 0.5:
                hints.append(f"usually while {name} is moving ({share:.0%}) — maybe {name}’s sound")
        times = sorted(c.time for c in everyone)
        answered = sum(1 for c in members if any(0.3 < t - c.time <= 2.5 for t in times))
        if answered >= 3 and answered / len(members) >= 0.4:
            hints.append(f"often answered by another sound within 2 seconds ({answered / len(members):.0%}) — conversation")
        return hints

    def set_type(self, camera_id: str, type_id: int, name: str | None = None, reply: str | None = None) -> dict:
        with self._lock:
            all_v = self._vocabularies()
            v = all_v.get(camera_id)
            if not v or not 0 <= type_id < len(v["types"]):
                raise KeyError(type_id)
            t = v["types"][type_id]
            if name is not None:
                t["name"] = name.strip()[:40] or t["name"]
            if reply is not None:
                if reply not in ("same", "none") and not (reply.isdigit() and int(reply) < len(v["types"])):
                    raise ValueError("reply must be same, none or a sound type number")
                t["reply"] = reply
            self._vocab_path().write_text(json.dumps(all_v))
            return t

    def reply_for(self, camera_id: str, type_id: int | None, rng=random) -> Call | None:
        """The recording to answer a sound of this type with, following the type's reply rule."""
        v = self.vocabulary(camera_id)
        if type_id is None or not v or type_id >= len(v.get("types", [])):
            return None
        rule = v["types"][type_id]["reply"]
        if rule == "none":
            return None
        target = type_id if rule == "same" else int(rule)
        options = [c for c in self.list(camera_id) if c.type == target]
        kept = [c for c in options if c.kept]
        if kept:
            return rng.choice(kept)
        example = v["types"][target]["example"]
        return next((c for c in options if c.id == example), None)

    # -- what happened around the birds (panic, fights), for the hints
    def record_event(self, camera_id: str, kind: str) -> None:
        path = self.folder / "events.json"
        with self._lock:
            ev = self.events() + [{"camera_id": camera_id, "kind": kind, "time": time.time()}]
            path.write_text(json.dumps(ev[-2000:]))

    def events(self) -> list[dict]:
        try:
            return json.loads((self.folder / "events.json").read_text())
        except (FileNotFoundError, ValueError):
            return []

    def wav(self, call_id: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{12}", call_id or ""):
            raise KeyError(call_id)
        path = self.folder / f"{call_id}.wav"
        if not path.exists():
            raise KeyError(call_id)
        return path.read_bytes()

    def keep(self, call_id: str, kept: bool) -> Call:
        with self._lock:
            calls = self.list()
            for c in calls:
                if c.id == call_id:
                    c.kept = kept
                    self._write(calls)
                    return c
        raise KeyError(call_id)

    def delete(self, call_id: str) -> None:
        self.wav(call_id)
        with self._lock:
            (self.folder / f"{call_id}.wav").unlink(missing_ok=True)
            self._write([c for c in self.list() if c.id != call_id])

    # -- answering
    def answer_settings(self) -> AnswerSettings:
        try:
            return AnswerSettings(**json.loads(self._settings.read_text()))
        except (FileNotFoundError, ValueError, TypeError):
            return AnswerSettings()

    def set_answer_settings(self, s: AnswerSettings) -> AnswerSettings:
        s.delay_s = max(0.5, min(30.0, float(s.delay_s)))
        s.min_interval_min = max(0.5, min(1440.0, float(s.min_interval_min)))
        s.max_per_hour = max(1, min(60, int(s.max_per_hour)))
        self._settings.write_text(json.dumps(asdict(s)))
        return s


def phrases(calls: list[Call]) -> list[list[Call]]:
    """Splits a camera's recordings into phrases: runs of sounds without a long pause."""
    out: list[list[Call]] = []
    for c in sorted((c for c in calls if c.type is not None), key=lambda c: c.time):
        if out and c.time - (out[-1][-1].time + out[-1][-1].seconds) <= PHRASE_GAP_S:
            out[-1].append(c)
        else:
            out.append([c])
    return out


def find_patterns(calls: list[Call], events: list[dict] | None = None) -> list[dict]:
    """Sequences of sound types (2 to 4 long) that keep coming back, with when they happen."""
    found: dict[tuple, list[float]] = {}
    for ph in phrases(calls):
        types = [c.type for c in ph]
        seen_here = set()
        for n in (2, 3, 4):
            for i in range(len(types) - n + 1):
                seq = tuple(types[i:i + n])
                if seq not in seen_here:  # count a sequence once per phrase
                    seen_here.add(seq)
                    found.setdefault(seq, []).append(ph[i].time)
    frequent = {seq: ts for seq, ts in found.items() if len(ts) >= MIN_PATTERN_COUNT}
    # drop a sequence that only ever appears inside a longer frequent one
    for seq in sorted(frequent, key=len):
        if any(len(longer) > len(seq) and len(frequent[longer]) >= len(frequent[seq])
               and any(longer[i:i + len(seq)] == seq for i in range(len(longer) - len(seq) + 1))
               for longer in frequent):
            frequent[seq] = []
    panics = [e["time"] for e in (events or []) if e.get("kind") == "panic"]
    out = []
    for seq, ts in sorted(frequent.items(), key=lambda kv: (-len(kv[1]) * len(kv[0]), kv[0])):
        if not ts:
            continue
        hours = [time.localtime(t).tm_hour for t in ts]
        top = max(set(hours), key=hours.count)
        before_panic = sum(1 for t in ts if any(0 <= p - t <= 15 for p in panics))
        hints = []
        if hours.count(top) / len(hours) >= 0.3:
            hints.append(f"most often around {top:02d}:00")
        if before_panic >= 2 and before_panic / len(ts) >= 0.3:
            hints.append(f"followed by a panic {before_panic / len(ts):.0%} of the time")
        if len(set(seq)) == 1:
            hints.append("the same sound repeated")
        elif len(seq) == 2:
            hints.append("one sound answered by another")
        out.append({"sequence": list(seq), "count": len(ts), "last": max(ts), "hints": hints})
        if len(out) >= MAX_PATTERNS:
            break
    return out


class PatternWatcher:
    """Notices, live, when the birds repeat one of their known patterns."""

    def __init__(self, library: "CallLibrary"):
        self.library = library
        self._recent: dict[str, list[tuple[float, int]]] = {}
        self.last: dict[str, dict] = {}

    def heard(self, camera_id: str, type_id: int | None, at: float) -> dict | None:
        if type_id is None:
            self._recent[camera_id] = []
            return None
        recent = [(t, k) for t, k in self._recent.get(camera_id, []) if at - t <= PHRASE_GAP_S * 4]
        if recent and at - recent[-1][0] > PHRASE_GAP_S:
            recent = []  # a pause: a new phrase starts
        recent = (recent + [(at, type_id)])[-4:]
        self._recent[camera_id] = recent
        types = [k for _, k in recent]
        for p in self.library.vocabulary(camera_id).get("patterns", []):  # most frequent first
            seq = p["sequence"]
            if len(seq) <= len(types) and types[-len(seq):] == seq:
                self.last[camera_id] = {"sequence": seq, "count": p["count"], "time": time.time()}
                return self.last[camera_id]
        return None


class Answerer:
    """Plays a kept call back when the birds call and then go quiet."""

    def __init__(self, library: CallLibrary, play, clock=time.monotonic, sleep=time.sleep, rng=random):
        self.library = library
        self.play = play  # (camera_id, wav bytes, why) -> None; raises if the speaker cannot play
        self.clock, self.sleep, self.rng = clock, sleep, rng
        self._last_heard: dict[str, float] = {}
        self._answers: dict[str, list[float]] = {}
        self.last_answer: dict[str, dict] = {}

    def heard(self, camera_id: str, type_id: int | None) -> None:
        s = self.library.answer_settings()
        if not s.enabled:
            return
        heard_at = self.clock()
        self._last_heard[camera_id] = heard_at
        threading.Thread(target=self._maybe_answer, args=(camera_id, heard_at, s, type_id), daemon=True).start()

    def _maybe_answer(self, camera_id: str, heard_at: float, s: AnswerSettings, type_id: int | None = None) -> bool:
        self.sleep(s.delay_s)
        if self._last_heard.get(camera_id) != heard_at:
            return False  # they kept calling: wait for the next pause
        now = self.clock()
        recent = [t for t in self._answers.get(camera_id, []) if now - t < 3600]
        if len(recent) >= s.max_per_hour or (recent and now - recent[-1] < s.min_interval_min * 60):
            return False
        call = self.library.reply_for(camera_id, type_id, self.rng)
        if call is None:
            return False
        try:
            self.play(camera_id, self.library.wav(call.id), f"answering sound type {type_id} with type {call.type}")
        except Exception as exc:  # noqa: BLE001
            log.warning("could not answer: %s", exc)
            return False
        self._answers[camera_id] = recent + [now]
        self.last_answer[camera_id] = {"heard_type": type_id, "call": call.id, "reply_type": call.type, "time": time.time()}
        return True
