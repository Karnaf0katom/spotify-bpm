"""BPM lookups: Deezer public API (no key) and optional GetSongBPM (free key)."""
from __future__ import annotations

import json
import time
from typing import Optional

from .errors import BpmError
from .http import Http, HttpError
from .matching import artist_matches, clean_title, title_similarity

DEEZER = "https://api.deezer.com"
GETSONGBPM = "https://api.getsong.co"


def _positive(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, 2) if v > 0 else None


class Deezer:
    """Deezer's public catalogue exposes a ``bpm`` field on /track/<id> (0 = unknown)."""

    def __init__(self, http: Optional[Http] = None, sleep=time.sleep):
        self.http = http or Http(min_interval=0.12, retries=2)
        self.sleep = sleep

    def _get(self, path: str, params: Optional[dict] = None) -> Optional[dict]:
        for attempt in range(3):
            try:
                d = self.http.get_json(DEEZER + path, params=params)
            except HttpError as e:
                if e.status == 404:
                    return None
                raise
            err = (d or {}).get("error") if isinstance(d, dict) else None
            if err:
                # Deezer returns HTTP 200 with an error body. code 4 = quota exceeded; 800 = no data.
                if err.get("code") == 4 and attempt < 2:
                    self.sleep(2.5 * (attempt + 1))
                    continue
                return None
            return d
        return None

    def by_isrc(self, isrc: str) -> Optional[dict]:
        return self._get(f"/track/isrc:{isrc}")

    def by_id(self, track_id) -> Optional[dict]:
        return self._get(f"/track/{track_id}")

    def search(self, artist: str, title: str, artists: Optional[list] = None,
               duration_s: Optional[float] = None) -> Optional[dict]:
        """Best fuzzy match by artist + title, returned as the full /track/<id> object."""
        t = clean_title(title)
        queries = [f'artist:"{artist.split(",")[0].strip()}" track:"{t}"', f"{artist.split(',')[0].strip()} {t}"]
        for q in queries:
            d = self._get("/search/track", {"q": q, "limit": 8})
            best, best_score = None, 0.0
            for cand in (d or {}).get("data") or []:
                if not artist_matches(artists or [artist], (cand.get("artist") or {}).get("name", "")):
                    continue
                score = title_similarity(title, cand.get("title", ""))
                if score < 0.85:
                    continue
                dur = cand.get("duration")
                if duration_s and dur and abs(dur - duration_s) > 6:
                    continue
                if score > best_score:
                    best, best_score = cand, score
            if best:
                return self.by_id(best["id"]) or best
        return None

    @staticmethod
    def bpm_of(track: Optional[dict]) -> Optional[float]:
        return _positive((track or {}).get("bpm"))


class GetSongBPM:
    """Optional. Needs a free API key from https://getsongbpm.com/api (they require a backlink)."""

    def __init__(self, api_key: str, http: Optional[Http] = None):
        self.key = api_key
        self.http = http or Http(min_interval=0.3, retries=2)

    def lookup(self, artist: str, title: str, artists: Optional[list] = None) -> Optional[float]:
        t = clean_title(title)
        first = artist.split(",")[0].strip()
        try:
            d = self.http.get_json(GETSONGBPM + "/search/", params={
                "api_key": self.key, "type": "both", "lookup": f"song:{t} artist:{first}"})
        except HttpError as e:
            if e.status in (401, 403):
                raise BpmError("getsongbpm_auth", "GetSongBPM rejected the API key.") from None
            return None
        res = (d or {}).get("search")
        if not isinstance(res, list):
            return None
        for r in res:
            if title_similarity(title, r.get("song_title", "")) < 0.85:
                continue
            if not artist_matches(artists or [artist], (r.get("artist") or {}).get("name", "")):
                continue
            v = _positive(r.get("tempo"))
            if v:
                return v
        return None
