import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bench import manifest, metrics  # noqa: E402


def test_accuracy_definitions():
    assert metrics.acc1(103.9, 100) and not metrics.acc1(104.1, 100)
    assert metrics.acc2(50, 100) and metrics.acc2(300, 100) and metrics.acc2(33.4, 100)
    assert not metrics.acc2(150, 100) and not metrics.acc1(None, 100)
    assert metrics.error_kind(200, 100) == "double" and metrics.error_kind(66.7, 100) == "two_thirds"
    assert metrics.error_kind(None, 100) == "abstain" and metrics.error_kind(120, 100) == "other"


def test_summary_counts_abstentions_and_ordering():
    items = [{"ref": 100, "pred": 100.5, "confidence": "high", "latency_s": 0.1, "genre": "a"},
             {"ref": 120, "pred": 60, "confidence": "low", "latency_s": 0.2, "genre": "a"},
             {"ref": 90, "pred": None, "confidence": "low", "latency_s": 0.3, "genre": "b"},
             {"ref": 140, "pred": 141, "confidence": "medium", "latency_s": 0.4, "genre": "b"}]
    m = metrics.summarize(items)
    assert m["n"] == 4 and m["coverage_pct"] == 75.0
    assert m["accuracy1_pct"] == 50.0 and m["accuracy1_among_accepted_pct"] == 66.7
    assert m["accuracy2_pct"] == 75.0 and m["half_error_pct"] == 25.0 and m["within_1bpm_pct"] == 50.0
    assert m["accuracy1_by_confidence_pct"] == {"high": 100.0, "low": 0.0, "medium": 100.0}
    assert m["pairwise_order_pct"] == pytest.approx(66.7)
    assert set(metrics.by_group(items)) == {"a", "b"}


def test_manifest_roundtrip(tmp_path):
    rows = [{"id": "x", "path": "audio/x.wav", "bpm": 120, "genre": "rock", "tags": "t", "offset_s": 0,
             "duration_s": 30, "dataset": "d", "license": "CC0"}]
    manifest.write(str(tmp_path / "m.csv"), rows)
    r = manifest.read(str(tmp_path / "m.csv"))[0]
    assert r["bpm"] == 120.0 and r["path"] == str(tmp_path / "audio/x.wav")


def test_groove_renderer_and_runner(tmp_path):
    pytest.importorskip("numpy")
    mido = pytest.importorskip("mido")
    from bench import groove, run
    mid = mido.MidiFile()
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(120)))
    for i in range(48):
        note = 36 if i % 2 == 0 else 38
        tr.append(mido.Message("note_on", note=note, velocity=100, time=0 if i == 0 else mid.ticks_per_beat))
        tr.append(mido.Message("note_on", note=42, velocity=80, time=0))
    import io
    buf = io.BytesIO()
    mid.save(file=buf)
    y = groove.render(buf.getvalue(), seconds=20)
    assert len(y) == 20 * groove.SR and abs(y).max() <= 0.81
    groove.write_wav(str(tmp_path / "a.wav"), y)
    manifest.write(str(tmp_path / "m.csv"), [{"id": "a", "path": "a.wav", "bpm": 120, "genre": "rock",
                                               "offset_s": 0, "duration_s": 20}])
    items = run.evaluate(manifest.read(str(tmp_path / "m.csv")), "numpy")
    assert abs(items[0]["pred"] - 120) < 1.0 and items[0]["kind"] == "correct"
