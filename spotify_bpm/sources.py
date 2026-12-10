"""Catalogue BPM providers. Each returns Evidence (identity + tempo), never a bare float.

* ReccoBeats   - default. Free, no key (https://reccobeats.com/docs/documentation/terms-of-service).
                 Batched by exact Spotify track ID; responses mapped by returned id, ISRC validated.
* GetSongBPM   - optional, needs a free key + backlink (https://getsongbpm.com/api). <=3000 req/h.
* AcousticBrainz via MusicBrainz - optional, CC0 data, historical (collection stopped 2022). 1 req/s.
* Deezer metadata - optional and OFF by default (see README: Deezer developer terms). Never cached.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from . import evidence as ev
from .errors import BpmError
from .evidence import Evidence
from .http import Http, HttpError
from .matching import Candidate, parse_title, rank_candidates, score_candidate

RECCOBEATS = "https://api.reccobeats.com/v1"
GETSONGBPM = "https://api.getsong.co"
MUSICBRAINZ = "https://musicbrainz.org/ws/2"
ACOUSTICBRAINZ = "https://acousticbrainz.org/api/v1"
DEEZER = "https://api.deezer.com"


def _positive(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _http_fail(source: str, e: Exception, version: str = "") -> Evidence:
    if isinstance(e, HttpError) and e.status == 429:
        return ev.fail(source, ev.RATE_LIMITED, str(e), version)
    if isinstance(e, HttpError) and e.status == 404:
        return ev.fail(source, ev.NO_MATCH, str(e), version)
    if isinstance(e, BpmError) and e.code == "network":
        return ev.fail(source, ev.NETWORK, str(e), version)
    return ev.fail(source, ev.ERROR, str(e), version)


def _spotify_id_from_href(href: str) -> Optional[str]:
    m = re.search(r"track[/:]([A-Za-z0-9]{22})", href or "")
    return m.group(1) if m else None


class Provider:
    name = "provider"
    version = "1"
    cacheable = True

    def lookup_many(self, tracks: list) -> dict:     # -> {track.id: Evidence}
        raise NotImplementedError


class ReccoBeats(Provider):
    name = "reccobeats"
    version = "rb-1"
    BATCH = 40

    def __init__(self, http: Optional[Http] = None, batch: int = 40):
        self.http = http or Http(min_interval=0.25, retries=3)
        self.batch = max(1, min(batch, self.BATCH))

    def _get(self, path: str, ids: list) -> list:
        d = self.http.get_json(RECCOBEATS + path, params={"ids": ",".join(ids)})
        return (d or {}).get("content") or []

    def lookup_many(self, tracks: list) -> dict:
        out: dict = {}
        by_id = {t.id: t for t in tracks if t.id}
        ids = list(by_id)
        for i in range(0, len(ids), self.batch):
            chunk = ids[i:i + self.batch]
            try:
                feats = self._get("/audio-features", chunk)
            except Exception as e:  # noqa: BLE001
                for sid in chunk:
                    out[sid] = _http_fail(self.name, e, self.version)
                continue
            seen = set()
            for f in feats:
                sid = _spotify_id_from_href(f.get("href", ""))
                if sid not in by_id or sid in seen:
                    continue                      # map by returned id, never by position
                seen.add(sid)
                t = by_id[sid]
                if t.isrc and f.get("isrc") and t.isrc.upper() != str(f["isrc"]).upper():
                    out[sid] = ev.fail(self.name, ev.IDENTITY, f"ISRC {f.get('isrc')} != {t.isrc}", self.version)
                    continue
                bpm = _positive(f.get("tempo"))
                if bpm is None:
                    out[sid] = ev.fail(self.name, ev.NO_BPM, "no tempo", self.version)
                    continue
                out[sid] = Evidence(self.name, bpm=round(bpm, 2), confidence="medium",
                                    match="exact Spotify ID" + (" + ISRC" if t.isrc and f.get("isrc") else ""),
                                    matched={"id": f.get("id"), "isrc": f.get("isrc"), "href": f.get("href")},
                                    version=self.version)
            missing = [sid for sid in chunk if sid not in out]
            if missing:
                # distinguish "unknown recording" from "known recording without tempo"
                known = set()
                try:
                    for tr in self._get("/track", missing):
                        sid = _spotify_id_from_href(tr.get("href", ""))
                        if sid:
                            known.add(sid)
                except Exception:  # noqa: BLE001
                    pass
                for sid in missing:
                    out[sid] = ev.fail(self.name, ev.NO_BPM if sid in known else ev.NO_MATCH,
                                       "recording known, no audio features" if sid in known else "not in ReccoBeats",
                                       self.version)
        return out


class _PerTrack(Provider):
    workers = 2

    def lookup(self, t) -> Evidence:
        raise NotImplementedError

    def lookup_many(self, tracks: list) -> dict:
        def one(t):
            try:
                return t.id, self.lookup(t)
            except Exception as e:  # noqa: BLE001  never abort the whole scan
                return t.id, _http_fail(self.name, e, self.version)
        with ThreadPoolExecutor(self.workers) as ex:
            return dict(ex.map(one, tracks))


class GetSongBPM(_PerTrack):
    """Needs a free API key from https://getsongbpm.com/api - they require a backlink to getsongbpm.com."""
    name = "getsongbpm"
    version = "gsb-2"
    workers = 1

    def __init__(self, api_key: str, http: Optional[Http] = None):
        self.key = api_key
        # documented limit 3000 requests/hour -> 1.25 s spacing (2880/h) across all workers
        self.http = http or Http(min_interval=1.25, retries=3, max_retry_after=120)

    def lookup(self, t) -> Evidence:
        first = t.artist.split(",")[0].strip()
        base = parse_title(t.title).base or t.title
        try:
            d = self.http.get_json(GETSONGBPM + "/search/", params={
                "api_key": self.key, "type": "both", "lookup": f"song:{base} artist:{first}"})
        except HttpError as e:
            if e.status in (401, 403):
                raise BpmError("getsongbpm_auth", "GetSongBPM rejected the API key.") from None
            raise
        res = (d or {}).get("search")
        if not isinstance(res, list) or not res:
            return ev.fail(self.name, ev.NO_MATCH, "", self.version)
        cands = []
        for r in res:
            dur = r.get("duration") or (r.get("song") or {}).get("duration")
            cands.append(Candidate(title=r.get("song_title") or r.get("title") or "",
                                   artist=(r.get("artist") or {}).get("name", ""),
                                   duration_s=_positive(dur), ref=r.get("song_uri") or r.get("uri") or r.get("id"),
                                   bpm=_positive(r.get("tempo")), raw=r))
        best, evid, status = rank_candidates(t, cands)
        if status == "ambiguous":
            return ev.fail(self.name, ev.AMBIGUOUS, "several recordings match with different tempi", self.version)
        if best is None:
            return ev.fail(self.name, ev.NO_MATCH, "", self.version)
        if not best.bpm:
            return ev.fail(self.name, ev.NO_BPM, "", self.version)
        conf = "medium" if "duration unknown" not in evid.reasons else "low"
        return Evidence(self.name, bpm=best.bpm, confidence=conf, match=", ".join(evid.reasons),
                        matched={"title": best.title, "artist": best.artist, "ref": best.ref},
                        version=self.version)


class AcousticBrainz(_PerTrack):
    """MusicBrainz (ISRC -> recording MBIDs) then AcousticBrainz rhythm.bpm. Data CC0; machine estimates
    (Essentia); collection stopped in 2022. MusicBrainz allows 1 request/second with a real User-Agent."""
    name = "acousticbrainz"
    version = "ab-1"
    workers = 1

    def __init__(self, mb_http: Optional[Http] = None, ab_http: Optional[Http] = None):
        self.mb = mb_http or Http(min_interval=1.1, retries=2)
        self.ab = ab_http or Http(min_interval=0.5, retries=2)

    def lookup(self, t) -> Evidence:
        if not t.isrc:
            return ev.fail(self.name, ev.NO_MATCH, "needs an ISRC", self.version)
        d = self.mb.get_json(f"{MUSICBRAINZ}/isrc/{t.isrc}", params={"inc": "artist-credits", "fmt": "json"})
        recs = (d or {}).get("recordings") or []
        cands = []
        for r in recs:
            artist = " ".join(c.get("name", "") for c in r.get("artist-credit") or [] if isinstance(c, dict))
            cands.append(Candidate(title=r.get("title", ""), artist=artist,
                                   duration_s=(r.get("length") or 0) / 1000 or None, ref=r.get("id")))
        ok = [c for c in cands if score_candidate(t, c).ok or not c.artist]
        if not ok:
            return ev.fail(self.name, ev.NO_MATCH, "no MusicBrainz recording", self.version)
        ids = ";".join(c.ref for c in ok[:25])
        a = self.ab.get_json(f"{ACOUSTICBRAINZ}/low-level", params={"recording_ids": ids, "features": "rhythm.bpm"})
        vals = []
        for c in ok:
            sub = (a or {}).get(c.ref) or {}
            for _, doc in sorted(sub.items()):
                b = _positive(((doc or {}).get("rhythm") or {}).get("bpm"))
                if b:
                    vals.append((c, b))
        if not vals:
            return ev.fail(self.name, ev.NO_BPM, "no AcousticBrainz data", self.version)
        bpms = sorted(b for _, b in vals)
        med = bpms[len(bpms) // 2]
        agree = sum(1 for b in bpms if abs(b - med) / med <= 0.04)
        conf = "medium" if agree == len(bpms) else "low"
        alts = sorted({round(b, 1) for b in bpms if abs(b - med) / med > 0.04})
        return Evidence(self.name, bpm=round(med, 2), confidence=conf, match="ISRC -> MusicBrainz recording",
                        matched={"mbids": [c.ref for c, _ in vals][:5]},
                        candidates=[{"bpm": b, "source": "acousticbrainz-submission"} for b in alts],
                        detail=f"{len(bpms)} submission(s), {agree} agree", version=self.version)


class DeezerMeta(_PerTrack):
    """OFF by default. Deezer's developer terms (updated 27 Oct 2026) reserve API access for approved
    developers and forbid building a separate database of Content and any use with AI systems. We only
    read the ``bpm`` metadata field, never download audio, and never cache the result."""
    name = "deezer"
    version = "dz-2"
    cacheable = False
    workers = 2

    def __init__(self, http: Optional[Http] = None):
        self.http = http or Http(min_interval=0.15, retries=2)

    def _get(self, path: str, params: Optional[dict] = None) -> Optional[dict]:
        d = self.http.get_json(DEEZER + path, params=params)
        if isinstance(d, dict) and d.get("error"):
            if (d["error"] or {}).get("code") == 4:
                raise HttpError(429, DEEZER + path, json.dumps(d))
            return None
        return d

    def lookup(self, t) -> Evidence:
        if t.isrc:
            exact = self._get(f"/track/isrc:{t.isrc}")
            if exact and exact.get("id"):
                # an exact ISRC match is the recording - never swap it for a fuzzy match that has a BPM
                b = _positive(exact.get("bpm"))
                if b is None:
                    return ev.fail(self.name, ev.NO_BPM, "exact ISRC match has no BPM", self.version, cacheable=False)
                return Evidence(self.name, bpm=b, confidence="medium", match="ISRC", version=self.version,
                                matched={"id": exact.get("id"), "isrc": t.isrc}, cacheable=False)
        first = t.artist.split(",")[0].strip()
        d = self._get("/search/track", {"q": f'artist:"{first}" track:"{parse_title(t.title).base}"', "limit": 10})
        cands = [Candidate(title=c.get("title", ""), artist=(c.get("artist") or {}).get("name", ""),
                           duration_s=_positive(c.get("duration")), isrc=c.get("isrc"), ref=c.get("id"))
                 for c in (d or {}).get("data") or []]
        best, evid, status = rank_candidates(t, cands)
        if best is None:
            return ev.fail(self.name, ev.AMBIGUOUS if status == "ambiguous" else ev.NO_MATCH, "", self.version,
                           cacheable=False)
        full = self._get(f"/track/{best.ref}") or {}
        b = _positive(full.get("bpm"))
        if b is None:
            return ev.fail(self.name, ev.NO_BPM, "", self.version, cacheable=False)
        return Evidence(self.name, bpm=b, confidence="low" if "duration unknown" in evid.reasons else "medium",
                        match=", ".join(evid.reasons), matched={"id": best.ref, "title": best.title},
                        version=self.version, cacheable=False)
