"""Local tempo analysis of *authorized* audio (your own files via --audio-map). numpy + ffmpeg.

The result is structured: candidate tempi related by 1/2, 2/3, 3/2 and 2 (only where the audio
supports them), acoustic scores kept separate from the soft 115-BPM prior, consistency over three
overlapping windows, the selected level with a reason, a variability flag and a confidence label.
Metrical alternatives are never averaged (80 and 160 never become 120)."""
from __future__ import annotations

import hashlib
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Optional

from .errors import BpmError

DETECTOR = "numpy-acf"
DETECTOR_VERSION = "numpy-acf-2"
SR = 22050
N_FFT = 1024
HOP = 256
PRIOR_CENTER = 115.0
PRIOR_OCTAVES = 1.0
SEARCH = (40.0, 250.0)
CONFIG = f"sr{SR}-hop{HOP}-prior{PRIOR_CENTER:g}-w15x3"
ONSET_MIN = 0.003            # mean full-band spectral flux below this = no onsets at all
STRENGTH_MIN = 0.12          # below this normalized periodicity we abstain (no_rhythm)
FAMILY = ((1.0, "base"), (0.5, "half"), (2.0, "double"), (1 / 3, "third"), (3.0, "triple"),
          (2 / 3, "two-thirds"), (1.5, "three-halves"))


@dataclass
class TempoAnalysis:
    bpm: Optional[float]
    reason: str = ""                    # "" | no_rhythm | metrical_ambiguity
    confidence: str = "low"
    candidates: list = field(default_factory=list)    # [{bpm, acoustic, prior, total, relation}]
    windows: list = field(default_factory=list)       # per-window selected tempo (or None)
    consistent: bool = False
    variability: bool = False
    selection_reason: str = ""
    analysis_scope: str = "file"
    offset_s: float = 0.0
    duration_s: float = 0.0
    detector: str = DETECTOR_VERSION
    strength: float = 0.0


def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def _np():
    try:
        import numpy as np
    except ImportError:
        raise BpmError("no_numpy", "Local detection needs numpy: pip install 'spotify-bpm[detect]'") from None
    return np


def decode_audio(data_or_path, sr: int = SR):
    """Decode audio bytes or a file path with ffmpeg to mono float32."""
    np = _np()
    if not have_ffmpeg():
        raise BpmError("no_ffmpeg", "Local detection needs ffmpeg on PATH.")
    is_path = isinstance(data_or_path, str)
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", data_or_path if is_path else "pipe:0",
           "-f", "s16le", "-ac", "1", "-ar", str(sr), "pipe:1"]
    p = subprocess.run(cmd, input=None if is_path else data_or_path, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=180)
    if p.returncode != 0 or not p.stdout:
        raise BpmError("decode_failed", "ffmpeg could not decode the audio: " + p.stderr.decode(errors="replace")[:200])
    return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def file_hash(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


FULL_WEIGHT = 0.5
BANDS = ((0, 150, 0.2), (150, 2000, 0.2), (2000, 11025, 0.1))   # Hz, weight (+ full band)


def onset_envelopes(y, sr: int = SR) -> list:
    """Spectral-flux onset envelopes for low / mid / high bands -> [(env, weight)].

    Kick/bass, snare/body and hats/cymbals are kept apart so dense hi-hats (often on half beats)
    cannot dominate the beat-level decision."""
    np = _np()
    if len(y) < N_FFT * 4:
        raise BpmError("too_short", "Audio too short for tempo estimation.")
    win = np.hanning(N_FFT).astype(np.float32)
    n_frames = 1 + (len(y) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n_frames)[:, None]
    mag = np.abs(np.fft.rfft(y[idx] * win, axis=1))
    freqs = np.fft.rfftfreq(N_FFT, 1.0 / sr)
    k = max(3, int(0.4 * sr / HOP))
    out = []
    for lo, hi, w in ((0, sr / 2 + 1, FULL_WEIGHT),) + BANDS:
        sel = (freqs >= lo) & (freqs < hi)
        if not sel.any():
            continue
        sub = mag[:, sel]
        edges = np.unique(np.geomspace(1, sub.shape[1], min(16, sub.shape[1]) + 1).astype(int) - 1)
        bands = np.stack([sub[:, a:b].sum(axis=1) for a, b in zip(edges[:-1], edges[1:]) if b > a], axis=1)
        logm = np.log1p(10.0 * bands / (bands.mean() + 1e-9))
        flux = np.maximum(0.0, np.diff(logm, axis=0)).mean(axis=1)
        trend = np.convolve(flux, np.ones(k) / k, mode="same")
        out.append((np.maximum(0.0, flux - trend), w))
    return out


def onset_envelope(y, sr: int = SR):
    """Weighted sum of the band envelopes (used for display / tests)."""
    np = _np()
    envs = onset_envelopes(y, sr)
    return sum(w * (e / (e.std() + 1e-9)) for e, w in envs)


def prior(bpm: float) -> float:
    return math.exp(-0.5 * (math.log2(bpm / PRIOR_CENTER) / PRIOR_OCTAVES) ** 2)


class _BandScorer:
    """Acoustic periodicity score per band from the onset envelope's autocorrelation (no prior).

    S(b) = (acf(L) + 0.5*acf(2L) + 0.25*acf(L/2)) / 1.75, L = beat period in frames (the L/2 term
    rewards an off-beat subdivision, which true beats usually have and 2/3-beat lags do not).
    Sub-harmonics score about as well as the true beat (that ambiguity is real); the prior and the
    window checks deal with it."""

    def __init__(self, env, fps: float):
        np = _np()
        e = env - env.mean()
        n = len(e)
        self.n = n
        ac = np.correlate(e, e, mode="full")[n - 1:]
        self.ok = ac[0] > 1e-12
        self.ac = ac / ac[0] if self.ok else ac
        self.fps = fps

    def _at(self, lag):
        np = _np()
        lag = np.clip(np.asarray(lag, dtype=float), 0, self.n - 2)
        l0 = np.floor(lag).astype(int)
        f = lag - l0
        return self.ac[l0] * (1 - f) + self.ac[l0 + 1] * f

    def score(self, bpm):
        np = _np()
        lag = 60.0 * self.fps / np.asarray(bpm, dtype=float)
        return (self._at(lag) + 0.5 * self._at(2 * lag) + 0.25 * self._at(lag / 2)) / 1.75


class _Scorer:
    def __init__(self, envs: list, fps: float):
        self.parts = [(_BandScorer(e, fps), w) for e, w in envs if e.std() > 1e-9]
        self.ok = bool(self.parts)
        tot = sum(w for _, w in self.parts) or 1.0
        self.parts = [(s, w / tot) for s, w in self.parts if s.ok]

    def score(self, bpm):
        return sum(w * s.score(bpm) for s, w in self.parts)


def _snap(scorer: _Scorer, target: float, tol: float = 0.03) -> tuple:
    np = _np()
    g = np.linspace(target * (1 - tol), target * (1 + tol), 121)
    s = scorer.score(g)
    i = int(np.argmax(s))
    return float(g[i]), float(s[i])


def _select(scorer: _Scorer) -> dict:
    """Pick a tempo from one envelope. Returns dict(bpm, strength, candidates, reason, ambiguous, rivals)."""
    np = _np()
    grid = np.geomspace(SEARCH[0], SEARCH[1], 900)
    s = scorer.score(grid)
    strength = float(s.max())
    peaks = [i for i in range(1, len(s) - 1) if s[i] >= s[i - 1] and s[i] >= s[i + 1] and s[i] >= 0.5 * strength]
    peaks.sort(key=lambda i: -s[i])
    cands = []
    for i in peaks:
        b, a = _snap(scorer, float(grid[i]), tol=0.015)
        if any(abs(b - c["bpm"]) / c["bpm"] < 0.02 for c in cands):
            continue
        cands.append({"bpm": round(b, 2), "acoustic": round(a / strength, 3), "prior": round(prior(b), 3)})
        if len(cands) >= 8:
            break
    for c in cands:
        c["total"] = round(c["acoustic"] * c["prior"], 4)
    strongest = max(cands, key=lambda c: c["acoustic"])
    cands.sort(key=lambda c: -c["total"])
    chosen = cands[0]
    for c in cands:
        c["relation"] = _related(c["bpm"], chosen["bpm"]) or "other"
    rivals = [c for c in cands[1:] if c["acoustic"] >= 0.85 * chosen["acoustic"]]
    if chosen is strongest:
        reason = "strongest acoustic peak"
    else:
        reason = (f"soft {PRIOR_CENTER:g}-BPM prior chose {chosen['bpm']:g} over the strongest peak "
                  f"{strongest['bpm']:g} (acoustic {chosen['acoustic']:.2f} vs 1.00)")
    return {"bpm": chosen["bpm"], "strength": strength, "candidates": cands[:6], "reason": reason,
            "ambiguous": bool(rivals), "rivals": rivals}


def refine(env, fps: float, bpm: float, tol: float = 0.015, steps: int = 241) -> float:
    """Sub-frame tempo refinement at a *fixed* beat level: maximize the mean onset strength on a
    phase-aligned pulse train (comb). Many pulses accumulate, so this beats frame quantization."""
    np = _np()
    n = len(env)
    t = np.arange(n, dtype=float)
    best, best_v = bpm, -1.0
    for b in np.linspace(bpm * (1 - tol), bpm * (1 + tol), steps):
        period = 60.0 * fps / b
        pulses = np.arange(0, n - 1, period)
        if len(pulses) < 4:
            return bpm
        phases = np.arange(0, period, 0.5)
        pos = phases[:, None] + pulses[None, :]
        pos = pos[:, : int((n - 1 - period) // period)]
        v = np.interp(pos, t, env).mean(axis=1).max()
        if v > best_v:
            best, best_v = float(b), float(v)
    return best


def _related(a: float, b: float, tol: float = 0.04) -> Optional[str]:
    for ratio, rel in FAMILY:
        if abs(a - b * ratio) / (b * ratio) <= tol:
            return rel
    return None


def analyze(y, sr: int = SR, scope: str = "file", offset_s: float = 0.0) -> TempoAnalysis:
    """Analyze up to ~30 s of mono audio."""
    np = _np()
    dur = len(y) / sr
    envs = onset_envelopes(y, sr)
    fps = sr / HOP
    if not any(e.std() > 1e-9 for e, _ in envs) or float(envs[0][0].mean()) < ONSET_MIN:
        return TempoAnalysis(None, "no_rhythm", "low", analysis_scope=scope, offset_s=offset_s, duration_s=dur,
                             selection_reason="silent or constant signal")
    whole = _Scorer(envs, fps)
    sel = _select(whole)
    if sel["strength"] < STRENGTH_MIN:
        return TempoAnalysis(None, "no_rhythm", "low", candidates=sel["candidates"], analysis_scope=scope,
                             offset_s=offset_s, duration_s=dur, strength=round(sel["strength"], 3),
                             selection_reason=f"periodicity {sel['strength']:.2f} below {STRENGTH_MIN}")
    # refine the selected level precisely (level is fixed; only the period is fine-tuned)
    full_env = envs[0][0]
    bpm = refine(full_env, fps, sel["bpm"])
    # three overlapping windows: 0-15, 7.5-22.5, 15-30 s (scaled to the excerpt length)
    windows = []
    if dur >= 20:
        w = min(15.0, dur / 2)
        starts = [0.0, (dur - w) / 2, dur - w]
        for st in starts:
            a, b = int(st * fps), int((st + w) * fps)
            ws = _Scorer([(e[a:b], wt) for e, wt in envs], fps)
            if b - a < 64 or not ws.ok:
                windows.append(None)
                continue
            windows.append(_select(ws)["bpm"] if ws.ok else None)
    rel = [(_related(wb, bpm) if wb else None) for wb in windows]
    consistent = bool(windows) and all(r == "base" for r in rel)
    flips = [r for r in rel if r not in (None, "base")]
    variability = any(wb is not None and r is None for wb, r in zip(windows, rel))
    if variability:
        conf = "low"
    elif sel["ambiguous"] and (flips or not consistent):
        conf = "low"
    elif sel["ambiguous"] or flips or not windows:
        conf = "medium"
    else:
        conf = "high" if sel["strength"] >= 0.25 else "medium"
    reason = ""
    sr_text = sel["reason"]
    if sel["ambiguous"]:
        alts = ", ".join(f"{c['bpm']:g} ({c['relation']})" for c in sel["rivals"])
        sr_text += f"; beat level uncertain vs {alts}"
        if conf == "low":
            reason = "metrical_ambiguity"
    if variability:
        sr_text += "; tempo varies between windows"
    return TempoAnalysis(round(bpm, 2), reason, conf, candidates=sel["candidates"],
                         windows=[None if w is None else round(w, 1) for w in windows], consistent=consistent,
                         variability=variability, selection_reason=sr_text, analysis_scope=scope,
                         offset_s=round(offset_s, 2), duration_s=round(dur, 2), strength=round(sel["strength"], 3))


def excerpt(y, sr: int = SR, seconds: float = 30.0, position: str = "middle") -> tuple:
    """Return (segment, offset_s)."""
    n = int(seconds * sr)
    if len(y) <= n:
        return y, 0.0
    start = 0 if position == "start" else (len(y) - n) // 2
    return y[start:start + n], start / sr


def analyze_file(path: str, seconds: float = 30.0, position: str = "middle") -> TempoAnalysis:
    y = decode_audio(path)
    seg, off = excerpt(y, SR, seconds, position)
    return analyze(seg, SR, scope="file", offset_s=off)


# backwards-compatible helper
def estimate_tempo(y, sr: int = SR, **_kw) -> Optional[float]:
    return analyze(y, sr).bpm
