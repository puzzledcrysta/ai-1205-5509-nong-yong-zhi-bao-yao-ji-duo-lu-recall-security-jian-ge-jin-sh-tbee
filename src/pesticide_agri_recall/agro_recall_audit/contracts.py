"""Data contracts for agro recall compliance receipts and channel ablation audits."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AuditReceiptItem:
    """Single approved pesticide SKU entry in the final audit receipt."""

    sku_id: str
    final_rank: int
    debiased_score: float
    calibrated_prob: float
    propensity: float
    ips_weight: float


@dataclass(frozen=True)
class ChannelAblationRow:
    """Per-channel contribution summary for recall diagnostics."""

    channel: str
    raw_hit_count: int
    survived_veto_count: int
    top_sku_id: str


@dataclass(frozen=True)
class AuditReceipt:
    """Immutable compliance and recall execution receipt persisted to SQLite WAL."""

    receipt_id: str
    query_id: str
    version_id: int
    config_hash: str
    status_code: str
    approved_items: tuple[AuditReceiptItem, ...]
    vetoed_slips: tuple[dict[str, object], ...]
    conflict_reports: tuple[dict[str, object], ...]
    ablation: tuple[ChannelAblationRow, ...]
    metrics: dict[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "receipt_id": self.receipt_id,
            "query_id": self.query_id,
            "version_id": self.version_id,
            "config_hash": self.config_hash,
            "status_code": self.status_code,
            "approved_items": [
                {
                    "sku_id": item.sku_id,
                    "final_rank": item.final_rank,
                    "debiased_score": item.debiased_score,
                    "calibrated_prob": item.calibrated_prob,
                    "propensity": item.propensity,
                    "ips_weight": item.ips_weight,
                }
                for item in self.approved_items
            ],
            "vetoed_slips": list(self.vetoed_slips),
            "conflict_reports": list(self.conflict_reports),
            "ablation": [
                {
                    "channel": row.channel,
                    "raw_hit_count": row.raw_hit_count,
                    "survived_veto_count": row.survived_veto_count,
                    "top_sku_id": row.top_sku_id,
                }
                for row in self.ablation
            ],
            "metrics": dict(self.metrics),
        }
