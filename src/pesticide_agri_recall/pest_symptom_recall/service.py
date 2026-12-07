"""Public service facade for pest symptom lexical recall."""

from __future__ import annotations

from typing import Any, Iterable

from .contracts import PestRecallQuery, PestRecallResponse, PestSkuDoc
from .symptom_bm25 import SymptomBm25Index


class PestSymptomRecallService:
    """Service managing the BM25 symptom index and recall execution."""

    def __init__(self, k1: float = 1.45, b: float = 0.72) -> None:
        self._index = SymptomBm25Index(k1=k1, b=b)

    def load_catalog(self, catalog_rows: Iterable[dict[str, Any]]) -> int:
        """Convert raw catalog dictionaries into PestSkuDoc records and index them."""
        docs: list[PestSkuDoc] = []
        for row in catalog_rows:
            docs.append(
                PestSkuDoc(
                    sku_id=str(row["sku_id"]),
                    trade_name=str(row.get("trade_name", "")),
                    target_pests=tuple(str(p) for p in row.get("target_pests", [])),
                    symptoms=tuple(str(s) for s in row.get("symptoms", [])),
                    formulation=str(row.get("formulation", "")),
                    phi_days=int(row.get("phi_days", 0)),
                )
            )
        self._index.rebuild(docs)
        return self._index.corpus_size

    def load_documents(self, docs: list[PestSkuDoc]) -> int:
        """Directly index pre-typed PestSkuDoc instances."""
        self._index.rebuild(docs)
        return self._index.corpus_size

    def recall(self, query: PestRecallQuery) -> PestRecallResponse:
        """Execute BM25 recall for a PestRecallQuery."""
        hits, terms = self._index.score_query(
            raw_text=query.raw_text,
            top_k=query.top_k,
            scale_multiplier=query.scale_multiplier,
        )
        return PestRecallResponse(
            query_id=query.query_id,
            hits=tuple(hits),
            tokenized_terms=terms,
            corpus_size=self._index.corpus_size,
        )

    def term_idf(self, term: str) -> float:
        """Expose term IDF for diagnostics and unit verification."""
        return self._index.idf(term.strip().lower())
