"""Parse a playlist reference: URL (with ?si=...), spotify: URI, bare ID, or a name."""
from __future__ import annotations

import re
import urllib.parse
from typing import Optional

_ID = r"[A-Za-z0-9]{22}"


def parse_playlist_id(ref: str) -> Optional[str]:
    """Return the 22-char playlist ID if ``ref`` is a URL / URI / bare ID, else None (a name)."""
    s = (ref or "").strip().strip("\"'")
    if not s:
        return None
    m = re.fullmatch(rf"spotify:(?:user:[^:]+:)?playlist:({_ID})", s)
    if m:
        return m.group(1)
    if re.match(r"^(https?:)?//", s) or s.startswith(("open.spotify.com", "play.spotify.com", "spotify.link")):
        if not re.match(r"^(https?:)?//", s):
            s = "https://" + s
        u = urllib.parse.urlparse(s)
        if u.hostname and u.hostname.endswith("spotify.com"):
            m = re.search(rf"/playlist/({_ID})(?:[/?#]|$)", u.path)
            if m:
                return m.group(1)
        return None
    if re.fullmatch(_ID, s):
        return s
    return None


def find_by_name(name: str, playlists: list) -> dict:
    """Case-insensitive exact match, then unique substring match. Raises LookupError."""
    from .errors import BpmError
    q = name.strip().lower()
    exact = [p for p in playlists if (p.get("name") or "").strip().lower() == q]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise BpmError("ambiguous_playlist", f"{len(exact)} playlists are named {name!r}; use the URL or ID.")
    part = [p for p in playlists if q in (p.get("name") or "").lower()]
    if len(part) == 1:
        return part[0]
    if not part:
        raise BpmError("no_such_playlist", f"No playlist matching {name!r}. Try `spotify-bpm playlists`.")
    names = ", ".join(repr(p.get("name")) for p in part[:6])
    raise BpmError("ambiguous_playlist", f"{len(part)} playlists match {name!r} ({names}); be more specific.")
