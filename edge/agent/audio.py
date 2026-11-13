"""Sound from the camera's microphone: loudness, calls (chirps/squawks) and live listening.

The camera's RTSP stream usually carries audio next to the video. A separate
reader decodes it (PyAV), turns it into 16 kHz mono and:
  - measures loudness every 0.1 s against a slowly adapting background level
  - counts calls: the sound jumping well above the background
  - closes one record per minute for the cloud
  - hands the raw sound to the live view for listening
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone

import numpy as np

from .contract import AudioMinute
from .sources import parse_source, redact

log = logging.getLogger("audio")

RATE = 16_000
WINDOW = RATE // 10      # 0.1 s
CALL_RISE_DB = 12.0      # a call is this much louder than the background
CALL_GAP_S = 0.25        # shorter gaps belong to the same call
FLOOR_RISE_DB = 0.02     # the background estimate rises slowly (per 0.1 s) and falls at once
SILENT_DB = -90.0
CLIP_MEMORY_S = 12.0     # sound kept in memory for recordings
CLIP_TAIL_S = 0.3        # sound kept before and after a call in its recording
CLIP_MAX_S = 4.0


def level_db(samples: np.ndarray) -> float:
    """RMS level in dB relative to full scale (int16)."""
    if samples.size == 0:
        return SILENT_DB
    rms = math.sqrt(float(np.mean(samples.astype(np.float64) ** 2)))
    return max(SILENT_DB, 20 * math.log10(rms / 32768.0 + 1e-12))


class AudioMonitor:
    """Turns a stream of 16 kHz samples into loudness, calls and one-minute records."""

    def __init__(self, camera_id: str, muted: Callable[[], bool] | None = None,
                 on_call: Callable[[float, float, float], None] | None = None):
        self.camera_id = camera_id
        # muted(): True while our own speaker plays, so its sound is not taken for a bird call
        self.muted = muted
        self.on_call = on_call  # (start time, end time, peak dB) once a call has ended
        self._call_start: float | None = None
        self._call_peak = SILENT_DB
        self._buf = np.zeros(0, dtype=np.int16)
        self.floor: float | None = None
        self.level = SILENT_DB
        self._loud = False
        self._last_call_end = -1e9
        self._minute: int | None = None
        self._reset()
        self.calls_total = 0

    def _reset(self) -> None:
        self._energy = 0.0
        self._windows = 0
        self._peak = SILENT_DB
        self._loud_s = 0.0
        self._calls = 0
        self._floors: list[float] = []

    def feed(self, samples: np.ndarray, ts: float) -> list[AudioMinute]:
        """`ts` is the wall-clock time of the first sample. Returns minutes that closed."""
        closed: list[AudioMinute] = []
        self._buf = np.concatenate((self._buf, samples.astype(np.int16)))
        n = 0
        while self._buf.size - n >= WINDOW:
            window = self._buf[n:n + WINDOW]
            t = ts + n / RATE
            n += WINDOW
            minute = int(t // 60) * 60
            if self._minute is None:
                self._minute = minute
            elif minute != self._minute:
                rec = self._close()
                if rec is not None:
                    closed.append(rec)
                self._minute = minute
            self._window(window, t)
        self._buf = self._buf[n:]
        return closed

    def _window(self, window: np.ndarray, t: float) -> None:
        db = level_db(window)
        self.level = db
        if self.floor is None or db < self.floor:
            self.floor = db
        else:
            self.floor += FLOOR_RISE_DB
        loud = db > self.floor + CALL_RISE_DB
        if self.muted is not None and self.muted():
            loud = False  # our own playback: neither a call nor "loud"
            self._call_start = None
        if loud and not self._loud and t - self._last_call_end > CALL_GAP_S:
            self._calls += 1
            self.calls_total += 1
            self._call_start, self._call_peak = t, db
        if loud:
            self._call_peak = max(self._call_peak, db)
        if self._loud and not loud:
            self._last_call_end = t
            if self._call_start is not None and self.on_call is not None:
                self.on_call(self._call_start, t, self._call_peak)
            self._call_start = None
        self._loud = loud
        self._energy += 10 ** (db / 10)
        self._windows += 1
        self._peak = max(self._peak, db)
        self._floors.append(self.floor)
        if loud:
            self._loud_s += WINDOW / RATE

    def _close(self) -> AudioMinute | None:
        if not self._windows:
            return None
        rec = AudioMinute(
            camera_id=self.camera_id,
            minute_start=datetime.fromtimestamp(self._minute, tz=timezone.utc),
            level_avg_db=round(10 * math.log10(self._energy / self._windows), 1),
            level_peak_db=round(self._peak, 1),
            floor_db=round(float(np.median(self._floors)), 1),
            loud_s=round(self._loud_s, 1),
            calls=self._calls,
        )
        self._reset()
        return rec

    def flush(self) -> list[AudioMinute]:
        rec = self._close() if self._minute is not None else None
        return [rec] if rec else []

    def live(self) -> dict:
        return {
            "level_db": round(self.level, 1),
            "floor_db": None if self.floor is None else round(self.floor, 1),
            "loud": self._loud,
            "calls_minute": self._calls,
            "calls_total": self.calls_total,
        }


class AudioReader:
    """Reads the audio track of a camera stream or file on its own thread."""

    def __init__(self, camera_id: str, source: str, stop: threading.Event,
                 on_minutes: Callable[[list[AudioMinute]], None],
                 on_pcm: Callable[[bytes], None] | None = None,
                 on_state: Callable[[dict], None] | None = None,
                 realtime_files: bool = False, reconnect_delay: float = 10.0,
                 muted: Callable[[], bool] | None = None,
                 on_clip: Callable[[np.ndarray, float, float], None] | None = None):
        self.monitor = AudioMonitor(camera_id, muted=muted, on_call=self._call_ended)
        # the last few seconds of sound, to cut recordings from: (start time, samples)
        self._recent: deque[tuple[float, np.ndarray]] = deque()
        self._recent_lock = threading.Lock()
        self._pending: list[tuple[float, float, float]] = []  # calls waiting for their last bit of sound
        self._on_clip = on_clip  # (samples, start time, peak dB)
        self._source, self._stop = source, stop
        self._on_minutes, self._on_pcm, self._on_state = on_minutes, on_pcm, on_state
        self._realtime_files = realtime_files
        self._reconnect_delay = reconnect_delay
        self.has_audio: bool | None = None  # None until known
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"audio-{camera_id}")

    def start(self) -> "AudioReader":
        self._thread.start()
        return self

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def _run(self) -> None:
        import av

        kind, target = parse_source(self._source)
        if kind == "webcam":
            log.info("no microphone support for USB webcams yet; sound is off for %s", self._source)
            return
        while not self._stop.is_set():
            options = {"rtsp_transport": "tcp", "timeout": "10000000"} if kind == "stream" else {}
            try:
                with av.open(target, options=options, timeout=15) as container:
                    streams = container.streams.audio
                    if not streams:
                        self.has_audio = False
                        log.warning("%s has no sound track. Turn on the camera's microphone/audio in its app "
                                    "(for IMOU: device settings > audio), then restart the agent.", redact(self._source))
                        return
                    self.has_audio = True
                    stream = streams[0]
                    log.info("listening to %s (%s, %d Hz)", redact(self._source), stream.codec_context.name,
                             stream.codec_context.sample_rate or 0)
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
                    started, first_pts = time.time(), None
                    for frame in container.decode(stream):
                        if self._stop.is_set():
                            break
                        if kind == "file":
                            pts = float(frame.pts * frame.time_base) if frame.pts is not None else 0.0
                            first_pts = pts if first_pts is None else first_pts
                            ts = started + (pts - first_pts)
                            if self._realtime_files and ts > time.time():
                                time.sleep(ts - time.time())
                        else:
                            ts = time.time()
                        for out in resampler.resample(frame):
                            samples = out.to_ndarray().reshape(-1).astype(np.int16)
                            self._handle(samples, ts)
                    if kind == "file":
                        break
            except Exception as exc:  # network drop, camera restart, unsupported codec
                log.warning("sound from %s stopped (%s), retrying in %.0fs", redact(self._source), exc,
                            self._reconnect_delay)
            if kind == "file":
                break
            self._stop.wait(self._reconnect_delay)
        rest = self.monitor.flush()
        if rest:
            self._on_minutes(rest)

    _last_state = 0.0

    def _call_ended(self, start: float, end: float, peak: float) -> None:
        if self._on_clip is not None:
            self._pending.append((start, end, peak))

    def recent(self, seconds: float, until: float | None = None, since: float | None = None) -> np.ndarray:
        """The sound between `since` (default: `seconds` before `until`) and `until` (default: latest)."""
        with self._recent_lock:
            chunks = list(self._recent)
        if not chunks:
            return np.zeros(0, dtype=np.int16)
        latest = chunks[-1][0] + chunks[-1][1].size / RATE
        until = latest if until is None else min(until, latest)
        since = until - seconds if since is None else since
        first = chunks[0][0]
        allpcm = np.concatenate([c for _, c in chunks])
        a = max(0, int((since - first) * RATE))
        b = max(a, int((until - first) * RATE))
        return allpcm[a:b]

    def _handle(self, samples: np.ndarray, ts: float) -> None:
        with self._recent_lock:
            self._recent.append((ts, samples))
            while self._recent and ts - self._recent[0][0] > CLIP_MEMORY_S:
                self._recent.popleft()
        closed = self.monitor.feed(samples, ts)
        if self._pending and self._on_clip is not None:
            latest = ts + samples.size / RATE
            ready = [p for p in self._pending if latest >= p[1] + CLIP_TAIL_S]
            self._pending = [p for p in self._pending if latest < p[1] + CLIP_TAIL_S]
            for start, end, peak in ready:
                since = max(start - CLIP_TAIL_S, end + CLIP_TAIL_S - CLIP_MAX_S)
                clip = self.recent(0, until=end + CLIP_TAIL_S, since=since)
                if clip.size:
                    self._on_clip(clip, since, peak)
        if closed:
            self._on_minutes(closed)
        if self._on_pcm is not None:
            self._on_pcm(samples.astype("<i2").tobytes())
        now = time.monotonic()
        if self._on_state is not None and now - self._last_state >= 0.2:
            self._last_state = now
            self._on_state(self.monitor.live())
