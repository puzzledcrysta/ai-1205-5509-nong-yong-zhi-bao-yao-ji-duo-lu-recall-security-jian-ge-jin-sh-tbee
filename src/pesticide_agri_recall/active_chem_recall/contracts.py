"""Data contracts for active-ingredient alias equivalence and chemical vector recall."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChemAliasEdge:
    """Equivalence edge linking two chemical formulation aliases."""

    alias_a: str
    alias_b: str


@dataclass(frozen=True)
class ChemProfile:
    """Pesticide active ingredient and formulation metadata."""

    sku_id: str
    active_ingredient: str
    aliases: tuple[str, ...]
    chem_class: str
    formulation: str
    target_pests: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ChemRecallQuery:
    """Query requesting active-ingredient or chemical-class similarity recall."""

    query_id: str
    target_chem: str
    query_text: str = ""
    top_k: int = 20


@dataclass(frozen=True)
class ChemRecallHit:
    """Single scored hit from the active-ingredient recall lane."""

    sku_id: str
    channel: str
    canonical_chem: str
    cosine_score: float
    exact_canonical_match: bool
    rank: int


@dataclass(frozen=True)
class ChemRecallResult:
    """Output bundle from active-ingredient recall."""

    query_id: str
    resolved_canonical: str
    hits: tuple[ChemRecallHit, ...]
    equivalence_classes: int = 0
