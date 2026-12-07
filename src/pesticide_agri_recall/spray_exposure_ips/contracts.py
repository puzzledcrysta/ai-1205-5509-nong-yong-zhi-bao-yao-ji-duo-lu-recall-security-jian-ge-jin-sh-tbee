"""Data contracts for IPS position debiasing and empty-hit metric safety."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ExposureRecord:
    """Historical spray-log exposure and click-through propensity record."""

    sku_id: str
    historical_slot: int
    historical_ctr: float
    relevance_grade: int = 0


@dataclass(frozen=True)
class DebiasedSkuRank:
    """Post-IPS debiased SKU ranking entry."""

    sku_id: str
    calibrated_prob: float
    propensity: float
    ips_weight: float
    debiased_score: float
    final_rank: int


@dataclass(frozen=True)
class MetricSummary:
    """Offline evaluation summary guarded against empty/zero-relevant pools."""

    ndcg_at_k: float
    mrr: float
    relevant_count: int
    zero_div_guarded: bool
    status_code: str


@dataclass(frozen=True)
class IpsDebiasResponse:
    """Output bundle from IPS position debiasing and metric evaluation."""

    query_id: str
    version_id: int
    config_hash: str
    ranked: tuple[DebiasedSkuRank, ...]
    metrics: MetricSummary
    cache_hit: bool
    status_code: str = "OK"
    diagnostics: dict[str, object] = field(default_factory=dict)
