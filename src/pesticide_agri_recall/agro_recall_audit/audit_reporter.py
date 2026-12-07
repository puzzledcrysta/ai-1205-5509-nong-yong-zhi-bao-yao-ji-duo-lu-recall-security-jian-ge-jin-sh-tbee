"""Receipt synthesis, deterministic receipt IDs, and channel ablation computation."""

from __future__ import annotations

import hashlib
import json

from pesticide_agri_recall.phi_ban_compliance.contracts import ComplianceEvaluation
from pesticide_agri_recall.spray_exposure_ips.contracts import IpsDebiasResponse

from .contracts import AuditReceipt, AuditReceiptItem, ChannelAblationRow


def build_receipt_id(query_id: str, version_id: int, config_hash: str, approved_skus: list[str]) -> str:
    """Compute deterministic SHA-256 receipt identifier keyed by policy version and hash."""
    raw = json.dumps(
        {
            "query_id": query_id,
            "version_id": version_id,
            "config_hash": config_hash,
            "approved_skus": approved_skus,
        },
        sort_keys=True,
    )
    return "RCP-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()


def compute_channel_ablation(
    channel_hits: dict[str, list[str]],
    allowed_set: set[str],
) -> tuple[ChannelAblationRow, ...]:
    """Summarize raw hit counts vs post-veto survival per recall channel."""
    rows: list[ChannelAblationRow] = []
    for channel_name in ("pest_symptom", "active_chem", "crop_zone"):
        hits = channel_hits.get(channel_name, [])
        survived = [sid for sid in hits if sid in allowed_set]
        rows.append(
            ChannelAblationRow(
                channel=channel_name,
                raw_hit_count=len(hits),
                survived_veto_count=len(survived),
                top_sku_id=survived[0] if survived else (hits[0] if hits else ""),
            )
        )
    return tuple(rows)


def assemble_audit_receipt(
    compliance: ComplianceEvaluation,
    ips_result: IpsDebiasResponse,
    channel_hits: dict[str, list[str]],
) -> AuditReceipt:
    """Assemble full compliance + recall audit receipt."""
    approved = tuple(
        AuditReceiptItem(
            sku_id=item.sku_id,
            final_rank=item.final_rank,
            debiased_score=item.debiased_score,
            calibrated_prob=item.calibrated_prob,
            propensity=item.propensity,
            ips_weight=item.ips_weight,
        )
        for item in ips_result.ranked
    )
    vetoed_slips = tuple(
        {
            "sku_id": v.sku_id,
            "canonical_chem": v.canonical_chem,
            "winning_rule_id": v.winning_rule_id,
            "winning_scope": v.winning_scope,
            "reason": v.reason,
            "all_triggered_rules": list(v.all_triggered_rules),
        }
        for v in compliance.vetoed
    )
    conflicts = tuple(
        {
            "sku_id": c.sku_id,
            "winning_rule_id": c.winning_rule_id,
            "winning_scope": c.winning_scope,
            "triggered_rule_ids": list(c.triggered_rule_ids),
            "conflict_count": c.conflict_count,
        }
        for c in compliance.conflicts
    )
    allowed_set = set(compliance.allowed_sku_ids)
    ablation = compute_channel_ablation(channel_hits, allowed_set)
    receipt_id = build_receipt_id(
        query_id=compliance.query_id,
        version_id=compliance.version_id,
        config_hash=compliance.config_hash,
        approved_skus=[a.sku_id for a in approved],
    )
    status = "EMPTY_POST_VETO" if not approved else ips_result.status_code
    metrics_dict: dict[str, object] = {
        "ndcg_at_k": ips_result.metrics.ndcg_at_k,
        "mrr": ips_result.metrics.mrr,
        "relevant_count": ips_result.metrics.relevant_count,
        "zero_div_guarded": ips_result.metrics.zero_div_guarded,
        "vetoed_count": len(vetoed_slips),
        "allowed_count": len(allowed_set),
    }
    return AuditReceipt(
        receipt_id=receipt_id,
        query_id=compliance.query_id,
        version_id=compliance.version_id,
        config_hash=compliance.config_hash,
        status_code=status,
        approved_items=approved,
        vetoed_slips=vetoed_slips,
        conflict_reports=conflicts,
        ablation=ablation,
        metrics=metrics_dict,
    )
