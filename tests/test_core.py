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
from spotify_bpm.spotify import SpotifyClient, Track

PID = "37i9dQZF1DXcBWIGoYBM5M"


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


# ---------------- fake providers ----------------
from spotify_bpm.evidence import Evidence
from spotify_bpm import evidence as ev
from spotify_bpm.sources import Provider


class FakeProvider(Provider):
    def __init__(self, name, table, version="1", confidence="medium"):
        self.name, self.table, self.version, self.conf = name, table, version, confidence
        self.calls = []

    def lookup_many(self, tracks):
        self.calls.append([t.id for t in tracks])
        out = {}
        for t in tracks:
            b = self.table.get(t.id)
            out[t.id] = Evidence(self.name, bpm=b, confidence=self.conf, version=self.version) if b else \
                ev.fail(self.name, ev.NO_MATCH, version=self.version)
        return out


def tr(title, artist, isrc=None, pos=1, dur=200000, tid=None):
    return Track(uri=f"spotify:track:{tid or title}", id=tid or title, title=title, artists=[artist], isrc=isrc,
                 duration_ms=dur, position=pos)


def test_make_rows_folds_range_but_keeps_raw():
    from spotify_bpm.resolve import TrackResult
    rows = make_rows([tr("A", "X")], [TrackResult(chosen=Evidence("reccobeats", bpm=60.0))], (80, 160))
    assert rows[0]["bpm"] == 120 and rows[0]["bpm_raw"] == 60.0 and rows[0]["fold_factor"] == 2.0


# ---------------- sorting / planning ----------------
def rows_of(*bpms):
    return [{"pos": i + 1, "uri": f"u{i}", "title": f"t{i}", "artist": "a", "album": "", "isrc": "", "bpm": b,
             "bpm_raw": b, "source": "reccobeats" if b else "", "confidence": "medium" if b else "",
             "reason": "" if b else "reccobeats:no_match", "cached": False} for i, b in enumerate(bpms)]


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
    assert c["by_source"] == {"reccobeats": 2, "none": 1}
    assert c["unknown_reasons"] == {"no_match": 1} and c["by_confidence"] == {"medium": 2}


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
    return Resolver([FakeProvider("reccobeats", {"1": 150.0, "2": 90.0})])


def test_execute_dry_run_creates_nothing():
    c, http = make_client()
    res = core.execute("sort", f"https://open.spotify.com/playlist/{PID}?si=abc", Options(), client=c,
                       resolver=fake_resolver())
    assert [r["title"] for r in res["plans"][0]["rows"]] == ["Song2", "Song1", "Song3"]   # slow -> fast, unknown last
    assert res["rows"][2]["reason"] == "reccobeats:no_match"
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
    c.playlist_tracks = lambda pid: ([tr("S", "Art", "ISRC1", tid="1")], [])
    res = core.execute("scan", "other", Options(), client=c, resolver=fake_resolver())
    assert res["coverage"]["with_bpm"] == 1


# ---------------- MCP ----------------
def test_mcp_is_read_only_and_policy_gated(monkeypatch):
    import datetime
    from spotify_bpm import mcp
    c, http = make_client()
    monkeypatch.setattr(core, "build_resolver", lambda o: fake_resolver())
    out = mcp.call_tool("sort", {"playlist": PID, "confirm": True}, c)      # confirm is ignored now
    assert out["applied"] is False and "never writes" in out["note"]
    assert not [r for r in http.requests if r[0] in ("POST", "PUT", "DELETE")]
    r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = r["result"]["tools"]
    assert {t["name"] for t in tools} == {"playlists", "scan", "sort", "group", "split", "filter"}
    assert all("confirm" not in t["inputSchema"].get("properties", {}) for t in tools)
    import io
    assert mcp.serve(io.StringIO(""), io.StringIO(), today=datetime.date(2027, 1, 7)) == 3
    assert mcp.serve(io.StringIO(""), io.StringIO(), today=datetime.date(2027, 1, 6)) == 0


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
