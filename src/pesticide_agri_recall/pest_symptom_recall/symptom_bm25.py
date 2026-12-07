"""BM25 lexical scoring and CJK+ASCII n-gram tokenizer for pest symptom recall."""

from __future__ import annotations

import math
import re
from collections import Counter

from .contracts import PestSkuDoc, SymptomHit

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_.\-%/]+", re.IGNORECASE)
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize_agri_text(text: str) -> list[str]:
    """Tokenize mixed Chinese-English agro terms with character bigrams/trigrams."""
    lowered = text.strip().lower()
    if not lowered:
        return []
    tokens: list[str] = []
    for match in _ASCII_TOKEN_RE.findall(lowered):
        tokens.append(match)
        for part in re.split(r"[\-_./%]+", match):
            if part and part != match:
                tokens.append(part)
    for span in _CJK_SPAN_RE.findall(lowered):
        if len(span) <= 2:
            tokens.append(span)
            continue
        tokens.append(span)
        for idx in range(len(span) - 1):
            tokens.append(span[idx : idx + 2])
        for idx in range(len(span) - 2):
            tokens.append(span[idx : idx + 3])
    return tokens


class SymptomBm25Index:
    """In-memory Okapi BM25 index tailored for pesticide symptom documents."""

    def __init__(self, k1: float = 1.45, b: float = 0.72) -> None:
        self.k1 = max(0.1, float(k1))
        self.b = min(1.0, max(0.0, float(b)))
        self._docs: dict[str, PestSkuDoc] = {}
        self._tf: dict[str, Counter[str]] = {}
        self._doc_len: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._avg_len: float = 1.0

    @property
    def corpus_size(self) -> int:
        return len(self._docs)

    def rebuild(self, docs: list[PestSkuDoc]) -> None:
        """Build inverted frequencies from pesticide catalog documents."""
        self._docs.clear()
        self._tf.clear()
        self._doc_len.clear()
        self._df.clear()

        total_tokens = 0
        for doc in docs:
            self._docs[doc.sku_id] = doc
            toks = tokenize_agri_text(doc.combined_text())
            counts = Counter(toks)
            self._tf[doc.sku_id] = counts
            doc_len = sum(counts.values())
            self._doc_len[doc.sku_id] = doc_len
            total_tokens += doc_len
            for term in counts:
                self._df[term] += 1

        self._avg_len = (total_tokens / len(docs)) if docs else 1.0
        if self._avg_len <= 0.0:
            self._avg_len = 1.0

    def idf(self, term: str) -> float:
        n_docs = len(self._docs)
        if n_docs == 0:
            return 0.0
        df = self._df.get(term, 0)
        return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    def score_query(
        self,
        raw_text: str,
        top_k: int = 20,
        scale_multiplier: float = 1.0,
    ) -> tuple[list[SymptomHit], tuple[str, ...]]:
        """Score all indexed documents via BM25 and return sorted top-k hits."""
        query_terms = tokenize_agri_text(raw_text)
        unique_q = list(dict.fromkeys(query_terms))
        if not unique_q or not self._docs:
            return [], tuple(unique_q)

        scored: list[tuple[float, str, tuple[str, ...]]] = []
        for sku_id, tf_map in self._tf.items():
            dl = self._doc_len[sku_id]
            norm_len = 1.0 - self.b + self.b * (dl / self._avg_len)
            acc = 0.0
            matched: list[str] = []
            for term in unique_q:
                freq = tf_map.get(term, 0)
                if freq <= 0:
                    continue
                matched.append(term)
                term_idf = self.idf(term)
                denom = freq + self.k1 * norm_len
                acc += term_idf * ((freq * (self.k1 + 1.0)) / denom)
            if acc > 0.0:
                scored.append((acc * scale_multiplier, sku_id, tuple(matched)))

        scored.sort(key=lambda item: (-item[0], item[1]))
        limited = scored[: max(0, top_k)]
        hits = [
            SymptomHit(
                sku_id=sku_id,
                channel="pest_symptom",
                raw_score=round(score, 8),
                matched_terms=terms,
                rank=idx,
            )
            for idx, (score, sku_id, terms) in enumerate(limited, start=1)
        ]
        return hits, tuple(unique_q)
