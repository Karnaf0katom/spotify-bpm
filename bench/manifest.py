"""Benchmark manifest format (CSV, one row per excerpt):

    id,path,bpm,genre,tags,offset_s,duration_s,dataset,license

* ``bpm``      reference tempo at the annotated beat level (no folding).
* ``path``     audio file (relative to the manifest). Audio is never committed to the repo.
* ``tags``     ';'-separated conditions, e.g. "live_drums;swing;half_time".
* ``offset_s`` / ``duration_s`` the exact excerpt that is evaluated (e.g. 0 / 30).
"""
from __future__ import annotations

import csv
import os

FIELDS = ["id", "path", "bpm", "genre", "tags", "offset_s", "duration_s", "dataset", "license"]


def read(path: str) -> list:
    base = os.path.dirname(os.path.abspath(path))
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r["bpm"] = float(r["bpm"])
            r["offset_s"] = float(r.get("offset_s") or 0)
            r["duration_s"] = float(r.get("duration_s") or 30)
            p = r["path"]
            r["path"] = p if os.path.isabs(p) else os.path.join(base, p)
            out.append(r)
    return out


def write(path: str, rows: list) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
