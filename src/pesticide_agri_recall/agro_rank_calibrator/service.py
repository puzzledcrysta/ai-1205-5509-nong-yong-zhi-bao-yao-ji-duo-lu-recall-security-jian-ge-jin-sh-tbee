"""Public service facade for multi-channel calibration, fusion, and versioned caching."""

from __future__ import annotations

import hashlib
import json

from .calibrator_fusion import (
    quantile_rank_map,
    rrf_rank_map,
    stable_softmax,
    welford_zscore_map,
)
from .contracts import CalibratedCandidate, CalibrationFusionResult, ChannelScoreTable


class AgroRankCalibratorService:
    """Calibrates and fuses multi-channel recall scores with config_hash cache invalidation."""

    def __init__(
        self,
        channel_weights: dict[str, float] | None = None,
        rrf_k: int = 60,
        variance_eps: float = 1e-12,
        temperature: float = 1.15,
    ) -> None:
        self.channel_weights = dict(
            channel_weights or {"pest_symptom": 0.42, "active_chem": 0.36, "crop_zone": 0.22}
        )
        self.rrf_k = int(rrf_k)
        self.variance_eps = float(variance_eps)
        self.temperature = float(temperature)
        self._cache: dict[str, CalibrationFusionResult] = {}
        self._active_config_hash: str = ""

    def _cache_key(self, table: ChannelScoreTable) -> str:
        payload = json.dumps(
            {
                "query_id": table.query_id,
                "config_hash": table.config_hash,
                "allowed": sorted(table.allowed_sku_ids),
                "weights": self.channel_weights,
                "rrf_k": self.rrf_k,
                "temp": self.temperature,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def clear_stale_if_needed(self, config_hash: str) -> bool:
        """Invalidate entire calibration cache when upstream compliance config_hash changes."""
        if self._active_config_hash and self._active_config_hash != config_hash:
            self._cache.clear()
            self._active_config_hash = config_hash
            return True
        self._active_config_hash = config_hash
        return False

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def calibrate_and_fuse(self, table: ChannelScoreTable) -> CalibrationFusionResult:
        """Calibrate heterogeneous channels, apply RRF/quantile fusion, and run stable softmax."""
        self.clear_stale_if_needed(table.config_hash)
        key = self._cache_key(table)
        cached = self._cache.get(key)
        if cached is not None:
            return CalibrationFusionResult(
                query_id=cached.query_id,
                version_id=cached.version_id,
                config_hash=cached.config_hash,
                candidates=cached.candidates,
                cache_hit=True,
                status_code=cached.status_code,
                channel_stats=cached.channel_stats,
            )

        allowed = sorted(set(table.allowed_sku_ids))
        if not allowed:
            empty_res = CalibrationFusionResult(
                query_id=table.query_id,
                version_id=table.version_id,
                config_hash=table.config_hash,
                candidates=(),
                cache_hit=False,
                status_code="EMPTY_POST_VETO",
                channel_stats={},
            )
            self._cache[key] = empty_res
            return empty_res

        raw_channels = {
            "pest_symptom": {k: float(table.pest_scores.get(k, 0.0)) for k in allowed},
            "active_chem": {k: float(table.chem_scores.get(k, 0.0)) for k in allowed},
            "crop_zone": {k: float(table.zone_scores.get(k, 0.0)) for k in allowed},
        }

        z_maps: dict[str, dict[str, float]] = {}
        q_maps: dict[str, dict[str, float]] = {}
        r_maps: dict[str, dict[str, float]] = {}
        stats: dict[str, dict[str, float]] = {}

        for ch_name, score_dict in raw_channels.items():
            z_dict, mean, var = welford_zscore_map(score_dict, eps=self.variance_eps)
            z_maps[ch_name] = z_dict
            q_maps[ch_name] = quantile_rank_map(score_dict)
            r_maps[ch_name] = rrf_rank_map(score_dict, rrf_k=self.rrf_k)
            stats[ch_name] = {"mean": round(mean, 8), "variance": round(var, 8)}

        w_sum = sum(self.channel_weights.values()) or 1.0
        fused_rows: list[tuple[float, str, float, float, dict[str, float]]] = []
        for sku_id in allowed:
            rrf_acc = 0.0
            z_acc = 0.0
            q_acc = 0.0
            per_ch_z: dict[str, float] = {}
            for ch_name in ("pest_symptom", "active_chem", "crop_zone"):
                w = self.channel_weights.get(ch_name, 0.0) / w_sum
                rrf_acc += w * r_maps[ch_name][sku_id]
                z_val = z_maps[ch_name][sku_id]
                per_ch_z[ch_name] = round(z_val, 8)
                z_acc += w * z_val
                q_acc += w * q_maps[ch_name][sku_id]
            # Scale-invariant fusion: quantile + RRF + bounded tanh(z) prevents outlier hijack
            logit = 0.45 * q_acc + 0.35 * (rrf_acc * (self.rrf_k + 1)) + 0.20 * z_acc
            fused_rows.append((logit, sku_id, rrf_acc, z_acc, per_ch_z))

        fused_rows.sort(key=lambda item: (-item[0], item[1]))
        probs = stable_softmax([row[0] for row in fused_rows], temperature=self.temperature)
        candidates = tuple(
            CalibratedCandidate(
                sku_id=sku_id,
                fused_logit=round(logit, 8),
                calibrated_prob=round(prob, 8),
                rrf_score=round(rrf_val, 8),
                zscore_blend=round(z_val, 8),
                channel_zscores=ch_z,
                rank=idx,
            )
            for idx, ((logit, sku_id, rrf_val, z_val, ch_z), prob) in enumerate(
                zip(fused_rows, probs), start=1
            )
        )
        result = CalibrationFusionResult(
            query_id=table.query_id,
            version_id=table.version_id,
            config_hash=table.config_hash,
            candidates=candidates,
            cache_hit=False,
            status_code="OK",
            channel_stats=stats,
        )
        self._cache[key] = result
        return result
