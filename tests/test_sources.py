import json

import pytest

from spotify_bpm import evidence as ev
from spotify_bpm.errors import BpmError
from spotify_bpm.http import Http, HttpError
from spotify_bpm.sources import AcousticBrainz, DeezerMeta, GetSongBPM, ReccoBeats
from spotify_bpm.spotify import Track

A = "A" * 22
B = "B" * 22
C = "C" * 22


def T(tid, title="Song", artist="Artist", isrc=None, dur=200000):
    return Track(uri=f"spotify:track:{tid}", id=tid, title=title, artists=[artist], isrc=isrc, duration_ms=dur)


class FakeHttp:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get_json(self, url, params=None, headers=None):
        self.calls.append((url, params))
        for prefix, fn in self.routes:
            if url.startswith(prefix) or prefix in url:
                return fn(url, params)
        raise AssertionError(url)


def test_reccobeats_maps_by_returned_id_not_order_and_validates_isrc():
    def feats(url, params):
        ids = params["ids"].split(",")
        assert ids == [A, B, C]
        # deliberately out of order, plus an unrelated id
        return {"content": [
            {"id": "rb2", "href": f"https://open.spotify.com/track/{B}", "isrc": "WRONG", "tempo": 100.0},
            {"id": "rb1", "href": f"https://open.spotify.com/track/{A}", "isrc": "ISRCA", "tempo": 128.004},
            {"id": "zz", "href": "https://open.spotify.com/track/" + "Z" * 22, "tempo": 90}]}

    def track(url, params):
        return {"content": []}
    http = FakeHttp([("/audio-features", feats), ("/track", track)])
    out = ReccoBeats(http=http).lookup_many([T(A, isrc="ISRCA"), T(B, isrc="ISRCB"), T(C)])
    assert out[A].bpm == 128.0 and out[A].source == "reccobeats" and "Spotify ID" in out[A].match
    assert out[B].bpm is None and out[B].reason == ev.IDENTITY
    assert out[C].reason == ev.NO_MATCH


def test_reccobeats_batches_of_40_and_known_without_tempo():
    ids = [f"{i:022d}" for i in range(45)]
    seen = []

    def feats(url, params):
        seen.append(len(params["ids"].split(",")))
        return {"content": []}

    def track(url, params):
        return {"content": [{"href": f"https://open.spotify.com/track/{ids[0]}"}]} if ids[0] in params["ids"] else {"content": []}
    out = ReccoBeats(http=FakeHttp([("/audio-features", feats), ("/track", track)])).lookup_many([T(i) for i in ids])
    assert seen == [40, 5]
    assert out[ids[0]].reason == ev.NO_BPM and out[ids[1]].reason == ev.NO_MATCH


def test_reccobeats_rate_limit_is_transient_and_not_cacheable():
    def boom(url, params):
        raise HttpError(429, url, "")
    out = ReccoBeats(http=FakeHttp([("/audio-features", boom)])).lookup_many([T(A)])
    assert out[A].reason == ev.RATE_LIMITED and not out[A].cacheable


def test_getsongbpm_ranks_checks_version_and_rejects_ambiguous():
    def search(results):
        return FakeHttp([("getsong", lambda u, p: {"search": results})])
    t = T(A, "Song - Radio Edit")
    res = [{"song_title": "Song", "artist": {"name": "Artist"}, "tempo": "120"},
           {"song_title": "Song (Radio Edit)", "artist": {"name": "Artist"}, "tempo": "121"}]
    e = GetSongBPM("k", http=search(res)).lookup(t)
    assert e.bpm == 121 and e.confidence == "low"            # version matched, no duration -> low
    res = [{"song_title": "Song", "artist": {"name": "Artist"}, "tempo": "100"},
           {"song_title": "Song", "artist": {"name": "Artist"}, "tempo": "140"}]
    assert GetSongBPM("k", http=search(res)).lookup(T(A)).reason == ev.AMBIGUOUS
    res = [{"song_title": "Song", "artist": {"name": "Other"}, "tempo": "100"}]
    assert GetSongBPM("k", http=search(res)).lookup(T(A)).reason == ev.NO_MATCH
    res = [{"song_title": "Song", "artist": {"name": "Artist"}, "tempo": "100", "duration": 260}]
    assert GetSongBPM("k", http=search(res)).lookup(T(A)).reason == ev.NO_MATCH   # duration differs


def test_getsongbpm_default_throttle_under_3000_per_hour():
    g = GetSongBPM("k")
    assert g.http.min_interval >= 1.2 and 3600 / g.http.min_interval <= 3000


def test_http_spacing_is_shared_across_threads():
    from concurrent.futures import ThreadPoolExecutor
    sleeps = []

    class R:
        status = 200
        headers = {}

        def read(self):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    h = Http(min_interval=1.25, sleep=sleeps.append, opener=lambda req, timeout: R())
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda _: h.get_json("http://x"), range(4)))
    assert sum(sleeps) >= 1.25 * 3 - 0.1


def test_deezer_exact_isrc_without_bpm_is_not_replaced_by_fuzzy():
    def route(url, params):
        if "isrc:" in url:
            return {"id": 1, "bpm": 0, "title": "Song"}
        if "/search/" in url:
            return {"data": [{"id": 2, "title": "Song", "artist": {"name": "Artist"}, "duration": 200}]}
        return {"id": 2, "bpm": 128}
    http = FakeHttp([("deezer", route)])
    e = DeezerMeta(http=http).lookup(T(A, isrc="ISRC1"))
    assert e.bpm is None and e.reason == ev.NO_BPM
    assert not any("/search/" in u for u, _ in http.calls)
    assert not e.cacheable                                     # Deezer results are never cached


def test_acousticbrainz_flow_and_disagreement():
    def mb(url, params):
        return {"recordings": [{"id": "m1", "title": "Song", "length": 200000,
                                "artist-credit": [{"name": "Artist"}]}]}

    def ab(url, params):
        assert params["features"] == "rhythm.bpm"
        return {"m1": {"0": {"rhythm": {"bpm": 120.2}}, "1": {"rhythm": {"bpm": 60.1}}}}
    p = AcousticBrainz(mb_http=FakeHttp([("musicbrainz", mb)]), ab_http=FakeHttp([("acousticbrainz", ab)]))
    e = p.lookup(T(A, isrc="I"))
    assert e.bpm in (120.2, 60.1) and e.confidence == "low" and e.candidates
    assert p.lookup(T(A)).reason == ev.NO_MATCH                 # needs ISRC
