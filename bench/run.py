"""Run a detector over a manifest and report Accuracy1/2 etc. No --range folding is applied.

    python -m bench.run bench-data/groove/manifest.csv --backend numpy --out results-numpy.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import manifest, metrics


def _analyzer(backend: str):
    from spotify_bpm.detect import SR, decode_audio
    if backend == "beatthis":
        from spotify_bpm import beatthis

        def run(y):
            return beatthis.analyze_signal(y, SR)
    else:
        from spotify_bpm import detect

        def run(y):
            return detect.analyze(y, SR)
    return decode_audio, SR, run


def evaluate(rows: list, backend: str = "numpy", workers: int = 1) -> list:
    decode, sr, run = _analyzer(backend)

    def one(r):
        y = decode(r["path"])
        a, b = int(r["offset_s"] * sr), int((r["offset_s"] + r["duration_s"]) * sr)
        seg = y[a:b]
        t0 = time.perf_counter()
        try:
            res = run(seg)
            pred, conf, why = res.bpm, res.confidence, res.selection_reason
        except Exception as e:  # noqa: BLE001
            pred, conf, why = None, "error", str(e)
        lat = time.perf_counter() - t0
        return {"id": r["id"], "genre": r.get("genre"), "tags": r.get("tags"), "ref": r["bpm"], "pred": pred,
                "confidence": conf, "latency_s": lat, "kind": metrics.error_kind(pred, r["bpm"]), "why": why}
    with ThreadPoolExecutor(max(1, workers)) as ex:
        return list(ex.map(one, rows))


def markdown(name: str, overall: dict, groups: dict) -> str:
    cols = ["n", "coverage_pct", "accuracy1_pct", "accuracy1_among_accepted_pct", "accuracy2_pct", "within_1bpm_pct",
            "half_error_pct", "double_error_pct", "triple_related_error_pct", "other_error_pct"]
    head = "| group | " + " | ".join(c.replace("_pct", " %").replace("_", " ") for c in cols) + " |"
    lines = [f"### {name}", "", head, "|" + "---|" * (len(cols) + 1)]
    for g, m in [("**all**", overall)] + list(groups.items()):
        lines.append(f"| {g} | " + " | ".join("" if m.get(c) is None else str(m.get(c)) for c in cols) + " |")
    lines += ["", f"Accuracy1 by confidence: {overall['accuracy1_by_confidence_pct']} (counts {overall['confidence_counts']})",
              f"Pairwise ordering: {overall['pairwise_order_pct']} %. Latency median {overall['latency_median_s']} s, "
              f"p95 {overall['latency_p95_s']} s (analysis only, decode excluded)."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bench.run")
    ap.add_argument("manifest")
    ap.add_argument("--backend", choices=["numpy", "beatthis"], default="numpy")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", help="write per-item results + metrics JSON")
    ap.add_argument("--report", help="write a markdown report")
    a = ap.parse_args(argv)
    rows = manifest.read(a.manifest)
    if a.limit:
        rows = rows[: a.limit]
    items = evaluate(rows, a.backend, a.workers)
    overall, groups = metrics.summarize(items), metrics.by_group(items)
    md = markdown(f"{a.backend} on {a.manifest} ({len(items)} excerpts)", overall, groups)
    print(md)
    if a.out:
        json.dump({"backend": a.backend, "overall": overall, "by_genre": groups, "items": items},
                  open(a.out, "w"), indent=1)
    if a.report:
        open(a.report, "w").write(md + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
