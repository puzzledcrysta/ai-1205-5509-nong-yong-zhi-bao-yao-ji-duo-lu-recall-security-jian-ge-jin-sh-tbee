"""Public service facade for IPS position debiasing and versioned cache invalidation."""

from __future__ import annotations

import hashlib
import json

from pesticide_agri_recall.agro_rank_calibrator.contracts import CalibrationFusionResult

from .contracts import ExposureRecord, IpsDebiasResponse
from .ips_debiaser import apply_ips_rerank, safe_ndcg_mrr


class SprayExposureIpsService:
    """Applies clipped IPS debiasing to calibrated candidates with config_hash caching."""

    def __init__(
        self,
        decay_alpha: float = 0.65,
        clip_min: float = 0.08,
        boost_weight: float = 0.35,
    ) -> None:
        self.decay_alpha = float(decay_alpha)
        self.clip_min = float(clip_min)
        self.boost_weight = float(boost_weight)
        self._cache: dict[str, IpsDebiasResponse] = {}
        self._seen_config_hash: str = ""

    def invalidate_on_hash_change(self, config_hash: str) -> bool:
        """Evict cached IPS results when compliance config_hash changes."""
        if self._seen_config_hash and self._seen_config_hash != config_hash:
            self._cache.clear()
            self._seen_config_hash = config_hash
            return True
        self._seen_config_hash = config_hash
        return False

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def _build_key(self, fusion: CalibrationFusionResult, top_k: int) -> str:
        raw = json.dumps(
            {
                "query_id": fusion.query_id,
                "config_hash": fusion.config_hash,
                "skus": [c.sku_id for c in fusion.candidates],
                "top_k": top_k,
                "alpha": self.decay_alpha,
                "clip": self.clip_min,
            },
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def debias_and_evaluate(
        self,
        fusion: CalibrationFusionResult,
        exposure_map: dict[str, ExposureRecord],
        top_k: int = 5,
    ) -> IpsDebiasResponse:
        """Debias calibrated candidates via IPS and compute guarded offline metrics."""
        self.invalidate_on_hash_change(fusion.config_hash)
        cache_key = self._build_key(fusion, top_k)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return IpsDebiasResponse(
                query_id=cached.query_id,
                version_id=cached.version_id,
                config_hash=cached.config_hash,
                ranked=cached.ranked,
                metrics=cached.metrics,
                cache_hit=True,
                status_code=cached.status_code,
                diagnostics=cached.diagnostics,
            )

        calibrated_pairs = [(c.sku_id, c.calibrated_prob) for c in fusion.candidates]
        reranked = apply_ips_rerank(
            calibrated_items=calibrated_pairs,
            exposure_map=exposure_map,
            decay_alpha=self.decay_alpha,
            clip_min=self.clip_min,
            boost_weight=self.boost_weight,
        )[: max(0, top_k)]

        rel_grades = {sid: exp.relevance_grade for sid, exp in exposure_map.items()}
        metrics = safe_ndcg_mrr([item.sku_id for item in reranked], rel_grades, k=max(1, top_k))
        status = metrics.status_code if not reranked else "OK"

        response = IpsDebiasResponse(
            query_id=fusion.query_id,
            version_id=fusion.version_id,
            config_hash=fusion.config_hash,
            ranked=tuple(reranked),
            metrics=metrics,
            cache_hit=False,
            status_code=status,
            diagnostics={
                "input_candidates": len(calibrated_pairs),
                "top_k": top_k,
                "clip_min": self.clip_min,
            },
        )
        self._cache[cache_key] = response
        return response
