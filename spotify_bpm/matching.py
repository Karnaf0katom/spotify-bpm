"""Title/artist normalization and fuzzy matching used by the BPM lookups."""
from __future__ import annotations

import difflib
import re
import unicodedata

_NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*(feat|ft\.|with|remaster|remix|version|edit|live|mono|stereo|deluxe|bonus|radio)[^\)\]]*[\)\]]",
    re.I)
_DASH_NOISE = re.compile(r"\s+-\s+(\d{4}\s+)?(remaster(ed)?|mono|stereo|single|radio|live|version|edit).*$", re.I)
_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring)\s+.*$", re.I)


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")


def clean_title(title: str) -> str:
    t = _NOISE.sub("", title or "")
    t = _DASH_NOISE.sub("", t)
    t = _FEAT.sub("", t)
    return t.strip()


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _ascii(s or "").lower()).strip()


def title_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, norm(clean_title(a)), norm(clean_title(b))).ratio()


def artist_matches(spotify_artists: list, other_artist: str) -> bool:
    o = norm(other_artist)
    if not o:
        return False
    for a in spotify_artists:
        n = norm(a)
        if n and (n in o or o in n or difflib.SequenceMatcher(None, n, o).ratio() >= 0.85):
            return True
    return False


def cache_key(isrc, artist: str, title: str) -> str:
    if isrc:
        return "isrc:" + isrc.upper()
    return "name:" + norm(artist) + "|" + norm(clean_title(title))
