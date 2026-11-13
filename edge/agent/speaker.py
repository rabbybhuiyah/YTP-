"""The camera's speaker: talk, play sound files, and respond automatically.

IMOU/Dahua cameras accept sound over their web interface
(POST /cgi-bin/audio.cgi?action=postAudio) as G.711 A-law at 8 kHz, with HTTP
digest authentication. Sound is sent at real-time speed so the camera's small
buffer never overflows.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np

log = logging.getLogger("speaker")

RATE = 8000
MAX_TALK_S = 30
MAX_SOUND_S = 120
MAX_UPLOAD = 15 * 1024 * 1024


class SpeakerError(Exception):
    pass


# ---- sound conversion ---------------------------------------------------------------

def to_alaw(data: bytes, max_seconds: float) -> bytes:
    """Any audio file (wav, mp3, m4a, ogg, webm from a browser...) -> 8 kHz mono G.711 A-law."""
    import av

    try:
        container = av.open(io.BytesIO(data))
    except Exception as exc:
        raise SpeakerError(f"not a sound file this computer can read ({exc})") from exc
    with container:
        if not container.streams.audio:
            raise SpeakerError("the file has no sound")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        parts = []
        for frame in container.decode(container.streams.audio[0]):
            for out in resampler.resample(frame):
                parts.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            parts.append(out.to_ndarray().reshape(-1))
    if not parts:
        raise SpeakerError("the file has no sound")
    pcm = np.concatenate(parts)[: int(max_seconds * RATE)].astype(np.float64)
    peak = np.abs(pcm).max() if pcm.size else 0
    if peak > 0:  # bring quiet recordings up, without clipping, so they are audible on a small speaker
        pcm *= min(4.0, 0.9 * 32767 / peak)
    return encode_alaw(np.clip(pcm, -32768, 32767).astype(np.int16))


def encode_alaw(pcm: np.ndarray) -> bytes:
    """16-bit PCM -> G.711 A-law (ITU-T G.711)."""
    x = pcm.astype(np.int32)
    sign = np.where(x >= 0, 0x80, 0x00)
    mag = np.minimum(np.abs(x), 32635) >> 3
    exp = np.zeros_like(mag)
    for e in range(1, 8):
        exp = np.where(mag >= (16 << e), e, exp)
    mant = np.where(exp == 0, mag >> 1, (mag >> exp) & 0x0F)
    return ((sign | (exp << 4) | mant) ^ 0x55).astype(np.uint8).tobytes()


def decode_alaw(data: bytes) -> np.ndarray:
    a = np.frombuffer(data, dtype=np.uint8).astype(np.int32) ^ 0x55
    sign, exp, mant = a & 0x80, (a >> 4) & 0x07, a & 0x0F
    mag = np.where(exp == 0, (mant << 4) + 8, ((mant << 4) + 0x108) << (exp - 1))
    return np.where(sign != 0, mag, -mag).astype(np.int16)


# ---- the camera -----------------------------------------------------------------------

@dataclass
class CameraLogin:
    host: str
    port: int
    user: str
    password: str

    @classmethod
    def from_source(cls, source: str | None, http_port: int = 80) -> "CameraLogin | None":
        """The camera's web address and login, taken from its RTSP address."""
        if not source or not source.lower().startswith("rtsp://"):
            return None
        u = urlsplit(source)
        if not u.hostname:
            return None
        return cls(host=u.hostname, port=http_port, user=unquote(u.username or "admin"), password=unquote(u.password or ""))


def _digest_header(challenge: str, method: str, uri: str, user: str, password: str) -> str:
    fields = dict(re.findall(r'(\w+)="?([^",]*)"?', challenge))
    realm, nonce = fields.get("realm", ""), fields.get("nonce", "")
    algorithm = fields.get("algorithm", "MD5")
    h = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
    ha1, ha2 = h(f"{user}:{realm}:{password}"), h(f"{method}:{uri}")
    parts = [f'username="{user}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"', f"algorithm={algorithm}"]
    if "auth" in fields.get("qop", "").split(","):
        cnonce, nc = uuid.uuid4().hex[:16], "00000001"
        response = h(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        parts += ["qop=auth", f"nc={nc}", f'cnonce="{cnonce}"']
    else:
        response = h(f"{ha1}:{nonce}:{ha2}")
    parts.append(f'response="{response}"')
    if "opaque" in fields:
        parts.append(f'opaque="{fields["opaque"]}"')
    return "Digest " + ", ".join(parts)


class DahuaSpeaker:
    PATH = "/cgi-bin/audio.cgi?action=postAudio&httptype=singlepart&channel=1"

    def __init__(self, login: CameraLogin, timeout: float = 8.0):
        self.login = login
        self.timeout = timeout
        self._lock = threading.Lock()
        self.speaking = False

    def _connect(self) -> socket.socket:
        return socket.create_connection((self.login.host, self.login.port), timeout=self.timeout)

    def _challenge(self) -> str:
        """Asks the camera for a digest challenge without sending any sound."""
        with self._connect() as s:
            s.sendall((f"POST {self.PATH} HTTP/1.1\r\nHost: {self.login.host}\r\n"
                       "Content-Type: Audio/G.711A\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").encode())
            head = _read_head(s)
        status = _status(head)
        if status == 404:
            raise SpeakerError("this camera does not accept sound over its web interface (404)")
        m = re.search(r"(?im)^WWW-Authenticate:\s*(Digest .*)$", head)
        if status != 401 or not m:
            raise SpeakerError(f"unexpected answer from the camera (HTTP {status})")
        return m.group(1).strip()

    def play(self, alaw: bytes, stop: threading.Event | None = None) -> None:
        """Sends the sound at real-time speed. Blocks until it has played."""
        if not self._lock.acquire(blocking=False):
            raise SpeakerError("the speaker is busy")
        try:
            self.speaking = True
            auth = _digest_header(self._challenge(), "POST", self.PATH, self.login.user, self.login.password)
            with self._connect() as s:
                s.sendall((f"POST {self.PATH} HTTP/1.1\r\nHost: {self.login.host}\r\nAuthorization: {auth}\r\n"
                           f"Content-Type: Audio/G.711A\r\nContent-Length: {len(alaw)}\r\nConnection: close\r\n\r\n").encode())
                chunk = RATE // 10  # 0.1 s
                started = time.monotonic()
                for i in range(0, len(alaw), chunk):
                    if stop is not None and stop.is_set():
                        break
                    due = started + i / RATE - 0.3  # keep ~0.3 s ahead of the camera
                    if due > time.monotonic():
                        time.sleep(due - time.monotonic())
                    s.sendall(alaw[i:i + chunk])
                s.settimeout(3)
                try:
                    head = _read_head(s)
                except (socket.timeout, OSError):
                    head = ""  # many cameras only answer after closing; the sound was sent
            status = _status(head) if head else 200
            if status == 401:
                raise SpeakerError("the camera refused the login (check the camera password)")
            if status >= 400:
                raise SpeakerError(f"the camera refused the sound (HTTP {status})")
        except OSError as exc:
            raise SpeakerError(f"could not reach the camera ({exc})") from exc
        finally:
            self.speaking = False
            self._lock.release()


def _read_head(s: socket.socket) -> str:
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 16384:
        part = s.recv(4096)
        if not part:
            break
        data += part
    return data.decode("latin-1")


def _status(head: str) -> int:
    m = re.match(r"HTTP/1\.[01] (\d{3})", head)
    return int(m.group(1)) if m else 0


# ---- sound library and automatic response -------------------------------------------

@dataclass
class Sound:
    id: str
    name: str
    seconds: float


@dataclass
class AutoResponse:
    enabled: bool = False
    sound_id: str | None = None
    on_panic: bool = True
    on_fight: bool = True
    min_interval_min: float = 10.0


class SoundLibrary:
    """Uploaded sounds, stored already converted, plus the automatic-response settings."""

    def __init__(self, folder: str | os.PathLike):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self._index = self.folder / "sounds.json"
        self._settings = self.folder / "auto-response.json"
        self._lock = threading.Lock()

    def list(self) -> list[Sound]:
        try:
            return [Sound(**s) for s in json.loads(self._index.read_text())]
        except (FileNotFoundError, ValueError, TypeError):
            return []

    def add(self, name: str, data: bytes) -> Sound:
        if len(data) > MAX_UPLOAD:
            raise SpeakerError("the file is too large (15 MB at most)")
        alaw = to_alaw(data, MAX_SOUND_S)
        sound = Sound(id=uuid.uuid4().hex[:12], name=(name.strip() or "Sound")[:60], seconds=round(len(alaw) / RATE, 1))
        with self._lock:
            (self.folder / f"{sound.id}.alaw").write_bytes(alaw)
            sounds = self.list() + [sound]
            self._index.write_text(json.dumps([asdict(s) for s in sounds]))
        return sound

    def get(self, sound_id: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{12}", sound_id or ""):
            raise SpeakerError("no such sound")
        path = self.folder / f"{sound_id}.alaw"
        if not path.exists():
            raise SpeakerError("no such sound")
        return path.read_bytes()

    def delete(self, sound_id: str) -> None:
        self.get(sound_id)
        with self._lock:
            (self.folder / f"{sound_id}.alaw").unlink(missing_ok=True)
            self._index.write_text(json.dumps([asdict(s) for s in self.list() if s.id != sound_id]))
            settings = self.auto_response()
            if settings.sound_id == sound_id:
                settings.enabled, settings.sound_id = False, None
                self.set_auto_response(settings)

    def auto_response(self) -> AutoResponse:
        try:
            return AutoResponse(**json.loads(self._settings.read_text()))
        except (FileNotFoundError, ValueError, TypeError):
            return AutoResponse()

    def set_auto_response(self, settings: AutoResponse) -> AutoResponse:
        if settings.enabled and not settings.sound_id:
            raise SpeakerError("choose a sound first")
        if settings.sound_id:
            self.get(settings.sound_id)
        settings.min_interval_min = max(1.0, min(1440.0, float(settings.min_interval_min)))
        self._settings.write_text(json.dumps(asdict(settings)))
        return settings


class Speakers:
    """One speaker per camera, plus the automatic response to bird events."""

    def __init__(self, library: SoundLibrary):
        self.library = library
        self._speakers: dict[str, DahuaSpeaker] = {}
        self._last_auto: dict[str, float] = {}
        self._played_until: dict[str, float] = {}
        self.last_event: dict[str, dict] = {}

    def recently_played(self, camera_id: str, margin: float = 1.5) -> bool:
        """True while the camera's speaker plays and shortly after: the microphone hears it too."""
        return self.speaking(camera_id) or time.monotonic() < self._played_until.get(camera_id, 0.0) + margin

    def configure(self, camera_id: str, source: str | None) -> None:
        login = CameraLogin.from_source(source)
        if login is None:
            self._speakers.pop(camera_id, None)
        elif camera_id not in self._speakers or self._speakers[camera_id].login != login:
            self._speakers[camera_id] = DahuaSpeaker(login)

    def speaking(self, camera_id: str) -> bool:
        s = self._speakers.get(camera_id)
        return bool(s and s.speaking)

    def play_async(self, camera_id: str, alaw: bytes, why: str) -> None:
        speaker = self._speakers.get(camera_id)
        if speaker is None:
            raise SpeakerError("this camera has no speaker this computer can reach (it needs a network camera)")
        if speaker.speaking:
            raise SpeakerError("the speaker is busy")

        def run():
            try:
                speaker.play(alaw)
                log.info("played %.1f s of sound on camera %s (%s)", len(alaw) / RATE, camera_id, why)
            except SpeakerError as exc:
                log.warning("speaker on camera %s: %s", camera_id, exc)
                self.last_event[camera_id] = {"kind": "speaker_error", "detail": str(exc), "time": time.time()}
            finally:
                self._played_until[camera_id] = time.monotonic()

        threading.Thread(target=run, daemon=True, name=f"speaker-{camera_id}").start()

    def on_bird_event(self, camera_id: str, kind: str, detail: str) -> bool:
        """Plays the chosen sound for a panic or fight, if switched on. True if it played."""
        self.last_event[camera_id] = {"kind": kind, "detail": detail, "time": time.time()}
        s = self.library.auto_response()
        if not s.enabled or not s.sound_id or not getattr(s, f"on_{kind}", False):
            return False
        now = time.monotonic()
        if now - self._last_auto.get(camera_id, -1e9) < s.min_interval_min * 60:
            return False
        try:
            self.play_async(camera_id, self.library.get(s.sound_id), f"automatic response to {kind}")
        except SpeakerError as exc:
            log.warning("automatic response skipped: %s", exc)
            return False
        self._last_auto[camera_id] = now
        return True
