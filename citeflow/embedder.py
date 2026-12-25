"""Hybrid Embedding & Reranker Engine: Local GPU/CPU, ONNX (FastEmbed), Remote OpenAI-Compatible APIs & LRU Caches."""

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from collections import OrderedDict
from typing import Any, Sequence

import httpx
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


def _normalize_rows(mat: np.ndarray) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim == 1:
        nrm = float(np.linalg.norm(arr))
        return (arr / nrm) if nrm > 0 else arr
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms > 0, norms, 1.0)
    return arr / norms


def _sigmoid_if_needed(score: float) -> float:
    if 0.0 <= score <= 1.0:
        return round(float(score), 4)
    try:
        return round(float(1.0 / (1.0 + math.exp(-float(score)))), 4)
    except OverflowError:
        return 0.0 if score < 0 else 1.0


class _BoundedLRU:
    """Thread-safe bounded LRU cache."""

    def __init__(self, maxsize: int = 512) -> None:
        self.maxsize = max(0, int(maxsize))
        self._data: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.RLock()
        self.hits = 0
        self.misses = 0

    def get(self, key: Any) -> Any:
        if self.maxsize <= 0:
            self.misses += 1
            return None
        with self._lock:
            val = self._data.get(key)
            if val is None:
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return val

    def put(self, key: Any, val: Any) -> None:
        if self.maxsize <= 0:
            return
        with self._lock:
            self._data[key] = val
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = 0
            self.misses = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


class LocalNeuralModels:
    """
    Unified Embedding & Reranker engine supporting 4 transparent tracks:
      1. Remote OpenAI-compatible Embedding API (`CITEFLOW_EMBEDDING_API_BASE`) + Cohere/SiliconFlow/vLLM Rerank API (`CITEFLOW_RERANK_API_BASE`)
      2. Lightweight local ONNX via FastEmbed (`CITEFLOW_EMBED_BACKEND=onnx`, zero PyTorch)
      3. Local GPU/CPU SentenceTransformer + CrossEncoder (with `torch.inference_mode()` + bounded concurrency semaphore)
      4. Deterministic BLAKE2b lexical stub for offline CI & minimal containers
    Includes thread-safe LRU caches for query vectors and rerank scores.
    """

    def __init__(
        self,
        embedding_model: str = "BAAI/bge-small-zh-v1.5",
        embedding_fallback: str = "shibing624/text2vec-base-chinese",
        reranker_model: str = "BAAI/bge-reranker-base",
        device: str = "auto",
        use_lexical_stub: bool = False,
        *,
        embed_backend: str = "",
        embedding_api_base: str = "",
        embedding_api_key: str = "",
        embedding_api_model: str = "",
        rerank_api_base: str = "",
        rerank_api_key: str = "",
        rerank_api_model: str = "",
        cache_size: int | None = None,
        inference_concurrency: int | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.embedding_model_name = embedding_model
        self.embedding_fallback_name = embedding_fallback
        self.reranker_model_name = reranker_model
        self.device = _resolve_device(device)
        self.use_lexical_stub = use_lexical_stub
        self.embed_backend = (embed_backend or os.getenv("CITEFLOW_EMBED_BACKEND", "auto")).strip().lower()

        self.embedding_api_base = (embedding_api_base or os.getenv("CITEFLOW_EMBEDDING_API_BASE", "")).strip().rstrip("/")
        self.embedding_api_key = (embedding_api_key or os.getenv("CITEFLOW_EMBEDDING_API_KEY", "")).strip()
        self.embedding_api_model = (
            embedding_api_model or os.getenv("CITEFLOW_EMBEDDING_API_MODEL", "") or embedding_model
        ).strip()

        self.rerank_api_base = (rerank_api_base or os.getenv("CITEFLOW_RERANK_API_BASE", "")).strip().rstrip("/")
        self.rerank_api_key = (rerank_api_key or os.getenv("CITEFLOW_RERANK_API_KEY", "")).strip()
        self.rerank_api_model = (
            rerank_api_model or os.getenv("CITEFLOW_RERANK_API_MODEL", "") or reranker_model
        ).strip()

        resolved_cache = cache_size if cache_size is not None else max(0, int(os.getenv("CITEFLOW_CACHE_SIZE", "512")))
        resolved_conc = (
            inference_concurrency
            if inference_concurrency is not None
            else max(1, int(os.getenv("CITEFLOW_INFERENCE_CONCURRENCY", "2")))
        )
        self._query_cache = _BoundedLRU(maxsize=resolved_cache)
        self._rerank_cache = _BoundedLRU(maxsize=resolved_cache * 2)
        self._infer_sem = threading.BoundedSemaphore(resolved_conc)
        self._init_lock = threading.RLock()
        self._http_transport = http_transport

        self._embedder = None
        self._onnx_embedder = None
        self._reranker = None

        self._remote_embed_active = bool(self.embedding_api_base) and not use_lexical_stub
        self._remote_rerank_active = bool(self.rerank_api_base) and not use_lexical_stub
        self.reranker_is_fallback = use_lexical_stub and not self._remote_rerank_active

        if use_lexical_stub:
            self.active_embedder_label = "lexical-stub"
            self.active_reranker_label = "lexical-stub"
        elif self._remote_embed_active:
            self.active_embedder_label = f"remote-api:{self.embedding_api_model}"
            self.active_reranker_label = (
                f"remote-api:{self.rerank_api_model}" if self._remote_rerank_active else reranker_model
            )
        else:
            self.active_embedder_label = embedding_model
            self.active_reranker_label = (
                f"remote-api:{self.rerank_api_model}" if self._remote_rerank_active else reranker_model
            )

    def cache_stats(self) -> dict[str, int]:
        return {
            "query_hits": self._query_cache.hits,
            "query_misses": self._query_cache.misses,
            "query_entries": len(self._query_cache),
            "rerank_hits": self._rerank_cache.hits,
            "rerank_misses": self._rerank_cache.misses,
            "rerank_entries": len(self._rerank_cache),
        }

    def clear_caches(self) -> None:
        self._query_cache.clear()
        self._rerank_cache.clear()

    def _http_client(self, timeout: float = 20.0) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": timeout}
        if self._http_transport is not None:
            kwargs["transport"] = self._http_transport
        return httpx.Client(**kwargs)

    def _remote_embed(self, texts: Sequence[str]) -> np.ndarray:
        url = self.embedding_api_base
        if not url.endswith("/embeddings"):
            url = f"{url}/embeddings" if url.endswith("/v1") else f"{url}/v1/embeddings"
        headers = {"Content-Type": "application/json"}
        if self.embedding_api_key:
            headers["Authorization"] = f"Bearer {self.embedding_api_key}"
        payload = {"model": self.embedding_api_model, "input": list(texts)}
        with self._http_client() as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        items = sorted(data.get("data") or [], key=lambda x: int(x.get("index", 0)))
        if len(items) != len(texts):
            raise RuntimeError(f"Remote embedding count mismatch: got {len(items)}, expected {len(texts)}")
        mat = np.asarray([it["embedding"] for it in items], dtype=np.float32)
        self.active_embedder_label = f"remote-api:{self.embedding_api_model}"
        return _normalize_rows(mat)

    def _remote_rerank(self, query: str, passages: Sequence[str]) -> list[float]:
        url = self.rerank_api_base
        if not url.endswith("/rerank"):
            url = f"{url}/rerank" if url.endswith("/v1") else f"{url}/v1/rerank"
        headers = {"Content-Type": "application/json"}
        if self.rerank_api_key:
            headers["Authorization"] = f"Bearer {self.rerank_api_key}"
        payload = {
            "model": self.rerank_api_model,
            "query": query,
            "documents": list(passages),
            "top_n": len(passages),
            "return_documents": False,
        }
        with self._http_client() as client:
            resp = client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        scores = [0.0] * len(passages)
        for item in data.get("results") or []:
            idx = int(item.get("index", -1))
            if 0 <= idx < len(passages):
                raw_sc = float(item.get("relevance_score", item.get("score", 0.0)))
                scores[idx] = _sigmoid_if_needed(raw_sc)
        self.active_reranker_label = f"remote-api:{self.rerank_api_model}"
        self.reranker_is_fallback = False
        return scores

    def _ensure_onnx_embedder(self):
        if self._onnx_embedder is not None:
            return self._onnx_embedder
        with self._init_lock:
            if self._onnx_embedder is not None:
                return self._onnx_embedder
            from fastembed import TextEmbedding

            self._onnx_embedder = TextEmbedding(model_name=self.embedding_model_name)
            self.active_embedder_label = f"{self.embedding_model_name} (onnx)"
            return self._onnx_embedder

    def _ensure_embedder(self):
        if self.use_lexical_stub or self._remote_embed_active:
            return None
        if self.embed_backend == "onnx":
            return None
        if self._embedder is not None:
            return self._embedder
        with self._init_lock:
            if self._embedder is not None:
                return self._embedder
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError:
                self.use_lexical_stub = True
                self.active_embedder_label = "lexical-stub (no-torch)"
                return None

            try:
                self._embedder = SentenceTransformer(self.embedding_model_name, device=self.device)
                self.active_embedder_label = f"{self.embedding_model_name} ({self.device})"
            except Exception:
                self._embedder = SentenceTransformer(self.embedding_fallback_name, device=self.device)
                self.active_embedder_label = f"{self.embedding_fallback_name} ({self.device})"
            return self._embedder

    def _ensure_reranker(self):
        if self.use_lexical_stub or self._remote_rerank_active:
            self.reranker_is_fallback = not self._remote_rerank_active
            return None
        if self._reranker is not None:
            return self._reranker
        with self._init_lock:
            if self._reranker is not None:
                return self._reranker
            try:
                from sentence_transformers import CrossEncoder
                import torch
            except ImportError:
                self._reranker = None
                self.active_reranker_label = "cosine-fallback"
                self.reranker_is_fallback = True
                return None

            try:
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
        """Cross-process deterministic BLAKE2b char-bigram hashing vectors for CI & lightweight containers."""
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
        if self.use_lexical_stub:
            return self._stub_embed(texts)
        if self._remote_embed_active:
            return self._remote_embed(texts)
        if self.embed_backend == "onnx":
            try:
                onnx_emb = self._ensure_onnx_embedder()
                arr = np.asarray(list(onnx_emb.embed(list(texts))), dtype=np.float32)
                return _normalize_rows(arr)
            except Exception:
                pass
        emb = self._ensure_embedder()
        if emb is None:
            return self._stub_embed(texts)
        with self._infer_sem:
            try:
                import torch

                with torch.inference_mode():
                    arr = emb.encode(list(texts), normalize_embeddings=True, batch_size=32, show_progress_bar=False)
            except ImportError:
                arr = emb.encode(list(texts), normalize_embeddings=True, batch_size=32, show_progress_bar=False)
        return np.asarray(arr, dtype=np.float32)

    def encode_queries(self, queries: Sequence[str]) -> np.ndarray:
        if not queries:
            return np.zeros((0, 1), dtype=np.float32)

        cached_vecs: list[np.ndarray | None] = []
        miss_indices: list[int] = []
        miss_queries: list[str] = []
        for idx, q in enumerate(queries):
            hit = self._query_cache.get(q)
            if hit is not None:
                cached_vecs.append(hit)
            else:
                cached_vecs.append(None)
                miss_indices.append(idx)
                miss_queries.append(q)

        if miss_queries:
            if self.use_lexical_stub:
                computed = self._stub_embed(miss_queries)
            elif self._remote_embed_active:
                computed = self._remote_embed(miss_queries)
            elif self.embed_backend == "onnx":
                try:
                    onnx_emb = self._ensure_onnx_embedder()
                    computed = _normalize_rows(np.asarray(list(onnx_emb.query_embed(miss_queries)), dtype=np.float32))
                except Exception:
                    computed = self._stub_embed(miss_queries)
            else:
                emb = self._ensure_embedder()
                if emb is None:
                    computed = self._stub_embed(miss_queries)
                else:
                    if "bge-" in self.active_embedder_label.lower():
                        prefixed = [f"为这个句子生成表示以用于检索相关文章：{q}" for q in miss_queries]
                    else:
                        prefixed = list(miss_queries)
                    with self._infer_sem:
                        try:
                            import torch

                            with torch.inference_mode():
                                computed = np.asarray(
                                    emb.encode(prefixed, normalize_embeddings=True, batch_size=16, show_progress_bar=False),
                                    dtype=np.float32,
                                )
                        except ImportError:
                            computed = np.asarray(
                                emb.encode(prefixed, normalize_embeddings=True, batch_size=16, show_progress_bar=False),
                                dtype=np.float32,
                            )

            for pos, vec in zip(miss_indices, computed):
                vec_f32 = np.asarray(vec, dtype=np.float32)
                cached_vecs[pos] = vec_f32
                self._query_cache.put(queries[pos], vec_f32)

        return np.vstack([v for v in cached_vecs if v is not None]).astype(np.float32, copy=False)

    def rerank(self, query: str, passages: Sequence[str]) -> list[float]:
        """Return calibrated [0, 1] relevance probabilities via Remote Rerank API, local Cross-Encoder, or cosine fallback."""
        if not passages:
            return []

        results: list[float | None] = [None] * len(passages)
        miss_indices: list[int] = []
        miss_passages: list[str] = []
        miss_keys: list[tuple[str, str]] = []

        for idx, p in enumerate(passages):
            p_hash = hashlib.blake2b(p.encode("utf-8"), digest_size=8).hexdigest()
            ckey = (query, p_hash)
            hit = self._rerank_cache.get(ckey)
            if hit is not None:
                results[idx] = float(hit)
            else:
                miss_indices.append(idx)
                miss_passages.append(p)
                miss_keys.append(ckey)

        if miss_passages:
            if self._remote_rerank_active:
                computed_scores = self._remote_rerank(query, miss_passages)
            else:
                rr = self._ensure_reranker()
                if rr is not None:
                    pairs = [(query, p) for p in miss_passages]
                    with self._infer_sem:
                        try:
                            import torch

                            with torch.inference_mode():
                                raw = rr.predict(pairs, show_progress_bar=False)
                        except ImportError:
                            raw = rr.predict(pairs, show_progress_bar=False)
                    arr = np.asarray(raw, dtype=np.float64)
                    computed_scores = [round(float(np.clip(x, 0.0, 1.0)), 4) for x in arr]
                else:
                    q_vec = self.encode_queries([query])[0]
                    p_vecs = self.encode_documents(miss_passages)
                    q_terms = set(re.findall(r"[\u4e00-\u9fff]{2}|[a-z0-9_.+-]{2,}", query.lower()))
                    computed_scores = []
                    for i, p in enumerate(miss_passages):
                        cos = float(np.dot(q_vec, p_vecs[i]))
                        p_low = p.lower()
                        ov = sum(1 for t in q_terms if t in p_low) / max(1, len(q_terms))
                        computed_scores.append(round(min(1.0, max(0.0, 0.55 * cos + 0.45 * ov)), 4))

            for pos, ckey, sc in zip(miss_indices, miss_keys, computed_scores):
                results[pos] = sc
                self._rerank_cache.put(ckey, sc)

        return [float(x if x is not None else 0.0) for x in results]
