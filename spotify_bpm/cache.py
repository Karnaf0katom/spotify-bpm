"""Versioned evidence cache (schema 2), thread-safe JSON.

Layout: {"schema": 2, "entries": {recording_key: {source: evidence_dict}}}

* Each source keeps its own record, so an old detection never hides a newer catalogue value
  and vice versa.
* A record is valid only while its ``version`` (provider/detector version) and ``config``
  (e.g. detector configuration + audio hash) match what would be computed now - so improving the
  detector automatically makes old detections eligible for re-analysis.
* Failures are cached briefly (14 days); transient failures (rate limits, network) never.
* The schema-1 file (bpm-cache.json) is ignored: its values came from sources v2 no longer uses.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from . import paths
from .evidence import TRANSIENT, Evidence

SCHEMA = 2
POSITIVE_TTL_S = 180 * 86400
NEGATIVE_TTL_S = 14 * 86400


class BpmCache:
    def __init__(self, path: Optional[Path] = None, enabled: bool = True, now=time.time):
        self.path = Path(path) if path else paths.cache_dir() / "bpm-cache-v2.json"
        self.enabled = enabled
        self.now = now
        self._lock = threading.Lock()
        self._dirty = False
        data = paths.read_json(self.path) if enabled else None
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            data = {"schema": SCHEMA, "entries": {}}
        self.data = data

    def get(self, key: str, source: str, version: str, config: str = "") -> Optional[Evidence]:
        if not self.enabled:
            return None
        with self._lock:
            rec = (self.data["entries"].get(key) or {}).get(source)
        if not rec or rec.get("version") != version or (config and rec.get("config") != config):
            return None
        age = self.now() - rec.get("ts", 0)
        ok = rec.get("bpm") is not None
        if (ok and source not in ("detect", "beatthis") and age > POSITIVE_TTL_S) or (not ok and age > NEGATIVE_TTL_S):
            return None
        e = Evidence.from_dict(rec)
        e.cached = True
        return e

    def put(self, key: str, e: Evidence) -> None:
        if not self.enabled or not e.cacheable or (not e.ok and e.reason in TRANSIENT):
            return
        with self._lock:
            ent = self.data["entries"].setdefault(key, {})
            old = ent.get(e.source)
            if not e.ok and old and old.get("bpm") is not None and old.get("version") == e.version:
                return  # never replace a good current value with a miss
            ent[e.source] = e.to_dict()
            self._dirty = True

    def all_for(self, key: str) -> dict:
        with self._lock:
            return dict(self.data["entries"].get(key) or {})

    def save(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if not self._dirty:
                return
            paths.write_json(self.path, self.data)
            self._dirty = False

    def stats(self) -> dict:
        with self._lock:
            ents = self.data["entries"]
            by: dict = {}
            for rec in ents.values():
                for src, r in rec.items():
                    k = src + (":ok" if r.get("bpm") is not None else ":miss")
                    by[k] = by.get(k, 0) + 1
            return {"schema": SCHEMA, "recordings": len(ents), "records": by, "path": str(self.path)}

    def clear(self) -> None:
        with self._lock:
            self.data = {"schema": SCHEMA, "entries": {}}
            self._dirty = True
        self.save()
