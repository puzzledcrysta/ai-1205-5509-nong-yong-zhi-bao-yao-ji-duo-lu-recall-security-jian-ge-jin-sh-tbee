"""Independent unit tests for M4 phi_ban_compliance (includes  and )."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pesticide_agri_recall.core import AgroSqliteGateway, StaleCatalogVersionError
from pesticide_agri_recall.phi_ban_compliance import (
    ComplianceContext,
    ComplianceRule,
    PhiBanComplianceService,
    SkuComplianceCandidate,
)


class TestPhiBanCompliance(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test_compliance.db"
        self.gateway = AgroSqliteGateway(self.db_path)
        self.default_rules = [
            {
                "rule_id": "NAT-BAN-001",
                "scope": "national",
                "active_ingredient": "chlorpyrifos",
                "banned_crops": ["leafy_greens", "leek"],
                "provinces": ["*"],
                "min_phi_days": 999,
                "reason": "National vegetable ban",
            },
            {
                "rule_id": "PHI-WIN-003",
                "scope": "phi_window",
                "active_ingredient": "abamectin",
                "banned_crops": [],
                "provinces": ["*"],
                "min_phi_days": 14,
                "reason": "Abamectin 14d PHI",
            },
        ]
        self.svc = PhiBanComplianceService(self.gateway, default_rules=self.default_rules)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rule_precedence_order_invariance(self) -> None:
        """Reordering conflicting compliance rules yields same winner & conflict log."""
        rules_a = [
            ComplianceRule("PHI-WIN-901", "phi_window", "imidacloprid", (), ("*",), 14, "PHI 14d"),
            ComplianceRule("NAT-BAN-900", "national", "imidacloprid", ("tea",), ("*",), 999, "Nat tea ban"),
            ComplianceRule("PROV-BAN-902", "provincial", "imidacloprid", ("tea",), ("Zhejiang",), 30, "Prov tea"),
        ]
        rules_b = [rules_a[2], rules_a[0], rules_a[1]]
        cand = [SkuComplianceCandidate("AG-TEA", "imidacloprid", 5, ("tea",), ("Zhejiang",))]
        ctx = ComplianceContext("Q-PREC", "tea", "Zhejiang", 10)

        res_a = self.svc.screen_candidates(ctx, cand, override_rules=rules_a)
        res_b = self.svc.screen_candidates(ctx, cand, override_rules=rules_b)
        self.assertEqual(res_a.vetoed[0].winning_rule_id, "NAT-BAN-900")
        self.assertEqual(res_a.vetoed[0].winning_rule_id, res_b.vetoed[0].winning_rule_id)
        self.assertEqual(res_a.conflicts[0].triggered_rule_ids, res_b.conflicts[0].triggered_rule_ids)
        self.assertEqual(res_a.conflicts[0].conflict_count, 3)

    def test_optimistic_lock_rejects_stale_edition(self) -> None:
        """SQLite WAL BEGIN IMMEDIATE optimistic lock rejects stale expected_version."""
        cur = self.svc.current_edition()
        self.assertEqual(cur.version_id, 1)
        v2 = self.svc.publish_edition(
            rules=self.default_rules,
            expected_version=1,
            author="qa",
            note="v2 bump",
        )
        self.assertEqual(v2.version_id, 2)
        with self.assertRaises(StaleCatalogVersionError) as ctx:
            self.svc.publish_edition(
                rules=self.default_rules,
                expected_version=1,
                author="stale_writer",
                note="should fail",
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)

    def test_phi_window_blocks_short_harvest_countdown(self) -> None:
        cand = [SkuComplianceCandidate("AG-AV", "abamectin", 14, ("apple",), ("Shandong",))]
        blocked = self.svc.screen_candidates(ComplianceContext("Q-PHI-1", "apple", "Shandong", 7), cand)
        allowed = self.svc.screen_candidates(ComplianceContext("Q-PHI-2", "apple", "Shandong", 14), cand)
        self.assertEqual(blocked.allowed_sku_ids, ())
        self.assertEqual(blocked.status_code, "EMPTY_POST_VETO")
        self.assertEqual(allowed.allowed_sku_ids, ("AG-AV",))

    def test_province_registration_mismatch_vetoed(self) -> None:
        cand = [SkuComplianceCandidate("AG-REG", "bifenazate", 7, ("apple",), ("Shaanxi",))]
        res = self.svc.screen_candidates(ComplianceContext("Q-PRV", "apple", "Guangdong", 20), cand)
        self.assertEqual(res.allowed_sku_ids, ())
        self.assertEqual(res.vetoed[0].winning_rule_id, "PROV-REG-AG-REG")

    def test_rollback_restores_previous_config_hash(self) -> None:
        v1 = self.svc.current_edition()
        new_rules = self.default_rules + [
            {
                "rule_id": "PROV-EXTRA",
                "scope": "provincial",
                "active_ingredient": "bifenazate",
                "banned_crops": ["apple"],
                "provinces": ["Shandong"],
                "min_phi_days": 30,
                "reason": "temp hold",
            }
        ]
        v2 = self.svc.publish_edition(new_rules, expected_version=1, note="add extra")
        self.assertNotEqual(v1.config_hash, v2.config_hash)
        rolled = self.svc.rollback_edition(target_version=1, expected_version=2)
        self.assertEqual(rolled.version_id, 1)
        self.assertEqual(rolled.config_hash, v1.config_hash)

    def test_wal_mode_enabled_on_sqlite_file(self) -> None:
        import sqlite3

        conn = sqlite3.connect(str(self.db_path))
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        conn.close()
        self.assertEqual(mode.lower(), "wal")


if __name__ == "__main__":
    unittest.main()
