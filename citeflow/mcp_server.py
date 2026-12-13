"""Runtime factory & Native MCP Server for CiteFlow v2.0 (live policy extraction + security context)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from citeflow.agent import CiteFlowAgent
from citeflow.config import load_config
from citeflow.embedder import LocalNeuralModels
from citeflow.evidence_security import RequestSecurityContext
from citeflow.ingest import build_corpus_chunks, extract_live_policy_params
from citeflow.llm_client import DualTrackLLMClient, LLMRequestOptions
from citeflow.policy_tools import execute_registered_tool
from citeflow.retriever import HybridRetriever
from citeflow.storage import TraceStore


def build_runtime(root_dir: Path | str | None = None, use_lexical_stub: bool = False) -> dict[str, Any]:
    cfg = load_config(root_dir)
    models = LocalNeuralModels(
        embedding_model=cfg.embedding_model,
        embedding_fallback=cfg.embedding_fallback,
        reranker_model=cfg.reranker_model,
        device=cfg.device,
        use_lexical_stub=use_lexical_stub,
    )
    chunks_naive = build_corpus_chunks(cfg.corpus_dir, strategy="fixed_naive")
    chunks_hier = build_corpus_chunks(cfg.corpus_dir, strategy="hierarchical_parent_child")
    live_policy = extract_live_policy_params(chunks_hier)

    ret_naive = HybridRetriever(chunks_naive, models, rrf_k=cfg.hybrid_rrf_k)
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
    )
    return {
        "config": cfg,
        "models": models,
        "chunks_naive": chunks_naive,
        "chunks_hier": chunks_hier,
        "live_policy": live_policy,
        "retriever_naive": ret_naive,
        "retriever_hier": ret_hier,
        "store": store,
        "llm": llm,
        "agent": agent,
    }


def create_mcp_server(root_dir: Path | str | None = None):
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("citeflow-enterprise-kb")
    rt = build_runtime(root_dir)

    @mcp.tool()
    def list_kb_documents() -> str:
        """列出企业知识库已入库文档清单、密级、切块数与实时解析出的政策费率摘要。"""
        by_doc: dict[str, dict[str, Any]] = {}
        for ch in rt["chunks_hier"]:
            item = by_doc.setdefault(
                ch.doc_name,
                {"doc_code": ch.doc_code, "security_level": ch.security_level, "chunks": 0, "table_chunks": 0},
            )
            item["chunks"] += 1
            if ch.is_table:
                item["table_chunks"] += 1
        return json.dumps(
            {"documents": by_doc, "total_chunks": len(rt["chunks_hier"]), "live_policy": rt["live_policy"]},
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
        )
        return json.dumps({"meta": meta, "hits": [h.to_dict() for h in hits]}, ensure_ascii=False, indent=2)

    @mcp.tool()
    def ask_citeflow_agent(
        query: str,
        pipeline_mode: str = "v3_agent_rerank",
        llm_provider: str = "extractive",
    ) -> str:
        """运行企业知识决策 Agent（含安全隔离、缺参 CLARIFY 追问、动态费率计算与逐事实证据审计）。"""
        res = rt["agent"].run(
            query,
            pipeline_mode=pipeline_mode,
            llm_options=LLMRequestOptions(provider=llm_provider),
            security_ctx=RequestSecurityContext(external_llm_enabled=(llm_provider in ("deepseek", "openai"))),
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

    return mcp


if __name__ == "__main__":
    server = create_mcp_server()
    server.run(transport="stdio")
