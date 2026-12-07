"""Argparse CLI entrypoint for pesticide_agri_recall."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Sequence

from pesticide_agri_recall import AgroRecallOrchestrator, build_default_orchestrator
from pesticide_agri_recall.agro_rank_calibrator.calibrator_fusion import (
    decimal_softmax_oracle,
    stable_softmax,
    welford_zscore_map,
)
from pesticide_agri_recall.core import StaleCatalogVersionError
from pesticide_agri_recall.phi_ban_compliance import ComplianceContext, ComplianceRule


def _package_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _run_with_db(db_arg: str | None) -> tuple[AgroRecallOrchestrator, tempfile.TemporaryDirectory[str] | None]:
    if db_arg:
        return build_default_orchestrator(db_path=db_arg, root_dir=_package_root()), None
    tmp = tempfile.TemporaryDirectory(prefix="agro_cli_")
    orch = build_default_orchestrator(db_path=Path(tmp.name) / "agro.db", root_dir=_package_root())
    return orch, tmp


def cmd_demo(args: argparse.Namespace) -> dict[str, object]:
    orch, tmp = _run_with_db(args.db_path)
    try:
        queries_file = _package_root() / "sample_data" / "coop_queries_batch.json"
        queries = json.loads(queries_file.read_text(encoding="utf-8"))
        receipts = [orch.execute_query(q).to_dict() for q in queries]
        edition = orch.compliance_service.current_edition()
        return {
            "mode": "demo",
            "active_version": edition.version_id,
            "config_hash": edition.config_hash,
            "receipts_count": len(receipts),
            "receipts": receipts,
        }
    finally:
        if tmp is not None:
            tmp.cleanup()


def cmd_degraded(args: argparse.Namespace) -> dict[str, object]:
    orch, tmp = _run_with_db(args.db_path)
    try:
        dirty_path = _package_root() / "sample_data" / "dirty_agro_edge_cases.json"
        dirty = json.loads(dirty_path.read_text(encoding="utf-8"))

        # 1. Empty post-veto pool guard
        empty_case = dirty["empty_post_veto_case"]
        # Screen only against chlorpyrifos SKU to force empty post-veto pool
        chlor_only = [r for r in orch.catalog_rows if r["sku_id"] == "AG-1003"]
        comp_empty = orch.compliance_service.screen_candidates(
            context=ComplianceContext(
                query_id=empty_case["query_id"],
                crop=empty_case["crop"],
                province=empty_case["province"],
                days_to_harvest=empty_case["days_to_harvest"],
            ),
            candidates=chlor_only,
        )

        # 2. Extreme logits & Welford constant / offset variance
        logits = list(dirty["extreme_logit_case"]["logits"])
        probs = stable_softmax(logits)
        oracle = decimal_softmax_oracle(logits)
        max_err = max(abs(a - b) for a, b in zip(probs, oracle))

        const_z, _, const_var = welford_zscore_map(
            {f"k{i}": v for i, v in enumerate(dirty["extreme_logit_case"]["constant_scores"])}
        )
        off_z, _, off_var = welford_zscore_map(
            {f"k{i}": v for i, v in enumerate(dirty["extreme_logit_case"]["offset_scores"])}
        )

        # 3. Shuffled alias invariance
        pairs = [tuple(p) for p in dirty["shuffled_alias_pairs"]]
        fwd = orch.chem_service.resolve_canonical_pair_batch(pairs)
        rev = orch.chem_service.resolve_canonical_pair_batch(list(reversed(pairs)))

        # 4. Rule conflict order invariance
        rules_fwd = [
            ComplianceRule(
                rule_id=r["rule_id"],
                scope=r["scope"],
                active_ingredient=r["active_ingredient"],
                banned_crops=tuple(r["banned_crops"]),
                provinces=tuple(r["provinces"]),
                min_phi_days=int(r["min_phi_days"]),
                reason=r["reason"],
            )
            for r in dirty["conflicting_rules"]
        ]
        tea_sku = [r for r in orch.catalog_rows if r["sku_id"] == "AG-1004"]
        eval_fwd = orch.compliance_service.screen_candidates(
            ComplianceContext("Q-CONFLICT-1", "tea", "Zhejiang", 10),
            tea_sku,
            override_rules=rules_fwd,
        )
        eval_rev = orch.compliance_service.screen_candidates(
            ComplianceContext("Q-CONFLICT-2", "tea", "Zhejiang", 10),
            tea_sku,
            override_rules=list(reversed(rules_fwd)),
        )

        return {
            "mode": "degraded",
            "empty_post_veto_status": comp_empty.status_code,
            "softmax_max_abs_err": max_err,
            "constant_var": const_var,
            "constant_z_all_zero": all(v == 0.0 for v in const_z.values()),
            "offset_var_nonnegative": off_var >= 0.0 and all(abs(v) < 2.0 for v in off_z.values()),
            "alias_order_invariant": fwd == rev,
            "conflict_winner_fwd": eval_fwd.vetoed[0].winning_rule_id,
            "conflict_winner_rev": eval_rev.vetoed[0].winning_rule_id,
        }
    finally:
        if tmp is not None:
            tmp.cleanup()


def cmd_recall(args: argparse.Namespace) -> dict[str, object]:
    orch, tmp = _run_with_db(args.db_path)
    try:
        receipt = orch.execute_query(
            {
                "query_id": args.query_id,
                "query_text": args.query,
                "crop": args.crop,
                "province": args.province,
                "climate_zone": args.zone,
                "days_to_harvest": args.days_to_harvest,
                "target_chem": args.chem,
                "top_k": args.top_k,
            }
        )
        return receipt.to_dict()
    finally:
        if tmp is not None:
            tmp.cleanup()


def cmd_ban_update(args: argparse.Namespace) -> dict[str, object]:
    orch, tmp = _run_with_db(args.db_path)
    try:
        current = orch.compliance_service.current_edition()
        new_rule = {
            "rule_id": args.rule_id,
            "scope": args.scope,
            "active_ingredient": args.chem,
            "banned_crops": [args.crop] if args.crop else [],
            "provinces": [args.province],
            "min_phi_days": args.min_phi,
            "reason": args.reason,
        }
        updated_rules = [dict(r) for r in current.rules] + [new_rule]
        try:
            edition = orch.compliance_service.publish_edition(
                rules=updated_rules,
                expected_version=args.expected_version,
                author="cli_operator",
                note="CLI rule append",
            )
            return {
                "status": "PUBLISHED",
                "version_id": edition.version_id,
                "config_hash": edition.config_hash,
                "rules_count": len(edition.rules),
            }
        except StaleCatalogVersionError as err:
            return {
                "status": "CONFLICT",
                "expected_version": err.expected_version,
                "actual_version": err.actual_version,
            }
    finally:
        if tmp is not None:
            tmp.cleanup()


def cmd_audit_log(args: argparse.Namespace) -> dict[str, object]:
    orch, tmp = _run_with_db(args.db_path)
    try:
        receipts = orch.audit_service.recent_receipts(limit=args.limit)
        return {"count": len(receipts), "receipts": receipts}
    finally:
        if tmp is not None:
            tmp.cleanup()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pesticide_agri_recall",
        description="Agricultural pesticide multi-channel recall and compliance CLI",
    )
    parser.add_argument("--db-path", default=None, help="Optional SQLite WAL database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run cooperative query batch and output compliance receipts")
    sub.add_parser("degraded", help="Run dirty/degraded edge-case verification suite")

    p_rec = sub.add_parser("recall", help="Execute a single compliance-gated recall query")
    p_rec.add_argument("--query-id", default="Q-CLI-1")
    p_rec.add_argument("--query", required=True)
    p_rec.add_argument("--crop", required=True)
    p_rec.add_argument("--province", default="Shandong")
    p_rec.add_argument("--zone", default="greenhouse")
    p_rec.add_argument("--days-to-harvest", type=int, default=14)
    p_rec.add_argument("--chem", default="")
    p_rec.add_argument("--top-k", type=int, default=5)

    p_ban = sub.add_parser("ban-update", help="Publish a new ban-list edition with optimistic lock")
    p_ban.add_argument("--expected-version", type=int, required=True)
    p_ban.add_argument("--rule-id", required=True)
    p_ban.add_argument("--scope", default="provincial")
    p_ban.add_argument("--chem", required=True)
    p_ban.add_argument("--crop", default="")
    p_ban.add_argument("--province", default="*")
    p_ban.add_argument("--min-phi", type=int, default=14)
    p_ban.add_argument("--reason", default="CLI compliance update")

    p_aud = sub.add_parser("audit-log", help="List recent persisted compliance receipts")
    p_aud.add_argument("--limit", type=int, default=10)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "demo": cmd_demo,
        "degraded": cmd_degraded,
        "recall": cmd_recall,
        "ban-update": cmd_ban_update,
        "audit-log": cmd_audit_log,
    }
    output = dispatch[args.command](args)
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
