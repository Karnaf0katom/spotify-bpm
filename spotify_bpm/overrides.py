"""User BPM corrections, keyed by exact Spotify track ID (one recording). Stored in the config dir.

locked=True  -> always wins over every other source and survives every future scan.
locked=False -> used only when no other source produced a BPM."""
from __future__ import annotations

import re
import threading
import time
from typing import Optional

from . import paths
from .errors import BpmError

_LOCK = threading.Lock()


def overrides_file():
    return paths.config_dir() / "overrides.json"


def parse_track_id(ref: str) -> str:
    s = (ref or "").strip()
    m = re.search(r"track[/:]([A-Za-z0-9]{22})", s) or re.fullmatch(r"([A-Za-z0-9]{22})", s)
    if not m:
        raise BpmError("bad_track", f"Not a Spotify track URL/URI/ID: {ref!r}")
    return m.group(1)


def load() -> dict:
    d = paths.read_json(overrides_file())
    return d if isinstance(d, dict) else {}


def set_override(track_ref: str, bpm: float, locked: bool, note: str = "", title: str = "") -> dict:
    if not (20 <= bpm <= 400):
        raise BpmError("bad_bpm", "BPM must be between 20 and 400.")
    tid = parse_track_id(track_ref)
    with _LOCK:
        d = load()
        d[tid] = {"bpm": round(float(bpm), 2), "locked": bool(locked), "note": note, "title": title,
                  "ts": int(time.time())}
        paths.write_secret_json(overrides_file(), d)
    return {"track_id": tid, **d[tid]}


def clear_override(track_ref: str) -> bool:
    tid = parse_track_id(track_ref)
    with _LOCK:
        d = load()
        found = d.pop(tid, None) is not None
        paths.write_secret_json(overrides_file(), d)
    return found


def get(track_id: str, table: Optional[dict] = None) -> Optional[dict]:
    return (table if table is not None else load()).get(track_id)
