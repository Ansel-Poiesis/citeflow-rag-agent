"""Centralized runtime configuration for CiteFlow v3.0 (local GPU/ONNX, remote OpenAI-compatible APIs & zero-trust)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CiteFlowConfig:
    root_dir: Path
    corpus_dir: Path
    eval_dataset_path: Path
    results_dir: Path
    db_path: Path
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_fallback: str = "shibing624/text2vec-base-chinese"
    reranker_model: str = "BAAI/bge-reranker-base"
    device: str = "auto"
    embed_backend: str = "auto"  # auto | sentence_transformers | onnx | remote | stub
    embedding_api_base: str = ""
    embedding_api_key: str = ""
    embedding_api_model: str = ""
    rerank_api_base: str = ""
    rerank_api_key: str = ""
    rerank_api_model: str = ""
    cache_size: int = 512
    inference_concurrency: int = 2
    rerank_abstain_threshold: float = 0.55
    fallback_abstain_threshold: float = 0.35
    hybrid_rrf_k: int = 60
    default_top_k: int = 5
    llm_provider: str = "extractive"
    llm_model: str = ""
    llm_base_url: str = ""


def load_config(root_dir: Path | str | None = None) -> CiteFlowConfig:
    base = Path(root_dir).resolve() if root_dir else Path(__file__).resolve().parent.parent
    data_dir = base / "data"
    runtime_dir = base / ".runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    results_dir = base / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    return CiteFlowConfig(
        root_dir=base,
        corpus_dir=data_dir / "corpus",
        eval_dataset_path=data_dir / "eval" / "golden_dataset.yaml",
        results_dir=results_dir,
        db_path=runtime_dir / "citeflow_traces.db",
        embedding_model=os.getenv("CITEFLOW_EMBED_MODEL", "BAAI/bge-small-zh-v1.5"),
        embedding_fallback=os.getenv("CITEFLOW_EMBED_FALLBACK", "shibing624/text2vec-base-chinese"),
        reranker_model=os.getenv("CITEFLOW_RERANK_MODEL", "BAAI/bge-reranker-base"),
        device=os.getenv("CITEFLOW_DEVICE", "auto"),
        embed_backend=os.getenv("CITEFLOW_EMBED_BACKEND", "auto").strip().lower(),
        embedding_api_base=os.getenv("CITEFLOW_EMBEDDING_API_BASE", "").strip(),
        embedding_api_key=os.getenv("CITEFLOW_EMBEDDING_API_KEY", "").strip(),
        embedding_api_model=os.getenv("CITEFLOW_EMBEDDING_API_MODEL", "").strip(),
        rerank_api_base=os.getenv("CITEFLOW_RERANK_API_BASE", "").strip(),
        rerank_api_key=os.getenv("CITEFLOW_RERANK_API_KEY", "").strip(),
        rerank_api_model=os.getenv("CITEFLOW_RERANK_API_MODEL", "").strip(),
        cache_size=max(0, int(os.getenv("CITEFLOW_CACHE_SIZE", "512"))),
        inference_concurrency=max(1, int(os.getenv("CITEFLOW_INFERENCE_CONCURRENCY", "2"))),
        rerank_abstain_threshold=float(os.getenv("CITEFLOW_ABSTAIN_THRESHOLD", "0.55")),
        fallback_abstain_threshold=float(os.getenv("CITEFLOW_FALLBACK_THRESHOLD", "0.35")),
        llm_provider=os.getenv("CITEFLOW_LLM_PROVIDER", "extractive"),
        llm_model=os.getenv("CITEFLOW_LLM_MODEL", ""),
        llm_base_url=os.getenv("CITEFLOW_LLM_BASE_URL", ""),
    )
