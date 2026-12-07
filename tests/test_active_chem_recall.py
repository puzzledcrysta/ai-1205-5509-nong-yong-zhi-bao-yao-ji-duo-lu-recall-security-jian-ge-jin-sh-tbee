"""Independent unit tests for M2 active_chem_recall (includes )."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from pesticide_agri_recall.active_chem_recall import (
    ActiveChemRecallService,
    ChemAliasEdge,
    ChemRecallQuery,
)

CATALOG_PATH = Path(__file__).resolve().parents[1] / "sample_data" / "coop_pesticide_catalog.json"


class TestActiveChemRecall(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = ActiveChemRecallService()
        self.catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        self.svc.load_catalog(self.catalog)

    def test_alias_order_invariance(self) -> None:
        """Shuffling alias pairs yields identical canonical representative."""
        pairs = [
            ("阿维菌素1.8%EC", "1.8% Abamectin EC"),
            ("abamectin-18g/L", "aver-1.8-ec"),
            ("1.8% Abamectin EC", "abamectin-18g/L"),
        ]
        forward = self.svc.resolve_canonical_pair_batch(pairs)
        reversed_map = self.svc.resolve_canonical_pair_batch(list(reversed(pairs)))
        self.assertEqual(forward, reversed_map)
        self.assertEqual(set(forward.values()), {"abamectin"})

    def test_chinese_trade_name_resolves_to_canonical_molecule(self) -> None:
        self.assertEqual(self.svc.canonicalize("康宽"), "chlorantraniliprole")
        self.assertEqual(self.svc.canonicalize("阿米西达"), "azoxystrobin")

    def test_exact_canonical_match_outranks_other_classes(self) -> None:
        res = self.svc.recall(ChemRecallQuery(query_id="Q-CHEM", target_chem="阿维菌素1.8%EC", top_k=5))
        self.assertEqual(res.resolved_canonical, "abamectin")
        self.assertEqual(res.hits[0].sku_id, "AG-1001")
        self.assertTrue(res.hits[0].exact_canonical_match)

    def test_extra_alias_edges_merge_equivalence_classes(self) -> None:
        svc = ActiveChemRecallService()
        n_classes = svc.load_catalog(
            self.catalog,
            extra_edges=[ChemAliasEdge("custom-aver-code", "1.8% Abamectin EC")],
        )
        self.assertGreater(n_classes, 0)
        self.assertEqual(svc.canonicalize("custom-aver-code"), "abamectin")

    def test_unrelated_query_stays_finite_bounded(self) -> None:
        res = self.svc.recall(ChemRecallQuery(query_id="Q-UNK", target_chem="unknown-mol-xyz", top_k=4))
        self.assertEqual(len(res.hits), 4)
        for hit in res.hits:
            self.assertFalse(hit.exact_canonical_match)
            self.assertGreaterEqual(hit.cosine_score, -1.0)
            self.assertLessEqual(hit.cosine_score, 1.0)

    def test_shuffling_catalog_input_preserves_recall_ranking(self) -> None:
        svc_rev = ActiveChemRecallService()
        svc_rev.load_catalog(list(reversed(self.catalog)))
        r1 = self.svc.recall(ChemRecallQuery(query_id="Q1", target_chem="甲维盐5%ME", top_k=5))
        r2 = svc_rev.recall(ChemRecallQuery(query_id="Q1", target_chem="甲维盐5%ME", top_k=5))
        self.assertEqual([h.sku_id for h in r1.hits], [h.sku_id for h in r2.hits])


if __name__ == "__main__":
    unittest.main()
