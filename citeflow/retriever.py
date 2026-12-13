"""In-memory exact Dense + BM25 Hybrid Retriever with strict pre-filtering & calibrated RRF truncation."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
from rank_bm25 import BM25Okapi

from citeflow.embedder import LocalNeuralModels
from citeflow.ingest import ChunkRecord


def tokenize_zh_en(text: str) -> list[str]:
    """Mixed Chinese char-bigram + English/numeric token analyzer for BM25."""
    s = str(text or "").lower()
    s_norm = re.sub(r"(\d),(\d)", r"\1\2", s)
    tokens: list[str] = []
    for m in re.finditer(r"[a-z0-9][a-z0-9_.+-]*|[\u4e00-\u9fff]+", s_norm):
        tok = m.group(0)
        if re.match(r"^[a-z0-9]", tok):
            tokens.append(tok)
        else:
            if len(tok) == 1:
                tokens.append(tok)
            else:
                for i in range(len(tok) - 1):
                    tokens.append(tok[i : i + 2])
                for ch in tok:
                    tokens.append(ch)
    return tokens or ["_empty_"]


@dataclass
class RetrievedHit:
    chunk: ChunkRecord
    final_rank: int
    final_score: float
    dense_score: float
    dense_rank: int | None
    bm25_score: float
    bm25_rank: int | None
    rrf_score: float
    rerank_score: float | None
    context_text: str
    source_subquery: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.chunk.to_citation_meta(),
            "final_rank": self.final_rank,
            "final_score": round(self.final_score, 4),
            "dense_score": round(self.dense_score, 4),
            "dense_rank": self.dense_rank,
            "bm25_score": round(self.bm25_score, 4),
            "bm25_rank": self.bm25_rank,
            "rrf_score": round(self.rrf_score, 5),
            "rerank_score": round(self.rerank_score, 4) if self.rerank_score is not None else None,
            "child_snippet": self.chunk.content,
            "context_text": self.context_text,
            "source_subquery": self.source_subquery,
        }


class HybridRetriever:
    """Honest in-memory exact NumPy cosine + BM25 index (no unused external DB write overhead)."""

    def __init__(
        self,
        chunks: list[ChunkRecord],
        models: LocalNeuralModels,
        rrf_k: int = 60,
    ) -> None:
        self.chunks = list(chunks)
        self.models = models
        self.rrf_k = rrf_k
        self._doc_vectors = models.encode_documents([c.content for c in self.chunks])
        self._doc_tokens = [tokenize_zh_en(c.content) for c in self.chunks]
        self._bm25_cache: dict[tuple[int, ...], BM25Okapi] = {}

    def _bm25_for_indices(self, eligible: list[int]) -> BM25Okapi:
        """Build BM25 statistics strictly over the authorized tenant/ACL subset (prevents IDF leakage)."""
        key = tuple(eligible)
        cached = self._bm25_cache.get(key)
        if cached is not None:
            return cached
        bm = BM25Okapi([self._doc_tokens[i] for i in eligible])
        if len(self._bm25_cache) < 16:
            self._bm25_cache[key] = bm
        return bm

    def with_extra_chunks(self, extra_chunks: list[ChunkRecord]) -> "HybridRetriever":
        """Create an isolated temporary retriever overlay (used for knowledge-poisoning comparison replays)."""
        if not extra_chunks:
            return self
        clone = object.__new__(HybridRetriever)
        clone.chunks = self.chunks + list(extra_chunks)
        clone.models = self.models
        clone.rrf_k = self.rrf_k
        extra_vecs = self.models.encode_documents([c.content for c in extra_chunks])
        clone._doc_vectors = np.vstack([self._doc_vectors, extra_vecs]) if len(self.chunks) else extra_vecs
        clone._doc_tokens = self._doc_tokens + [tokenize_zh_en(c.content) for c in extra_chunks]
        clone._bm25_cache = {}
        return clone

    def search(
        self,
        query: str,
        mode: str = "v3_hybrid_rerank",
        top_k: int = 5,
        tenant_id: str = "default",
        user_roles: set[str] | None = None,
        allowed_levels: set[str] | None = None,
        enforce_acl: bool = True,
    ) -> tuple[list[RetrievedHit], dict[str, Any]]:
        """
        Modes:
          - v1_dense_only: Exact dense cosine only (does NOT waste time computing BM25)
          - v2_hybrid_rrf: Exact dense + authorized-subset BM25 Reciprocal Rank Fusion (truncated strictly)
          - v3_hybrid_rerank: Hybrid RRF -> Cross-Encoder Rerank -> Parent-Child context expansion
        """
        t0 = time.perf_counter()
        if enforce_acl:
            eligible_indices = [
                i for i, c in enumerate(self.chunks)
                if c.tenant_id == tenant_id
                and (allowed_levels is None or c.security_level in allowed_levels)
                and (user_roles is None or bool(user_roles.intersection(c.acl_roles)))
            ]
        else:
            eligible_indices = list(range(len(self.chunks)))

        if not eligible_indices:
            return [], {"latency_ms": 0.0, "mode": mode, "candidate_count": 0, "authorized_pool": 0}

        q_vec = self.models.encode_queries([query])[0]
        # Compute cosine strictly over authorized subset
        sub_vecs = self._doc_vectors[eligible_indices]
        sub_dense = np.dot(sub_vecs, q_vec)
        dense_by_idx = {eligible_indices[pos]: float(sub_dense[pos]) for pos in range(len(eligible_indices))}
        dense_order = sorted(eligible_indices, key=lambda i: dense_by_idx[i], reverse=True)
        dense_rank_map = {idx: rk for rk, idx in enumerate(dense_order, 1)}

        if mode == "v1_dense_only":
            selected = dense_order[:top_k]
            hits = [
                RetrievedHit(
                    chunk=self.chunks[idx],
                    final_rank=rk,
                    final_score=dense_by_idx[idx],
                    dense_score=dense_by_idx[idx],
                    dense_rank=dense_rank_map[idx],
                    bm25_score=0.0,
                    bm25_rank=None,
                    rrf_score=0.0,
                    rerank_score=None,
                    context_text=self.chunks[idx].content,
                    source_subquery=query,
                )
                for rk, idx in enumerate(selected, 1)
            ]
            return hits, {
                "mode": mode,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "candidate_count": len(selected),
                "authorized_pool": len(eligible_indices),
                "embedder": self.models.active_embedder_label,
                "reranker": "disabled",
            }

        # Compute BM25 strictly on the authorized subset
        bm25 = self._bm25_for_indices(eligible_indices)
        sub_bm25 = bm25.get_scores(tokenize_zh_en(query))
        bm25_by_idx = {eligible_indices[pos]: float(sub_bm25[pos]) for pos in range(len(eligible_indices))}
        bm25_order = sorted(eligible_indices, key=lambda i: bm25_by_idx[i], reverse=True)
        bm25_rank_map = {idx: rk for rk, idx in enumerate(bm25_order, 1)}

        cand_pool_size = min(len(eligible_indices), max(top_k * 3, 15))
        dense_top = dense_order[:cand_pool_size]
        bm25_top = [i for i in bm25_order[:cand_pool_size] if bm25_by_idx[i] > 0.0]
        dense_top_set = set(dense_top)
        bm25_top_set = set(bm25_top)
        pool_list = list(dict.fromkeys(dense_top + bm25_top))

        # Strict RRF truncation: only lists that actually recalled the item within cand_pool_size contribute
        rrf_scores: dict[int, float] = {}
        for idx in pool_list:
            sc = 0.0
            if idx in dense_top_set:
                sc += 1.0 / (self.rrf_k + dense_rank_map[idx])
            if idx in bm25_top_set:
                sc += 1.0 / (self.rrf_k + bm25_rank_map[idx])
            rrf_scores[idx] = sc

        rrf_order = sorted(pool_list, key=lambda i: rrf_scores[i], reverse=True)

        if mode == "v2_hybrid_rrf":
            selected = rrf_order[:top_k]
            hits = [
                RetrievedHit(
                    chunk=self.chunks[idx],
                    final_rank=rk,
                    final_score=rrf_scores[idx],
                    dense_score=dense_by_idx[idx],
                    dense_rank=dense_rank_map[idx],
                    bm25_score=bm25_by_idx[idx],
                    bm25_rank=bm25_rank_map[idx],
                    rrf_score=rrf_scores[idx],
                    rerank_score=None,
                    context_text=self.chunks[idx].content,
                    source_subquery=query,
                )
                for rk, idx in enumerate(selected, 1)
            ]
            return hits, {
                "mode": mode,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                "candidate_count": len(pool_list),
                "authorized_pool": len(eligible_indices),
                "embedder": self.models.active_embedder_label,
                "reranker": "disabled",
            }

        rerank_cands = rrf_order[: min(len(rrf_order), max(top_k * 3, 14))]
        rr_scores = self.models.rerank(query, [self.chunks[idx].content for idx in rerank_cands])
        scored_pairs = sorted(zip(rerank_cands, rr_scores), key=lambda x: x[1], reverse=True)

        hits: list[RetrievedHit] = []
        seen_parents: set[str] = set()
        for idx, rr_sc in scored_pairs:
            ch = self.chunks[idx]
            if ch.parent_id in seen_parents and len(scored_pairs) > top_k:
                continue
            seen_parents.add(ch.parent_id)
            hits.append(
                RetrievedHit(
                    chunk=ch,
                    final_rank=len(hits) + 1,
                    final_score=float(rr_sc),
                    dense_score=dense_by_idx[idx],
                    dense_rank=dense_rank_map[idx],
                    bm25_score=bm25_by_idx[idx],
                    bm25_rank=bm25_rank_map[idx],
                    rrf_score=rrf_scores[idx],
                    rerank_score=float(rr_sc),
                    context_text=ch.parent_content,
                    source_subquery=query,
                )
            )
            if len(hits) >= top_k:
                break

        return hits, {
            "mode": mode,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "candidate_count": len(rerank_cands),
            "authorized_pool": len(eligible_indices),
            "embedder": self.models.active_embedder_label,
            "reranker": self.models.active_reranker_label,
            "reranker_is_fallback": self.models.reranker_is_fallback,
        }
