"""Minimal Spotify Web API client (Feb-2026 playlist routes: /me/playlists, /playlists/{id}/items).

Deliberately small: it can read playlists and create NEW playlists. The only write helper that
adds tracks refuses any playlist that this client instance did not create, so a source playlist
can never be modified or deleted. Adapted from music-buddy (MIT)."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import auth
from .errors import BpmError
from .http import Http, HttpError, UncertainWrite

API = "https://api.spotify.com/v1"


@dataclass
class Track:
    uri: str
    id: str
    title: str
    artists: list
    album: str = ""
    isrc: Optional[str] = None
    duration_ms: Optional[int] = None
    position: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)

    @classmethod
    def from_spotify(cls, t: dict, position: int = 0) -> "Track":
        ext = t.get("external_ids") or {}
        return cls(uri=t.get("uri", ""), id=t.get("id") or "", title=t.get("name", ""),
                   artists=[a.get("name", "") for a in t.get("artists") or []],
                   album=(t.get("album") or {}).get("name", ""),
                   isrc=(ext.get("isrc") or None), duration_ms=t.get("duration_ms"), position=position)


class SpotifyClient:
    def __init__(self, http: Optional[Http] = None, token: Optional[dict] = None,
                 now: Callable[[], float] = time.time):
        self.http = http or Http(retries=3)
        self.token = token
        self.now = now
        self.created: set = set()
        self._me: Optional[dict] = None

    # ---- plumbing
    def _access_token(self, force: bool = False) -> str:
        if self.token is None:
            self.token = auth.load_token()
        if force or auth.needs_refresh(self.token, self.now()):
            self.token = auth.refresh(self.token, self.http, self.now)
        return self.token["access_token"]

    def _call(self, method: str, path: str, params: Optional[dict] = None, body: Any = None) -> Any:
        url = path if path.startswith("http") else API + path
        for attempt in (0, 1):
            hdrs = {"Authorization": "Bearer " + self._access_token(force=attempt == 1)}
            try:
                _, _, raw = self.http.request(method, url, params=params, headers=hdrs, json_body=body)
            except UncertainWrite:
                raise
            except HttpError as e:
                if e.status == 401 and attempt == 0:
                    continue
                raise _friendly(e) from None
            if not raw:
                return None
            try:
                return json.loads(raw)
            except ValueError:
                return None
        raise BpmError("login_expired", "Spotify login expired. Run `spotify-bpm login`.")

    # ---- reads
    def me(self) -> dict:
        if self._me is None:
            self._me = self._call("GET", "/me") or {}
        return self._me

    def playlists(self) -> list:
        out, url, params = [], "/me/playlists", {"limit": 50}
        while url:
            page = self._call("GET", url, params) or {}
            for p in page.get("items") or []:
                if p:
                    out.append({"id": p.get("id"), "name": p.get("name"), "uri": p.get("uri"),
                                "owner": (p.get("owner") or {}).get("id"),
                                "tracks": ((p.get("tracks") or p.get("items") or {}) or {}).get("total"),
                                "url": (p.get("external_urls") or {}).get("spotify")})
            url, params = page.get("next"), None
        return out

    def playlist_info(self, playlist_id: str) -> dict:
        try:
            p = self._call("GET", f"/playlists/{playlist_id}", {"fields": "id,name,owner(id),external_urls"}) or {}
        except BpmError:
            p = {}
        return {"id": playlist_id, "name": p.get("name") or playlist_id,
                "url": (p.get("external_urls") or {}).get("spotify")
                or f"https://open.spotify.com/playlist/{playlist_id}"}

    def playlist_tracks(self, playlist_id: str) -> tuple:
        """Return (tracks, skipped) - skipped = local files / episodes / removed items."""
        tracks: list = []
        skipped: list = []
        url: Optional[str] = f"/playlists/{playlist_id}/items"
        params: Optional[dict] = {"limit": 50, "additional_types": "track"}
        pos = 0
        while url:
            page = self._call("GET", url, params) or {}
            for row in page.get("items") or []:
                pos += 1
                t = (row or {}).get("item") or (row or {}).get("track")
                if not t:
                    skipped.append({"position": pos, "reason": "unavailable item"})
                elif (row or {}).get("is_local") or t.get("is_local") or str(t.get("uri", "")).startswith("spotify:local:"):
                    skipped.append({"position": pos, "reason": "local file", "name": t.get("name")})
                elif t.get("type", "track") != "track":
                    skipped.append({"position": pos, "reason": t.get("type", "non-track"), "name": t.get("name")})
                else:
                    tr = Track.from_spotify(t, position=pos)
                    if tr.uri:
                        tracks.append(tr)
            url, params = page.get("next"), None
        return tracks, skipped

    # ---- writes (new playlists only)
    def _owned_with_name(self, name: str) -> list:
        me = self.me().get("id")
        return [p for p in self.playlists() if p.get("owner") == me and (p.get("name") or "") == name]

    def create_playlist(self, name: str, description: str = "", public: bool = False) -> dict:
        before = {p["id"] for p in self._owned_with_name(name)}
        body = {"name": name, "description": description, "public": bool(public)}
        for attempt in (0, 1):
            try:
                p = self._call("POST", "/me/playlists", body=body) or {}
                break
            except UncertainWrite:
                # read back: did the create land? adopt it instead of creating a second copy
                new = [x for x in self._owned_with_name(name) if x["id"] not in before]
                if len(new) == 1:
                    p = {"id": new[0]["id"], "name": name, "uri": new[0].get("uri"),
                         "external_urls": {"spotify": new[0].get("url")}}
                    break
                if new or attempt == 1:
                    raise BpmError("uncertain_write", f"Could not verify whether playlist {name!r} was created; "
                                                      "check Spotify before retrying.") from None
        if not p.get("id"):
            raise BpmError("create_failed", "Spotify did not return a playlist id.")
        self.created.add(p["id"])
        return {"id": p["id"], "name": p.get("name"), "uri": p.get("uri"),
                "url": (p.get("external_urls") or {}).get("spotify")}

    def _count(self, playlist_id: str) -> int:
        d = self._call("GET", f"/playlists/{playlist_id}/items", {"limit": 1, "fields": "total"}) or {}
        return int(d.get("total") or 0)

    def add_to_new_playlist(self, playlist_id: str, uris: list) -> None:
        if playlist_id not in self.created:
            raise BpmError("refused", "Refusing to modify a playlist this tool did not create.")
        uris = list(uris)
        done = 0
        for i in range(0, len(uris), 100):
            chunk = uris[i:i + 100]
            for attempt in (0, 1):
                try:
                    self._call("POST", f"/playlists/{playlist_id}/items", body={"uris": chunk})
                    break
                except UncertainWrite:
                    n = self._count(playlist_id)          # read back before any retry
                    if n == done + len(chunk):
                        break                              # it landed
                    if n != done or attempt == 1:
                        raise BpmError("partial_write", f"Playlist {playlist_id} has {n} tracks, expected "
                                                        f"{done} or {done + len(chunk)}; not retrying.") from None
            done += len(chunk)


def _friendly(e: HttpError) -> BpmError:
    msg = ""
    try:
        msg = (json.loads(e.body).get("error") or {}).get("message", "")
    except (ValueError, AttributeError, TypeError):
        pass
    if e.status == 403:
        return BpmError("forbidden", "Spotify said 403" + (f": {msg}" if msg else "") +
                        ". If this is another user's playlist or your app is in development mode, "
                        "add your account under User Management in the Spotify dashboard, and make "
                        "sure you logged in with the playlist-read scopes.")
    if e.status == 404:
        return BpmError("not_found", "Spotify said 404 (playlist not found, or not visible to you).")
    if e.status == 429:
        return BpmError("rate_limited", "Spotify rate limit hit; wait a bit and retry.")
    return BpmError(f"http_{e.status}", f"Spotify HTTP {e.status}" + (f": {msg}" if msg else ""))
