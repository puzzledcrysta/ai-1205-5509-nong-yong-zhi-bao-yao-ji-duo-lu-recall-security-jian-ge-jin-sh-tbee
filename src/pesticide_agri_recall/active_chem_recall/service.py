"""Public service facade for active-ingredient alias canonicalization and recall."""

from __future__ import annotations

from typing import Any, Iterable

from .chem_canonical import ActiveChemIndex, ChemAliasDisjointSet, extract_core_molecule
from .contracts import ChemAliasEdge, ChemProfile, ChemRecallQuery, ChemRecallResult


class ActiveChemRecallService:
    """Service wrapping canonical chemical alias resolution and similarity retrieval."""

    def __init__(self) -> None:
        self._index = ActiveChemIndex()

    def load_catalog(
        self,
        catalog_rows: Iterable[dict[str, Any]],
        extra_edges: list[ChemAliasEdge] | None = None,
    ) -> int:
        profiles = [
            ChemProfile(
                sku_id=str(row["sku_id"]),
                active_ingredient=str(row.get("active_ingredient", "")),
                aliases=tuple(str(a) for a in row.get("aliases", [])),
                chem_class=str(row.get("chem_class", "")),
                formulation=str(row.get("formulation", "")),
                target_pests=tuple(str(p) for p in row.get("target_pests", [])),
            )
            for row in catalog_rows
        ]
        return self._index.build(profiles, extra_edges=extra_edges)

    def resolve_canonical_pair_batch(self, alias_pairs: list[tuple[str, str]]) -> dict[str, str]:
        """Merge arbitrary alias pairs and return canonical representative mapping."""
        dsu = ChemAliasDisjointSet()
        tokens: set[str] = set()
        for left, right in alias_pairs:
            dsu.union(left, right)
            tokens.add(left)
            tokens.add(right)
        return {tok: dsu.canonical_of(tok) for tok in sorted(tokens)}

    def canonicalize(self, chem_label: str) -> str:
        """Resolve an active-ingredient surface string to its canonical molecule key."""
        canon = self._index.dsu.canonical_of(chem_label)
        return canon or extract_core_molecule(chem_label)

    def recall(self, query: ChemRecallQuery) -> ChemRecallResult:
        """Retrieve chemical-lane candidates ranked by canonical and trigram cosine."""
        resolved, hits = self._index.search(
            target_chem=query.target_chem,
            query_text=query.query_text,
            top_k=query.top_k,
        )
        return ChemRecallResult(
            query_id=query.query_id,
            resolved_canonical=resolved,
            hits=tuple(hits),
            equivalence_classes=self._index.dsu.class_count(),
        )
