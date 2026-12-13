"""Local GPU-accelerated Chinese Embedding & Cross-Encoder Reranker (deterministic stub for CI)."""

from __future__ import annotations

import hashlib
import re
from typing import Sequence

import numpy as np


def _resolve_device(requested: str) -> str:
    if requested and requested != "auto":
        return requested
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


class LocalNeuralModels:
    """Lazy-loaded local SentenceTransformer + CrossEncoder running on CUDA or CPU (no forced mirrors)."""

    def __init__(
        self,
        embedding_model: str = "BAAI/bge-small-zh-v1.5",
        embedding_fallback: str = "shibing624/text2vec-base-chinese",
        reranker_model: str = "BAAI/bge-reranker-base",
        device: str = "auto",
        use_lexical_stub: bool = False,
    ) -> None:
        self.embedding_model_name = embedding_model
        self.embedding_fallback_name = embedding_fallback
        self.reranker_model_name = reranker_model
        self.device = _resolve_device(device)
        self.use_lexical_stub = use_lexical_stub
        self._embedder = None
        self._reranker = None
        self.reranker_is_fallback = use_lexical_stub
        self.active_embedder_label = "lexical-stub" if use_lexical_stub else embedding_model
        self.active_reranker_label = "lexical-stub" if use_lexical_stub else reranker_model

    def _ensure_embedder(self):
        if self.use_lexical_stub:
            return None
        if self._embedder is not None:
            return self._embedder
        from sentence_transformers import SentenceTransformer

        try:
            self._embedder = SentenceTransformer(self.embedding_model_name, device=self.device)
            self.active_embedder_label = f"{self.embedding_model_name} ({self.device})"
        except Exception:
            self._embedder = SentenceTransformer(self.embedding_fallback_name, device=self.device)
            self.active_embedder_label = f"{self.embedding_fallback_name} ({self.device})"
        return self._embedder

    def _ensure_reranker(self):
        if self.use_lexical_stub:
            self.reranker_is_fallback = True
            return None
        if self._reranker is not None:
            return self._reranker
        from sentence_transformers import CrossEncoder
        import torch

        try:
            # Explicit Sigmoid activation for calibrated [0, 1] probabilities
            self._reranker = CrossEncoder(
                self.reranker_model_name,
                device=self.device,
                default_activation_function=torch.nn.Sigmoid(),
            )
            self.active_reranker_label = f"{self.reranker_model_name} ({self.device})"
            self.reranker_is_fallback = False
        except Exception:
            self._reranker = None
            self.active_reranker_label = "cosine-fallback"
            self.reranker_is_fallback = True
        return self._reranker

    @staticmethod
    def _stub_embed(texts: Sequence[str], dim: int = 128) -> np.ndarray:
        """Cross-process deterministic BLAKE2b char-bigram hashing vectors for CI unit tests."""
        mat = np.zeros((len(texts), dim), dtype=np.float32)
        for i, t in enumerate(texts):
            norm = re.sub(r"\s+", "", t.lower())
            grams = [norm[j : j + 2] for j in range(max(1, len(norm) - 1))] or [norm]
            for g in grams:
                digest = hashlib.blake2b(g.encode("utf-8"), digest_size=4).digest()
                h = int.from_bytes(digest, "little") % dim
                mat[i, h] += 1.0
            nrm = np.linalg.norm(mat[i])
            if nrm > 0:
                mat[i] /= nrm
        return mat

    def encode_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 1), dtype=np.float32)
        emb = self._ensure_embedder()
        if emb is None:
            return self._stub_embed(texts)
        arr = emb.encode(list(texts), normalize_embeddings=True, batch_size=32, show_progress_bar=False)
        return np.asarray(arr, dtype=np.float32)

    def encode_queries(self, queries: Sequence[str]) -> np.ndarray:
        if not queries:
            return np.zeros((0, 1), dtype=np.float32)
        emb = self._ensure_embedder()
        if emb is None:
            return self._stub_embed(queries)
        if "bge-" in self.active_embedder_label.lower():
            prefixed = [f"为这个句子生成表示以用于检索相关文章：{q}" for q in queries]
        else:
            prefixed = list(queries)
        arr = emb.encode(prefixed, normalize_embeddings=True, batch_size=16, show_progress_bar=False)
        return np.asarray(arr, dtype=np.float32)

    def rerank(self, query: str, passages: Sequence[str]) -> list[float]:
        """Return calibrated [0, 1] relevance probabilities via explicit Sigmoid Cross-Encoder."""
        if not passages:
            return []
        rr = self._ensure_reranker()
        if rr is not None:
            pairs = [(query, p) for p in passages]
            raw = rr.predict(pairs, show_progress_bar=False)
            arr = np.asarray(raw, dtype=np.float64)
            return [round(float(np.clip(x, 0.0, 1.0)), 4) for x in arr]

        q_vec = self.encode_queries([query])[0]
        p_vecs = self.encode_documents(passages)
        q_terms = set(re.findall(r"[\u4e00-\u9fff]{2}|[a-z0-9_.+-]{2,}", query.lower()))
        scores: list[float] = []
        for idx, p in enumerate(passages):
            cos = float(np.dot(q_vec, p_vecs[idx]))
            p_low = p.lower()
            ov = sum(1 for t in q_terms if t in p_low) / max(1, len(q_terms))
            scores.append(round(min(1.0, max(0.0, 0.55 * cos + 0.45 * ov)), 4))
        return scores
