"""IPS propensity clipping, position debiasing, and zero-relevant metric guards."""

from __future__ import annotations

import math

from .contracts import DebiasedSkuRank, ExposureRecord, MetricSummary


def compute_propensity(slot: int, decay_alpha: float = 0.65, clip_min: float = 0.08) -> tuple[float, float]:
    """Compute examination propensity 1 / slot^alpha with lower clip bound."""
    safe_slot = max(1, int(slot))
    raw_prop = safe_slot ** (-max(0.0, float(decay_alpha)))
    clipped = max(float(clip_min), min(1.0, raw_prop))
    ips_weight = 1.0 / clipped
    return clipped, ips_weight


def safe_ndcg_mrr(
    ordered_sku_ids: list[str],
    relevance_grades: dict[str, int],
    k: int = 5,
) -> MetricSummary:
    """Evaluate NDCG@K and MRR with explicit zero-relevant and empty-pool guards."""
    if not ordered_sku_ids:
        return MetricSummary(
            ndcg_at_k=0.0,
            mrr=0.0,
            relevant_count=0,
            zero_div_guarded=True,
            status_code="EMPTY_POST_VETO",
        )

    positive_grades = [max(0, int(relevance_grades.get(sid, 0))) for sid in relevance_grades]
    rel_count = sum(1 for g in positive_grades if g > 0)
    if rel_count == 0:
        return MetricSummary(
            ndcg_at_k=0.0,
            mrr=0.0,
            relevant_count=0,
            zero_div_guarded=True,
            status_code="NO_RELEVANT_HITS",
        )

    cutoff = max(1, min(k, len(ordered_sku_ids)))
    dcg = 0.0
    mrr = 0.0
    for idx, sku_id in enumerate(ordered_sku_ids[:cutoff], start=1):
        rel = max(0, int(relevance_grades.get(sku_id, 0)))
        if rel > 0:
            dcg += (2.0**rel - 1.0) / math.log2(idx + 1)
            if mrr == 0.0:
                mrr = 1.0 / idx

    ideal_grades = sorted((g for g in positive_grades if g > 0), reverse=True)[:cutoff]
    idcg = sum((2.0**g - 1.0) / math.log2(idx + 1) for idx, g in enumerate(ideal_grades, start=1))
    ndcg = (dcg / idcg) if idcg > 0.0 else 0.0
    return MetricSummary(
        ndcg_at_k=round(ndcg, 6),
        mrr=round(mrr, 6),
        relevant_count=rel_count,
        zero_div_guarded=False,
        status_code="OK",
    )


def apply_ips_rerank(
    calibrated_items: list[tuple[str, float]],
    exposure_map: dict[str, ExposureRecord],
    decay_alpha: float = 0.65,
    clip_min: float = 0.08,
    boost_weight: float = 0.35,
) -> list[DebiasedSkuRank]:
    """Re-weight calibrated probabilities using clipped IPS weights to recover tail items."""
    if not calibrated_items:
        return []

    scored: list[tuple[float, str, float, float, float]] = []
    # Normalize IPS multiplier around slot=1 baseline so boost scales smoothly
    max_ips = 1.0 / max(1e-6, clip_min)
    for sku_id, cal_prob in calibrated_items:
        exp = exposure_map.get(sku_id)
        if exp is None:
            prop, ips_w = 1.0, 1.0
            ctr_signal = 0.0
        else:
            prop, ips_w = compute_propensity(exp.historical_slot, decay_alpha=decay_alpha, clip_min=clip_min)
            ctr_signal = max(0.0, float(exp.historical_ctr))
        norm_ips = (ips_w - 1.0) / max(1e-6, max_ips - 1.0)
        debias_bonus = float(boost_weight) * norm_ips * (0.5 + ctr_signal)
        final_score = float(cal_prob) + debias_bonus
        scored.append((final_score, sku_id, cal_prob, prop, ips_w))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [
        DebiasedSkuRank(
            sku_id=sku_id,
            calibrated_prob=round(cal_prob, 8),
            propensity=round(prop, 6),
            ips_weight=round(ips_w, 6),
            debiased_score=round(score, 8),
            final_rank=idx,
        )
        for idx, (score, sku_id, cal_prob, prop, ips_w) in enumerate(scored, start=1)
    ]
