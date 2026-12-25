"""Centralized runtime configuration for CiteFlow v3.0 (dual-track local GPU + cloud/Ollama LLM)."""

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
        rerank_abstain_threshold=float(os.getenv("CITEFLOW_ABSTAIN_THRESHOLD", "0.55")),
        fallback_abstain_threshold=float(os.getenv("CITEFLOW_FALLBACK_THRESHOLD", "0.35")),
        llm_provider=os.getenv("CITEFLOW_LLM_PROVIDER", "extractive"),
        llm_model=os.getenv("CITEFLOW_LLM_MODEL", ""),
        llm_base_url=os.getenv("CITEFLOW_LLM_BASE_URL", ""),
    )
