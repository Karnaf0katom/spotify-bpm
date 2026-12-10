"""Evidence records: one per (recording, source). Successful lookups and failures both carry
structured information so they can be cached, explained and exported."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Optional

# failure reason codes
NO_MATCH = "no_match"            # provider has no matching recording
NO_BPM = "no_bpm"                # provider found the recording but has no tempo
AMBIGUOUS = "ambiguous_match"    # several plausible recordings that disagree
IDENTITY = "identity_mismatch"   # provider returned a different recording
RATE_LIMITED = "rate_limited"
NETWORK = "network"
NO_AUDIO = "no_audio"            # no authorized audio for local detection
DECODE_FAILED = "decode_failed"
METRICAL = "metrical_ambiguity"  # detector cannot decide between e.g. 85 and 170
NO_RHYTHM = "no_rhythm"          # detector found no clear periodicity
LOW_CONFIDENCE = "low_confidence"
ERROR = "error"

TRANSIENT = {RATE_LIMITED, NETWORK, ERROR}
CONF_ORDER = {"low": 0, "medium": 1, "high": 2}


@dataclass
class Evidence:
    source: str
    bpm: Optional[float] = None
    reason: str = ""                       # failure code when bpm is None
    confidence: str = "medium"             # low | medium | high
    match: str = ""                        # why we think this is the same recording
    matched: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)   # alternative tempi [{bpm, score, level}]
    selection_reason: str = ""
    analysis_scope: str = "catalog"        # catalog | preview | file | user
    variability: bool = False
    version: str = ""                      # provider / detector version (cache validity)
    config: str = ""                       # detector configuration / audio hash
    detail: str = ""
    ts: int = field(default_factory=lambda: int(time.time()))
    cached: bool = False
    cacheable: bool = True

    @property
    def ok(self) -> bool:
        return self.bpm is not None and self.bpm > 0

    def meets(self, min_conf: str) -> bool:
        return self.ok and CONF_ORDER.get(self.confidence, 0) >= CONF_ORDER.get(min_conf, 0)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("cached", None)
        d.pop("cacheable", None)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Evidence":
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d and k not in ("cached", "cacheable")}
        return cls(**known)


def fail(source: str, reason: str, detail: str = "", version: str = "", cacheable: bool = True) -> Evidence:
    return Evidence(source=source, bpm=None, reason=reason, confidence="low", detail=detail, version=version,
                    cacheable=cacheable and reason not in TRANSIENT)
