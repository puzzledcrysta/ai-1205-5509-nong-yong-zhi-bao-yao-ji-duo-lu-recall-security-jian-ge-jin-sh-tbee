"""Data contracts for multi-channel calibration and RRF/quantile fusion."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChannelScoreTable:
    """Raw channel scores aligned by SKU ID before compliance filtering and fusion."""

    query_id: str
    pest_scores: dict[str, float]
    chem_scores: dict[str, float]
    zone_scores: dict[str, float]
    allowed_sku_ids: tuple[str, ...]
    version_id: int
    config_hash: str


@dataclass(frozen=True)
class CalibratedCandidate:
    """Fused and calibrated candidate SKU with per-channel diagnostics."""

    sku_id: str
    fused_logit: float
    calibrated_prob: float
    rrf_score: float
    zscore_blend: float
    channel_zscores: dict[str, float] = field(default_factory=dict)
    rank: int = 0


@dataclass(frozen=True)
class CalibrationFusionResult:
    """Output bundle from calibrated multi-channel rank fusion."""

    query_id: str
    version_id: int
    config_hash: str
    candidates: tuple[CalibratedCandidate, ...]
    cache_hit: bool
    status_code: str = "OK"
    channel_stats: dict[str, dict[str, float]] = field(default_factory=dict)
