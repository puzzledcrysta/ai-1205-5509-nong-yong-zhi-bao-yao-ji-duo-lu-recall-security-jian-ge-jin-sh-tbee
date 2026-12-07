"""Independent unit tests for M5 agro_rank_calibrator."""

from __future__ import annotations

import math
import unittest

from pesticide_agri_recall.agro_rank_calibrator import AgroRankCalibratorService, ChannelScoreTable
from pesticide_agri_recall.agro_rank_calibrator.calibrator_fusion import (
    decimal_softmax_oracle,
    stable_softmax,
    welford_zscore_map,
)


class TestAgroRankCalibrator(unittest.TestCase):
    def test_extreme_logits_softmax_parity(self) -> None:
        """Stable softmax on +-500 logits produces no NaN/Inf and matches Decimal oracle."""
        logits = [512.0, -512.0, 509.5, 0.0, -499.0]
        probs = stable_softmax(logits, temperature=1.0)
        oracle = decimal_softmax_oracle(logits, temperature=1.0)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=6)
        max_diff = max(abs(a - b) for a, b in zip(probs, oracle))
        self.assertLess(max_diff, 1e-6)

    def test_welford_large_offset_and_zero_variance(self) -> None:
        """Welford single-pass z-score avoids catastrophic cancellation and div-by-zero."""
        const_scores = {"A": 100000.0, "B": 100000.0, "C": 100000.0}
        z_const, mean_c, var_c = welford_zscore_map(const_scores, eps=1e-12)
        self.assertEqual(var_c, 0.0)
        self.assertAlmostEqual(mean_c, 100000.0, places=6)
        self.assertEqual(z_const, {"A": 0.0, "B": 0.0, "C": 0.0})

        offset_scores = {"A": 1e5 + 1e-4, "B": 1e5 + 2e-4, "C": 1e5 + 3e-4}
        z_off, _, var_off = welford_zscore_map(offset_scores, eps=1e-12)
        self.assertGreater(var_off, 0.0)
        self.assertTrue(all(math.isfinite(v) for v in z_off.values()))
        self.assertLess(z_off["A"], z_off["B"])
        self.assertLess(z_off["B"], z_off["C"])

    def test_heterogeneous_channel_scaling_invariance(self) -> None:
        """Multiplying one channel raw score by 1000x does not distort fusion order."""
        svc = AgroRankCalibratorService()
        base = ChannelScoreTable(
            query_id="Q-SCALE",
            pest_scores={"S1": 12.0, "S2": 9.0, "S3": 3.0},
            chem_scores={"S1": 0.2, "S2": 0.9, "S3": 0.1},
            zone_scores={"S1": 0.7, "S2": 0.85, "S3": 0.4},
            allowed_sku_ids=("S1", "S2", "S3"),
            version_id=1,
            config_hash="hash-v1",
        )
        scaled = ChannelScoreTable(
            query_id="Q-SCALE-2",
            pest_scores={k: v * 1000.0 for k, v in base.pest_scores.items()},
            chem_scores=base.chem_scores,
            zone_scores=base.zone_scores,
            allowed_sku_ids=base.allowed_sku_ids,
            version_id=1,
            config_hash="hash-v1",
        )
        r1 = svc.calibrate_and_fuse(base)
        r2 = svc.calibrate_and_fuse(scaled)
        self.assertEqual([c.sku_id for c in r1.candidates], [c.sku_id for c in r2.candidates])

    def test_config_hash_change_invalidates_cache(self) -> None:
        """Upstream config_hash mutation evicts stale calibration cache."""
        svc = AgroRankCalibratorService()
        t1 = ChannelScoreTable(
            query_id="Q-CACHE",
            pest_scores={"S1": 5.0, "S2": 3.0},
            chem_scores={"S1": 0.5, "S2": 0.8},
            zone_scores={"S1": 0.6, "S2": 0.9},
            allowed_sku_ids=("S1", "S2"),
            version_id=1,
            config_hash="hash-v1",
        )
        res1 = svc.calibrate_and_fuse(t1)
        res1_hit = svc.calibrate_and_fuse(t1)
        self.assertFalse(res1.cache_hit)
        self.assertTrue(res1_hit.cache_hit)
        self.assertEqual(svc.cache_size, 1)

        t2 = ChannelScoreTable(
            query_id="Q-CACHE",
            pest_scores=t1.pest_scores,
            chem_scores=t1.chem_scores,
            zone_scores=t1.zone_scores,
            allowed_sku_ids=("S1",),
            version_id=2,
            config_hash="hash-v2",
        )
        res2 = svc.calibrate_and_fuse(t2)
        self.assertFalse(res2.cache_hit)
        self.assertEqual(svc.cache_size, 1)
        self.assertEqual([c.sku_id for c in res2.candidates], ["S1"])

    def test_empty_allowed_pool_returns_empty_post_veto_status(self) -> None:
        svc = AgroRankCalibratorService()
        res = svc.calibrate_and_fuse(
            ChannelScoreTable("Q-EMP", {"S1": 10.0}, {"S1": 0.5}, {"S1": 0.8}, (), 1, "h1")
        )
        self.assertEqual(res.status_code, "EMPTY_POST_VETO")
        self.assertEqual(res.candidates, ())

    def test_single_candidate_probability_equals_one(self) -> None:
        svc = AgroRankCalibratorService()
        res = svc.calibrate_and_fuse(
            ChannelScoreTable("Q-ONE", {"S1": 4.2}, {"S1": 0.5}, {"S1": 0.8}, ("S1",), 1, "h1")
        )
        self.assertEqual(len(res.candidates), 1)
        self.assertAlmostEqual(res.candidates[0].calibrated_prob, 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
