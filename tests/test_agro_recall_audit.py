"""Independent unit tests for M7 agro_recall_audit."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pesticide_agri_recall.agro_recall_audit import AgroRecallAuditService
from pesticide_agri_recall.core import AgroSqliteGateway
from pesticide_agri_recall.phi_ban_compliance.contracts import (
    ComplianceEvaluation,
    RuleConflictReport,
    VetoDecision,
)
from pesticide_agri_recall.spray_exposure_ips.contracts import (
    DebiasedSkuRank,
    IpsDebiasResponse,
    MetricSummary,
)


class TestAgroRecallAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.gateway = AgroSqliteGateway(Path(self.tmp.name) / "audit.db")
        self.svc = AgroRecallAuditService(self.gateway)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _sample_inputs(self, version_id: int = 1, config_hash: str = "hash-a") -> tuple[ComplianceEvaluation, IpsDebiasResponse]:
        comp = ComplianceEvaluation(
            query_id="Q-AUD-1",
            version_id=version_id,
            config_hash=config_hash,
            allowed_sku_ids=("AG-1005", "AG-1006"),
            vetoed=(
                VetoDecision(
                    sku_id="AG-1003",
                    canonical_chem="chlorpyrifos",
                    winning_rule_id="NAT-BAN-001",
                    winning_scope="national",
                    reason="National vegetable ban",
                    all_triggered_rules=("NAT-BAN-001",),
                ),
            ),
            conflicts=(
                RuleConflictReport("AG-1003", "NAT-BAN-001", "national", ("NAT-BAN-001", "PHI-1"), 2),
            ),
        )
        ips = IpsDebiasResponse(
            query_id="Q-AUD-1",
            version_id=version_id,
            config_hash=config_hash,
            ranked=(
                DebiasedSkuRank("AG-1005", 0.62, 0.31, 3.2, 0.75, 1),
                DebiasedSkuRank("AG-1006", 0.38, 0.28, 3.5, 0.51, 2),
            ),
            metrics=MetricSummary(0.95, 1.0, 2, False, "OK"),
            cache_hit=False,
        )
        return comp, ips

    def test_record_execution_persists_receipt_and_veto_events(self) -> None:
        comp, ips = self._sample_inputs()
        receipt = self.svc.record_execution(
            comp,
            ips,
            {
                "pest_symptom": ["AG-1005", "AG-1003"],
                "active_chem": ["AG-1005"],
                "crop_zone": ["AG-1006", "AG-1003"],
            },
        )
        self.assertTrue(receipt.receipt_id.startswith("RCP-"))
        self.assertEqual(self.svc.veto_event_count(version_id=1), 1)
        stored = self.svc.recent_receipts(limit=5)
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["receipt_id"], receipt.receipt_id)

    def test_channel_ablation_counts_raw_vs_survived(self) -> None:
        comp, ips = self._sample_inputs()
        receipt = self.svc.record_execution(
            comp,
            ips,
            {
                "pest_symptom": ["AG-1003", "AG-1005"],
                "active_chem": ["AG-1005"],
                "crop_zone": ["AG-1003"],
            },
        )
        by_ch = {row.channel: row for row in receipt.ablation}
        self.assertEqual(by_ch["pest_symptom"].raw_hit_count, 2)
        self.assertEqual(by_ch["pest_symptom"].survived_veto_count, 1)
        self.assertEqual(by_ch["pest_symptom"].top_sku_id, "AG-1005")
        self.assertEqual(by_ch["crop_zone"].survived_veto_count, 0)

    def test_receipt_id_changes_when_version_or_hash_changes(self) -> None:
        c1, i1 = self._sample_inputs(version_id=1, config_hash="hash-v1")
        c2, i2 = self._sample_inputs(version_id=2, config_hash="hash-v2")
        r1 = self.svc.record_execution(c1, i1, {"pest_symptom": ["AG-1005"]})
        r2 = self.svc.record_execution(c2, i2, {"pest_symptom": ["AG-1005"]})
        self.assertNotEqual(r1.receipt_id, r2.receipt_id)

    def test_atomic_json_snapshot_export_roundtrip(self) -> None:
        comp, ips = self._sample_inputs()
        receipt = self.svc.record_execution(comp, ips, {"pest_symptom": ["AG-1005"]})
        out_path = Path(self.tmp.name) / "exports" / "receipt.json"
        written = self.svc.export_receipt_snapshot(receipt, out_path)
        self.assertTrue(written.is_file())
        loaded = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual(loaded["receipt_id"], receipt.receipt_id)
        self.assertEqual(loaded["metrics"]["vetoed_count"], 1)

    def test_empty_approved_items_marks_empty_post_veto_status(self) -> None:
        comp = ComplianceEvaluation("Q-E", 1, "h1", (), (), ())
        ips = IpsDebiasResponse("Q-E", 1, "h1", (), MetricSummary(0.0, 0.0, 0, True, "EMPTY_POST_VETO"), False, "EMPTY_POST_VETO")
        receipt = self.svc.record_execution(comp, ips, {"pest_symptom": ["AG-1003"]})
        self.assertEqual(receipt.status_code, "EMPTY_POST_VETO")

    def test_cache_invalidation_clears_old_receipt_cache(self) -> None:
        c1, i1 = self._sample_inputs(version_id=1, config_hash="hash-1")
        self.svc.record_execution(c1, i1, {})
        self.assertTrue(self.svc.invalidate_cache_if_stale("hash-2"))
        self.assertFalse(self.svc.invalidate_cache_if_stale("hash-2"))


if __name__ == "__main__":
    unittest.main()
