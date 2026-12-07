"""Deterministic compliance rule precedence engine and veto gate."""

from __future__ import annotations

from .contracts import (
    ComplianceContext,
    ComplianceRule,
    RuleConflictReport,
    SkuComplianceCandidate,
    VetoDecision,
)

SCOPE_PRECEDENCE: dict[str, int] = {
    "national": 0,
    "provincial": 1,
    "phi_window": 2,
    "registration": 3,
}


def _scope_rank(scope: str) -> int:
    return SCOPE_PRECEDENCE.get(scope.strip().lower(), 99)


def _rule_matches_province(rule_provinces: tuple[str, ...], province: str) -> bool:
    norm_prov = province.strip().lower()
    normalized = {p.strip().lower() for p in rule_provinces}
    return "*" in normalized or norm_prov in normalized


def evaluate_candidate_rules(
    candidate: SkuComplianceCandidate,
    context: ComplianceContext,
    rules: tuple[ComplianceRule, ...] | list[ComplianceRule],
) -> tuple[bool, VetoDecision | None, RuleConflictReport | None]:
    """Evaluate all matching compliance rules with deterministic precedence."""
    norm_crop = context.crop.strip().lower()
    norm_chem = candidate.canonical_chem.strip().lower()
    norm_prov = context.province.strip().lower()

    triggered: list[ComplianceRule] = []
    for rule in rules:
        if rule.active_ingredient.strip().lower() != norm_chem:
            continue
        if not _rule_matches_province(rule.provinces, context.province):
            continue
        banned_set = {c.strip().lower() for c in rule.banned_crops}
        crop_banned = norm_crop in banned_set
        phi_violated = rule.min_phi_days > 0 and context.days_to_harvest < rule.min_phi_days
        if crop_banned or (rule.scope == "phi_window" and phi_violated):
            triggered.append(rule)

    # Also enforce label PHI & provincial registration floor if no statutory rule already fired
    if candidate.sku_phi_days > 0 and context.days_to_harvest < candidate.sku_phi_days:
        triggered.append(
            ComplianceRule(
                rule_id=f"LABEL-PHI-{candidate.sku_id}",
                scope="phi_window",
                active_ingredient=norm_chem,
                banned_crops=(),
                provinces=("*",),
                min_phi_days=candidate.sku_phi_days,
                reason=(
                    f"Harvest in {context.days_to_harvest}d is below label PHI "
                    f"{candidate.sku_phi_days}d"
                ),
            )
        )

    allowed_provs = {p.strip().lower() for p in candidate.provinces_allowed}
    if "*" not in allowed_provs and norm_prov not in allowed_provs:
        triggered.append(
            ComplianceRule(
                rule_id=f"PROV-REG-{candidate.sku_id}",
                scope="registration",
                active_ingredient=norm_chem,
                banned_crops=(norm_crop,),
                provinces=(context.province,),
                min_phi_days=0,
                reason=f"SKU {candidate.sku_id} not registered for sale in {context.province}",
            )
        )

    if not triggered:
        return True, None, None

    # Sort deterministically by (scope precedence, highest min_phi_days, lexical rule_id)
    ordered = sorted(
        triggered,
        key=lambda r: (_scope_rank(r.scope), -int(r.min_phi_days), r.rule_id),
    )
    winner = ordered[0]
    triggered_ids = tuple(r.rule_id for r in ordered)
    veto = VetoDecision(
        sku_id=candidate.sku_id,
        canonical_chem=norm_chem,
        winning_rule_id=winner.rule_id,
        winning_scope=winner.scope,
        reason=winner.reason,
        all_triggered_rules=triggered_ids,
    )
    conflict = (
        RuleConflictReport(
            sku_id=candidate.sku_id,
            winning_rule_id=winner.rule_id,
            winning_scope=winner.scope,
            triggered_rule_ids=triggered_ids,
            conflict_count=len(ordered),
        )
        if len(ordered) > 1
        else None
    )
    return False, veto, conflict
