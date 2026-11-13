"""Live view served by the agent on this computer only.

    GET /health
    GET /cameras/{camera_id}/live.mjpg   annotated live video (MJPEG, plays in an <img>)
    GET /events                          live counts for every camera (server-sent events)
    GET /cameras/{camera_id}/audio.pcm   live sound: raw 16-bit mono 16 kHz, little-endian
    POST /cameras/{camera_id}/talk       body: a recording (any format) to say through the camera
    POST /cameras/{camera_id}/play       {"sound": id} plays a saved sound
    GET /sounds, POST /sounds?name=..., DELETE /sounds/{id}
    GET /auto-response, PUT /auto-response
    GET /cameras/{camera_id}/follow, PUT /cameras/{camera_id}/follow   auto-follow settings
    GET /language/{camera_id}                       sound types, patterns and recent recordings
    POST /language/{camera_id}/learn                regroup the recordings into sound types now
    PUT /language/{camera_id}/types/{n}             {"name": ..., "reply": "same" | "none" | "<type>"}
    GET /recordings/{id}.wav, GET /recordings/{id}.png (picture of the sound)
    POST /recordings/{id}/keep {"kept": true}, DELETE /recordings/{id}
    POST /cameras/{camera_id}/play-recording {"recording": id}
    POST /cameras/{camera_id}/record-now            keeps the last 10 seconds of sound
    GET /answer, PUT /answer                        talking back: on/off and limits
    POST /cameras/{camera_id}/ptz        {"pan": -1..1, "tilt": -1..1}; both 0 stops

Requests that change something are accepted only from the dashboard's own
addresses (checked on the Origin header), so other websites cannot use them.

Bound to 127.0.0.1, so it is reachable only from the computer the agent runs on.
Browsers may read /events only from the dashboard origins given at start-up.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

from .geometry import Track

log = logging.getLogger("live")
BOUNDARY = "frame"


@dataclass
class _Camera:
    name: str = ""
    frame: np.ndarray | None = None
    frame_seq: int = 0
    tracks: list[Track] = field(default_factory=list)
    state: dict = field(default_factory=dict)
    state_seq: int = 0
    updated: float = 0.0
    detect_fps: float = 0.0
    audio: dict | None = None
    listeners: list = field(default_factory=list)  # queues of raw sound for live listening


class LiveHub:
    """The newest frame, tracks and counts per camera, shared between threads."""

    def __init__(self, max_width: int = 960, jpeg_quality: int = 75):
        self.speakers = None  # agent.speaker.Speakers, when the speaker is available
        self.followers: dict = {}  # camera id -> agent.follow.Follower, for steerable cameras
        self.save_follow = None    # callable(camera_id, settings)
        self.calls = None          # agent.calls.CallLibrary
        self.answerer = None       # agent.calls.Answerer
        self.watcher = None        # agent.calls.PatternWatcher
        self.audio_readers: dict = {}
        self._cams: dict[str, _Camera] = {}
        self._cond = threading.Condition()
        self.max_width = max_width
        self.jpeg_quality = jpeg_quality

    def _cam(self, camera_id: str) -> _Camera:
        return self._cams.setdefault(camera_id, _Camera())

    def publish_frame(self, camera_id: str, frame: np.ndarray) -> None:
        """Called for every frame the camera delivers (full frame rate)."""
        with self._cond:
            cam = self._cam(camera_id)
            cam.frame = frame
            cam.frame_seq += 1
            self._cond.notify_all()

    def publish_detection(self, camera_id: str, name: str, tracks: list[Track], state: dict, detect_fps: float) -> None:
        """Called after each detection (detector rate)."""
        with self._cond:
            cam = self._cam(camera_id)
            cam.name, cam.tracks, cam.state, cam.detect_fps = name, tracks, state, detect_fps
            cam.state_seq += 1
            cam.updated = time.time()
            self._cond.notify_all()

    def publish_audio_state(self, camera_id: str, audio: dict) -> None:
        with self._cond:
            cam = self._cam(camera_id)
            cam.audio = audio
            cam.state_seq += 1
            self._cond.notify_all()

    def publish_pcm(self, camera_id: str, pcm: bytes) -> None:
        """Hands raw sound to everyone listening. Slow listeners lose sound, never the camera."""
        cam = self._cams.get(camera_id)
        if cam is None:
            return
        for q in list(cam.listeners):
            try:
                q.put_nowait(pcm)
            except queue.Full:
                pass

    def listen(self, camera_id: str) -> "queue.Queue[bytes] | None":
        with self._cond:
            cam = self._cams.get(camera_id)
            if cam is None or cam.audio is None:
                return None
            q: queue.Queue[bytes] = queue.Queue(maxsize=50)  # about 5 s of sound
            cam.listeners.append(q)
            return q

    def stop_listening(self, camera_id: str, q) -> None:
        with self._cond:
            cam = self._cams.get(camera_id)
            if cam is not None and q in cam.listeners:
                cam.listeners.remove(q)

    def forget(self, camera_id: str) -> None:
        with self._cond:
            self._cams.pop(camera_id, None)
            self._cond.notify_all()

    def wait_frame(self, camera_id: str, after_seq: int, timeout: float = 5.0):
        """Returns (seq, frame, tracks) once a frame newer than after_seq exists, else None."""
        with self._cond:
            end = time.time() + timeout
            while True:
                cam = self._cams.get(camera_id)
                if cam is not None and cam.frame is not None and cam.frame_seq > after_seq:
                    return cam.frame_seq, cam.frame, list(cam.tracks)
                left = end - time.time()
                if left <= 0:
                    return None
                self._cond.wait(left)

    def snapshot(self) -> tuple[int, dict]:
        with self._cond:
            seq = sum(c.state_seq for c in self._cams.values())
            return seq, {
                cid: {"name": c.name, "people": len(c.tracks), "detect_fps": round(c.detect_fps, 1),
                      "updated": c.updated, **c.state, "audio": c.audio,
                      "speaker": None if self.speakers is None else {
                          "speaking": self.speakers.speaking(cid),
                          "last_event": self.speakers.last_event.get(cid)},
                      "follow": self.followers[cid].state() if cid in self.followers else None,
                      "language": None if self.watcher is None else {
                          "last_pattern": self.watcher.last.get(cid),
                          "last_answer": self.answerer.last_answer.get(cid) if self.answerer else None}}
                for cid, c in self._cams.items()
            }

    def wait_state(self, after_seq: int, timeout: float = 5.0) -> tuple[int, dict]:
        with self._cond:
            self._cond.wait_for(lambda: sum(c.state_seq for c in self._cams.values()) != after_seq, timeout)
        return self.snapshot()

    def annotate(self, frame: np.ndarray, tracks: list[Track]) -> bytes:
        """Draws each person's box and ID and encodes a JPEG."""
        img = frame
        h, w = img.shape[:2]
        if w > self.max_width:
            img = cv2.resize(img, (self.max_width, int(h * self.max_width / w)), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]
        else:
            img = img.copy()
        thick = max(2, w // 400)
        for t in tracks:
            if t.box is None:
                continue
            x1, y1, x2, y2 = (int(t.box[0] * w), int(t.box[1] * h), int(t.box[2] * w), int(t.box[3] * h))
            cv2.rectangle(img, (x1, y1), (x2, y2), (80, 220, 80), thick)
            label = t.label or f"#{t.id}"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(img, (x1, max(0, y1 - th - 6)), (x1 + tw + 6, y1), (80, 220, 80), -1)
            cv2.putText(img, label, (x1 + 3, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        ok, jpeg = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
        if not ok:
            raise RuntimeError("could not encode live frame")
        return jpeg.tobytes()


class _Handler(BaseHTTPRequestHandler):
    hub: LiveHub
    origins: set[str]
    max_fps: float
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet: the dashboard polls
        log.debug(fmt, *args)

    def _cors(self) -> None:
        origin = self.headers.get("Origin")
        if origin and origin in self.origins:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self):  # noqa: N802  (CORS preflight from the dashboard)
        self.send_response(204 if self.headers.get("Origin") in self.origins else 403)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _allowed(self) -> bool:
        """Changes only from the dashboard. A browser always sends Origin on these requests."""
        if self.headers.get("Origin") in self.origins:
            return True
        self._json(403, {"detail": "Only the dashboard on this computer may do this"})
        return False

    def _body(self, limit: int) -> bytes | None:
        size = int(self.headers.get("Content-Length") or 0)
        if size <= 0 or size > limit:
            self._json(413 if size > limit else 400, {"detail": "Missing or too large body"})
            return None
        return self.rfile.read(size)

    def _speaker_call(self, fn) -> None:
        from .speaker import SpeakerError

        if self.hub.speakers is None:
            self._json(503, {"detail": "The speaker is not available on this agent"})
            return
        try:
            self._json(*fn(self.hub.speakers))
        except SpeakerError as exc:
            self._json(409, {"detail": str(exc)})

    def do_POST(self):  # noqa: N802
        from dataclasses import asdict
        from urllib.parse import parse_qs, urlsplit

        from .speaker import MAX_TALK_S, MAX_UPLOAD, to_alaw

        if not self._allowed():
            return
        url = urlsplit(self.path)
        parts = url.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "cameras" and parts[2] == "talk":
            body = self._body(MAX_UPLOAD)
            if body is not None:
                self._speaker_call(lambda s: (s.play_async(parts[1], to_alaw(body, MAX_TALK_S), "talk"), (202, {"ok": True}))[1])
        elif len(parts) == 3 and parts[0] == "cameras" and parts[2] == "play":
            body = self._body(1000)
            if body is not None:
                sound = (json.loads(body or b"{}") or {}).get("sound", "")
                self._speaker_call(lambda s: (s.play_async(parts[1], s.library.get(sound), "play"), (202, {"ok": True}))[1])
        elif len(parts) == 3 and parts[0] == "cameras" and parts[2] == "ptz":
            body = self._body(200)
            if body is not None:
                follower = self.hub.followers.get(parts[1])
                if follower is None:
                    self._json(409, {"detail": "This camera cannot be steered from this computer"})
                    return
                try:
                    want = json.loads(body)
                    pan = max(-1.0, min(1.0, float(want.get("pan", 0))))
                    tilt = max(-1.0, min(1.0, float(want.get("tilt", 0))))
                    follower.manual(pan, tilt)
                    self._json(200, follower.state())
                except (ValueError, TypeError, AttributeError):
                    self._json(422, {"detail": "pan and tilt must be numbers"})
                except Exception as exc:  # noqa: BLE001 (camera refused or unreachable)
                    self._json(409, {"detail": str(exc)})
        elif parts and parts[0] in ("language", "recordings") or (
                len(parts) == 3 and parts[0] == "cameras" and parts[2] in ("play-recording", "record-now")):
            self._language_post(parts)
        elif parts == ["sounds"]:
            body = self._body(MAX_UPLOAD)
            if body is not None:
                name = parse_qs(url.query).get("name", ["Sound"])[0]
                self._speaker_call(lambda s: (201, asdict(s.library.add(name, body))))
        else:
            self._json(404, {"detail": "Not found"})

    def do_PUT(self):  # noqa: N802
        from dataclasses import asdict

        from .speaker import AutoResponse

        if not self._allowed():
            return
        path_parts = self.path.split("?")[0].strip("/").split("/")
        if path_parts[0] in ("language", "answer"):
            self._language_put(path_parts)
            return
        if len(path_parts) == 3 and path_parts[0] == "cameras" and path_parts[2] == "follow":
            from .follow import FollowSettings

            follower = self.hub.followers.get(path_parts[1])
            body = self._body(1000)
            if body is None:
                return
            if follower is None:
                self._json(409, {"detail": "This camera cannot be steered from this computer"})
                return
            try:
                settings = FollowSettings(**json.loads(body))
            except (TypeError, ValueError):
                self._json(422, {"detail": "Invalid settings"})
                return
            follower.error = None
            follower.settings = settings
            if self.hub.save_follow is not None:
                self.hub.save_follow(path_parts[1], settings)
            self._json(200, follower.state())
            return
        if self.path.split("?")[0] != "/auto-response":
            self._json(404, {"detail": "Not found"})
            return
        body = self._body(2000)
        if body is None:
            return
        try:
            wanted = AutoResponse(**json.loads(body))
        except (TypeError, ValueError):
            self._json(422, {"detail": "Invalid settings"})
            return
        self._speaker_call(lambda s: (200, asdict(s.library.set_auto_response(wanted))))

    def do_DELETE(self):  # noqa: N802
        if not self._allowed():
            return
        parts = self.path.split("?")[0].strip("/").split("/")
        if len(parts) == 2 and parts[0] == "recordings" and self.hub.calls is not None:
            try:
                self.hub.calls.delete(parts[1])
                self._json(200, {"ok": True})
            except KeyError:
                self._json(404, {"detail": "No such recording"})
            return
        if len(parts) == 2 and parts[0] == "sounds":
            self._speaker_call(lambda s: (s.library.delete(parts[1]), (200, {"ok": True}))[1])
        else:
            self._json(404, {"detail": "Not found"})

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            if path == "/health":
                self._json(200, {"ok": True})
            elif path == "/events":
                self._events()
            elif path.startswith("/cameras/") and path.endswith("/live.mjpg"):
                self._mjpeg(path[len("/cameras/"):-len("/live.mjpg")])
            elif path.startswith("/language/") or path.startswith("/recordings/") or path == "/answer":
                self._language_get(path)
            elif path == "/sounds":
                from dataclasses import asdict

                self._speaker_call(lambda s: (200, {"sounds": [asdict(x) for x in s.library.list()]}))
            elif path == "/auto-response":
                from dataclasses import asdict

                self._speaker_call(lambda s: (200, asdict(s.library.auto_response())))
            elif path.startswith("/cameras/") and path.endswith("/audio.pcm"):
                self._pcm(path[len("/cameras/"):-len("/audio.pcm")])
            else:
                self._json(404, {"detail": "Not found"})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the viewer closed the page

    def _mjpeg(self, camera_id: str) -> None:
        if self.hub.wait_frame(camera_id, 0, timeout=0.5) is None:
            self._json(404, {"detail": "No live video for this camera (yet)"})
            return
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        seq, min_gap, last = 0, 1.0 / self.max_fps, 0.0
        while True:
            got = self.hub.wait_frame(camera_id, seq, timeout=10)
            if got is None:
                return  # camera stopped
            seq, frame, tracks = got
            wait = min_gap - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.time()
            jpeg = self.hub.annotate(frame, tracks)
            self.wfile.write(
                f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n".encode()
                + jpeg + b"\r\n"
            )
            self.wfile.flush()

    def _pcm(self, camera_id: str) -> None:
        q = self.hub.listen(camera_id)
        if q is None:
            self._json(404, {"detail": "No live sound for this camera"})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("X-Sample-Rate", "16000")
            self.send_header("Access-Control-Expose-Headers", "X-Sample-Rate")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self._cors()
            self.end_headers()
            while True:
                try:
                    chunk = q.get(timeout=10)
                except queue.Empty:
                    return  # the sound stopped
                self.wfile.write(chunk)
                self.wfile.flush()
        finally:
            self.hub.stop_listening(camera_id, q)

    def _events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self._cors()
        self.end_headers()
        seq = -1
        while True:
            seq, state = self.hub.wait_state(seq, timeout=5)
            # at most ~5 updates a second per viewer; a heartbeat when nothing changes
            self.wfile.write(f"data: {json.dumps({'time': time.time(), 'cameras': state})}\n\n".encode())
            self.wfile.flush()
            time.sleep(0.2)


def _recording_out(c) -> dict:
    return {"id": c.id, "time": c.time, "seconds": c.seconds, "peak_db": c.peak_db, "kept": c.kept,
            "manual": c.manual, "type": c.type}


def _language_methods():
    """Handlers for the birds' vocabulary; attached to _Handler below."""

    def _send_bytes(self, data: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def _language_get(self, path: str) -> None:
        lib = self.hub.calls
        if lib is None:
            self._json(503, {"detail": "Sound recording is not available on this agent"})
            return
        parts = path.strip("/").split("/")
        if parts == ["answer"]:
            from dataclasses import asdict

            self._json(200, asdict(lib.answer_settings()))
        elif len(parts) == 2 and parts[0] == "language":
            from .language import MIN_CALLS

            cam = parts[1]
            v = lib.vocabulary(cam)
            recs = sorted(lib.list(cam), key=lambda c: -c.time)
            counts = {}
            for c in recs:
                if c.type is not None:
                    counts[c.type] = counts.get(c.type, 0) + 1
            types = [{**t, "count": counts.get(t["id"], t["count"]),
                      "kept": [r.id for r in recs if r.type == t["id"] and r.kept][:5]} for t in v.get("types", [])]
            self._json(200, {
                "types": types, "patterns": v.get("patterns", []), "recordings": len(recs),
                "min_recordings": MIN_CALLS, "learned_at": v.get("learned_at"),
                "learned_from": v.get("learned_from", 0),
                "recent": [_recording_out(c) for c in recs[:40]],
            })
        elif len(parts) == 2 and parts[0] == "recordings" and parts[1].endswith((".wav", ".png")):
            rid, ext = parts[1][:-4], parts[1][-3:]
            try:
                wav = lib.wav(rid)
            except KeyError:
                self._json(404, {"detail": "No such recording"})
                return
            if ext == "wav":
                self._send_bytes(wav, "audio/wav")
            else:
                from .language import read_wav, spectrogram_png

                self._send_bytes(spectrogram_png(read_wav(wav)), "image/png")
        else:
            self._json(404, {"detail": "Not found"})

    def _language_post(self, parts: list[str]) -> None:
        import threading

        lib = self.hub.calls
        if lib is None:
            self._json(503, {"detail": "Sound recording is not available on this agent"})
            return
        if len(parts) == 3 and parts[0] == "language" and parts[2] == "learn":
            v = lib.relearn(parts[1])
            if not v.get("types"):
                self._json(409, {"detail": "Not enough recordings yet to learn from"})
            else:
                self._json(200, {"types": len(v["types"]), "patterns": len(v.get("patterns", []))})
        elif len(parts) == 3 and parts[0] == "recordings" and parts[2] == "keep":
            body = self._body(200)
            if body is None:
                return
            try:
                c = lib.keep(parts[1], bool(json.loads(body).get("kept", True)))
                self._json(200, _recording_out(c))
            except (KeyError, ValueError):
                self._json(404, {"detail": "No such recording"})
        elif parts[0] == "cameras" and parts[2] == "play-recording":
            body = self._body(200)
            if body is None:
                return
            rid = (json.loads(body or b"{}") or {}).get("recording", "")
            try:
                wav = lib.wav(rid)
            except KeyError:
                self._json(404, {"detail": "No such recording"})
                return
            from .speaker import to_alaw

            self._speaker_call(lambda s: (s.play_async(parts[1], to_alaw(wav, 10), "playing a recording"), (202, {"ok": True}))[1])
        elif parts[0] == "cameras" and parts[2] == "record-now":
            reader = self.hub.audio_readers.get(parts[1])
            samples = reader.recent(10.0) if reader is not None else None
            if samples is None or samples.size == 0:
                self._json(409, {"detail": "No sound from this camera right now"})
                return
            import time as _t

            from .audio import RATE

            c = lib.save(parts[1], samples, _t.time() - samples.size / RATE, 0.0, manual=True)
            if c is not None:
                lib.keep(c.id, True)
            self._json(201, _recording_out(c) if c else {"ok": False})
        else:
            self._json(404, {"detail": "Not found"})

    def _language_put(self, parts: list[str]) -> None:
        from dataclasses import asdict

        from .calls import AnswerSettings

        lib = self.hub.calls
        body = self._body(2000)
        if body is None:
            return
        if lib is None:
            self._json(503, {"detail": "Sound recording is not available on this agent"})
            return
        try:
            data = json.loads(body)
            if parts == ["answer"]:
                self._json(200, asdict(lib.set_answer_settings(AnswerSettings(**data))))
            elif len(parts) == 4 and parts[0] == "language" and parts[2] == "types":
                self._json(200, lib.set_type(parts[1], int(parts[3]), data.get("name"), data.get("reply")))
            else:
                self._json(404, {"detail": "Not found"})
        except KeyError:
            self._json(404, {"detail": "No such sound type"})
        except (TypeError, ValueError) as exc:
            self._json(422, {"detail": str(exc) or "Invalid request"})

    return {f.__name__: f for f in (_send_bytes, _language_get, _language_post, _language_put)}


for _name, _fn in _language_methods().items():
    setattr(_Handler, _name, _fn)


class LiveServer:
    def __init__(self, hub: LiveHub, port: int, origins: list[str], max_fps: float = 15.0, host: str = "127.0.0.1"):
        handler = type("Handler", (_Handler,), {"hub": hub, "origins": set(origins), "max_fps": max_fps})
        self._server = ThreadingHTTPServer((host, port), handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="live-server")

    def start(self) -> "LiveServer":
        self._thread.start()
        log.info("live view on http://127.0.0.1:%d", self.port)
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
