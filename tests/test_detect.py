"""Detector tests, split into: exact tempo (main gate), octave-tolerant (diagnostic) and abstention."""
import math

import pytest

np = pytest.importorskip("numpy")

from spotify_bpm.detect import SR, analyze, refine, onset_envelopes  # noqa: E402


def drums(bpm, seconds=30.0, kick="every", snare=True, hats=True, swing=0.0, seed=0, noise=0.003):
    """Kick / snare / hi-hat pattern. kick='every' (four-on-the-floor) or 'one-three'."""
    rs = np.random.RandomState(seed)
    y = np.zeros(int(seconds * SR), np.float32)
    p = 60.0 / bpm
    t = np.arange(int(0.06 * SR)) / SR
    k_ = (np.sin(2 * math.pi * 55 * t) * np.exp(-t * 35)).astype(np.float32)
    s_ = (rs.randn(len(t)) * np.exp(-t * 30)).astype(np.float32) * 0.5
    h_ = (rs.randn(len(t)) * np.exp(-t * 250)).astype(np.float32) * 0.2
    n = 0
    while (n + 1) * p < seconds:
        st = int(n * p * SR)
        if kick == "every" or n % 2 == 0:
            y[st:st + len(t)] += k_
        if snare and n % 2 == 1:
            y[st:st + len(t)] += s_
        if hats:
            for q in (0.0, 0.5 + swing):
                h = int((n + q) * p * SR)
                if h + len(t) < len(y):
                    y[h:h + len(t)] += h_
        n += 1
    return y + rs.randn(len(y)).astype(np.float32) * noise


# ---------- exact tempo: must hit the annotated level within 1 BPM ----------
@pytest.mark.parametrize("bpm", [96, 110, 124, 128, 140])
def test_exact_tempo_four_on_the_floor(bpm):
    a = analyze(drums(bpm))
    assert a.bpm is not None and abs(a.bpm - bpm) <= 1.0, (a.bpm, a.candidates)


@pytest.mark.parametrize("bpm", [85, 96, 110, 124])
def test_exact_tempo_backbeat(bpm):
    a = analyze(drums(bpm, kick="one-three"))
    assert a.bpm is not None and abs(a.bpm - bpm) <= 1.0, (a.bpm, a.candidates)


@pytest.mark.parametrize("bpm", [145, 155])
def test_no_three_halves_error_on_backbeat(bpm):
    # v1 returned ~2/3 of the tempo (e.g. 103 for 155) on patterns like this; v2 may pick an octave
    # level, but never a 2/3 or 3/2 relative
    a = analyze(drums(bpm, kick="one-three"))
    assert a.bpm is not None
    assert min(abs(a.bpm - bpm * m) / (bpm * m) for m in (0.5, 1, 2)) < 0.02, (a.bpm, a.candidates)


def test_refine_has_sub_frame_precision():
    y = drums(127.3)
    env = onset_envelopes(y)[0][0]
    assert abs(refine(env, SR / 256, 126.8) - 127.3) < 0.1


# ---------- octave tolerant: diagnostic only (beat level may legitimately differ) ----------
@pytest.mark.parametrize("bpm", [70, 170, 180])
def test_octave_tolerant_and_alternatives_reported(bpm):
    a = analyze(drums(bpm, kick="one-three"))
    assert a.bpm is not None
    assert min(abs(a.bpm - bpm * m) / (bpm * m) for m in (0.5, 1, 2)) < 0.02, a.bpm
    if abs(a.bpm - bpm) / bpm > 0.04:
        # when the selected level is not the annotated one, the annotated level must be offered
        assert any(abs(c["bpm"] - bpm) / bpm < 0.03 for c in a.candidates), a.candidates
        assert a.confidence != "high"


def test_structured_result_fields():
    a = analyze(drums(128))
    assert a.analysis_scope == "file" and a.detector.startswith("numpy-acf-")
    assert len(a.windows) == 3 and a.consistent and not a.variability
    assert a.selection_reason and a.confidence in ("low", "medium", "high")
    for c in a.candidates:
        assert {"bpm", "acoustic", "prior", "total", "relation"} <= set(c)


def test_never_averages_metrical_alternatives():
    a = analyze(drums(80, kick="one-three"))
    for c in [a.bpm] + [c["bpm"] for c in a.candidates]:
        assert not (100 < c < 140 and abs(c - 120) < 5), "80/160 must never become ~120"


def test_tempo_change_sets_variability():
    y = np.concatenate([drums(100, 15, seed=1), drums(130, 15, seed=2)])
    a = analyze(y)
    assert a.variability or a.confidence == "low" or not a.consistent


# ---------- abstention ----------
def test_silence_abstains():
    a = analyze(np.zeros(SR * 30, np.float32))
    assert a.bpm is None and a.reason == "no_rhythm"


def test_white_noise_abstains():
    a = analyze(np.random.RandomState(1).randn(SR * 30).astype(np.float32) * 0.1)
    assert a.bpm is None and a.reason == "no_rhythm"


def test_sustained_tone_abstains():
    t = np.arange(SR * 30) / SR
    a = analyze((0.3 * np.sin(2 * math.pi * 220 * t)).astype(np.float32))
    assert a.bpm is None
