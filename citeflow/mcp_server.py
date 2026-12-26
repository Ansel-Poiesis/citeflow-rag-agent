"""Runtime factory & Native MCP Server for CiteFlow v3.0 (persistent corpus, declarative policy packs & security context)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from citeflow.agent import CiteFlowAgent
from citeflow.config import load_config
from citeflow.embedder import LocalNeuralModels
from citeflow.evidence_security import RequestSecurityContext
from citeflow.ingest import build_corpus_chunks, extract_live_policy_params
from citeflow.llm_client import DualTrackLLMClient, LLMRequestOptions
from citeflow.policy_pack import PolicyPackRegistry
from citeflow.policy_tools import execute_registered_tool
from citeflow.retriever import HybridRetriever
from citeflow.storage import TraceStore
from citeflow.store_backend import PersistentCorpusStore, PersistentHybridRetriever


def build_runtime(
    root_dir: Path | str | None = None,
    use_lexical_stub: bool = False,
    use_persistent_store: bool = False,
    corpus_dir: Path | str | None = None,
    corpus_db_path: Path | str | None = None,
) -> dict[str, Any]:
    cfg = load_config(root_dir)
    active_corpus_dir = Path(corpus_dir).resolve() if corpus_dir else cfg.corpus_dir
    models = LocalNeuralModels(
        embedding_model=cfg.embedding_model,
        embedding_fallback=cfg.embedding_fallback,
        reranker_model=cfg.reranker_model,
        device=cfg.device,
        use_lexical_stub=use_lexical_stub,
        embed_backend=cfg.embed_backend,
        embedding_api_base=cfg.embedding_api_base,
        embedding_api_key=cfg.embedding_api_key,
        embedding_api_model=cfg.embedding_api_model,
        rerank_api_base=cfg.rerank_api_base,
        rerank_api_key=cfg.rerank_api_key,
        rerank_api_model=cfg.rerank_api_model,
        cache_size=cfg.cache_size,
        inference_concurrency=cfg.inference_concurrency,
    )
    chunks_naive = build_corpus_chunks(active_corpus_dir, strategy="fixed_naive")
    chunks_hier = build_corpus_chunks(active_corpus_dir, strategy="hierarchical_parent_child")
    live_policy = extract_live_policy_params(chunks_hier)

    policy_registry = PolicyPackRegistry()
    policy_packs_dir = cfg.root_dir / "data" / "policy_packs"
    if not policy_packs_dir.exists():
        packaged_packs_dir = Path(__file__).resolve().parent / "data" / "policy_packs"
        if packaged_packs_dir.exists():
            policy_packs_dir = packaged_packs_dir
    policy_registry.load_directory(policy_packs_dir)

    ret_naive = HybridRetriever(chunks_naive, models, rrf_k=cfg.hybrid_rrf_k)
    corpus_store: PersistentCorpusStore | None = None
    version_verifier = None
    if use_persistent_store:
        db_target = Path(corpus_db_path) if corpus_db_path else (cfg.root_dir / ".runtime" / "citeflow_corpus.db")
        corpus_store = PersistentCorpusStore(db_target)
        corpus_store.ingest_chunk_records(chunks_hier, models)
        # Reload all active chunks from SQLite so previously uploaded documents survive restarts accurately
        chunks_hier = corpus_store.load_all_active_chunks()
        live_policy = extract_live_policy_params([c for c in chunks_hier if c.tenant_id == "default"])
        ret_hier: Any = PersistentHybridRetriever(corpus_store, models, rrf_k=cfg.hybrid_rrf_k)
        version_verifier = corpus_store.verify_chunk_version
    else:
        ret_hier = HybridRetriever(chunks_hier, models, rrf_k=cfg.hybrid_rrf_k)

    if not use_lexical_stub:
        models.rerank("预热查询", ["预热文档片段"])

    store = TraceStore(cfg.db_path)
    llm = DualTrackLLMClient()
    agent = CiteFlowAgent(
        retriever_naive=ret_naive,
        retriever_hierarchical=ret_hier,
        live_policy=live_policy,
        llm_client=llm,
        trace_store=store,
        abstain_threshold=cfg.rerank_abstain_threshold,
        fallback_threshold=cfg.fallback_abstain_threshold,
        version_verifier=version_verifier,
        policy_registry=policy_registry,
    )
    return {
        "config": cfg,
        "models": models,
        "chunks_naive": chunks_naive,
        "chunks_hier": chunks_hier,
        "live_policy": live_policy,
        "policy_registry": policy_registry,
        "retriever_naive": ret_naive,
        "retriever_hier": ret_hier,
        "corpus_store": corpus_store,
        "store": store,
        "llm": llm,
        "agent": agent,
    }


def create_mcp_server(
    root_dir: Path | str | None = None,
    *,
    use_persistent_store: bool | None = None,
    use_lexical_stub: bool | None = None,
):
    try:
        from mcp.server.mcpserver import MCPServer as _MCPServer  # mcp >= 2.0
    except ImportError:
        from mcp.server.fastmcp import FastMCP as _MCPServer  # mcp 1.x

    persist = (
        use_persistent_store
        if use_persistent_store is not None
        else os.getenv("CITEFLOW_USE_PERSISTENT_STORE", "1").strip() in ("1", "true", "yes")
    )
    stub = (
        use_lexical_stub
        if use_lexical_stub is not None
        else os.getenv("CITEFLOW_USE_LEXICAL_STUB", "0").strip() in ("1", "true", "yes")
    )

    mcp = _MCPServer("citeflow-enterprise-kb")
    rt = build_runtime(root_dir, use_lexical_stub=stub, use_persistent_store=persist)

    @mcp.tool()
    def list_kb_documents(tenant_id: str = "default", limit: int = 50) -> str:
        """列出指定租户在企业知识库中的已入库文档清单、版本号、密级与切块摘要（支持 limit 截断防上下文膨胀）。"""
        cap = min(max(1, int(limit)), 200)
        if rt["corpus_store"] is not None:
            docs = rt["corpus_store"].list_documents(tenant_id=tenant_id)
            sliced = docs[:cap]
            return json.dumps(
                {
                    "backend": "sqlite_fts5_persistent",
                    "tenant_id": tenant_id,
                    "document_count": len(docs),
                    "returned_count": len(sliced),
                    "truncated": len(docs) > len(sliced),
                    "documents": [
                        {
                            "doc_id": d["doc_id"],
                            "doc_name": d["doc_name"],
                            "doc_code": d["doc_code"],
                            "security_level": d["security_level"],
                            "version": d["version"],
                            "updated_at": d["updated_at"],
                        }
                        for d in sliced
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )

        by_doc: dict[str, dict[str, Any]] = {}
        for ch in rt["chunks_hier"]:
            if ch.tenant_id != tenant_id:
                continue
            item = by_doc.setdefault(
                ch.doc_name,
                {"doc_code": ch.doc_code, "security_level": ch.security_level, "chunks": 0, "table_chunks": 0},
            )
            item["chunks"] += 1
            if ch.is_table:
                item["table_chunks"] += 1
        doc_items = list(by_doc.items())
        sliced_docs = dict(doc_items[:cap])
        return json.dumps(
            {
                "backend": "in_memory",
                "tenant_id": tenant_id,
                "document_count": len(doc_items),
                "returned_count": len(sliced_docs),
                "truncated": len(doc_items) > len(sliced_docs),
                "documents": sliced_docs,
                "total_chunks": len(rt["chunks_hier"]),
            },
            ensure_ascii=False,
            indent=2,
        )

    @mcp.tool()
    def search_enterprise_kb(
        query: str,
        mode: str = "v3_hybrid_rerank",
        top_k: int = 5,
        tenant_id: str = "default",
    ) -> str:
        """在受控租户与角色范围内执行企业知识库三阶段混合检索，返回精排分数与原文坐标。"""
        hits, meta = rt["retriever_hier"].search(
            query,
            mode=mode,
            top_k=min(max(1, top_k), 10),
            tenant_id=tenant_id,
            user_roles={"public", "employee"},
            allowed_levels={"L1", "L2"},
        )
        return json.dumps({"meta": meta, "hits": [h.to_dict() for h in hits]}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def ask_citeflow_agent(
        query: str,
        pipeline_mode: str = "v3_agent_rerank",
        llm_provider: str = "extractive",
        tenant_id: str = "default",
    ) -> str:
        """运行企业知识决策 Agent（含安全隔离、缺参 CLARIFY 追问、动态费率计算与单元格逐事实审计）。"""
        res = rt["agent"].run(
            query,
            pipeline_mode=pipeline_mode,
            llm_options=LLMRequestOptions(provider=llm_provider),
            security_ctx=RequestSecurityContext(
                tenant_id=tenant_id,
                external_llm_enabled=(llm_provider in ("deepseek", "openai")),
            ),
        )
        return json.dumps(res.to_dict(), ensure_ascii=False, indent=2)

    @mcp.tool()
    def run_policy_calculator(tool_name: str, arguments_json: str) -> str:
        """调用白名单只读业务计算工具（calc_travel_reimbursement / calc_qps_expansion / calc_multiyear_mcp_quote）。"""
        try:
            args = json.loads(arguments_json)
        except Exception as exc:
            return json.dumps({"status": "invalid_json", "reason": str(exc)}, ensure_ascii=False)
        out = execute_registered_tool(tool_name, args, rt["live_policy"])
        return json.dumps(out, ensure_ascii=False, indent=2)

    @mcp.tool()
    def list_policy_packs(limit: int = 50) -> str:
        """列出已加载的声明式规则包与 DriftRadar invariants.v1 权威不变量规则摘要（支持 limit 截断）。"""
        cap = min(max(1, int(limit)), 200)
        raw = rt["policy_registry"].list_summary()
        rules = raw["rules"]
        sliced = rules[:cap]
        compact = {
            "packs": [{"pack_id": p["pack_id"], "rule_count": p["rule_count"], "source_format": p.get("source_format")} for p in raw["packs"]],
            "total_rules": raw["total_rules"],
            "returned_rules": len(sliced),
            "truncated": len(rules) > len(sliced),
            "rules": [
                {
                    "concept_key": r["concept_key"],
                    "concept_label": r["concept_label"],
                    "operator": r["operator"],
                    "value": r["comparable_value"] if r["comparable_value"] is not None else r["value"],
                    "unit": r["canonical_unit"],
                    "display": r["display"],
                    "source": r["source_path"],
                }
                for r in sliced
            ],
        }
        return json.dumps(compact, ensure_ascii=False)

    @mcp.tool()
    def evaluate_declarative_policy(concept_key_or_query: str, inputs_json: str = "{}") -> str:
        """依据声明式规则包或 DriftRadar 不变量执行零硬编码合规阈值校验与缺参 CLARIFY 追问。"""
        try:
            inputs = json.loads(inputs_json) if inputs_json.strip() else {}
        except Exception as exc:
            return json.dumps({"status": "invalid_json", "reason": str(exc)}, ensure_ascii=False)
        out = rt["policy_registry"].evaluate_rule(concept_key_or_query, inputs)
        return json.dumps(out, ensure_ascii=False, indent=2)

    return mcp


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="CiteFlow v3.0 Enterprise KB MCP Server (stdio)")
    parser.add_argument("--root", default=None, help="Project root directory override")
    parser.add_argument("--lexical-stub", action="store_true", help="Run without local neural models")
    parser.add_argument("--in-memory", action="store_true", help="Use in-memory retriever instead of SQLite FTS5")
    cli_args = parser.parse_args()
    server = create_mcp_server(
        root_dir=cli_args.root,
        use_persistent_store=(False if cli_args.in_memory else None),
        use_lexical_stub=(True if cli_args.lexical_stub else None),
    )
    server.run(transport="stdio")
