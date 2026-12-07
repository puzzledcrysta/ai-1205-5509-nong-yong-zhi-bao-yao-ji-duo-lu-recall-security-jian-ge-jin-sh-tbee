"""Data contracts for pest symptom lexical recall."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PestSkuDoc:
    """Indexed pesticide document with pest and symptom descriptors."""

    sku_id: str
    trade_name: str
    target_pests: tuple[str, ...]
    symptoms: tuple[str, ...]
    formulation: str = ""
    phi_days: int = 0

    def combined_text(self) -> str:
        parts = [self.trade_name, self.formulation, *self.target_pests, *self.symptoms]
        return " ".join(p for p in parts if p)


@dataclass(frozen=True)
class PestRecallQuery:
    """Cooperative search query targeting pests and visible crop symptoms."""

    query_id: str
    raw_text: str
    top_k: int = 20
    scale_multiplier: float = 1.0


@dataclass(frozen=True)
class SymptomHit:
    """Single scored hit emitted by the BM25 symptom channel."""

    sku_id: str
    channel: str
    raw_score: float
    matched_terms: tuple[str, ...]
    rank: int


@dataclass(frozen=True)
class PestRecallResponse:
    """Full channel response for pest symptom recall."""

    query_id: str
    hits: tuple[SymptomHit, ...]
    tokenized_terms: tuple[str, ...] = field(default_factory=tuple)
    corpus_size: int = 0
