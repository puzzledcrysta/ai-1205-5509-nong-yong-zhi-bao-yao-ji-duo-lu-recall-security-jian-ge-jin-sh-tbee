"""Independent unit tests for M1 pest_symptom_recall."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from pesticide_agri_recall.pest_symptom_recall import (
    PestRecallQuery,
    PestSkuDoc,
    PestSymptomRecallService,
)
from pesticide_agri_recall.pest_symptom_recall.symptom_bm25 import tokenize_agri_text

CATALOG_PATH = Path(__file__).resolve().parents[1] / "sample_data" / "coop_pesticide_catalog.json"


class TestPestSymptomRecall(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = PestSymptomRecallService()
        self.catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        self.svc.load_catalog(self.catalog)

    def test_cjk_and_ascii_tokenization_preserves_subtokens(self) -> None:
        tokens = tokenize_agri_text("大棚番茄 晚疫病 azoxystrobin-25sc")
        self.assertIn("晚疫病", tokens)
        self.assertIn("晚疫", tokens)
        self.assertIn("azoxystrobin", tokens)
        self.assertIn("25sc", tokens)

    def test_bm25_retrieves_spider_mite_sku_first(self) -> None:
        resp = self.svc.recall(PestRecallQuery(query_id="Q1", raw_text="红蜘蛛 叶背细密蛛丝", top_k=5))
        self.assertGreaterEqual(len(resp.hits), 2)
        top_ids = [h.sku_id for h in resp.hits[:2]]
        self.assertEqual(set(top_ids), {"AG-1001", "AG-1008"})

    def test_empty_query_returns_zero_hits_cleanly(self) -> None:
        resp = self.svc.recall(PestRecallQuery(query_id="Q-EMPTY", raw_text="   ", top_k=5))
        self.assertEqual(resp.hits, ())
        self.assertEqual(resp.tokenized_terms, ())

    def test_empty_corpus_returns_zero_hits(self) -> None:
        empty_svc = PestSymptomRecallService()
        empty_svc.load_documents([])
        resp = empty_svc.recall(PestRecallQuery(query_id="Q-NO-CORPUS", raw_text="红蜘蛛", top_k=5))
        self.assertEqual(resp.corpus_size, 0)
        self.assertEqual(resp.hits, ())

    def test_bm25_scale_multiplier_preserves_relative_ordering(self) -> None:
        r1 = self.svc.recall(PestRecallQuery(query_id="Q-S1", raw_text="二化螟 枯心苗", top_k=5, scale_multiplier=1.0))
        r2 = self.svc.recall(PestRecallQuery(query_id="Q-S2", raw_text="二化螟 枯心苗", top_k=5, scale_multiplier=100.0))
        self.assertEqual([h.sku_id for h in r1.hits], [h.sku_id for h in r2.hits])
        self.assertAlmostEqual(r2.hits[0].raw_score, r1.hits[0].raw_score * 100.0, places=4)

    def test_idf_monotonic_rare_vs_common_term(self) -> None:
        docs = [
            PestSkuDoc("D1", "药剂甲", ("蚜虫",), ("卷缩",)),
            PestSkuDoc("D2", "药剂乙", ("蚜虫",), ("蜜露",)),
            PestSkuDoc("D3", "药剂丙", ("蚜虫", "红蜘蛛"), ("蛛丝",)),
        ]
        custom = PestSymptomRecallService()
        custom.load_documents(docs)
        self.assertGreater(custom.term_idf("蛛丝"), custom.term_idf("蚜虫"))


if __name__ == "__main__":
    unittest.main()
