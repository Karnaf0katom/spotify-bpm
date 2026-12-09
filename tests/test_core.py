import json
import math

import pytest

from spotify_bpm import core
from spotify_bpm.buckets import (bucket_index, bucket_label, fold_bpm, parse_buckets, parse_range,
                                 step_buckets)
from spotify_bpm.cache import BpmCache
from spotify_bpm.core import Options
from spotify_bpm.errors import BpmError
from spotify_bpm.http import Http
from spotify_bpm.refs import find_by_name, parse_playlist_id
from spotify_bpm.resolve import Resolver, make_rows
from spotify_bpm.sources import Deezer, GetSongBPM
from spotify_bpm.spotify import SpotifyClient, Track

PID = "1UWIaRtU9tJYSU7CZ8QipQ"


# ---------------- playlist id parsing ----------------
@pytest.mark.parametrize("ref", [
    f"https://open.spotify.com/playlist/{PID}",
    f"https://open.spotify.com/playlist/{PID}?si=0123456789abcdef",
    f"https://open.spotify.com/playlist/{PID}?si=abc&pt=def",
    f"http://open.spotify.com/playlist/{PID}/",
    f"open.spotify.com/playlist/{PID}",
    f"https://open.spotify.com/intl-de/playlist/{PID}?si=x",
    f"https://open.spotify.com/embed/playlist/{PID}",
    f"spotify:playlist:{PID}",
    f"spotify:user:someone:playlist:{PID}",
    f"  {PID}  ",
    PID,
])
def test_parse_playlist_id(ref):
    assert parse_playlist_id(ref) == PID


@pytest.mark.parametrize("ref", ["My Road Trip", "", "gym", "https://example.com/playlist/" + PID,
                                 "https://open.spotify.com/track/" + PID, "spotify:track:" + PID])
def test_parse_playlist_id_names_and_garbage(ref):
    assert parse_playlist_id(ref) is None


def test_find_by_name():
    pls = [{"id": "a", "name": "Gym Mix"}, {"id": "b", "name": "Gym"}, {"id": "c", "name": "Chill"}]
    assert find_by_name("gym", pls)["id"] == "b"          # exact beats substring
    assert find_by_name("chi", pls)["id"] == "c"
    with pytest.raises(BpmError):
        find_by_name("nope", pls)
    with pytest.raises(BpmError):
        find_by_name("mix", pls + [{"id": "d", "name": "Remix"}])


# ---------------- normalization & buckets ----------------
def test_fold_bpm():
    assert fold_bpm(60, 80, 160) == 120
    assert fold_bpm(70, 80, 160) == 140
    assert fold_bpm(200, 80, 160) == 100
    assert fold_bpm(260, 80, 160) == 130
    assert fold_bpm(120, 80, 160) == 120
    assert fold_bpm(None, 80, 160) is None
    assert fold_bpm(0, 80, 160) == 0
    assert fold_bpm(100, 90, 110) == 100
    assert fold_bpm(45, 100, 110) == 45                    # no octave fits: unchanged
    assert fold_bpm(55, 100, 110) == 110


def test_parse_range():
    assert parse_range("80-160") == (80.0, 160.0)
    for bad in ("160-80", "abc", "0-10"):
        with pytest.raises(BpmError):
            parse_range(bad)


def test_parse_buckets():
    b = parse_buckets("110-130, 90-110,130+")
    assert b == [(90, 110), (110, 130), (130, None)]
    assert parse_buckets("-90,90-120") == [(0, 90), (90, 120)]
    assert [bucket_label(x) for x in b] == ["90-110", "110-130", "130+"]
    for bad in ("90-110,100-120", "x", "", "120-100", "130+,140-150"):
        with pytest.raises(BpmError):
            parse_buckets(bad)


def test_bucket_index_half_open():
    b = parse_buckets("90-110,110-130,130+")
    assert bucket_index(89.9, b) is None
    assert bucket_index(90, b) == 0
    assert bucket_index(110, b) == 1                       # boundary goes to the upper bucket
    assert bucket_index(129.99, b) == 1
    assert bucket_index(300, b) == 2
    assert bucket_index(None, b) is None


def test_step_buckets():
    assert step_buckets([93, 127.5, 101], 10) == [(90, 100), (100, 110), (110, 120), (120, 130)]
    assert step_buckets([], 10) == []
    with pytest.raises(BpmError):
        step_buckets([100], 0)


# ---------------- fake network ----------------
class FakeDeezer(Deezer):
    """In-memory Deezer. tracks: dict id -> track object; isrc map; search results."""

    def __init__(self, by_isrc=None, searches=None, tracks=None):
        self._isrc = by_isrc or {}
        self._search = searches or []
        self._tracks = tracks or {}
        self.calls = []
        self.http = Http()

    def by_isrc(self, isrc):
        self.calls.append(("isrc", isrc))
        return self._isrc.get(isrc)

    def by_id(self, track_id):
        self.calls.append(("id", track_id))
        return self._tracks.get(track_id)

    def _get(self, path, params=None):
        self.calls.append(("get", path))
        return {"data": self._search}


def tr(title, artist, isrc=None, pos=1, dur=200000):
    return Track(uri=f"spotify:track:{title}", id=title, title=title, artists=[artist], isrc=isrc,
                 duration_ms=dur, position=pos)


def test_resolve_prefers_isrc_then_search():
    dz = FakeDeezer(by_isrc={"ISRC1": {"id": 1, "bpm": 123.4, "preview": "p"}})
    r = Resolver(deezer=dz, workers=1)
    res = r.resolve(tr("A", "X", "ISRC1"))
    assert (res.bpm, res.source, res.cached) == (123.4, "deezer", False)
    assert all(c[0] != "get" for c in dz.calls)            # no name search needed


def test_resolve_ignores_zero_bpm_and_falls_back_to_search():
    dz = FakeDeezer(by_isrc={"I": {"id": 1, "bpm": 0, "title": "Song"}},
                    searches=[{"id": 2, "title": "Song", "artist": {"name": "Artist"}, "duration": 200}],
                    tracks={2: {"id": 2, "bpm": 98.0}})
    res = Resolver(deezer=dz, workers=1).resolve(tr("Song", "Artist", "I"))
    assert res.bpm == 98.0 and res.source == "deezer"


def test_resolve_search_rejects_wrong_artist_title_and_duration():
    cands = [{"id": 1, "title": "Song", "artist": {"name": "Somebody Else"}, "duration": 200},
             {"id": 2, "title": "Different Thing", "artist": {"name": "Artist"}, "duration": 200},
             {"id": 3, "title": "Song", "artist": {"name": "Artist"}, "duration": 400}]
    dz = FakeDeezer(searches=cands, tracks={i: {"id": i, "bpm": 100} for i in (1, 2, 3)})
    assert Resolver(deezer=dz, workers=1).resolve(tr("Song", "Artist")).bpm is None


def test_resolve_search_cleans_remaster_suffix():
    dz = FakeDeezer(searches=[{"id": 5, "title": "Song", "artist": {"name": "The Artist"}, "duration": 200}],
                    tracks={5: {"id": 5, "bpm": 111}})
    res = Resolver(deezer=dz, workers=1).resolve(tr("Song - 2011 Remaster", "Artist"))
    assert res.bpm == 111


def test_cache_hit_skips_network_and_keeps_source(tmp_path):
    cache = BpmCache(tmp_path / "c.json")
    dz = FakeDeezer(by_isrc={"I": {"id": 1, "bpm": 140}})
    r = Resolver(cache=cache, deezer=dz, workers=1)
    first = r.resolve(tr("A", "X", "I"))
    n = len(dz.calls)
    second = r.resolve(tr("A", "X", "I"))
    assert len(dz.calls) == n
    assert (second.bpm, second.source, second.cached) == (140, "deezer", True) and not first.cached
    cache.save()
    assert BpmCache(tmp_path / "c.json").get("isrc:I")["bpm"] == 140      # persisted


def test_negative_cache_and_detect_retry(tmp_path):
    cache = BpmCache(tmp_path / "c.json")
    dz = FakeDeezer(by_isrc={"I": {"id": 1, "bpm": 0, "preview": "http://p"}})
    r = Resolver(cache=cache, deezer=dz, workers=1)
    assert r.resolve(tr("A", "X", "I")).bpm is None
    n = len(dz.calls)
    assert r.resolve(tr("A", "X", "I")).bpm is None
    assert len(dz.calls) == n                                  # miss remembered, no new lookups
    r2 = Resolver(cache=cache, deezer=dz, detect=True, detector=lambda b: 128.0,
                  downloader=lambda url: b"mp3", workers=1)
    res = r2.resolve(tr("A", "X", "I"))                        # --detect gets another chance
    assert (res.bpm, res.source) == (128.0, "detect")


def test_detect_only_when_deezer_has_nothing():
    dz = FakeDeezer(by_isrc={"I": {"id": 1, "bpm": 90, "preview": "p"}})
    r = Resolver(deezer=dz, detect=True, detector=lambda b: 1 / 0, downloader=lambda u: b"", workers=1)
    assert r.resolve(tr("A", "X", "I")).source == "deezer"


def test_getsongbpm_used_when_deezer_misses():
    class G(GetSongBPM):
        def __init__(self):
            self.key = "k"

        def lookup(self, artist, title, artists=None):
            return 101.0
    res = Resolver(deezer=FakeDeezer(), getsongbpm=G(), workers=1).resolve(tr("Song", "Artist"))
    assert (res.bpm, res.source) == (101.0, "getsongbpm")


def test_getsongbpm_parsing():
    class H:
        def get_json(self, url, params=None, headers=None):
            return {"search": [{"song_title": "Other", "artist": {"name": "Artist"}, "tempo": "50"},
                               {"song_title": "Song", "artist": {"name": "Artist"}, "tempo": "117"}]}
    assert GetSongBPM("k", http=H()).lookup("Artist", "Song") == 117.0


def test_resolve_survives_network_errors():
    class Boom(FakeDeezer):
        def by_isrc(self, isrc):
            raise BpmError("network", "down")
    res = Resolver(deezer=Boom(), workers=1).resolve(tr("A", "X", "I"))
    assert res.bpm is None and "down" in res.note


def test_make_rows_folds_range_but_keeps_raw():
    t = [tr("A", "X")]
    from spotify_bpm.resolve import BpmResult
    rows = make_rows(t, [BpmResult(60.0, "deezer")], (80, 160))
    assert rows[0]["bpm"] == 120 and rows[0]["bpm_raw"] == 60.0


# ---------------- sorting / planning ----------------
def rows_of(*bpms):
    return [{"pos": i + 1, "uri": f"u{i}", "title": f"t{i}", "artist": "a", "album": "", "isrc": "", "bpm": b,
             "bpm_raw": b, "source": "deezer" if b else "", "cached": False} for i, b in enumerate(bpms)]


def test_sort_default_is_slow_to_fast_unknown_last_stable():
    rows = rows_of(120, None, 90, 120, 150.5)
    assert [r["pos"] for r in core.sort_rows(rows)] == [3, 1, 4, 5, 2]
    assert [r["pos"] for r in core.sort_rows(rows, desc=True)] == [5, 1, 4, 3, 2]
    p = core.make_plans("sort", "My List", rows, Options())[0]
    assert p.name == "My List (slow to fast)" and [r["bpm"] for r in p.rows][:2] == [90, 120]
    assert core.make_plans("sort", "L", rows, Options(desc=True))[0].name == "L (fast to slow)"
    assert len(core.make_plans("sort", "L", rows, Options(drop_unknown=True))[0].rows) == 4


def test_split_group_filter_plans():
    rows = rows_of(85, 95, 105, 112, 125, 140, None)
    plans = core.make_plans("split", "L", rows, Options(buckets="90-110,110-130"))
    assert [(p.name, len(p.rows)) for p in plans] == [("L · 90-110 BPM", 2), ("L · 110-130 BPM", 2)]
    plans = core.make_plans("split", "L", rows, Options(step=20, include_unknown=True))
    assert [(p.name, len(p.rows)) for p in plans] == [
        ("L · 80-100 BPM", 2), ("L · 100-120 BPM", 2), ("L · 120-140 BPM", 1), ("L · 140-160 BPM", 1),
        ("L · unknown BPM", 1)]
    assert plans[-1].name == "L · unknown BPM"
    g = core.make_plans("group", "L", rows, Options(buckets="90-110,110-130"))[0]
    assert [r["bpm"] for r in g.rows] == [95, 105, 112, 125, 85, 140, None]   # bucketed first, rest after
    f = core.make_plans("filter", "L", rows, Options(min_bpm=100, max_bpm=125))[0]
    assert [r["bpm"] for r in f.rows] == [105, 112, 125]
    with pytest.raises(BpmError):
        core.make_plans("filter", "L", rows, Options())
    with pytest.raises(BpmError):
        core.make_plans("split", "L", rows, Options())


def test_min_tracks_skips_small_buckets():
    rows = rows_of(95, 105, 125)
    plans = core.make_plans("split", "L", rows, Options(buckets="90-110,110-130", min_tracks=2))
    assert [p.name for p in plans] == ["L · 90-110 BPM"]


def test_coverage():
    rows = rows_of(100, None, 120)
    rows[0]["cached"] = True
    c = core.coverage(rows)
    assert c["with_bpm"] == 2 and c["without_bpm"] == 1 and c["from_cache"] == 1
    assert c["by_source"] == {"deezer": 2, "none": 1}


# ---------------- Spotify client safety + end-to-end with a fake HTTP ----------------
class FakeSpotifyHttp:
    def __init__(self):
        self.requests = []
        self.n = 0

    def request(self, method, url, params=None, headers=None, json_body=None, data=None):
        self.requests.append((method, url.replace("https://api.spotify.com/v1", ""), json_body))
        path = url.replace("https://api.spotify.com/v1", "")
        if method == "GET" and path == "/me":
            return 200, {}, json.dumps({"id": "me", "display_name": "Me"}).encode()
        if method == "GET" and path == "/me/playlists":
            return 200, {}, json.dumps({"items": [{"id": "x" * 22, "name": "Other", "owner": {"id": "me"}}],
                                        "next": None}).encode()
        if method == "GET" and path == f"/playlists/{PID}":
            return 200, {}, json.dumps({"id": PID, "name": "Road Trip"}).encode()
        if method == "GET" and path == f"/playlists/{PID}/items":
            items = [{"item": {"type": "track", "uri": f"spotify:track:{i}", "id": str(i), "name": f"Song{i}",
                               "artists": [{"name": "Art"}], "external_ids": {"isrc": f"ISRC{i}"},
                               "duration_ms": 200000}} for i in (1, 2, 3)]
            items.insert(1, {"is_local": True, "item": {"uri": "spotify:local:::", "name": "local", "is_local": True}})
            items.append({"item": {"type": "episode", "uri": "spotify:episode:1", "name": "Pod"}})
            return 200, {}, json.dumps({"items": items, "next": None}).encode()
        if method == "POST" and path == "/me/playlists":
            self.n += 1
            return 201, {}, json.dumps({"id": f"new{self.n}", "name": json_body["name"],
                                        "external_urls": {"spotify": f"https://x/{self.n}"}}).encode()
        if method == "POST" and path.endswith("/items"):
            return 201, {}, b'{"snapshot_id":"s"}'
        raise AssertionError(f"unexpected request {method} {path}")


def make_client():
    http = FakeSpotifyHttp()
    c = SpotifyClient(http=http, token={"access_token": "t", "expires_at": 4102444800, "refresh_token": "r"})
    return c, http


def fake_resolver():
    dz = FakeDeezer(by_isrc={"ISRC1": {"id": 1, "bpm": 150.0}, "ISRC2": {"id": 2, "bpm": 90.0},
                             "ISRC3": {"id": 3, "bpm": 0}})
    return Resolver(deezer=dz, workers=1)


def test_execute_dry_run_creates_nothing():
    c, http = make_client()
    res = core.execute("sort", f"https://open.spotify.com/playlist/{PID}?si=abc", Options(), client=c,
                       resolver=fake_resolver())
    assert [r["title"] for r in res["plans"][0]["rows"]] == ["Song2", "Song1", "Song3"]   # slow -> fast, unknown last
    assert len(res["skipped"]) == 2 and res["applied"] is False
    assert not [r for r in http.requests if r[0] in ("POST", "PUT", "DELETE", "PATCH")]


def test_execute_apply_creates_new_playlist_only():
    c, http = make_client()
    res = core.execute("sort", PID, Options(), apply=True, client=c, resolver=fake_resolver())
    writes = [r for r in http.requests if r[0] != "GET"]
    assert [w[1] for w in writes] == ["/me/playlists", "/playlists/new1/items"]
    assert writes[1][2] == {"uris": ["spotify:track:2", "spotify:track:1", "spotify:track:3"]}
    assert res["created"][0]["name"] == "Road Trip (slow to fast)"
    assert all(PID not in w[1] for w in writes)                   # source never touched


def test_apply_refuses_duplicate_name_and_source_modification():
    c, http = make_client()
    with pytest.raises(BpmError) as e:
        core.execute("sort", PID, Options(name="Other"), apply=True, client=c, resolver=fake_resolver())
    assert e.value.code == "duplicate_name"
    with pytest.raises(BpmError) as e:
        c.add_to_new_playlist(PID, ["spotify:track:1"])           # not created by us
    assert e.value.code == "refused"


def test_scan_by_playlist_name():
    c, _ = make_client()
    c.playlist_info = lambda pid: {"id": pid, "name": "Other", "url": None}
    c.playlist_tracks = lambda pid: ([tr("S", "Art", "ISRC1")], [])
    res = core.execute("scan", "other", Options(), client=c, resolver=fake_resolver())
    assert res["coverage"]["with_bpm"] == 1


# ---------------- MCP ----------------
def test_mcp_dry_run_vs_confirm():
    from spotify_bpm import mcp
    c, http = make_client()
    core.build_resolver = lambda o: fake_resolver()
    out = mcp.call_tool("sort", {"playlist": PID}, c)
    assert out["applied"] is False and "DRY RUN" in out["note"]
    assert not [r for r in http.requests if r[0] == "POST"]
    out = mcp.call_tool("sort", {"playlist": PID, "confirm": True}, c)
    assert out["applied"] and out["created"][0]["tracks"] == 3
    out = mcp.call_tool("scan", {"playlist": PID, "confirm": True}, c)   # scan never writes
    assert out["applied"] is False
    r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert {t["name"] for t in r["result"]["tools"]} == {"playlists", "scan", "sort", "group", "split", "filter"}
    r = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}})
    assert r["result"]["serverInfo"]["name"] == "spotify-bpm"


# ---------------- auth ----------------
def test_pkce_challenge_rfc7636_vector():
    from spotify_bpm.auth import code_challenge
    assert code_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_refresh_persists_rotated_refresh_token(tmp_path, monkeypatch):
    from spotify_bpm import auth, paths
    monkeypatch.setenv("SPOTIFY_BPM_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "a" * 32)

    class H:
        def request(self, method, url, data=None, headers=None, **kw):
            assert b"grant_type=refresh_token" in data and b"refresh_token=OLD" in data
            return 200, {}, json.dumps({"access_token": "NEWA", "expires_in": 3600, "refresh_token": "NEWR"}).encode()
    old = {"access_token": "x", "refresh_token": "OLD", "expires_at": 0, "scope": "s"}
    auth.refresh(old, H(), now=lambda: 1000)
    saved = json.loads(paths.token_file().read_text())
    assert saved["refresh_token"] == "NEWR" and saved["access_token"] == "NEWA" and saved["expires_at"] == 4600
    assert oct(paths.token_file().stat().st_mode & 0o777) == "0o600"

    class H2(H):
        def request(self, *a, **k):
            return 200, {}, json.dumps({"access_token": "A2", "expires_in": 60}).encode()
    auth.refresh(saved, H2(), now=lambda: 0)
    assert json.loads(paths.token_file().read_text())["refresh_token"] == "NEWR"   # kept when not rotated


def test_parse_callback():
    from spotify_bpm.auth import parse_callback
    q = parse_callback('"http://127.0.0.1:8888/callback?code=AQD&state=st"')
    assert q["code"] == "AQD" and q["state"] == "st"
    with pytest.raises(BpmError):
        parse_callback("http://127.0.0.1:8888/callback?error=access_denied")
    with pytest.raises(BpmError):
        parse_callback("http://127.0.0.1:8888/callback")
