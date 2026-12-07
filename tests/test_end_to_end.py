"""End-to-end tests for pipeline propagation, CLI subcommands, and live HTTP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from pesticide_agri_recall import build_default_orchestrator
from pesticide_agri_recall.server import create_http_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "e2e.db"
        self.orch = build_default_orchestrator(db_path=self.db_path, root_dir=PROJECT_ROOT)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_full_pipeline_blocks_chlorpyrifos_on_leafy_greens(self) -> None:
        receipt = self.orch.execute_query(
            {
                "query_id": "Q-E2E-1",
                "query_text": "露地生菜 蚜虫 毒死蜱 甲维盐",
                "crop": "leafy_greens",
                "province": "Shandong",
                "climate_zone": "greenhouse",
                "days_to_harvest": 6,
                "target_chem": "emamectin_benzoate_5",
                "top_k": 5,
            }
        )
        approved_ids = [item.sku_id for item in receipt.approved_items]
        vetoed_ids = [slip["sku_id"] for slip in receipt.vetoed_slips]
        self.assertNotIn("AG-1003", approved_ids)
        self.assertIn("AG-1003", vetoed_ids)
        self.assertIn("AG-1006", approved_ids)

    def test_ban_edition_propagation_invalidates_downstream_caches_and_alters_output(self) -> None:
        query = {
            "query_id": "Q-PROP-1",
            "query_text": "大棚番茄 晚疫病 azoxystrobin-25sc",
            "crop": "tomato",
            "province": "Shandong",
            "climate_zone": "greenhouse",
            "days_to_harvest": 10,
            "target_chem": "azoxystrobin-25sc",
            "top_k": 5,
        }
        r1 = self.orch.execute_query(query)
        self.assertIn("AG-1005", [item.sku_id for item in r1.approved_items])
        self.assertEqual(self.orch.calibrator_service.cache_size, 1)
        self.assertEqual(self.orch.ips_service.cache_size, 1)

        # Publish v2 banning azoxystrobin on tomato in Shandong
        current = self.orch.compliance_service.current_edition()
        new_rules = [dict(r) for r in current.rules] + [
            {
                "rule_id": "PROV-TOMATO-HOLD",
                "scope": "provincial",
                "active_ingredient": "azoxystrobin",
                "banned_crops": ["tomato"],
                "provinces": ["Shandong"],
                "min_phi_days": 30,
                "reason": "Temporary Shandong tomato residue hold",
            }
        ]
        v2 = self.orch.compliance_service.publish_edition(new_rules, expected_version=current.version_id)
        self.assertNotEqual(v2.config_hash, current.config_hash)

        r2 = self.orch.execute_query(query)
        self.assertEqual(r2.version_id, v2.version_id)
        self.assertEqual(r2.config_hash, v2.config_hash)
        self.assertNotIn("AG-1005", [item.sku_id for item in r2.approved_items])
        self.assertIn("AG-1005", [s["sku_id"] for s in r2.vetoed_slips])

        # Verify audit ledger persists both versions
        receipts = self.orch.audit_service.recent_receipts(limit=10)
        self.assertEqual({rec["version_id"] for rec in receipts}, {current.version_id, v2.version_id})

    def test_cli_demo_returns_valid_json(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "pesticide_agri_recall.cli", "demo"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "demo")
        self.assertGreaterEqual(payload["receipts_count"], 4)

    def test_cli_degraded_verifies_all_edge_cases(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "pesticide_agri_recall.cli", "degraded"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "degraded")
        self.assertEqual(payload["empty_post_veto_status"], "EMPTY_POST_VETO")
        self.assertLess(payload["softmax_max_abs_err"], 1e-6)
        self.assertTrue(payload["alias_order_invariant"])
        self.assertEqual(payload["conflict_winner_fwd"], payload["conflict_winner_rev"])

    def test_live_http_server_healthz_routes_and_domain_apis(self) -> None:
        srv = create_http_server(host="127.0.0.1", port=0, orchestrator=self.orch)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            def call_json(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Content-Type": "application/json"} if body is not None else {}
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode("utf-8"))

            code, hz = call_json("GET", "/healthz")
            self.assertEqual(code, 200)
            self.assertEqual(hz["status"], "ok")

            code, rts = call_json("GET", "/routes")
            self.assertEqual(code, 200)
            self.assertGreaterEqual(len(rts["routes"]), 8)

            code, q_res = call_json(
                "POST",
                "/api/v1/recall/query",
                {
                    "query_id": "Q-HTTP-1",
                    "query_text": "苹果 红蜘蛛 阿维菌素",
                    "crop": "apple",
                    "province": "Shaanxi",
                    "climate_zone": "temperate_orchard",
                    "days_to_harvest": 20,
                    "target_chem": "阿维菌素1.8%EC",
                    "top_k": 3,
                },
            )
            self.assertEqual(code, 200)
            self.assertIn("approved_items", q_res)

            code, cur = call_json("GET", "/api/v1/bans/current")
            self.assertEqual(code, 200)
            cur_ver = cur["version_id"]

            # Stale publish returns 409 Conflict
            code, conflict = call_json(
                "POST",
                "/api/v1/bans/publish",
                {"rules": cur["rules"], "expected_version": cur_ver + 99},
            )
            self.assertEqual(code, 409)
            self.assertEqual(conflict["actual_version"], cur_ver)

            code, aud = call_json("GET", "/api/v1/audit/receipts")
            self.assertEqual(code, 200)
            self.assertGreaterEqual(aud["count"], 1)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_rollback_endpoint_restores_prior_policy(self) -> None:
        srv = create_http_server(host="127.0.0.1", port=0, orchestrator=self.orch)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            def call(method: str, path: str, body: dict | None = None) -> dict:
                data = json.dumps(body).encode("utf-8") if body is not None else None
                headers = {"Content-Type": "application/json"} if body is not None else {}
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            v1 = call("GET", "/api/v1/bans/current")
            v2 = call("POST", "/api/v1/bans/publish", {"rules": [], "expected_version": v1["version_id"], "note": "clear"})
            self.assertEqual(v2["version_id"], 2)
            rolled = call("POST", "/api/v1/bans/rollback", {"target_version": 1, "expected_version": 2})
            self.assertEqual(rolled["config_hash"], v1["config_hash"])
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
