import json
import os

import pytest

from spotify_bpm import evidence as ev
from spotify_bpm.cache import BpmCache
from spotify_bpm.evidence import Evidence
from spotify_bpm.resolve import LocalDetector, Resolver, make_rows
from spotify_bpm.sources import Provider
from spotify_bpm.spotify import Track

A, B, C = "A" * 22, "B" * 22, "C" * 22


def T(tid, title="Song", isrc=None):
    return Track(uri=f"spotify:track:{tid}", id=tid, title=title, artists=["Artist"], isrc=isrc, duration_ms=200000)


class P(Provider):
    def __init__(self, name, table, version="1", conf="medium", reason=ev.NO_MATCH):
        self.name, self.table, self.version, self.conf, self.reason = name, table, version, conf, reason
        self.calls = []

    def lookup_many(self, tracks):
        self.calls.append(sorted(t.id for t in tracks))
        return {t.id: (Evidence(self.name, bpm=self.table[t.id], confidence=self.conf, version=self.version)
                       if self.table.get(t.id) else ev.fail(self.name, self.reason, version=self.version))
                for t in tracks}


def test_chain_order_and_failure_reasons_exported():
    rb = P("reccobeats", {A: 120.0})
    gsb = P("getsongbpm", {B: 99.0})
    res = Resolver([rb, gsb]).resolve_many([T(A), T(B), T(C)])
    assert gsb.calls == [[B, C]]                      # only what the first source missed
    rows = make_rows([T(A), T(B), T(C)], res)
    assert [r["source"] for r in rows] == ["reccobeats", "getsongbpm", ""]
    assert rows[2]["reason"] == "reccobeats:no_match; getsongbpm:no_match"
    assert len(rows[2]["evidence"]) == 2


def test_locked_override_beats_everything_unlocked_is_fallback():
    rb = P("reccobeats", {A: 120.0, B: 130.0})
    ov = {A: {"bpm": 60.0, "locked": True}, B: {"bpm": 65.0, "locked": False}, C: {"bpm": 70.0, "locked": False}}
    res = Resolver([rb], overrides=ov).resolve_many([T(A), T(B), T(C)])
    assert (res[0].chosen.bpm, res[0].chosen.source) == (60.0, "override")
    assert res[1].chosen.bpm == 130.0                  # a source wins over an unlocked override
    assert (res[2].chosen.bpm, res[2].chosen.confidence) == (70.0, "medium")
    assert rb.calls == [[B, C]]                         # locked track never looked up


def test_min_confidence_skips_low_and_tries_next_source():
    low = P("reccobeats", {A: 120.0, B: 80.0}, conf="low")
    med = P("getsongbpm", {A: 121.0})
    res = Resolver([low, med], min_confidence="medium").resolve_many([T(A), T(B)])
    assert res[0].chosen.source == "getsongbpm"
    assert res[1].chosen is None and "low_confidence" in res[1].reasons


def test_rate_limited_is_not_cached_but_no_match_is(tmp_path):
    cache = BpmCache(tmp_path / "c.json")
    p = P("reccobeats", {}, reason=ev.RATE_LIMITED)
    Resolver([p], cache=cache).resolve_many([T(A)])
    Resolver([p], cache=cache).resolve_many([T(A)])
    assert len(p.calls) == 2
    q = P("getsongbpm", {})
    Resolver([q], cache=cache).resolve_many([T(B)])
    Resolver([q], cache=cache).resolve_many([T(B)])
    assert len(q.calls) == 1


def test_cache_v2_schema_per_source_and_version_invalidation(tmp_path):
    path = tmp_path / "c.json"
    p1 = P("reccobeats", {A: 128.0}, version="rb-1")
    Resolver([p1], cache=BpmCache(path)).resolve_many([T(A, isrc="I1")])
    d = json.loads(path.read_text())
    assert d["schema"] == 2 and d["entries"]["isrc:I1"]["reccobeats"]["bpm"] == 128.0
    p1b = P("reccobeats", {A: 999.0}, version="rb-1")
    r = Resolver([p1b], cache=BpmCache(path)).resolve_many([T(A, isrc="I1")])
    assert r[0].chosen.bpm == 128.0 and r[0].chosen.cached and p1b.calls == []
    p2 = P("reccobeats", {A: 127.0}, version="rb-2")          # new provider version -> re-run
    r = Resolver([p2], cache=BpmCache(path)).resolve_many([T(A, isrc="I1")])
    assert r[0].chosen.bpm == 127.0 and p2.calls == [[A]]


def test_old_schema_cache_is_ignored(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"isrc:I1": {"bpm": 100, "source": "deezer"}}))
    assert BpmCache(path).data == {"schema": 2, "entries": {}}


def test_detection_cache_depends_on_detector_config_and_audio_hash(tmp_path):
    f = tmp_path / "a.wav"
    f.write_bytes(b"one")
    calls = []

    class A_:
        bpm, reason, confidence, candidates, selection_reason = 100.0, "", "high", [], "x"
        analysis_scope, variability, offset_s, duration_s, windows = "file", False, 0.0, 30.0, []

    def analyzer(p):
        calls.append(p)
        return A_()
    cache = BpmCache(tmp_path / "c.json")
    det = LocalDetector({A: str(f)}, analyzer=analyzer)
    r = Resolver([det], cache=cache).resolve_many([T(A)])
    assert r[0].chosen.source == "detect" and r[0].chosen.analysis_scope == "file"
    Resolver([LocalDetector({A: str(f)}, analyzer=analyzer)], cache=cache).resolve_many([T(A)])
    assert len(calls) == 1                                  # cached
    f.write_bytes(b"two")                                   # audio changed -> re-analyze
    Resolver([LocalDetector({A: str(f)}, analyzer=analyzer)], cache=cache).resolve_many([T(A)])
    assert len(calls) == 2
    r = Resolver([LocalDetector({}, analyzer=analyzer)], cache=cache).resolve_many([T(B)])
    assert r[0].reasons == "detect:no_audio"


def test_detect_flag_without_audio_map_explains(tmp_path):
    from spotify_bpm import core
    from spotify_bpm.errors import BpmError
    with pytest.raises(BpmError) as e:
        core.build_resolver(core.Options(detect=True))
    assert "audio-map" in e.value.message


def test_audio_map_csv_and_json(tmp_path):
    from spotify_bpm.audiomap import load_audio_map
    (tmp_path / "m.csv").write_text(f"spotify_id,path\nhttps://open.spotify.com/track/{A}?si=1,a.flac\n")
    assert load_audio_map(str(tmp_path / "m.csv")) == {A: str(tmp_path / "a.flac")}
    (tmp_path / "m.json").write_text(json.dumps({f"spotify:track:{B}": "/abs/b.mp3"}))
    assert load_audio_map(str(tmp_path / "m.json")) == {B: "/abs/b.mp3"}


def test_override_persistence(tmp_path, monkeypatch):
    from spotify_bpm import overrides
    monkeypatch.setenv("SPOTIFY_BPM_CONFIG_DIR", str(tmp_path))
    overrides.set_override(f"https://open.spotify.com/track/{A}?si=x", 87.5, True, note="tapped")
    assert overrides.load()[A]["locked"] and overrides.load()[A]["bpm"] == 87.5
    assert overrides.clear_override(A) and overrides.load() == {}
    from spotify_bpm.errors import BpmError
    with pytest.raises(BpmError):
        overrides.set_override(A, 5, True)
