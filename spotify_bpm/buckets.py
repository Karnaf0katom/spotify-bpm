"""Tempo bucketing and half/double-time normalization."""
from __future__ import annotations

import math
from typing import Iterable, Optional

from .errors import BpmError

Bucket = tuple  # (lo, hi_or_None)  -> half-open [lo, hi); hi None = open ended


def parse_range(text: str) -> tuple:
    """'80-160' -> (80.0, 160.0)."""
    try:
        lo, hi = (float(x) for x in text.replace(" ", "").split("-", 1))
    except ValueError:
        raise BpmError("bad_range", f"Bad range {text!r}; use e.g. 80-160.") from None
    if not (0 < lo < hi):
        raise BpmError("bad_range", f"Bad range {text!r}; need 0 < low < high.")
    return lo, hi


def fold_bpm(bpm: Optional[float], lo: float, hi: float) -> Optional[float]:
    """Fold half/double tempo into [lo, hi] by repeatedly doubling/halving.

    If no octave lands inside the range (range narrower than 2x), the value is unchanged.
    """
    if bpm is None or bpm <= 0:
        return bpm
    b = float(bpm)
    for _ in range(8):
        if b < lo:
            b *= 2
        elif b > hi:
            b /= 2
        else:
            return round(b, 2)
    return float(bpm)


def parse_buckets(spec: str) -> list:
    """'90-110,110-130,130+' -> [(90,110),(110,130),(130,None)]. '-90' means below 90.

    Buckets are half-open [lo, hi). Overlaps are rejected.
    """
    out = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        try:
            if part.endswith(("+", "-")) and part[:-1].replace(".", "", 1).isdigit():
                out.append((float(part[:-1]), None))
            elif part.startswith("-") and part[1:].replace(".", "", 1).isdigit():
                out.append((0.0, float(part[1:])))
            else:
                lo, hi = part.split("-", 1)
                lo, hi = float(lo), float(hi)
                if hi <= lo:
                    raise ValueError
                out.append((lo, hi))
        except ValueError:
            raise BpmError("bad_buckets", f"Bad bucket {part!r}; use e.g. 90-110,110-130,130+.") from None
    if not out:
        raise BpmError("bad_buckets", "No buckets given.")
    out.sort(key=lambda b: b[0])
    for a, b in zip(out, out[1:]):
        if a[1] is None or a[1] > b[0]:
            raise BpmError("bad_buckets", f"Buckets overlap: {bucket_label(a)} and {bucket_label(b)}.")
    return out


def step_buckets(bpms: Iterable[float], step: float) -> list:
    """Aligned buckets of width ``step`` covering all given tempos."""
    vals = [b for b in bpms if b]
    if step <= 0:
        raise BpmError("bad_step", "--step must be > 0.")
    if not vals:
        return []
    lo = math.floor(min(vals) / step) * step
    hi = math.floor(max(vals) / step) * step + step
    out, x = [], lo
    while x < hi:
        out.append((float(x), float(x + step)))
        x += step
    return out


def _n(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def bucket_label(b) -> str:
    lo, hi = b
    return f"{_n(lo)}+" if hi is None else f"{_n(lo)}-{_n(hi)}"


def bucket_index(bpm: Optional[float], buckets: list) -> Optional[int]:
    if bpm is None:
        return None
    for i, (lo, hi) in enumerate(buckets):
        if bpm >= lo and (hi is None or bpm < hi):
            return i
    return None
