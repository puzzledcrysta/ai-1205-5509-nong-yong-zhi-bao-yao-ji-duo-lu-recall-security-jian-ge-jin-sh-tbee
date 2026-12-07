"""Welford z-score, quantile/RRF rank fusion, and stable softmax."""

from __future__ import annotations

import math
from decimal import Decimal, getcontext
from typing import Iterable


def welford_mean_std(values: Iterable[float], eps: float = 1e-12) -> tuple[float, float, float]:
    """Single-pass Welford mean and stabilized standard deviation."""
    count = 0
    mean = 0.0
    m2 = 0.0
    for raw in values:
        x = float(raw)
        count += 1
        delta = x - mean
        mean += delta / count
        delta2 = x - mean
        m2 += delta * delta2
    if count == 0:
        return 0.0, 0.0, math.sqrt(eps)
    variance = max(0.0, m2 / count)
    std = math.sqrt(variance + eps)
    return mean, variance, std


def welford_zscore_map(scores: dict[str, float], eps: float = 1e-12) -> tuple[dict[str, float], float, float]:
    """Standardize channel scores via Welford single-pass reduction."""
    if not scores:
        return {}, 0.0, 0.0
    ordered_keys = sorted(scores)
    mean, variance, std = welford_mean_std((scores[k] for k in ordered_keys), eps=eps)
    if variance <= eps * 0.5:
        # Constant channel carries zero discrimination; map cleanly to 0.0 without NaN
        return {k: 0.0 for k in ordered_keys}, mean, variance
    return {k: (scores[k] - mean) / std for k in ordered_keys}, mean, variance


def quantile_rank_map(scores: dict[str, float]) -> dict[str, float]:
    """Convert raw channel scores into scale-invariant [0, 1] quantile scores."""
    if not scores:
        return {}
    n = len(scores)
    if n == 1:
        only_key = next(iter(scores))
        return {only_key: 1.0}
    ordered = sorted(scores.items(), key=lambda kv: (kv[1], kv[0]))
    out: dict[str, float] = {}
    idx = 0
    while idx < n:
        end = idx + 1
        while end < n and ordered[end][1] == ordered[idx][1]:
            end += 1
        avg_rank = 0.5 * (idx + end - 1)
        q_val = avg_rank / (n - 1)
        for pos in range(idx, end):
            out[ordered[pos][0]] = q_val
        idx = end
    return out


def rrf_rank_map(scores: dict[str, float], rrf_k: int = 60) -> dict[str, float]:
    """Compute Reciprocal Rank Fusion contributions 1 / (k + rank)."""
    if not scores:
        return {}
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return {sku_id: 1.0 / (rrf_k + rank) for rank, (sku_id, _) in enumerate(ordered, start=1)}


def stable_softmax(logits: list[float], temperature: float = 1.0) -> list[float]:
    """Max-shifted numerically stable softmax preventing exp overflow/underflow."""
    if not logits:
        return []
    temp = max(1e-6, float(temperature))
    scaled = [float(x) / temp for x in logits]
    peak = max(scaled)
    exps = [math.exp(x - peak) for x in scaled]
    denom = math.fsum(exps)
    if denom <= 0.0 or not math.isfinite(denom):
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [val / denom for val in exps]


def decimal_softmax_oracle(logits: list[float], temperature: float = 1.0) -> list[float]:
    """High-precision Decimal reference oracle for verifying  numerical parity."""
    if not logits:
        return []
    getcontext().prec = 60
    temp = Decimal(str(max(1e-6, float(temperature))))
    scaled = [Decimal(str(x)) / temp for x in logits]
    peak = max(scaled)
    exps = [(x - peak).exp() for x in scaled]
    total = sum(exps, Decimal(0))
    return [float(val / total) for val in exps]
