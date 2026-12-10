"""Build a benchmark set from the Groove MIDI Dataset (Google Magenta, CC BY 4.0).

Downloads the MIDI-only release (~3 MB), renders each selected 4/4 "beat" performance to audio with a
tiny built-in drum synthesizer (no third-party samples), crops the first 30 s, and writes a manifest.
The reference tempo is the metronome tempo the drummer played to. Rendered audio stays local.

    pip install mido numpy
    python -m bench.groove --out bench-data/groove --per-genre 25

Citation: Gillick, Roberts, Engel, Eck, Bamman. "Learning to Groove with Inverse Sequence
Transformations." ICML 2019. https://magenta.tensorflow.org/datasets/groove
"""
from __future__ import annotations

import argparse
import csv
import io
import math
import os
import random
import urllib.request
import wave
import zipfile

URL = "https://storage.googleapis.com/magentadata/datasets/groove/groove-v1.0.0-midionly.zip"
SR = 22050


def _hits():
    import numpy as np
    rs = np.random.RandomState(7)
    t = np.arange(int(0.35 * SR)) / SR

    def env(d):
        return np.exp(-t / d)
    noise = rs.randn(len(t))
    hp = np.diff(np.concatenate([[0], noise]))           # crude high-pass
    kick = np.sin(2 * math.pi * (50 + 80 * np.exp(-t * 40)) * t) * env(0.12)
    snare = 0.6 * noise * env(0.06) + 0.4 * np.sin(2 * math.pi * 190 * t) * env(0.05)
    hat_c = 0.35 * hp * env(0.015)
    hat_o = 0.30 * hp * env(0.12)
    ride = 0.25 * hp * env(0.25) + 0.05 * np.sin(2 * math.pi * 3200 * t) * env(0.3)
    crash = 0.35 * hp * env(0.35)

    def tom(f):
        return np.sin(2 * math.pi * f * t) * env(0.15)
    m = {}
    for n in (35, 36):
        m[n] = kick
    for n in (37, 38, 39, 40):
        m[n] = snare
    for n in (42, 44, 22):
        m[n] = hat_c
    for n in (46, 26):
        m[n] = hat_o
    for n in (51, 53, 59):
        m[n] = ride
    for n in (49, 52, 55, 57):
        m[n] = crash
    for n, f in ((41, 90), (43, 110), (45, 130), (47, 150), (48, 175), (50, 200), (58, 160)):
        m[n] = tom(f)
    return {k: v.astype("float32") for k, v in m.items()}


def render(midi_bytes: bytes, seconds: float = 30.0):
    import mido
    import numpy as np
    hits = _hits()
    mid = mido.MidiFile(file=io.BytesIO(midi_bytes))
    y = np.zeros(int((seconds + 1) * SR), np.float32)
    t = 0.0
    for msg in mid:                       # iterating a MidiFile yields messages with time in seconds
        t += msg.time
        if t > seconds:
            break
        if msg.type == "note_on" and msg.velocity > 0:
            h = hits.get(msg.note)
            if h is None:
                continue
            s = int(t * SR)
            e = min(len(y), s + len(h))
            y[s:e] += h[: e - s] * (msg.velocity / 127.0)
    y = y[: int(seconds * SR)]
    peak = float(np.abs(y).max()) or 1.0
    return y / peak * 0.8


def write_wav(path: str, y) -> None:
    import numpy as np
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bench.groove")
    ap.add_argument("--out", required=True)
    ap.add_argument("--zip", help="use an already downloaded groove-v1.0.0-midionly.zip")
    ap.add_argument("--per-genre", type=int, default=25)
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)
    os.makedirs(os.path.join(a.out, "audio"), exist_ok=True)
    data = open(a.zip, "rb").read() if a.zip else urllib.request.urlopen(URL, timeout=60).read()
    z = zipfile.ZipFile(io.BytesIO(data))
    info = list(csv.DictReader(io.TextIOWrapper(z.open("groove/info.csv"), encoding="utf-8")))
    pool = [r for r in info if r["beat_type"] == "beat" and r["time_signature"] == "4-4"
            and float(r["duration"]) >= a.seconds + 1]
    rnd = random.Random(a.seed)
    rnd.shuffle(pool)
    per: dict = {}
    rows = []
    for r in pool:
        genre = r["style"].split("/")[0]
        if per.get(genre, 0) >= a.per_genre:
            continue
        per[genre] = per.get(genre, 0) + 1
        rid = os.path.splitext(os.path.basename(r["midi_filename"]))[0] + "-" + r["drummer"]
        y = render(z.read("groove/" + r["midi_filename"]), a.seconds)
        rel = os.path.join("audio", rid + ".wav")
        write_wav(os.path.join(a.out, rel), y)
        rows.append({"id": rid, "path": rel, "bpm": r["bpm"], "genre": genre, "tags": "drums_only;live_drums;expressive",
                     "offset_s": 0, "duration_s": a.seconds, "dataset": "groove-midi-v1.0.0 (rendered)",
                     "license": "CC BY 4.0"})
    from .manifest import write
    write(os.path.join(a.out, "manifest.csv"), rows)
    print(f"wrote {len(rows)} excerpts: " + ", ".join(f"{g}={n}" for g, n in sorted(per.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
