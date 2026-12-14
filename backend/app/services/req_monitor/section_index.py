"""Pluggable section & change-unit search index (SQLite BM25 + RRF, ES/Milvus skeleton)."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Protocol, Sequence, runtime_checkable

_WORD_RE = re.compile(r"[A-Za-z0-9_.-]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass(frozen=True, slots=True)
class IndexCandidate:
    item_id: int
    doc_type: str
    heading_path: str
    text: str
    extra_text: str = ""


@dataclass(frozen=True, slots=True)
class IndexHit:
    item_id: int
    score: float
    bm25_score: float
    semantic_score: float


def tokenize_mixed(text: str) -> list[str]:
    """Tokenize Chinese + English/code identifiers with CJK character bigrams."""
    if not text:
        return []
    lowered = text.lower()
    tokens: list[str] = []
    for m in _WORD_RE.finditer(lowered):
        tok = m.group(0)
        if len(tok) >= 1:
            tokens.append(tok)
    for m in _CJK_RE.finditer(lowered):
        seg = m.group(0)
        if len(seg) == 1:
            tokens.append(seg)
        else:
            for i in range(len(seg) - 1):
                tokens.append(seg[i : i + 2])
            if len(seg) <= 8:
                tokens.append(seg)
    return tokens


@runtime_checkable
class SectionIndex(Protocol):
    def search(
        self,
        query: str,
        candidates: Sequence[IndexCandidate],
        *,
        top_k: int = 10,
        doc_types: Sequence[str] | None = None,
    ) -> list[IndexHit]:
        ...


class SqliteFtsSectionIndex:
    """In-process hybrid BM25 + token-cosine RRF scorer requiring zero external services."""

    def search(
        self,
        query: str,
        candidates: Sequence[IndexCandidate],
        *,
        top_k: int = 10,
        doc_types: Sequence[str] | None = None,
    ) -> list[IndexHit]:
        if not query.strip() or not candidates:
            return []
        allowed = set(doc_types) if doc_types else None
        filtered = [c for c in candidates if allowed is None or c.doc_type in allowed]
        if not filtered:
            return []

        q_tokens = tokenize_mixed(query)
        if not q_tokens:
            return []
        q_counts = Counter(q_tokens)
        q_norm = math.sqrt(sum(v * v for v in q_counts.values())) or 1.0

        doc_tokens_list: list[list[str]] = []
        df: Counter[str] = Counter()
        for cand in filtered:
            toks = tokenize_mixed(f"{cand.heading_path}\n{cand.text}\n{cand.extra_text}")
            doc_tokens_list.append(toks)
            for unique_tok in set(toks):
                df[unique_tok] += 1

        n_docs = len(filtered)
        avg_dl = (sum(len(t) for t in doc_tokens_list) / n_docs) if n_docs else 1.0
        avg_dl = max(avg_dl, 1.0)
        k1 = 1.5
        b = 0.75

        bm25_scores: list[float] = []
        cos_scores: list[float] = []
        for toks in doc_tokens_list:
            tf = Counter(toks)
            dl = max(len(toks), 1)
            bm25 = 0.0
            for qt in set(q_tokens):
                f = tf.get(qt, 0)
                if f <= 0:
                    continue
                idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                bm25 += idf * ((f * (k1 + 1.0)) / (f + k1 * (1.0 - b + b * dl / avg_dl)))
            bm25_scores.append(bm25)

            d_norm = math.sqrt(sum(v * v for v in tf.values())) or 1.0
            dot = sum(q_counts[t] * tf.get(t, 0) for t in q_counts)
            cos_scores.append(dot / (q_norm * d_norm))

        bm25_ranks = {
            idx: rank
            for rank, idx in enumerate(
                sorted(range(n_docs), key=lambda i: bm25_scores[i], reverse=True),
                start=1,
            )
        }
        cos_ranks = {
            idx: rank
            for rank, idx in enumerate(
                sorted(range(n_docs), key=lambda i: cos_scores[i], reverse=True),
                start=1,
            )
        }

        hits: list[IndexHit] = []
        rrf_k = 60.0
        for idx, cand in enumerate(filtered):
            b_val = bm25_scores[idx]
            c_val = cos_scores[idx]
            if b_val <= 0.0 and c_val <= 0.0:
                continue
            rrf = (1.0 / (rrf_k + bm25_ranks[idx])) + (1.0 / (rrf_k + cos_ranks[idx]))
            # Combine normalized RRF with direct lexical signal for stable thresholding.
            score = min(1.0, rrf * 20.0 + c_val * 0.5)
            hits.append(
                IndexHit(
                    item_id=cand.item_id,
                    score=round(score, 4),
                    bm25_score=round(b_val, 4),
                    semantic_score=round(c_val, 4),
                )
            )

        hits.sort(key=lambda h: (h.score, h.semantic_score, h.bm25_score), reverse=True)
        return hits[: max(1, top_k)]


class EsMilvusSectionIndex:
    """Production Elasticsearch + Milvus hybrid RRF adapter skeleton."""

    def __init__(self) -> None:
        self._fallback = SqliteFtsSectionIndex()

    def search(
        self,
        query: str,
        candidates: Sequence[IndexCandidate],
        *,
        top_k: int = 10,
        doc_types: Sequence[str] | None = None,
    ) -> list[IndexHit]:
        return self._fallback.search(query, candidates, top_k=top_k, doc_types=doc_types)


def get_section_index(mode: str | None = None) -> SectionIndex:
    selected = (mode or "sqlite").strip().lower()
    if selected in {"es_milvus", "hybrid"}:
        return EsMilvusSectionIndex()
    return SqliteFtsSectionIndex()
