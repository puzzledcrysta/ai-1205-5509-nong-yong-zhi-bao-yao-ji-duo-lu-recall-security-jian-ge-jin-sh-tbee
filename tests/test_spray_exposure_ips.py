"""Independent unit tests for M6 spray_exposure_ips."""

from __future__ import annotations

import unittest

from pesticide_agri_recall.agro_rank_calibrator.contracts import (
    CalibratedCandidate,
    CalibrationFusionResult,
)
from pesticide_agri_recall.spray_exposure_ips import ExposureRecord, SprayExposureIpsService
from pesticide_agri_recall.spray_exposure_ips.ips_debiaser import compute_propensity, safe_ndcg_mrr


class TestSprayExposureIps(unittest.TestCase):
    def test_empty_post_veto_and_zero_relevant_metric_guard(self) -> None:
        """Empty post-veto pool & zero-relevant ground truth avoid div-by-zero."""
        empty_metrics = safe_ndcg_mrr([], {"S1": 3}, k=5)
        self.assertEqual(empty_metrics.status_code, "EMPTY_POST_VETO")
        self.assertTrue(empty_metrics.zero_div_guarded)
        self.assertEqual(empty_metrics.ndcg_at_k, 0.0)
        self.assertEqual(empty_metrics.mrr, 0.0)

        no_rel = safe_ndcg_mrr(["S1", "S2"], {"S1": 0, "S2": 0}, k=5)
        self.assertEqual(no_rel.status_code, "NO_RELEVANT_HITS")
        self.assertTrue(no_rel.zero_div_guarded)
        self.assertEqual(no_rel.ndcg_at_k, 0.0)

    def test_ips_position_debiasing_lifts_tail_high_ctr_item(self) -> None:
        """High-quality SKU suppressed at historical slot 8 recovers rank via IPS."""
        svc = SprayExposureIpsService(decay_alpha=0.65, clip_min=0.08, boost_weight=0.35)
        fusion = CalibrationFusionResult(
            query_id="Q-IPS",
            version_id=1,
            config_hash="h-ips-1",
            candidates=(
                CalibratedCandidate("HEAD-SKU", 1.2, 0.52, 0.015, 0.3, rank=1),
                CalibratedCandidate("TAIL-SKU", 1.1, 0.48, 0.014, 0.25, rank=2),
            ),
            cache_hit=False,
        )
        exposure = {
            "HEAD-SKU": ExposureRecord("HEAD-SKU", historical_slot=1, historical_ctr=0.22, relevance_grade=1),
            "TAIL-SKU": ExposureRecord("TAIL-SKU", historical_slot=8, historical_ctr=0.45, relevance_grade=3),
        }
        res = svc.debias_and_evaluate(fusion, exposure_map=exposure, top_k=2)
        self.assertEqual(res.ranked[0].sku_id, "TAIL-SKU")
        self.assertGreater(res.ranked[0].ips_weight, res.ranked[1].ips_weight)

    def test_propensity_clip_prevents_explosive_weights(self) -> None:
        prop, weight = compute_propensity(slot=5000, decay_alpha=0.8, clip_min=0.10)
        self.assertAlmostEqual(prop, 0.10, places=6)
        self.assertAlmostEqual(weight, 10.0, places=6)

    def test_ips_cache_evicted_on_config_hash_change(self) -> None:
        svc = SprayExposureIpsService()
        f1 = CalibrationFusionResult(
            query_id="Q-C",
            version_id=1,
            config_hash="hash-1",
            candidates=(CalibratedCandidate("S1", 1.0, 1.0, 0.01, 0.0, rank=1),),
            cache_hit=False,
        )
        exp = {"S1": ExposureRecord("S1", 3, 0.3, 2)}
        r1 = svc.debias_and_evaluate(f1, exp, top_k=3)
        r1_hit = svc.debias_and_evaluate(f1, exp, top_k=3)
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r1_hit.cache_hit)

        f2 = CalibrationFusionResult(
            query_id="Q-C",
            version_id=2,
            config_hash="hash-2",
            candidates=(CalibratedCandidate("S1", 1.0, 1.0, 0.01, 0.0, rank=1),),
            cache_hit=False,
        )
        r2 = svc.debias_and_evaluate(f2, exp, top_k=3)
        self.assertFalse(r2.cache_hit)
        self.assertEqual(svc.cache_size, 1)

    def test_perfect_ranking_yields_ndcg_and_mrr_one(self) -> None:
        metrics = safe_ndcg_mrr(["A", "B", "C"], {"A": 3, "B": 2, "C": 0}, k=3)
        self.assertEqual(metrics.status_code, "OK")
        self.assertAlmostEqual(metrics.ndcg_at_k, 1.0, places=6)
        self.assertAlmostEqual(metrics.mrr, 1.0, places=6)

    def test_empty_fusion_candidates_triggers_guarded_response(self) -> None:
        svc = SprayExposureIpsService()
        f_empty = CalibrationFusionResult("Q-E", 1, "h1", (), False, status_code="EMPTY_POST_VETO")
        res = svc.debias_and_evaluate(f_empty, {}, top_k=5)
        self.assertEqual(res.status_code, "EMPTY_POST_VETO")
        self.assertTrue(res.metrics.zero_div_guarded)


if __name__ == "__main__":
    unittest.main()
