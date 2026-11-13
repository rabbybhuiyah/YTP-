"""The birds' vocabulary: group recorded vocalisations into sound types.

This does not translate. It finds sounds that are shaped alike (pitch, pitch
movement, length, syllables, tone), groups them into types, and describes when
each type happens, so a person can work out what it may mean.
"""
from __future__ import annotations

import io
import math

import numpy as np

from .audio import RATE

N_FFT, HOP = 512, 160              # 32 ms windows every 10 ms
FMIN, FMAX, N_MELS = 500.0, 8000.0, 32  # the range of most small birds' voices
MIN_CALLS = 15                     # fewer than this: nothing to learn yet
MAX_TYPES = 12


def _mel_filters() -> np.ndarray:
    def hz_to_mel(f): return 2595 * np.log10(1 + f / 700)
    def mel_to_hz(m): return 700 * (10 ** (m / 2595) - 1)
    mels = np.linspace(hz_to_mel(FMIN), hz_to_mel(FMAX), N_MELS + 2)
    bins = np.floor((N_FFT + 1) * mel_to_hz(mels) / RATE).astype(int)
    fb = np.zeros((N_MELS, N_FFT // 2 + 1))
    for i in range(N_MELS):
        a, b, c = bins[i], bins[i + 1], bins[i + 2]
        if b > a:
            fb[i, a:b] = (np.arange(a, b) - a) / (b - a)
        if c > b:
            fb[i, b:c] = (c - np.arange(b, c)) / (c - b)
    return fb


_FB = _mel_filters()
_FREQS = np.fft.rfftfreq(N_FFT, 1 / RATE)


def spectrogram(samples: np.ndarray) -> np.ndarray:
    """Power spectrogram, shape (frames, N_FFT // 2 + 1)."""
    x = samples.astype(np.float64) / 32768.0
    if x.size < N_FFT:
        x = np.pad(x, (0, N_FFT - x.size))
    frames = 1 + (x.size - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
    return np.abs(np.fft.rfft(x[idx] * np.hanning(N_FFT), axis=1)) ** 2


def features(samples: np.ndarray) -> np.ndarray | None:
    """A fixed-length description of one vocalisation, or None if there is no clear sound in it."""
    spec = spectrogram(samples)
    band = (_FREQS >= FMIN) & (_FREQS <= FMAX)
    energy_db = 10 * np.log10(spec[:, band].sum(axis=1) + 1e-12)
    voiced = energy_db > energy_db.max() - 20
    if voiced.sum() < 3:
        return None
    mel = np.log(spec[voiced] @ _FB.T + 1e-10)
    peak_hz = _FREQS[band][np.argmax(spec[voiced][:, band], axis=1)]
    pitch = np.log2(peak_hz / 1000.0)
    t = np.arange(pitch.size) * HOP / RATE
    slope = float(np.polyfit(t, pitch, 1)[0]) if pitch.size >= 3 else 0.0
    # syllables: separate bursts of sound
    on = voiced.astype(int)
    syllables = int(np.sum(np.diff(np.r_[0, on]) == 1))
    flat = np.exp(np.mean(np.log(spec[voiced][:, band] + 1e-12), axis=1)) / (np.mean(spec[voiced][:, band], axis=1) + 1e-12)
    duration = voiced.sum() * HOP / RATE
    return np.concatenate([
        mel.mean(axis=0), mel.std(axis=0),                              # timbre and its variation
        [pitch.mean(), pitch.std(), pitch.min(), pitch.max(), slope],   # pitch and its movement
        [math.log(duration + 1e-3), syllables, float(flat.mean())],     # length, rhythm, noisiness
    ])


# Feature groups weighted so pitch and rhythm count as much as the 64 timbre numbers
_WEIGHTS = np.r_[np.full(64, 1 / 8), np.full(5, 1.0), np.full(3, 1.0)]


def _silhouette(x: np.ndarray, labels: np.ndarray) -> float:
    d = np.sqrt(((x[:, None, :] - x[None, :, :]) ** 2).sum(-1))
    scores = []
    for i in range(len(x)):
        same = labels == labels[i]
        if same.sum() <= 1:
            scores.append(0.0)
            continue
        a = d[i, same].sum() / (same.sum() - 1)
        b = min(d[i, labels == k].mean() for k in set(labels.tolist()) if k != labels[i])
        scores.append((b - a) / max(a, b, 1e-12))
    return float(np.mean(scores))


def learn(feats: list[np.ndarray]) -> dict | None:
    """Groups vocalisations into types. Returns a model, or None if there is too little to learn from."""
    from scipy.cluster.hierarchy import fcluster, linkage

    if len(feats) < MIN_CALLS:
        return None
    x = np.vstack(feats)
    mean, std = x.mean(axis=0), x.std(axis=0) + 1e-9
    z = (x - mean) / std * _WEIGHTS
    tree = linkage(z, method="ward")
    best_k, best_score, best_labels = 1, -1.0, np.zeros(len(z), dtype=int)
    for k in range(2, min(MAX_TYPES, len(z) // 3) + 1):
        labels = fcluster(tree, k, criterion="maxclust") - 1
        if len(set(labels.tolist())) < 2:
            continue
        score = _silhouette(z, labels)
        if score > best_score + 0.01:
            best_k, best_score, best_labels = k, score, labels
    if best_score < 0.15:  # no real structure: everything is one kind of sound
        best_k, best_labels = 1, np.zeros(len(z), dtype=int)
    centroids = np.vstack([z[best_labels == k].mean(axis=0) for k in range(best_k)])
    # how far a sound may be from its type's centre and still belong to it
    spread = [float(np.percentile(np.linalg.norm(z[best_labels == k] - centroids[k], axis=1), 95)) for k in range(best_k)]
    return {"mean": mean.tolist(), "std": std.tolist(), "centroids": centroids.tolist(),
            "radius": [max(s * 1.5, 0.5) for s in spread], "labels": best_labels.tolist(),
            "quality": round(best_score, 3)}


def assign(model: dict, feat: np.ndarray) -> int | None:
    """The type of a new vocalisation, or None if it is unlike every known type."""
    z = (feat - np.asarray(model["mean"])) / np.asarray(model["std"]) * _WEIGHTS
    d = np.linalg.norm(np.asarray(model["centroids"]) - z, axis=1)
    k = int(d.argmin())
    return k if d[k] <= model["radius"][k] else None


def spectrogram_png(samples: np.ndarray, width: int = 320, height: int = 120) -> bytes:
    """A small picture of a vocalisation: time left to right, pitch bottom to top."""
    import cv2

    spec = spectrogram(samples)
    band = (_FREQS >= FMIN) & (_FREQS <= FMAX)
    img = 10 * np.log10(spec[:, band].T + 1e-12)
    img = np.clip((img - (img.max() - 60)) / 60, 0, 1)[::-1]
    img = cv2.resize((img * 255).astype(np.uint8), (width, height), interpolation=cv2.INTER_AREA)
    ok, png = cv2.imencode(".png", cv2.applyColorMap(img, cv2.COLORMAP_VIRIDIS))
    return png.tobytes() if ok else b""


def read_wav(data: bytes) -> np.ndarray:
    import wave

    with wave.open(io.BytesIO(data)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
