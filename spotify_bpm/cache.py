"""Tiny JSON cache for resolved tempos (thread-safe). Keys are ISRCs or normalized artist|title."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from . import paths

NEGATIVE_TTL_S = 14 * 86400


class BpmCache:
    def __init__(self, path: Optional[Path] = None, enabled: bool = True):
        self.path = Path(path) if path else paths.cache_file()
        self.enabled = enabled
        self._lock = threading.Lock()
        self._dirty = False
        data = paths.read_json(self.path) if enabled else None
        self.data: dict = data if isinstance(data, dict) else {}

    def get(self, key: str) -> Optional[dict]:
        with self._lock:
            e = self.data.get(key)
            return dict(e) if e else None

    def put(self, key: str, bpm: Optional[float], source: Optional[str], tried: list) -> None:
        with self._lock:
            old = self.data.get(key) or {}
            if bpm is None and old.get("bpm"):
                return  # never replace a good value with a miss
            self.data[key] = {"bpm": bpm, "source": source, "tried": sorted(set(tried)),
                              "ts": int(time.time())}
            self._dirty = True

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
            hit = sum(1 for e in self.data.values() if e.get("bpm"))
            return {"entries": len(self.data), "with_bpm": hit, "path": str(self.path)}

    def clear(self) -> None:
        with self._lock:
            self.data = {}
            self._dirty = True
        self.save()
