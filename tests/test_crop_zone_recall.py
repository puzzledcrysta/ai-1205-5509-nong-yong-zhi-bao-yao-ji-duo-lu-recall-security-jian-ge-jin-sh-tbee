"""Independent unit tests for M3 crop_zone_recall."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from pesticide_agri_recall.crop_zone_recall import CropZoneProfile, CropZoneQuery, CropZoneRecallService

CATALOG_PATH = Path(__file__).resolve().parents[1] / "sample_data" / "coop_pesticide_catalog.json"


class TestCropZoneRecall(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = CropZoneRecallService()
        self.catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        self.svc.load_catalog(self.catalog)

    def test_exact_crop_and_zone_match_ranks_highest(self) -> None:
        res = self.svc.recall(
            CropZoneQuery(
                query_id="QZ-1",
                crop="tomato",
                province="Shandong",
                climate_zone="greenhouse",
                days_to_harvest=10,
                top_k=5,
            )
        )
        self.assertTrue(res.hits[0].crop_matched)
        self.assertTrue(res.hits[0].zone_matched)
        self.assertTrue(res.hits[0].province_matched)

    def test_taxonomy_neighbor_crop_scores_higher_than_unrelated_crop(self) -> None:
        svc = CropZoneRecallService()
        svc.load_profiles(
            [
                CropZoneProfile("S-SOL", ("eggplant",), ("greenhouse",), ("Shandong",), 5, "SC"),
                CropZoneProfile("S-CER", ("wheat",), ("greenhouse",), ("Shandong",), 5, "SC"),
            ]
        )
        res = svc.recall(CropZoneQuery("QZ-TAX", "tomato", "Shandong", "greenhouse", 10, top_k=2))
        self.assertEqual(res.hits[0].sku_id, "S-SOL")
        self.assertGreater(res.hits[0].affinity_score, res.hits[1].affinity_score)

    def test_phi_margin_days_computed_accurately(self) -> None:
        res = self.svc.recall(
            CropZoneQuery("QZ-PHI", "apple", "Shaanxi", "temperate_orchard", 20, top_k=8)
        )
        by_id = {h.sku_id: h for h in res.hits}
        self.assertEqual(by_id["AG-1001"].phi_margin_days, 6)  # 20 - 14

    def test_climate_neighbor_bonus_applies_without_exact_zone(self) -> None:
        svc = CropZoneRecallService()
        svc.load_profiles(
            [
                CropZoneProfile("S-NEIGH", ("tomato",), ("humid_plain",), ("Shandong",), 5, "SC"),
                CropZoneProfile("S-FAR", ("tomato",), ("tea_hill",), ("Shandong",), 5, "SC"),
            ]
        )
        res = svc.recall(CropZoneQuery("QZ-CLIM", "tomato", "Shandong", "greenhouse", 10, top_k=2))
        self.assertEqual(res.hits[0].sku_id, "S-NEIGH")

    def test_province_mismatch_penalized(self) -> None:
        svc = CropZoneRecallService()
        svc.load_profiles(
            [
                CropZoneProfile("S-IN", ("rice",), ("subtropical_paddy",), ("Hunan",), 7, "SC"),
                CropZoneProfile("S-OUT", ("rice",), ("subtropical_paddy",), ("Heilongjiang",), 7, "SC"),
            ]
        )
        res = svc.recall(CropZoneQuery("QZ-PRV", "rice", "Hunan", "subtropical_paddy", 15, top_k=2))
        self.assertEqual(res.hits[0].sku_id, "S-IN")
        self.assertTrue(res.hits[0].province_matched)
        self.assertFalse(res.hits[1].province_matched)

    def test_empty_profile_index_returns_empty_result(self) -> None:
        svc = CropZoneRecallService()
        svc.load_profiles([])
        res = svc.recall(CropZoneQuery("QZ-EMPTY", "rice", "Hunan", "subtropical_paddy", 15, top_k=5))
        self.assertEqual(res.hits, ())
        self.assertEqual(res.evaluated_count, 0)


if __name__ == "__main__":
    unittest.main()
