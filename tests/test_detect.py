import math
import shutil

import pytest

np = pytest.importorskip("numpy")

from spotify_bpm.detect import estimate_tempo, SR


def click_track(bpm, seconds=30, sr=SR, accent=True):
    y = np.zeros(int(seconds * sr), dtype=np.float32)
    period = 60.0 / bpm
    t = np.arange(0, int(0.05 * sr)) / sr
    thump = (np.sin(2 * math.pi * 80 * t) * np.exp(-t * 60)).astype(np.float32)
    hat = (np.random.RandomState(0).randn(len(t)) * np.exp(-t * 200)).astype(np.float32) * 0.5
    k = 0
    while k * period < seconds - 0.1:
        s = int(k * period * sr)
        y[s:s + len(t)] += thump * (1.0 if (k % 4 == 0 or not accent) else 0.7)
        h = int((k + 0.5) * period * sr)
        if h + len(t) < len(y):
            y[h:h + len(t)] += hat
        k += 1
    return y


@pytest.mark.parametrize("bpm", [90, 100, 124, 140])
def test_estimate_tempo_on_synthetic_beat(bpm):
    est = estimate_tempo(click_track(bpm))
    assert est is not None
    # allow exact or octave error; octave errors are what --range exists to fix
    assert min(abs(est - bpm), abs(est - 2 * bpm), abs(est - bpm / 2)) < 3, est


def test_silence_has_no_tempo():
    assert estimate_tempo(np.zeros(SR * 10, dtype=np.float32)) is None
