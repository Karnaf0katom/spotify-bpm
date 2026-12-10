"""Beat This! backend - tested with a mocked tracker (the real model is an optional extra)."""
import pytest

np = pytest.importorskip("numpy")

from spotify_bpm import beatthis  # noqa: E402


def test_tempo_from_beats_linear_fit_handles_missed_and_extra_beats():
    period = 60 / 123.4
    beats = list(np.arange(0, 30, period) + 0.13)
    del beats[10]                       # missed beat
    beats.insert(20, beats[19] + 0.01)  # extra (double) detection
    bpm, cv, n = beatthis.tempo_from_beats(beats)
    assert abs(bpm - 123.4) < 0.05 and n >= 50


def test_analyze_signal_with_mock_tracker():
    period = 60 / 100.0
    beats = np.arange(0, 30, period)

    def fake(y, sr):
        return beats, beats[::4]
    a = beatthis.analyze_signal(np.zeros(22050 * 30, np.float32), tracker=fake, refine_level=False)
    assert abs(a.bpm - 100) < 0.01 and a.confidence == "high" and a.detector == beatthis.DETECTOR_VERSION
    assert {c["relation"] for c in a.candidates} == {"base", "half", "double"}


def test_analyze_signal_too_few_beats_abstains():
    a = beatthis.analyze_signal(np.zeros(1000, np.float32), tracker=lambda y, sr: ([0.1, 0.6], []))
    assert a.bpm is None and a.reason == "no_rhythm"


def test_missing_backend_gives_helpful_error(monkeypatch):
    import builtins
    real = builtins.__import__

    def imp(name, *a, **k):
        if name.startswith("beat_this"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", imp)
    monkeypatch.setattr(beatthis, "_TRACKER", None)
    from spotify_bpm.errors import BpmError
    with pytest.raises(BpmError) as e:
        beatthis._tracker()
    assert "[beat]" in e.value.message


def test_grid_level_with_comb_refinement():
    import sys
    sys.path.insert(0, __file__.rsplit("/", 1)[0])
    from test_detect import drums
    y = drums(126.0)
    off = np.arange(0, 30, 60 / 123.0)                    # grid at the right level but 2.4 % slow
    a = beatthis.analyze_signal(y, tracker=lambda y, sr: (off, off[::4]))
    assert abs(a.bpm - 126.0) < 0.3, a.bpm
