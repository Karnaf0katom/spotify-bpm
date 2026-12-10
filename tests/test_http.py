import json
import urllib.error

import pytest

from spotify_bpm.errors import BpmError
from spotify_bpm.http import Http, UncertainWrite
from spotify_bpm.spotify import SpotifyClient


def opener_raising(exc, calls):
    def op(req, timeout):
        calls.append(req.get_method())
        raise exc
    return op


def test_post_timeout_is_not_blindly_retried():
    calls = []
    h = Http(retries=3, sleep=lambda s: None, opener=opener_raising(TimeoutError("timed out"), calls))
    with pytest.raises(UncertainWrite):
        h.request("POST", "http://x/me/playlists", json_body={})
    assert calls == ["POST"]


def test_post_5xx_is_uncertain_but_429_retried():
    calls = []
    err = urllib.error.HTTPError("http://x", 502, "bad", {}, None)
    h = Http(retries=3, sleep=lambda s: None, opener=opener_raising(err, calls))
    with pytest.raises(UncertainWrite):
        h.request("POST", "http://x", json_body={})
    assert calls == ["POST"]
    calls.clear()
    err = urllib.error.HTTPError("http://x", 429, "slow", {"Retry-After": "0"}, None)
    h = Http(retries=2, sleep=lambda s: None, opener=opener_raising(err, calls))
    with pytest.raises(BpmError):
        h.request("POST", "http://x", json_body={})
    assert calls == ["POST", "POST", "POST"]


def test_get_timeout_is_retried():
    calls = []
    h = Http(retries=2, sleep=lambda s: None, opener=opener_raising(TimeoutError("t"), calls))
    with pytest.raises(BpmError):
        h.request("GET", "http://x")
    assert calls == ["GET", "GET", "GET"]


class FlakySpotify:
    """Create times out but actually lands; first append times out and lands; second times out and doesn't."""

    def __init__(self, create_lands=True):
        self.playlists = [{"id": "old", "name": "Mix (slow to fast)", "owner": {"id": "me"}}]
        self.items = {}
        self.create_lands = create_lands
        self.posts = 0
        self.append_mode = ["lands", "lost"]

    def request(self, method, url, params=None, headers=None, json_body=None, data=None):
        path = url.replace("https://api.spotify.com/v1", "")
        if method == "GET" and path == "/me":
            return 200, {}, b'{"id":"me"}'
        if method == "GET" and path == "/me/playlists":
            return 200, {}, json.dumps({"items": self.playlists, "next": None}).encode()
        if method == "POST" and path == "/me/playlists":
            self.posts += 1
            if self.create_lands:
                self.playlists.append({"id": "new1", "name": json_body["name"], "owner": {"id": "me"}})
            raise UncertainWrite(url, "timeout")
        if method == "GET" and path.endswith("/items"):
            return 200, {}, json.dumps({"total": len(self.items.get("new1", []))}).encode()
        if method == "POST" and path.endswith("/items"):
            mode = self.append_mode.pop(0) if self.append_mode else "ok"
            if mode in ("lands", "ok"):
                self.items.setdefault("new1", []).extend(json_body["uris"])
            if mode == "ok":
                return 201, {}, b"{}"
            raise UncertainWrite(url, "timeout")
        raise AssertionError(path)


def client(http):
    return SpotifyClient(http=http, token={"access_token": "t", "expires_at": 4102444800, "refresh_token": "r"})


def test_create_timeout_reads_back_and_adopts_instead_of_duplicating():
    h = FlakySpotify(create_lands=True)
    c = client(h)
    p = c.create_playlist("Mix (slow to fast) 2")
    assert p["id"] == "new1" and h.posts == 1 and "new1" in c.created
    uris = [f"spotify:track:{i}" for i in range(150)]
    c.add_to_new_playlist("new1", uris)          # chunk 1 times out but landed; chunk 2 lost -> retried once
    assert h.items["new1"] == uris


def test_create_timeout_not_landed_is_retried_once():
    h = FlakySpotify(create_lands=False)
    c = client(h)
    with pytest.raises(BpmError) as e:
        c.create_playlist("X")
    assert e.value.code == "uncertain_write" and h.posts == 2


def test_still_refuses_foreign_playlists():
    c = client(FlakySpotify())
    with pytest.raises(BpmError) as e:
        c.add_to_new_playlist("old", ["spotify:track:1"])
    assert e.value.code == "refused"
