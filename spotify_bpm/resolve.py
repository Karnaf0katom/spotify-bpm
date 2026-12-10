"""BPM resolution chain (v2).

Order: locked user overrides > cache > ReccoBeats > GetSongBPM (key) > MusicBrainz/AcousticBrainz
(opt-in) > Deezer metadata (opt-in, never cached) > local detection of *your own* audio (--audio-map)
> unlocked overrides. The first evidence meeting --min-confidence wins; every source's evidence and
failure reason is kept for --explain and the CSV/JSON exports."""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import evidence as ev
from .buckets import fold_bpm
from .cache import BpmCache
from .evidence import Evidence
from .matching import cache_key
from .sources import Provider


@dataclass
class TrackResult:
    chosen: Optional[Evidence] = None
    evidence: list = field(default_factory=list)
    note: str = ""

    @property
    def reasons(self) -> str:
        return "; ".join(f"{e.source}:{e.reason}" for e in self.evidence if not e.ok and e.reason)

    @property
    def best_rejected(self) -> Optional[Evidence]:
        ok = [e for e in self.evidence if e.ok and e is not self.chosen]
        return max(ok, key=lambda e: ev.CONF_ORDER.get(e.confidence, 0)) if ok else None


class LocalDetector(Provider):
    """Detection on audio files the user mapped to Spotify IDs (--audio-map)."""

    def __init__(self, audio_map: dict, backend: str = "numpy", seconds: float = 30.0, workers: int = 2,
                 analyzer: Optional[Callable] = None):
        self.audio_map = audio_map
        self.backend = backend
        self.seconds = seconds
        self.workers = max(1, workers)
        if backend == "beatthis":
            from . import beatthis
            self.name, self.version = "beatthis", beatthis.DETECTOR_VERSION
            self._analyze = analyzer or (lambda p: beatthis.analyze_file(p, seconds))
        else:
            from . import detect
            self.name, self.version = "detect", detect.DETECTOR_VERSION
            self._analyze = analyzer or (lambda p: detect.analyze_file(p, seconds))
        from .detect import CONFIG
        self._cfg = f"{CONFIG}:{seconds:g}s"
        self._hash: dict = {}

    def config_for(self, t) -> str:
        p = self.audio_map.get(t.id)
        if not p or not os.path.exists(p):
            return "missing"
        if p not in self._hash:
            from .detect import file_hash
            self._hash[p] = file_hash(p)
        return f"{self._cfg}:{self._hash[p]}"

    def lookup_many(self, tracks: list) -> dict:
        def one(t):
            p = self.audio_map.get(t.id)
            if not p or not os.path.exists(p):
                return t.id, ev.fail(self.name, ev.NO_AUDIO, "no mapped audio file" if not p else f"missing file {p}",
                                     self.version, cacheable=False)
            try:
                a = self._analyze(p)
            except Exception as e:  # noqa: BLE001
                code = getattr(e, "code", "")
                return t.id, ev.fail(self.name, ev.DECODE_FAILED if code in ("decode_failed", "too_short") else ev.ERROR,
                                     str(e), self.version, cacheable=False)
            e = Evidence(self.name, bpm=a.bpm, reason=a.reason or ("" if a.bpm else ev.NO_RHYTHM),
                         confidence=a.confidence, match="user-mapped audio file",
                         matched={"file": os.path.basename(p), "offset_s": a.offset_s, "duration_s": a.duration_s,
                                  "windows": a.windows},
                         candidates=a.candidates, selection_reason=a.selection_reason,
                         analysis_scope=a.analysis_scope, variability=a.variability, version=self.version,
                         config=self.config_for(t))
            return t.id, e
        with ThreadPoolExecutor(self.workers) as ex:
            return dict(ex.map(one, tracks))


class Resolver:
    def __init__(self, providers: Optional[list] = None, cache: Optional[BpmCache] = None,
                 overrides: Optional[dict] = None, min_confidence: str = "low"):
        self.providers = providers or []
        self.cache = cache or BpmCache(enabled=False)
        self.overrides = overrides or {}
        self.min_conf = min_confidence

    def resolve_many(self, tracks: list, progress: Optional[Callable[[int, int], None]] = None) -> list:
        results = [TrackResult() for _ in tracks]
        keys = [cache_key(t.isrc, t.artist, t.title, t.id) for t in tracks]
        pending = []
        for i, t in enumerate(tracks):
            ov = self.overrides.get(t.id)
            if ov and ov.get("locked"):
                e = Evidence("override", bpm=float(ov["bpm"]), confidence="high", match="locked user override",
                             analysis_scope="user", detail=ov.get("note", ""), cacheable=False)
                results[i].chosen = e
                results[i].evidence.append(e)
            else:
                pending.append(i)
        total = len(tracks)
        for prov in self.providers:
            if not pending:
                break
            todo = []
            for i in pending:
                cfg = prov.config_for(tracks[i]) if hasattr(prov, "config_for") else ""
                c = self.cache.get(keys[i], prov.name, prov.version, cfg) if prov.cacheable else None
                if c is not None:
                    results[i].evidence.append(c)
                else:
                    todo.append(i)
            if todo:
                uniq = {}
                for i in todo:
                    uniq.setdefault(tracks[i].id, tracks[i])
                fresh = prov.lookup_many(list(uniq.values()))
                for i in todo:
                    e = fresh.get(tracks[i].id) or ev.fail(prov.name, ev.ERROR, "no result", prov.version)
                    if prov.cacheable:
                        self.cache.put(keys[i], e)
                    results[i].evidence.append(Evidence(**{**e.__dict__}))
            still = []
            for i in pending:
                last = results[i].evidence[-1] if results[i].evidence else None
                if last is not None and last.source == prov.name and last.meets(self.min_conf):
                    results[i].chosen = last
                else:
                    still.append(i)
            pending = still
            if progress:
                progress(total - len(pending), total)
        for i in pending:
            t = tracks[i]
            ov = self.overrides.get(t.id)
            if ov:
                e = Evidence("override", bpm=float(ov["bpm"]), confidence="medium", match="unlocked user override",
                             analysis_scope="user", cacheable=False)
                results[i].chosen = e
                results[i].evidence.append(e)
            elif any(e.ok for e in results[i].evidence):
                results[i].evidence.append(ev.fail("filter", ev.LOW_CONFIDENCE, f"below --min-confidence {self.min_conf}"))
        self.cache.save()
        return results


def _alts(e: Optional[Evidence]) -> str:
    if not e or not e.candidates:
        return ""
    vals = [c for c in e.candidates if c.get("bpm") and abs(c["bpm"] - (e.bpm or 0)) / max(e.bpm or 1, 1) > 0.04]
    return " / ".join(f"{c['bpm']:g}" + (f" ({c['relation']})" if c.get("relation") else "") for c in vals[:4])


def make_rows(tracks: list, results: list, rng: Optional[tuple] = None) -> list:
    rows = []
    for t, r in zip(tracks, results):
        e = r.chosen
        raw = e.bpm if e else None
        bpm = fold_bpm(raw, *rng) if (rng and raw) else raw
        factor = round(bpm / raw, 3) if raw and bpm else None
        rows.append({
            "pos": t.position, "uri": t.uri, "title": t.title, "artist": t.artist, "album": t.album,
            "isrc": t.isrc or "", "bpm": round(bpm, 2) if bpm else None, "bpm_raw": raw,
            "fold_factor": factor, "source": e.source if e else "", "confidence": e.confidence if e else "",
            "cached": bool(e and e.cached), "reason": (e.reason if e else r.reasons) or "",
            "match": e.match if e else "", "alternatives": _alts(e),
            "selection_reason": e.selection_reason if e else "", "analysis_scope": e.analysis_scope if e else "",
            "variability": bool(e and e.variability),
            "evidence": [x.to_dict() for x in r.evidence],
        })
    return rows


def now() -> float:  # pragma: no cover - trivial
    return time.time()
