"""Optional learned backend: Beat This! (CPJKU, MIT code and weights), checkpoint ``small0`` on CPU.

pip install 'spotify-bpm[beat]'   (pulls PyTorch - large). Imported lazily; the model is loaded
once per process. Tempo comes from a linear fit of beat times (t_k = a + s*k, BPM = 60/s) after
assigning beat indices robustly (missed/extra beats), which avoids single-interval quantization."""
from __future__ import annotations

import threading
from typing import Optional

from .detect import SR, TempoAnalysis, _np, decode_audio, excerpt
from .errors import BpmError

DETECTOR_VERSION = "beatthis-small0-2"
_LOCK = threading.Lock()
_TRACKER = None


def _tracker(checkpoint: str = "small0"):
    global _TRACKER
    with _LOCK:
        if _TRACKER is None:
            try:
                from beat_this.inference import Audio2Beats  # type: ignore
            except ImportError:
                raise BpmError("no_beatthis", "Beat This! backend not installed: pip install 'spotify-bpm[beat]'") from None
            _TRACKER = Audio2Beats(checkpoint_path=checkpoint, device="cpu", dbn=False)
        return _TRACKER


def tempo_from_beats(beats) -> tuple:
    """Return (bpm, cv, n_used) from beat times via a robust linear fit, or (None, None, 0)."""
    np = _np()
    b = np.asarray(sorted(beats), dtype=float)
    if len(b) < 4:
        return None, None, 0
    ioi = np.diff(b)
    med = float(np.median(ioi))
    if med <= 0:
        return None, None, 0
    k = np.round((b - b[0]) / med).astype(int)
    keep = np.concatenate([[True], np.diff(k) > 0])       # drop extra beats that map to the same index
    k, t = k[keep], b[keep]
    if len(t) < 4:
        return None, None, 0
    s, a = np.polyfit(k, t, 1)
    resid = t - (a + s * k)
    good = np.abs(resid) < 0.25 * s
    if good.sum() >= 4 and good.sum() < len(t):
        s, a = np.polyfit(k[good], t[good], 1)
    cv = float(np.std(np.diff(t)) / np.mean(np.diff(t))) if len(t) > 2 else 1.0
    return 60.0 / s, cv, int(good.sum())


def analyze_signal(y, sr: int = SR, scope: str = "file", offset_s: float = 0.0, tracker=None,
                   refine_level: bool = True) -> TempoAnalysis:
    np = _np()
    trk = tracker or _tracker()
    beats, downbeats = trk(np.asarray(y, dtype=np.float32), sr)
    bpm, cv, n = tempo_from_beats(beats)
    dur = len(y) / sr
    if bpm is None:
        return TempoAnalysis(None, "no_rhythm", "low", analysis_scope=scope, offset_s=offset_s, duration_s=dur,
                             detector=DETECTOR_VERSION, selection_reason="fewer than 4 beats found")
    fit = bpm
    if refine_level:
        # The beat grid fixes the metrical level; a comb search on the onset envelope then fixes the
        # precision (beat-index fits drift a few % when beats are missed or doubled).
        from .detect import HOP, onset_envelopes, refine
        env = onset_envelopes(np.asarray(y, dtype=np.float32), sr)[0][0]
        if env.std() > 1e-9:
            bpm = refine(env, sr / HOP, bpm, tol=0.035, steps=281)
    half = len(beats) // 2
    b1, _, _ = tempo_from_beats(beats[:half + 1])
    b2, _, _ = tempo_from_beats(beats[half:])
    variability = bool(b1 and b2 and abs(b1 - b2) / bpm > 0.04)
    conf = "high" if cv < 0.05 and n >= 16 and not variability else "medium" if cv < 0.12 else "low"
    cands = [{"bpm": round(bpm, 2), "relation": "base", "acoustic": None, "prior": None}]
    for r, rel in ((0.5, "half"), (2.0, "double")):
        if 40 <= bpm * r <= 250:
            cands.append({"bpm": round(bpm * r, 2), "relation": rel, "acoustic": None, "prior": None})
    return TempoAnalysis(round(bpm, 2), "", conf, candidates=cands,
                         windows=[None if b1 is None else round(b1, 1), None if b2 is None else round(b2, 1)],
                         consistent=not variability, variability=variability,
                         selection_reason=f"Beat This! beat grid ({n} beats, IOI cv {cv:.3f}, fit {fit:.2f}"
                                          f"{', comb-refined' if refine_level else ''})",
                         analysis_scope=scope, offset_s=offset_s, duration_s=round(dur, 2),
                         detector=DETECTOR_VERSION)


def analyze_file(path: str, seconds: float = 30.0, position: str = "middle", tracker=None) -> TempoAnalysis:
    y = decode_audio(path)
    seg, off = excerpt(y, SR, seconds, position)
    return analyze_signal(seg, SR, scope="file", offset_s=off, tracker=tracker)
