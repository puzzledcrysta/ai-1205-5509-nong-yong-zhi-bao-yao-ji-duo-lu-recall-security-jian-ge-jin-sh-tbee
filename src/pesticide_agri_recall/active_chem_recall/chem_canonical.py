"""Union-find alias canonicalizer and chemical vector cosine matcher."""

from __future__ import annotations

import math
import re
from collections import Counter

from .contracts import ChemAliasEdge, ChemProfile, ChemRecallHit

_CORE_CHEM_KEYWORDS = (
    "abamectin",
    "emamectin",
    "chlorantraniliprole",
    "chlorpyrifos",
    "imidacloprid",
    "azoxystrobin",
    "acetamiprid",
    "bifenazate",
)

_ZH_TO_EN_CHEM = {
    "阿维菌素": "abamectin",
    "甲维盐": "emamectin",
    "甲氨基阿维菌素苯甲酸盐": "emamectin",
    "氯虫苯甲酰胺": "chlorantraniliprole",
    "康宽": "chlorantraniliprole",
    "毒死蜱": "chlorpyrifos",
    "乐斯本": "chlorpyrifos",
    "吡虫啉": "imidacloprid",
    "一遍净": "imidacloprid",
    "嘧菌酯": "azoxystrobin",
    "阿米西达": "azoxystrobin",
    "啶虫脒": "acetamiprid",
    "莫比朗": "acetamiprid",
    "联苯肼酯": "bifenazate",
    "爱卡螨": "bifenazate",
}


def normalize_chem_surface(raw: str) -> str:
    """Normalize formulation punctuation and whitespace deterministically."""
    cleaned = raw.strip().lower()
    cleaned = re.sub(r"[\s_\-]+", " ", cleaned)
    return cleaned.strip()


def extract_core_molecule(text: str) -> str:
    """Map surface strings and Chinese trade names to core molecule token."""
    norm = normalize_chem_surface(text)
    for zh_name, en_mol in sorted(_ZH_TO_EN_CHEM.items(), key=lambda kv: -len(kv[0])):
        if zh_name in norm:
            return en_mol
    for mol in _CORE_CHEM_KEYWORDS:
        if mol in norm:
            return mol
    return norm


class ChemAliasDisjointSet:
    """Disjoint-set equivalence merger with deterministic representative selection."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}
        self._members: dict[str, set[str]] = {}

    def register(self, label: str) -> str:
        norm = normalize_chem_surface(label)
        if not norm:
            return ""
        if norm not in self._parent:
            self._parent[norm] = norm
            self._members[norm] = {norm}
        return self.find(norm)

    def find(self, label: str) -> str:
        norm = normalize_chem_surface(label)
        if norm not in self._parent:
            return norm
        cur = norm
        while self._parent[cur] != cur:
            self._parent[cur] = self._parent[self._parent[cur]]
            cur = self._parent[cur]
        return cur

    def union(self, left: str, right: str) -> str:
        """Merge two aliases into one equivalence class; representative is deterministic."""
        r1 = self.register(left)
        r2 = self.register(right)
        if not r1 or not r2:
            return r1 or r2
        if r1 == r2:
            return r1
        merged = self._members[r1] | self._members[r2]
        # Deterministic representative: prefer shortest ASCII core molecule, then lexicographical min
        rep = min(
            merged,
            key=lambda s: (
                0 if extract_core_molecule(s) in _CORE_CHEM_KEYWORDS else 1,
                len(extract_core_molecule(s)),
                extract_core_molecule(s),
                len(s),
                s,
            ),
        )
        other = r2 if rep == r1 else r1
        for member in merged:
            self._parent[member] = rep
        self._members[rep] = merged
        if other != rep and other in self._members:
            del self._members[other]
        return rep

    def canonical_of(self, label: str) -> str:
        norm = normalize_chem_surface(label)
        if not norm:
            return ""
        if norm in self._parent:
            rep = self.find(norm)
            return extract_core_molecule(rep)
        return extract_core_molecule(norm)

    def class_count(self) -> int:
        return len(self._members)


def _char_trigram_vec(text: str) -> Counter[str]:
    norm = f" {normalize_chem_surface(text)} "
    if len(norm) < 3:
        return Counter([norm])
    return Counter(norm[i : i + 3] for i in range(len(norm) - 2))


def _cosine_similarity(vec_a: Counter[str], vec_b: Counter[str]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    common = set(vec_a) & set(vec_b)
    dot = sum(vec_a[k] * vec_b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class ActiveChemIndex:
    """Chemical recall scorer combining canonical equivalence matching and char-trigram cosine."""

    def __init__(self) -> None:
        self.dsu = ChemAliasDisjointSet()
        self._profiles: dict[str, ChemProfile] = {}
        self._sku_canonical: dict[str, str] = {}
        self._sku_vectors: dict[str, Counter[str]] = {}

    def build(self, profiles: list[ChemProfile], extra_edges: list[ChemAliasEdge] | None = None) -> int:
        self.dsu = ChemAliasDisjointSet()
        self._profiles.clear()
        self._sku_canonical.clear()
        self._sku_vectors.clear()

        # Sort deterministically before building DSU so input order cannot alter class state
        for prof in sorted(profiles, key=lambda p: p.sku_id):
            self._profiles[prof.sku_id] = prof
            base = prof.active_ingredient
            self.dsu.register(base)
            for alias in sorted(prof.aliases):
                self.dsu.union(base, alias)

        if extra_edges:
            for edge in sorted(extra_edges, key=lambda e: (e.alias_a, e.alias_b)):
                self.dsu.union(edge.alias_a, edge.alias_b)

        for sku_id, prof in self._profiles.items():
            canon = self.dsu.canonical_of(prof.active_ingredient)
            self._sku_canonical[sku_id] = canon
            descriptor = " ".join(
                [canon, prof.chem_class.lower(), prof.formulation.lower(), *prof.target_pests]
            )
            self._sku_vectors[sku_id] = _char_trigram_vec(descriptor)

        return self.dsu.class_count()

    def search(self, target_chem: str, query_text: str = "", top_k: int = 20) -> tuple[str, list[ChemRecallHit]]:
        resolved_canon = self.dsu.canonical_of(target_chem or query_text)
        q_vec = _char_trigram_vec(f"{resolved_canon} {normalize_chem_surface(query_text)}")
        scored: list[tuple[float, str, str, bool]] = []
        for sku_id, prof in self._profiles.items():
            sku_canon = self._sku_canonical[sku_id]
            exact = bool(resolved_canon and sku_canon == resolved_canon)
            cos = _cosine_similarity(q_vec, self._sku_vectors[sku_id])
            # Map cosine to [-1, 1] style dense channel range, boosted for canonical equivalence
            score = (0.85 + 0.15 * cos) if exact else (cos * 0.65 - 0.10)
            scored.append((score, sku_id, sku_canon, exact))

        scored.sort(key=lambda item: (-item[0], item[1]))
        hits = [
            ChemRecallHit(
                sku_id=sku_id,
                channel="active_chem",
                canonical_chem=canon,
                cosine_score=round(score, 8),
                exact_canonical_match=exact,
                rank=idx,
            )
            for idx, (score, sku_id, canon, exact) in enumerate(scored[: max(0, top_k)], start=1)
        ]
        return resolved_canon, hits
