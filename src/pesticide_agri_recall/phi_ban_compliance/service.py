"""Public service facade for PHI and banned-crop compliance gate with WAL optimistic lock."""

from __future__ import annotations

from typing import Any, Iterable

from pesticide_agri_recall.active_chem_recall.service import ActiveChemRecallService
from pesticide_agri_recall.core import AgroSqliteGateway, BanEditionRecord

from .compliance_gate import evaluate_candidate_rules
from .contracts import (
    ComplianceContext,
    ComplianceEvaluation,
    ComplianceRule,
    RuleConflictReport,
    SkuComplianceCandidate,
    VetoDecision,
)


def _dict_to_rule(raw: dict[str, Any]) -> ComplianceRule:
    return ComplianceRule(
        rule_id=str(raw["rule_id"]),
        scope=str(raw.get("scope", "phi_window")),
        active_ingredient=str(raw.get("active_ingredient", "")).strip().lower(),
        banned_crops=tuple(str(c).strip().lower() for c in raw.get("banned_crops", [])),
        provinces=tuple(str(p).strip() for p in raw.get("provinces", ["*"])),
        min_phi_days=int(raw.get("min_phi_days", 0)),
        reason=str(raw.get("reason", "")),
    )


class PhiBanComplianceService:
    """Manages versioned compliance editions in SQLite WAL and screens recall candidates."""

    def __init__(
        self,
        gateway: AgroSqliteGateway,
        chem_service: ActiveChemRecallService | None = None,
        default_rules: list[dict[str, Any]] | None = None,
    ) -> None:
        self._gateway = gateway
        self._chem = chem_service or ActiveChemRecallService()
        self._gateway.ensure_seeded(default_rules or [])

    def current_edition(self) -> BanEditionRecord:
        edition = self._gateway.get_active_edition()
        if edition is None:
            edition = self._gateway.ensure_seeded([])
        return edition

    def publish_edition(
        self,
        rules: list[dict[str, Any]] | list[ComplianceRule],
        expected_version: int,
        author: str = "compliance_officer",
        note: str = "ban-list update",
    ) -> BanEditionRecord:
        """Persist a new ban-list edition under SQLite WAL optimistic locking."""
        serialized = [r.to_dict() if isinstance(r, ComplianceRule) else dict(r) for r in rules]
        return self._gateway.publish_ban_edition(
            rules=serialized,
            expected_version=expected_version,
            author=author,
            note=note,
        )

    def rollback_edition(self, target_version: int, expected_version: int) -> BanEditionRecord:
        """Roll back active compliance rules to an earlier persisted edition."""
        return self._gateway.rollback_to_version(
            target_version=target_version,
            expected_version=expected_version,
        )

    def screen_candidates(
        self,
        context: ComplianceContext,
        candidates: Iterable[SkuComplianceCandidate] | Iterable[dict[str, Any]],
        override_rules: list[ComplianceRule] | None = None,
    ) -> ComplianceEvaluation:
        """Screen candidate SKUs against the active compliance edition."""
        edition = self.current_edition()
        active_rules = (
            tuple(override_rules)
            if override_rules is not None
            else tuple(_dict_to_rule(r) for r in edition.rules)
        )

        allowed: list[str] = []
        vetoed: list[VetoDecision] = []
        conflicts: list[RuleConflictReport] = []

        for item in candidates:
            if isinstance(item, SkuComplianceCandidate):
                cand = item
            else:
                raw_chem = str(item.get("active_ingredient", item.get("canonical_chem", "")))
                cand = SkuComplianceCandidate(
                    sku_id=str(item["sku_id"]),
                    canonical_chem=self._chem.canonicalize(raw_chem),
                    sku_phi_days=int(item.get("phi_days", item.get("sku_phi_days", 0))),
                    registered_crops=tuple(str(c) for c in item.get("registered_crops", [])),
                    provinces_allowed=tuple(str(p) for p in item.get("provinces_allowed", ["*"])),
                )
            ok, veto, conflict = evaluate_candidate_rules(cand, context, active_rules)
            if ok:
                allowed.append(cand.sku_id)
            else:
                assert veto is not None
                vetoed.append(veto)
                if conflict is not None:
                    conflicts.append(conflict)

        status_code = "OK" if allowed else "EMPTY_POST_VETO"
        return ComplianceEvaluation(
            query_id=context.query_id,
            version_id=edition.version_id,
            config_hash=edition.config_hash,
            allowed_sku_ids=tuple(allowed),
            vetoed=tuple(vetoed),
            conflicts=tuple(conflicts),
            status_code=status_code,
        )
