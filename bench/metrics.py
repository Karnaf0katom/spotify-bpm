"""Tempo-estimation metrics.

Accuracy1: |pred - ref| / ref <= 4%.  Accuracy2: same, allowing pred to match ref x {1/3, 1/2, 1, 2, 3}.
Abstentions (pred None) count as wrong in "over all" figures and are excluded from "among accepted"."""
from __future__ import annotations

import math
import statistics
from typing import Optional

FACTORS2 = (1 / 3, 0.5, 1.0, 2.0, 3.0)


def rel_err(pred: float, ref: float) -> float:
    return abs(pred - ref) / ref


def acc1(pred: Optional[float], ref: float, tol: float = 0.04) -> bool:
    return pred is not None and rel_err(pred, ref) <= tol


def acc2(pred: Optional[float], ref: float, tol: float = 0.04) -> bool:
    return pred is not None and any(rel_err(pred, ref * m) <= tol for m in FACTORS2)


def error_kind(pred: Optional[float], ref: float, tol: float = 0.04) -> str:
    if pred is None:
        return "abstain"
    for m, name in ((1.0, "correct"), (0.5, "half"), (2.0, "double"), (1 / 3, "third"), (3.0, "triple"),
                    (2 / 3, "two_thirds"), (1.5, "three_halves")):
        if rel_err(pred, ref * m) <= tol:
            return name
    return "other"


def _pct(n: int, d: int) -> Optional[float]:
    return round(100.0 * n / d, 1) if d else None


def summarize(items: list) -> dict:
    """items: [{ref, pred, confidence?, latency_s?, genre?}] -> metrics dict."""
    n = len(items)
    accepted = [x for x in items if x.get("pred") is not None]
    a1 = sum(acc1(x["pred"], x["ref"]) for x in items)
    a1_1 = sum(acc1(x["pred"], x["ref"], 0.01) for x in items)
    a2 = sum(acc2(x["pred"], x["ref"]) for x in items)
    w1 = sum(x["pred"] is not None and abs(x["pred"] - x["ref"]) <= 1.0 for x in items)
    kinds: dict = {}
    for x in items:
        k = error_kind(x["pred"], x["ref"])
        kinds[k] = kinds.get(k, 0) + 1
    lat = sorted(x["latency_s"] for x in items if x.get("latency_s") is not None)
    by_conf: dict = {}
    for x in accepted:
        c = x.get("confidence") or "?"
        t = by_conf.setdefault(c, [0, 0])
        t[0] += acc1(x["pred"], x["ref"])
        t[1] += 1
    # pairwise ordering: pairs whose reference tempi differ by > 4%
    pairs = ok = 0
    acc = [x for x in accepted]
    for i in range(len(acc)):
        for j in range(i + 1, len(acc)):
            a, b = acc[i], acc[j]
            if rel_err(max(a["ref"], b["ref"]), min(a["ref"], b["ref"])) <= 0.04:
                continue
            pairs += 1
            ok += (a["ref"] < b["ref"]) == (a["pred"] < b["pred"])
    return {
        "n": n,
        "coverage_pct": _pct(len(accepted), n),
        "accuracy1_pct": _pct(a1, n),
        "accuracy1_among_accepted_pct": _pct(sum(acc1(x["pred"], x["ref"]) for x in accepted), len(accepted)),
        "accuracy1_1pct_pct": _pct(a1_1, n),
        "within_1bpm_pct": _pct(w1, n),
        "accuracy2_pct": _pct(a2, n),
        "half_error_pct": _pct(kinds.get("half", 0), n),
        "double_error_pct": _pct(kinds.get("double", 0), n),
        "triple_related_error_pct": _pct(sum(kinds.get(k, 0) for k in ("third", "triple", "two_thirds", "three_halves")), n),
        "other_error_pct": _pct(kinds.get("other", 0), n),
        "error_kinds": kinds,
        "accuracy1_by_confidence_pct": {c: _pct(v[0], v[1]) for c, v in sorted(by_conf.items())},
        "confidence_counts": {c: v[1] for c, v in sorted(by_conf.items())},
        "pairwise_order_pct": _pct(ok, pairs),
        "latency_median_s": round(statistics.median(lat), 3) if lat else None,
        "latency_p95_s": round(lat[min(len(lat) - 1, math.ceil(0.95 * len(lat)) - 1)], 3) if lat else None,
    }


def by_group(items: list, key: str = "genre") -> dict:
    groups: dict = {}
    for x in items:
        groups.setdefault(x.get(key) or "?", []).append(x)
    return {g: summarize(v) for g, v in sorted(groups.items())}
