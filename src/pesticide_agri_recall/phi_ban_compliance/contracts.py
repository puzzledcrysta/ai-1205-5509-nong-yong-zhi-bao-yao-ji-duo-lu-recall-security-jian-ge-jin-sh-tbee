"""Data contracts for PHI and banned-crop compliance gating."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ComplianceRule:
    """Single regulatory or PHI constraint rule."""

    rule_id: str
    scope: str  # "national" | "provincial" | "phi_window"
    active_ingredient: str
    banned_crops: tuple[str, ...]
    provinces: tuple[str, ...]
    min_phi_days: int
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "scope": self.scope,
            "active_ingredient": self.active_ingredient,
            "banned_crops": list(self.banned_crops),
            "provinces": list(self.provinces),
            "min_phi_days": self.min_phi_days,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SkuComplianceCandidate:
    """Candidate pesticide SKU evaluated by the compliance gate."""

    sku_id: str
    canonical_chem: str
    sku_phi_days: int
    registered_crops: tuple[str, ...]
    provinces_allowed: tuple[str, ...]


@dataclass(frozen=True)
class ComplianceContext:
    """Target agricultural deployment context for compliance screening."""

    query_id: str
    crop: str
    province: str
    days_to_harvest: int


@dataclass(frozen=True)
class RuleConflictReport:
    """Deterministic audit of multiple triggered rules on the same SKU."""

    sku_id: str
    winning_rule_id: str
    winning_scope: str
    triggered_rule_ids: tuple[str, ...]
    conflict_count: int


@dataclass(frozen=True)
class VetoDecision:
    """Veto record for a blocked pesticide SKU."""

    sku_id: str
    canonical_chem: str
    winning_rule_id: str
    winning_scope: str
    reason: str
    all_triggered_rules: tuple[str, ...]


@dataclass(frozen=True)
class ComplianceEvaluation:
    """Full compliance screening result carrying active policy version and hash."""

    query_id: str
    version_id: int
    config_hash: str
    allowed_sku_ids: tuple[str, ...]
    vetoed: tuple[VetoDecision, ...]
    conflicts: tuple[RuleConflictReport, ...] = field(default_factory=tuple)
    status_code: str = "OK"
