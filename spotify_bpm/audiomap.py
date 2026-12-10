"""--audio-map: map Spotify track IDs to audio files you own (CSV or JSON).

CSV: header with ``spotify_id`` (or ``track``/``uri``/``url``) and ``path`` columns.
JSON: {"<spotify id or url>": "/path/to/file.flac", ...} or a list of {"spotify_id":..,"path":..}.
Relative paths are resolved against the map file's directory."""
from __future__ import annotations

import csv
import json
import os

from .errors import BpmError
from .overrides import parse_track_id


def load_audio_map(path: str) -> dict:
    base = os.path.dirname(os.path.abspath(path))
    if not os.path.exists(path):
        raise BpmError("no_audio_map", f"Audio map not found: {path}")
    pairs = []
    if path.lower().endswith(".json"):
        d = json.load(open(path, encoding="utf-8"))
        if isinstance(d, dict):
            pairs = list(d.items())
        elif isinstance(d, list):
            pairs = [(r.get("spotify_id") or r.get("track") or r.get("uri"), r.get("path")) for r in d]
    else:
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                k = r.get("spotify_id") or r.get("track") or r.get("uri") or r.get("url")
                pairs.append((k, r.get("path") or r.get("file")))
    out = {}
    for k, p in pairs:
        if not k or not p:
            continue
        p = os.path.expanduser(p)
        out[parse_track_id(k)] = p if os.path.isabs(p) else os.path.join(base, p)
    return out
