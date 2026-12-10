"""Shared logic for the CLI and the MCP server: load a playlist, resolve BPMs, plan, (optionally) create."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import paths
from .buckets import bucket_index, bucket_label, parse_buckets, parse_range, step_buckets
from .cache import BpmCache
from .errors import BpmError
from .refs import find_by_name, parse_playlist_id
from .resolve import LocalDetector, Resolver, make_rows
from .sources import AcousticBrainz, DeezerMeta, GetSongBPM, ReccoBeats
from .spotify import SpotifyClient

OPS = ("scan", "sort", "group", "split", "filter")


@dataclass
class Options:
    detect: bool = False                 # v1 flag; v2 detects only on --audio-map files
    range: Optional[str] = None          # "80-160"
    getsongbpm_key: Optional[str] = None
    use_cache: bool = True
    workers: int = 2
    reccobeats: bool = True
    acousticbrainz: bool = False
    deezer: bool = False                 # opt-in metadata only (see README: Deezer terms)
    audio_map: Optional[str] = None
    detector: str = "numpy"              # numpy | beatthis
    min_confidence: str = "low"
    desc: bool = False                   # sort: fast -> slow
    drop_unknown: bool = False           # sort/filter: leave tracks without BPM out of the new playlist
    buckets: Optional[str] = None
    step: Optional[float] = None
    include_unknown: bool = False        # split: also create an "unknown BPM" playlist
    min_bpm: Optional[float] = None
    max_bpm: Optional[float] = None
    name: Optional[str] = None           # base name for the new playlist(s)
    public: bool = False
    allow_duplicates: bool = False
    min_tracks: int = 1                  # split: skip buckets smaller than this


@dataclass
class Plan:
    name: str
    description: str
    rows: list = field(default_factory=list)


def getsongbpm_key(explicit: Optional[str] = None) -> Optional[str]:
    return explicit or os.environ.get("GETSONGBPM_API_KEY") or paths.load_config().get("getsongbpm_key") or None


def build_resolver(o: Options) -> Resolver:
    from . import overrides
    from .audiomap import load_audio_map
    if o.detect and not o.audio_map:
        raise BpmError("detect_needs_audio", "--detect no longer downloads Deezer previews (Deezer's developer "
                       "terms forbid it). Give your own audio files with --audio-map FILE instead.")
    if o.min_confidence not in ("low", "medium", "high"):
        raise BpmError("bad_confidence", "--min-confidence must be low, medium or high.")
    providers = []
    if o.reccobeats:
        providers.append(ReccoBeats())
    key = getsongbpm_key(o.getsongbpm_key)
    if key:
        providers.append(GetSongBPM(key))
    if o.acousticbrainz:
        providers.append(AcousticBrainz())
    if o.deezer:
        providers.append(DeezerMeta())
    if o.audio_map:
        providers.append(LocalDetector(load_audio_map(o.audio_map), backend=o.detector, workers=o.workers))
    return Resolver(providers, cache=BpmCache(enabled=o.use_cache), overrides=overrides.load(),
                    min_confidence=o.min_confidence)


def resolve_playlist(client: SpotifyClient, ref: str) -> dict:
    pid = parse_playlist_id(ref)
    if pid:
        return client.playlist_info(pid)
    p = find_by_name(ref, client.playlists())
    return {"id": p["id"], "name": p["name"], "url": p.get("url")}


# ---- ordering / planning ------------------------------------------------------------------
def sort_rows(rows: list, desc: bool = False) -> list:
    """Known tempos ordered slow->fast (or fast->slow with desc); unknown tempos always last.
    Ties keep the original playlist order."""
    known = [r for r in rows if r["bpm"]]
    unknown = [r for r in rows if not r["bpm"]]
    known.sort(key=lambda r: (-r["bpm"] if desc else r["bpm"], r["pos"]))
    return known + unknown


def pick_buckets(rows: list, o: Options) -> list:
    if o.buckets:
        return parse_buckets(o.buckets)
    if o.step:
        return step_buckets([r["bpm"] for r in rows], o.step)
    raise BpmError("need_buckets", "Give --buckets 90-110,110-130,130+ or --step 10.")


def group_rows(rows: list, buckets: list) -> tuple:
    """Return ([(bucket, rows_sorted_slow_to_fast)], unplaced_rows). Unplaced = no BPM or outside all buckets."""
    groups = [[] for _ in buckets]
    unplaced = []
    for r in rows:
        i = bucket_index(r["bpm"], buckets)
        (groups[i] if i is not None else unplaced).append(r)
    out = [(b, sort_rows(g)) for b, g in zip(buckets, groups)]
    return out, unplaced


def make_plans(op: str, src_name: str, rows: list, o: Options) -> list:
    base = o.name or src_name
    note = f"Created by spotify-bpm from '{src_name}'."
    if op == "sort":
        r = sort_rows(rows, o.desc)
        if o.drop_unknown:
            r = [x for x in r if x["bpm"]]
        way = "fast to slow" if o.desc else "slow to fast"
        return [Plan(o.name or f"{base} ({way})", f"{note} Sorted {way} by BPM.", r)]
    if op == "filter":
        lo, hi = o.min_bpm, o.max_bpm
        if lo is None and hi is None:
            raise BpmError("need_range", "Give --min and/or --max.")
        r = [x for x in rows if x["bpm"] and (lo is None or x["bpm"] >= lo) and (hi is None or x["bpm"] <= hi)]
        r = sort_rows(r, o.desc)
        lab = f"{'' if lo is None else f'{lo:g}'}-{'' if hi is None else f'{hi:g}'}"
        return [Plan(o.name or f"{base} ({lab} BPM)", f"{note} Tracks between {lab} BPM.", r)]
    if op in ("group", "split"):
        buckets = pick_buckets(rows, o)
        groups, unplaced = group_rows(rows, buckets)
        if op == "group":
            allr = [r for _, g in groups for r in g] + ([] if o.drop_unknown else unplaced)
            return [Plan(o.name or f"{base} (grouped by BPM)", f"{note} Grouped into " +
                         ", ".join(bucket_label(b) for b in buckets) + " BPM.", allr)]
        plans = [Plan(f"{base} · {bucket_label(b)} BPM", f"{note} {bucket_label(b)} BPM.", g)
                 for b, g in groups if len(g) >= max(1, o.min_tracks)]
        if o.include_unknown and unplaced:
            plans.append(Plan(f"{base} · unknown BPM", f"{note} No BPM found.", unplaced))
        return plans
    raise BpmError("bad_op", f"Unknown operation {op!r}.")


def coverage(rows: list) -> dict:
    by: dict = {}
    for r in rows:
        k = r["source"] or "none"
        by[k] = by.get(k, 0) + 1
    conf: dict = {}
    reasons: dict = {}
    for r in rows:
        if r["bpm"]:
            conf[r["confidence"]] = conf.get(r["confidence"], 0) + 1
        else:
            for part in (r.get("reason") or "unknown").split("; "):
                code = part.split(":")[-1]
                reasons[code] = reasons.get(code, 0) + 1
    return {"total": len(rows), "with_bpm": sum(1 for r in rows if r["bpm"]),
            "without_bpm": sum(1 for r in rows if not r["bpm"]),
            "from_cache": sum(1 for r in rows if r["cached"] and r["bpm"]), "by_source": by,
            "by_confidence": conf, "unknown_reasons": reasons}


# ---- applying (NEW playlists only) ------------------------------------------------------------
def apply_plans(client: SpotifyClient, plans: list, o: Options) -> list:
    existing = {(p.get("name") or "").lower() for p in client.playlists() if p.get("owner") == client.me().get("id")}
    if not o.allow_duplicates:
        dup = [p.name for p in plans if p.name.lower() in existing]
        if dup:
            raise BpmError("duplicate_name", "A playlist already exists named: " + "; ".join(repr(d) for d in dup) +
                           ". Pass --name to choose another name, or --allow-duplicates.")
    created = []
    for p in plans:
        if not p.rows:
            continue
        new = client.create_playlist(p.name, p.description[:300], o.public)
        client.add_to_new_playlist(new["id"], [r["uri"] for r in p.rows])
        created.append({"name": p.name, "tracks": len(p.rows), "url": new.get("url"), "id": new["id"]})
    return created


# ---- one entry point for CLI + MCP -----------------------------------------------------------
def execute(op: str, ref: str, o: Options, apply: bool = False, client: Optional[SpotifyClient] = None,
            progress: Optional[Callable[[int, int], None]] = None, resolver: Optional[Resolver] = None) -> dict:
    if op not in OPS:
        raise BpmError("bad_op", f"Unknown operation {op!r}.")
    client = client or SpotifyClient()
    rng = parse_range(o.range) if o.range else None
    info = resolve_playlist(client, ref)
    tracks, skipped = client.playlist_tracks(info["id"])
    res = resolver or build_resolver(o)
    rows = make_rows(tracks, res.resolve_many(tracks, progress), rng)
    out = {"playlist": info, "skipped": skipped, "coverage": coverage(rows), "rows": rows,
           "range": o.range, "applied": False, "plans": [], "created": []}
    if op == "scan":
        return out
    plans = make_plans(op, info["name"], rows, o)
    out["plans"] = [{"name": p.name, "description": p.description, "tracks": len(p.rows), "rows": p.rows} for p in plans]
    if apply:
        out["created"] = apply_plans(client, plans, o)
        out["applied"] = True
    return out
