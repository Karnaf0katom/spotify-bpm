"""Optional local tempo estimation (needs numpy + ffmpeg).

Onset-strength envelope (log-magnitude spectral flux) -> autocorrelation -> tempo prior.
Accuracy on 30-second previews is decent for steady beats and weaker on rubato / half-time
material - hence the --range folding option."""
from __future__ import annotations

import shutil
import subprocess
from typing import Optional

from .errors import BpmError

SR = 22050
N_FFT = 1024
HOP = 256


def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def decode_audio(data: bytes, sr: int = SR):
    """Decode any ffmpeg-readable audio bytes to mono float32."""
    try:
        import numpy as np
    except ImportError:
        raise BpmError("no_numpy", "Local detection needs numpy: pip install 'spotify-bpm[detect]'") from None
    if not have_ffmpeg():
        raise BpmError("no_ffmpeg", "Local detection needs ffmpeg on PATH.")
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(sr), "pipe:1"],
                       input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if p.returncode != 0 or not p.stdout:
        raise BpmError("decode_failed", "ffmpeg could not decode the preview.")
    return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def onset_envelope(y, sr: int = SR):
    import numpy as np
    if len(y) < N_FFT * 4:
        raise BpmError("too_short", "Audio too short for tempo estimation.")
    win = np.hanning(N_FFT).astype(np.float32)
    n_frames = 1 + (len(y) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n_frames)[:, None]
    mag = np.abs(np.fft.rfft(y[idx] * win, axis=1))
    # group bins into ~40 log-spaced bands so bass hits and hi-hats both count
    edges = np.unique(np.geomspace(2, mag.shape[1] - 1, 41).astype(int))
    bands = np.stack([mag[:, a:b].sum(axis=1) for a, b in zip(edges[:-1], edges[1:])], axis=1)
    logm = np.log1p(100.0 * bands)
    flux = np.maximum(0.0, np.diff(logm, axis=0)).mean(axis=1)
    # remove slow trend, normalize
    k = max(3, int(0.4 * sr / HOP))
    trend = np.convolve(flux, np.ones(k) / k, mode="same")
    env = np.maximum(0.0, flux - trend)
    if env.std() > 0:
        env = env / env.std()
    return env


def estimate_tempo(y, sr: int = SR, lo: float = 60.0, hi: float = 200.0, prior: float = 115.0) -> Optional[float]:
    """Return a BPM estimate or None when there is no clear periodicity."""
    import numpy as np
    env = onset_envelope(y, sr)
    fps = sr / HOP
    n = len(env)
    env = env - env.mean()
    ac = np.correlate(env, env, mode="full")[n - 1:]
    if ac[0] <= 0:
        return None
    ac = ac / ac[0]
    lags = np.arange(int(fps * 60 / hi), min(int(fps * 60 / lo) + 1, n // 2))
    if len(lags) < 3:
        return None

    def at(l):
        l = np.asarray(l)
        l0 = np.clip(np.floor(l).astype(int), 0, n - 2)
        f = l - l0
        return ac[l0] * (1 - f) + ac[l0 + 1] * f

    cand = np.linspace(lags[0], lags[-1], 4 * len(lags))
    # reinforce with multiples of the beat period (2x, 3x, 4x) - a true beat repeats
    score = at(cand) + 0.6 * at(np.minimum(cand * 2, n - 2)) + 0.4 * at(np.minimum(cand * 3, n - 2)) \
        + 0.3 * at(np.minimum(cand * 4, n - 2))
    bpm = 60.0 * fps / cand
    score = score * np.exp(-0.5 * (np.log2(bpm / prior) / 0.9) ** 2)  # soft tempo prior
    i = int(np.argmax(score))
    if score[i] <= 0.05:
        return None
    return round(float(bpm[i]), 1)


def detect_from_bytes(data: bytes, **kw) -> Optional[float]:
    return estimate_tempo(decode_audio(data), **kw)
