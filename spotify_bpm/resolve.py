"""BPM resolution: cache -> Deezer (ISRC, then artist+title) -> GetSongBPM (optional) -> local detection (optional)."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Optional

from .buckets import fold_bpm
from .cache import NEGATIVE_TTL_S, BpmCache
from .matching import cache_key
from .sources import Deezer, GetSongBPM


@dataclass
class BpmResult:
    bpm: Optional[float] = None      # raw value as found (before --range folding)
    source: Optional[str] = None     # deezer | getsongbpm | detect | None
    cached: bool = False
    note: str = ""


class Resolver:
    def __init__(self, cache: Optional[BpmCache] = None, deezer: Optional[Deezer] = None,
                 getsongbpm: Optional[GetSongBPM] = None, detect: bool = False,
                 detector: Optional[Callable[[bytes], Optional[float]]] = None,
                 downloader: Optional[Callable[[str], bytes]] = None,
                 workers: int = 4, now: Callable[[], float] = time.time):
        self.cache = cache or BpmCache(enabled=False)
        self.deezer = deezer or Deezer()
        self.gsb = getsongbpm
        self.detect = detect
        self.detector = detector
        self.downloader = downloader
        self.workers = max(1, workers)
        self.now = now

    # ---- single track
    def _deezer_track(self, t) -> Optional[dict]:
        found = None
        if t.isrc:
            found = self.deezer.by_isrc(t.isrc)
            if found and self.deezer.bpm_of(found):
                return found
        dur = (t.duration_ms or 0) / 1000 or None
        alt = self.deezer.search(t.artist, t.title, t.artists, dur) if t.title else None
        if alt and (not found or self.deezer.bpm_of(alt)):
            return alt
        return found or alt

    def resolve(self, t) -> BpmResult:
        key = cache_key(t.isrc, t.artist, t.title)
        entry = self.cache.get(key) if self.cache.enabled else None
        tried: set = set()
        if entry:
            if entry.get("bpm"):
                return BpmResult(entry["bpm"], entry.get("source"), True)
            if self.now() - entry.get("ts", 0) < NEGATIVE_TTL_S:
                tried = set(entry.get("tried") or [])
        dz = None
        bpm, source = None, None
        errors = []
        if "deezer" not in tried:
            try:
                dz = self._deezer_track(t)
                bpm = Deezer.bpm_of(dz)
                source = "deezer" if bpm else None
                tried.add("deezer")
            except Exception as e:  # network trouble must not abort the whole scan
                errors.append(f"deezer: {e}")
        if bpm is None and self.gsb and "getsongbpm" not in tried:
            try:
                bpm = self.gsb.lookup(t.artist, t.title, t.artists)
                source = "getsongbpm" if bpm else None
                tried.add("getsongbpm")
            except Exception as e:
                errors.append(f"getsongbpm: {e}")
        if bpm is None and self.detect and "detect" not in tried:
            try:
                if dz is None:
                    dz = self._deezer_track(t)
                prev = (dz or {}).get("preview")
                if prev:
                    data = (self.downloader or self.deezer.http.get_bytes)(prev)
                    if self.detector is None:
                        from .detect import detect_from_bytes
                        bpm = detect_from_bytes(data)
                    else:
                        bpm = self.detector(data)
                    source = "detect" if bpm else None
                    tried.add("detect")
                else:
                    errors.append("no preview available")
            except Exception as e:
                errors.append(f"detect: {e}")
        if not errors or bpm:
            self.cache.put(key, bpm, source, list(tried))
        return BpmResult(bpm, source, False, "; ".join(errors))

    # ---- many tracks
    def resolve_many(self, tracks: list, progress: Optional[Callable[[int, int], None]] = None) -> list:
        results: list = [None] * len(tracks)
        done = [0]

        def work(i):
            results[i] = self.resolve(tracks[i])
            done[0] += 1
            if progress:
                progress(done[0], len(tracks))
            if done[0] % 25 == 0:
                self.cache.save()

        if self.workers == 1:
            for i in range(len(tracks)):
                work(i)
        else:
            with ThreadPoolExecutor(self.workers) as ex:
                list(ex.map(work, range(len(tracks))))
        self.cache.save()
        return results


def make_rows(tracks: list, results: list, rng: Optional[tuple] = None) -> list:
    """Combine tracks and BPM results into plain dict rows (the unit all commands work on)."""
    rows = []
    for t, r in zip(tracks, results):
        raw = r.bpm
        bpm = fold_bpm(raw, *rng) if rng else raw
        rows.append({"pos": t.position, "uri": t.uri, "title": t.title, "artist": t.artist, "album": t.album,
                     "isrc": t.isrc or "", "bpm": bpm, "bpm_raw": raw, "source": r.source or "",
                     "cached": r.cached})
    return rows
