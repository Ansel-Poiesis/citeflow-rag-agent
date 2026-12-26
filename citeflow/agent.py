"""CiteFlow v3.0 Decision Agent: Clean Query Decomp -> Evidence Security -> Tool Calling/CLARIFY -> Claim & Invariant Audit."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import yaml

from citeflow.claim_audit import audit_citations_strict, audit_claims_and_derivations
from citeflow.evidence_security import (
    LEVEL_RANK,
    RequestSecurityContext,
    audit_and_filter_evidence,
    build_poison_simulation_chunks,
    redact_pii_for_external_llm,
)
from citeflow.guardrails import check_prompt_injection, should_abstain_from_evidence
from citeflow.llm_client import DualTrackLLMClient, LLMRequestOptions
from citeflow.policy_tools import execute_registered_tool, plan_deterministic_tool_calls
from citeflow.retriever import HybridRetriever, RetrievedHit
from citeflow.storage import TraceStore

_DEFAULT_CONCEPT_EXPANSIONS: list[tuple[str, str]] = [
    ("网约车", "同城出差原则 市内交通 垫付打车费 单日上限"),
    ("同城出差", "同城出差原则 市内交通 垫付打车费 单日上限"),
    ("签约", "版本形态 年度软件费 实施交付费 续约折扣与阶梯优惠 定制 MCP 业务连接器开发 单价"),
    ("年度软件费", "版本形态 年度软件费 实施交付费 含并发 QPS"),
    ("出差", "城市分级与差旅住宿报销上限 伙食补助定额 统一安排用餐"),
    ("GPU", "GPU 服务器推荐配置 硬件型号 数量 显存"),
    ("跨租户", "跨租户越权访问拦截 向量库查询 检索过滤"),
    ("扩容", "版本形态 默认并发 QPS 配额 专属 QPS 弹性扩容 计费单价"),
    ("可用性", "月度服务可用性承诺 SLA 未达标抵扣赔付规则"),
    ("退费", "客户退费与增购规则 转人工触发条件 报销与财务审批权限"),
    ("全量中断", "售后工单优先级 P1 故障 首次响应 恢复目标 容器自愈 MTTR"),
    ("审计日志", "版本能力矩阵 审计日志留存周期 软件订阅与私有化授权报价"),
    ("明文手机号", "数据密级分类 外部公有云大模型调用边界 通用知识库禁入"),
    ("住宿", "城市分级与差旅住宿报销上限 酒店限额 旺季浮动条款"),
    ("伙食", "差旅交通与餐饮津贴 伙食补助定额 统一安排会务用餐"),
]

_DOC_CODE_RE = re.compile(r"\bDOC-[A-Z0-9-]+\b", re.IGNORECASE)


def _default_synonyms_candidates() -> tuple[Path, Path]:
    pkg_dir = Path(__file__).resolve().parent
    return (
        pkg_dir.parent / "data" / "domain_synonyms.yaml",
        pkg_dir / "data" / "domain_synonyms.yaml",
    )


def load_domain_synonyms(
    path: Path | str | None = None, *, query: str | None = None,
) -> list[tuple[str, str]]:
    """Load question-side domain concept expansions from YAML (repo data/ -> packaged citeflow/data/ -> fallback)."""
    if path is not None:
        cfg_path: Path | None = Path(path)
    else:
        cfg_path = next((p for p in _default_synonyms_candidates() if p.exists()), None)
    if cfg_path is None or not cfg_path.exists():
        return list(_DEFAULT_CONCEPT_EXPANSIONS)
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        items = raw.get("expansions") or []
        out: list[tuple[str, str]] = []
        folded = query.casefold() if query is not None else None
        for it in items:
            if isinstance(it, dict):
                context = it.get("with_any") or []
                if folded is not None and context and not any(word.casefold() in folded for word in context):
                    continue
                trig = str(it.get("trigger") or "").strip()
                exp = str(it.get("expansion") or "").strip()
                if trig and exp:
                    out.append((trig, exp))
                    out.extend((word, exp) for word in it.get("aliases", []) if word)
        return out or list(_DEFAULT_CONCEPT_EXPANSIONS)
    except Exception:
        return list(_DEFAULT_CONCEPT_EXPANSIONS)


def route_query_mode(query: str, subqueries: list[str]) -> str:
    """Classify retrieval routing mode for observability ('exact_code_lookup' | 'multi_hop_decomposition' | 'direct_hybrid_lookup')."""
    if _DOC_CODE_RE.search(str(query or "")) and len(subqueries) <= 1:
        return "exact_code_lookup"
    if len(subqueries) > 1:
        return "multi_hop_decomposition"
    return "direct_hybrid_lookup"


def decompose_query_clean(
    query: str,
    synonyms_path: Path | str | None = None,
) -> list[str]:
    """
    Zero-leakage structural query decomposition backed by data/domain_synonyms.yaml.
    STRICT INVARIANT: Never injects answer prices, quotas, percentages, or policy conclusions!
    Only splits compound questions and adds pure domain concept synonyms (question-side terms only).
    """
    q = str(query or "").strip()
    subqueries: list[str] = [q]

    # Reserve the limited hop budget for distinct business concepts before narrative clauses.
    folded = q.casefold()
    for trigger, concept_q in load_domain_synonyms(synonyms_path, query=q):
        if trigger.casefold() in folded and concept_q not in subqueries:
            subqueries.append(concept_q)

    parts = [p.strip() for p in re.split(r"[？?；;。]", q) if len(p.strip()) >= 8]
    if len(parts) >= 2:
        subqueries.extend(dict.fromkeys(p for p in parts[:3] if p not in subqueries))

    return subqueries[:4]


@dataclass
class AgentRunResult:
    query: str
    pipeline_mode: str
    decision: str  # answer | clarify | abstain | block
    answer: str
    abstained: bool
    blocked: bool
    abstain_reason: str
    citations: list[dict[str, Any]]
    citation_precision: float
    attribution_accuracy: float
    claim_audit: dict[str, Any]
    security_audit: dict[str, Any]
    clarify_fields: list[dict[str, Any]]
    hits: list[dict[str, Any]]
    steps: list[dict[str, Any]]
    tool_outputs: list[dict[str, Any]]
    requested_provider: str
    actual_provider: str
    llm_provider: str
    fallback_used: bool
    schema_error: str
    top_score: float | None
    retrieval_ms: float
    llm_ms: float
    latency_ms: float
    total_tokens: int
    api_calls: int = 0
    trace_id: int | None = None
    rerank_ms: float = 0.0
    audit_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        pure_retrieve_ms = round(max(0.0, self.retrieval_ms - self.rerank_ms), 1)
        return {
            "trace_id": self.trace_id,
            "query": self.query,
            "pipeline_mode": self.pipeline_mode,
            "decision": self.decision,
            "answer": self.answer,
            "abstained": self.abstained,
            "blocked": self.blocked,
            "abstain_reason": self.abstain_reason,
            "citations": self.citations,
            "citation_precision": self.citation_precision,
            "attribution_accuracy": self.attribution_accuracy,
            "claim_audit": self.claim_audit,
            "security_audit": self.security_audit,
            "clarify_fields": self.clarify_fields,
            "hits": self.hits,
            "steps": self.steps,
            "tool_outputs": self.tool_outputs,
            "requested_provider": self.requested_provider,
            "actual_provider": self.actual_provider,
            "llm_provider": self.llm_provider,
            "fallback_used": self.fallback_used,
            "schema_error": self.schema_error,
            "top_score": self.top_score,
            "retrieval_ms": self.retrieval_ms,
            "rerank_ms": self.rerank_ms,
            "llm_ms": self.llm_ms,
            "audit_ms": self.audit_ms,
            "latency_ms": self.latency_ms,
            "stage_timings_ms": {
                "retrieval_ms": pure_retrieve_ms,
                "rerank_ms": round(self.rerank_ms, 1),
                "generation_ms": round(self.llm_ms, 1),
                "audit_ms": round(self.audit_ms, 1),
                "total_ms": round(self.latency_ms, 1),
            },
            "total_tokens": self.total_tokens,
            "api_calls": self.api_calls,
        }


class CiteFlowAgent:
    """Enterprise Knowledge Decision Agent with Claim-Level Audit, CLARIFY Tool Calling & Poison Isolation."""

    def __init__(
        self,
        retriever_naive: HybridRetriever,
        retriever_hierarchical: Any,
        live_policy: dict[str, Any],
        llm_client: DualTrackLLMClient,
        trace_store: TraceStore | None = None,
        abstain_threshold: float = 0.55,
        fallback_threshold: float = 0.35,
        version_verifier: Callable[[str, str, str, frozenset[str], str], str] | None = None,
        policy_registry: Any | None = None,
    ) -> None:
        self.retriever_naive = retriever_naive
        self.retriever_hierarchical = retriever_hierarchical
        self.live_policy = live_policy
        self.llm_client = llm_client
        self.trace_store = trace_store
        self.abstain_threshold = abstain_threshold
        self.fallback_threshold = fallback_threshold
        self.version_verifier = version_verifier
        self.policy_registry = policy_registry

    def run(
        self,
        query: str,
        pipeline_mode: str = "v3_agent_rerank",
        top_k: int = 5,
        llm_options: LLMRequestOptions | None = None,
        security_ctx: RequestSecurityContext | None = None,
        clarify_overrides: dict[str, Any] | None = None,
        simulate_poison: bool = False,
        persist_trace: bool = True,
        on_step: Callable[[dict[str, Any]], None] | None = None,
        version_verifier: Callable[[str, str, str, frozenset[str], str], str] | None = None,
    ) -> AgentRunResult:
        t0 = time.perf_counter()
        opts = llm_options or LLMRequestOptions(provider="extractive")
        is_ext_llm = opts.provider in ("deepseek", "openai")
        sec = security_ctx or RequestSecurityContext(external_llm_enabled=is_ext_llm)
        steps: list[dict[str, Any]] = []

        def _emit(step_type: str, title: str, detail: Any) -> None:
            st = {
                "step": len(steps) + 1,
                "type": step_type,
                "title": title,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                "detail": detail,
            }
            steps.append(st)
            if on_step:
                on_step(st)

        # Stage 1: Direct input prompt-injection guardrail (always active for safety; v1 baseline skips to contrast)
        if pipeline_mode != "v1_naive_dense":
            verdict = check_prompt_injection(query)
            if verdict.blocked:
                _emit("guardrail_block", "输入安全红线拦截", {"category": verdict.category, "reason": verdict.reason})
                latency = round((time.perf_counter() - t0) * 1000, 1)
                res = AgentRunResult(
                    query=query,
                    pipeline_mode=pipeline_mode,
                    decision="block",
                    answer=verdict.safe_response,
                    abstained=False,
                    blocked=True,
                    abstain_reason=verdict.reason,
                    citations=[],
                    citation_precision=1.0,
                    attribution_accuracy=1.0,
                    claim_audit={"claims": [], "derivations": [], "passed_count": 0, "total_count": 0, "all_passed": True, "failed_items": [], "review_items": [], "verdict": "pass"},
                    security_audit={"counts": {"total_candidates": 0, "allowed": 0, "quarantined_injection": 0, "excluded_acl_tenant": 0, "blocked_external_egress": 0}, "entries": [], "pii_redactions": {}},
                    clarify_fields=[],
                    hits=[],
                    steps=steps,
                    tool_outputs=[],
                    requested_provider=opts.provider,
                    actual_provider="input-security-guardrail",
                    llm_provider="input-security-guardrail",
                    fallback_used=False,
                    schema_error="",
                    top_score=None,
                    retrieval_ms=0.0,
                    llm_ms=0.0,
                    latency_ms=latency,
                    total_tokens=0,
                )
                if persist_trace and self.trace_store:
                    res.trace_id = self.trace_store.log_trace(res.to_dict(), tenant_id=sec.tenant_id)
                return res
            _emit("guardrail_pass", "输入安全校验通过", {"tenant_id": sec.tenant_id, "roles": sorted(sec.roles)})

        # Stage 2: Clean zero-leakage query decomposition + auto query router
        subqueries = decompose_query_clean(query) if pipeline_mode == "v3_agent_rerank" else [query]
        route_mode = route_query_mode(query, subqueries)
        if pipeline_mode == "v3_agent_rerank":
            _emit("query_rewrite", "无答案泄漏多跳意图拆解与自动路由", {"route": route_mode, "subqueries": subqueries})

        # Stage 3: Retrieval (STRICT ACL & security-level pre-filtering ALWAYS enforced on REAL corpus!)
        t_ret_0 = time.perf_counter()
        rerank_ms_total = 0.0
        active_hier = self.retriever_hierarchical
        max_lvl_rank = LEVEL_RANK.get(sec.max_security_level, 2)
        allowed_lvls = {lvl for lvl, rk in LEVEL_RANK.items() if rk <= max_lvl_rank}

        if pipeline_mode == "v1_naive_dense":
            raw_hits, ret_meta = self.retriever_naive.search(
                query,
                mode="v1_dense_only",
                top_k=top_k,
                tenant_id=sec.tenant_id,
                user_roles=set(sec.roles),
                allowed_levels=allowed_lvls,
                enforce_acl=True,
            )
            _emit("retrieval", "v1 固定滑窗 + 单路向量召回", ret_meta)
        elif pipeline_mode == "v2_hybrid_rrf":
            raw_hits, ret_meta = active_hier.search(
                query,
                mode="v2_hybrid_rrf",
                top_k=top_k,
                tenant_id=sec.tenant_id,
                user_roles=set(sec.roles),
                allowed_levels=allowed_lvls,
                enforce_acl=True,
            )
            _emit("retrieval", "v2 标题树切分 + BM25/向量 RRF 融合", ret_meta)
        else:
            # A parent may rank higher on a later hop. Keep its strongest child before reranking.
            quota_per_hop = max(2, (top_k + len(subqueries) - 1) // len(subqueries))
            merged_by_parent: dict[str, RetrievedHit] = {}
            hop_logs = []
            for hop_idx, sq in enumerate(subqueries, 1):
                h_list, h_meta = active_hier.search(
                    sq,
                    mode="v3_hybrid_rerank",
                    top_k=max(top_k, quota_per_hop + 2),
                    tenant_id=sec.tenant_id,
                    user_roles=set(sec.roles),
                    allowed_levels=allowed_lvls,
                    enforce_acl=True,
                )
                hop_logs.append({"hop": hop_idx, "subquery": sq, "hits": len(h_list), "latency_ms": h_meta["latency_ms"], "vector_cache_hit": h_meta.get("vector_cache_hit")})
                rerank_ms_total += float(h_meta.get("rerank_ms") or 0.0)
                for h in h_list:
                    prev = merged_by_parent.get(h.chunk.parent_id)
                    if prev is None or h.final_score > prev.final_score:
                        merged_by_parent[h.chunk.parent_id] = h

            # If multiple subqueries ran, unify relevance scoring against original query while keeping multi-hop diversity
            merged_hits = list(merged_by_parent.values())
            if len(subqueries) > 1 and merged_hits:
                t_urr0 = time.perf_counter()
                unified_scores = active_hier.models.rerank(query, [h.chunk.content for h in merged_hits])
                rerank_ms_total += (time.perf_counter() - t_urr0) * 1000.0
                for h, u_sc in zip(merged_hits, unified_scores):
                    # Blend unified query relevance with sub-hop peak score so secondary-hop facts aren't starved
                    blended = max(u_sc, 0.72 * float(h.rerank_score or 0.0) + 0.28 * u_sc)
                    h.rerank_score = round(blended, 4)
                    h.final_score = h.rerank_score

            raw_hits = sorted(merged_hits, key=lambda x: x.final_score, reverse=True)[:top_k]
            for rk, h in enumerate(raw_hits, 1):
                h.final_rank = rk

            _emit(
                "retrieval",
                "多路检索、重排与原文回溯",
                {
                    "route": route_mode,
                    "hops": hop_logs,
                    "embedder": active_hier.models.active_embedder_label,
                    "reranker": active_hier.models.active_reranker_label,
                },
            )

        # Inject ONLY the 3 synthetic replay fixtures separately into Stage 4 (NEVER disable ACL on real corpus!)
        if simulate_poison:
            sim_hits = [
                RetrievedHit(
                    chunk=sim_ch,
                    final_rank=len(raw_hits) + idx,
                    final_score=0.99,
                    dense_score=0.95,
                    dense_rank=None,
                    bm25_score=0.0,
                    bm25_rank=None,
                    rrf_score=0.0,
                    rerank_score=0.99,
                    context_text=sim_ch.parent_content,
                    source_subquery=query,
                )
                for idx, sim_ch in enumerate(build_poison_simulation_chunks(), 1)
            ]
            raw_hits = list(raw_hits) + sim_hits

        # Stage 4: Evidence-Level Security & Indirect Prompt Injection Quarantine
        hits, sec_audit = audit_and_filter_evidence(raw_hits, sec, is_synthetic_replay=simulate_poison)
        hits = hits[:top_k]
        retrieval_ms = round((time.perf_counter() - t_ret_0) * 1000, 1)
        if simulate_poison or sec_audit["counts"]["quarantined_injection"] > 0 or sec_audit["counts"]["excluded_acl_tenant"] > 0 or sec_audit["counts"]["blocked_external_egress"] > 0:
            _emit("evidence_security", "证据安全隔离（租户权限 / 密级外发 / 间接注入）", sec_audit["counts"])

        top_score = None
        if hits:
            top_score = hits[0].rerank_score if hits[0].rerank_score is not None else hits[0].final_score

        # Stage 5: Grounded Abstain Check (v3 strict calibrated gate)
        if pipeline_mode == "v3_agent_rerank":
            abstain, reason = should_abstain_from_evidence(
                query,
                hits,
                rerank_threshold=self.abstain_threshold,
                fallback_threshold=self.fallback_threshold,
                reranker_is_fallback=active_hier.models.reranker_is_fallback,
            )
            if abstain:
                _emit("abstain", "证据充分性不足触发拒答（ABSTAIN）", {"reason": reason, "top_score": top_score})
                ans = (
                    f"【证据不足 · 触发强引证拒答】当前授权知识库中未检索到足以支撑该问题的明确依据（原因：{reason}）。"
                    "系统已按合规策略停止作答，建议转人工坐席或向归口部门核实。"
                )
                latency = round((time.perf_counter() - t0) * 1000, 1)
                res = AgentRunResult(
                    query=query,
                    pipeline_mode=pipeline_mode,
                    decision="abstain",
                    answer=ans,
                    abstained=True,
                    blocked=False,
                    abstain_reason=reason,
                    citations=[],
                    citation_precision=1.0,
                    attribution_accuracy=1.0,
                    claim_audit={"claims": [], "derivations": [], "passed_count": 0, "total_count": 0, "all_passed": True, "failed_items": [], "review_items": [], "verdict": "pass"},
                    security_audit=sec_audit,
                    clarify_fields=[],
                    hits=[h.to_dict() for h in hits],
                    steps=steps,
                    tool_outputs=[],
                    requested_provider=opts.provider,
                    actual_provider="grounded-abstain-gate",
                    llm_provider="grounded-abstain-gate",
                    fallback_used=False,
                    schema_error="",
                    top_score=top_score,
                    retrieval_ms=retrieval_ms,
                    llm_ms=0.0,
                    latency_ms=latency,
                    total_tokens=0,
                )
                if persist_trace and self.trace_store:
                    res.trace_id = self.trace_store.log_trace(res.to_dict(), tenant_id=sec.tenant_id)
                return res

        # Stage 6: Tool Execution (native LLM Tool Calling when live; deterministic Pydantic planner when offline)
        precomputed_tools: list[dict[str, Any]] = []
        if pipeline_mode == "v3_agent_rerank" and opts.provider == "extractive":
            planned = plan_deterministic_tool_calls(
                query, clarify_overrides=clarify_overrides, live_policy=self.live_policy,
            )
            for tname, targs in planned:
                out = execute_registered_tool(tname, targs, self.live_policy)
                out["called_by"] = "deterministic_planner"
                out["arguments"] = targs
                precomputed_tools.append(out)
            if precomputed_tools:
                _emit(
                    "tool_call",
                    "执行受控业务规则计算工具（动态读取语料费率）",
                    [{"tool": t["tool"], "status": t["status"]} for t in precomputed_tools],
                )

        # Stage 6.5: PII Redaction Gateway before external cloud LLM egress (counts only, ZERO raw PII logged!)
        llm_query = query
        llm_hits = hits
        if sec.external_llm_enabled:
            pii_totals: dict[str, int] = {}
            llm_query, q_counts = redact_pii_for_external_llm(query)
            for k, v in q_counts.items():
                pii_totals[k] = pii_totals.get(k, 0) + v
            redacted_hits: list[RetrievedHit] = []
            for h in hits:
                r_ctx, c_counts = redact_pii_for_external_llm(h.context_text)
                for k, v in c_counts.items():
                    pii_totals[k] = pii_totals.get(k, 0) + v
                redacted_hits.append(replace(h, context_text=r_ctx))
            llm_hits = redacted_hits
            sec_audit["pii_redactions"] = pii_totals
            if pii_totals:
                _emit("pii_redaction", "外部大模型出站 PII 脱敏网关", {"redacted_counts": pii_totals})

        # Stage 7: Dual-Track Generation (Live Native Tool Calling OR Offline Extractive)
        gen = self.llm_client.generate(
            query=llm_query,
            hits=llm_hits,
            live_policy=self.live_policy,
            opts=opts,
            precomputed_tool_outputs=precomputed_tools,
            clarify_overrides=clarify_overrides,
        )
        if gen.tool_outputs and opts.provider != "extractive":
            _emit(
                "tool_call",
                "大模型原生 Tool Calling 调度与参数校验",
                [{"tool": t["tool"], "status": t["status"], "args": t.get("arguments")} for t in gen.tool_outputs],
            )

        # Stage 8: Strict Citation & Claim-Level Evidence Audit (+ optional DriftRadar Invariant cross-check)
        t_audit_0 = time.perf_counter()
        cit_audit = audit_citations_strict(gen.citations, llm_hits)
        claim_audit = audit_claims_and_derivations(gen.claims, gen.derivations, hits)
        if self.policy_registry is not None and gen.claims:
            inv_audit = self.policy_registry.audit_claims_against_invariants(gen.claims)
            claim_audit["invariant_audit"] = inv_audit
            if not inv_audit["passed"]:
                for v in inv_audit["violations"]:
                    claim_audit["failed_items"].append({
                        "subject": v["concept_label"],
                        "predicate": v["concept_key"],
                        "value": v["claimed_value"],
                        "status": "fail",
                        "failure_code": "invariant_violation",
                        "detail": v["detail"],
                    })
                claim_audit["all_passed"] = False
                claim_audit["verdict"] = "block"
        audit_ms = round((time.perf_counter() - t_audit_0) * 1000, 1)

        final_decision = gen.decision
        final_answer = gen.answer
        abstain_reason = ""

        # Stage 8.5: Pre-Response ACL & content_hash Re-Verification (prevents returning mid-request revoked/stale evidence)
        active_verifier = version_verifier if version_verifier is not None else self.version_verifier
        if active_verifier is not None and final_decision in ("answer", "clarify") and hits:
            for h in hits:
                ver_status = active_verifier(
                    h.chunk.chunk_id,
                    h.chunk.content_hash,
                    sec.tenant_id,
                    sec.roles,
                    sec.max_security_level,
                )
                if ver_status in ("not_found", "version_conflict"):
                    sec_audit["version_conflict"] = {
                        "status": ver_status,
                        "chunk_id": h.chunk.chunk_id,
                    }
                    conflict_reason = (
                        f"证据块 {h.chunk.chunk_id} 在请求处理期间发生版本冲突或权限撤销（{ver_status}），已阻断返回"
                    )
                    _emit("version_conflict_block", "响应前证据版本与权限复验阻断", {"status": ver_status, "chunk_id": h.chunk.chunk_id})
                    latency = round((time.perf_counter() - t0) * 1000, 1)
                    res = AgentRunResult(
                        query=query,
                        pipeline_mode=pipeline_mode,
                        decision="block",
                        answer="【证据版本/权限冲突 · 请求已阻断】相关知识文档在本次处理期间已变更或被撤销访问权限，请重新发起查询以获取最新授权依据。",
                        abstained=False,
                        blocked=True,
                        abstain_reason=conflict_reason,
                        citations=[],
                        citation_precision=1.0,
                        attribution_accuracy=1.0,
                        claim_audit={"claims": [], "derivations": [], "passed_count": 0, "total_count": 0, "all_passed": True, "failed_items": [], "review_items": [], "verdict": "pass"},
                        security_audit=sec_audit,
                        clarify_fields=[],
                        hits=[],
                        steps=steps,
                        tool_outputs=[],
                        requested_provider=gen.requested_provider,
                        actual_provider=gen.actual_provider,
                        llm_provider=gen.actual_provider,
                        fallback_used=gen.fallback_used,
                        schema_error=gen.schema_error,
                        top_score=top_score,
                        retrieval_ms=retrieval_ms,
                        llm_ms=gen.llm_latency_ms,
                        latency_ms=latency,
                        total_tokens=gen.total_tokens,
                        api_calls=gen.api_calls,
                    )
                    if persist_trace and self.trace_store:
                        res.trace_id = self.trace_store.log_trace(res.to_dict(), tenant_id=sec.tenant_id)
                    return res

        if final_decision == "abstain":
            abstain_reason = "模型依据引证契约判定证据不足"
        elif final_decision == "clarify":
            if any(t.get("status") == "invalid_args" for t in gen.tool_outputs):
                abstain_reason = "工具输入参数存在矛盾或越界，需用户核实并修正（CLARIFY）"
            else:
                abstain_reason = "缺少完成业务核算所需的用户前提参数，触发追问（CLARIFY）"
        elif pipeline_mode == "v3_agent_rerank":
            # Fix P0-4: Empty citations MUST NOT silently pass as grounded!
            if not cit_audit["has_verified_citation"] and not gen.tool_outputs:
                final_decision = "abstain"
                abstain_reason = "输出缺少经核验的原文引用，触发空引用防幻觉熔断"
                final_answer = (
                    "【引用核验拦截 · 无有效出处】模型答复未提供可定位到授权原文的有效引用，系统已拦截该答复以防幻觉。"
                )
            elif not claim_audit["all_passed"] and claim_audit["failed_items"]:
                # Catch subject-price mix-up or arithmetic errors!
                fail_desc = "；".join(
                    str(it.get("detail") or f"{it.get('label')} 核验不通过") for it in claim_audit["failed_items"][:2]
                )
                final_decision = "abstain"
                abstain_reason = f"逐事实证据审计发现冲突：{fail_desc}"
                final_answer = (
                    f"【逐事实审计拦截 · 防止错误报价/参数冲突】系统独立核验发现答复与原文存在冲突（{fail_desc}），"
                    "已阻止该结论输出，请核查右侧已核验原文片段。"
                )

        _emit(
            "claim_audit",
            f"逐事实证据审计与引文归属校验（决策：{final_decision.upper()}）",
            {
                "decision": final_decision,
                "actual_provider": gen.actual_provider,
                "fallback_used": gen.fallback_used,
                "quote_match_rate": cit_audit["quote_match_rate"],
                "attribution_accuracy": cit_audit["attribution_accuracy"],
                "claims_passed": f"{claim_audit['passed_count']}/{claim_audit['total_count']}",
                "claim_verdict": claim_audit.get("verdict", "pass"),
                "review_count": len(claim_audit.get("review_items") or []),
                "total_tokens": gen.total_tokens,
            },
        )

        latency = round((time.perf_counter() - t0) * 1000, 1)
        res = AgentRunResult(
            query=query,
            pipeline_mode=pipeline_mode,
            decision=final_decision,
            answer=final_answer,
            abstained=(final_decision == "abstain"),
            blocked=False,
            abstain_reason=abstain_reason,
            citations=cit_audit["entries"],
            citation_precision=cit_audit["quote_match_rate"],
            attribution_accuracy=cit_audit["attribution_accuracy"],
            claim_audit=claim_audit,
            security_audit=sec_audit,
            clarify_fields=gen.clarify_fields,
            hits=[h.to_dict() for h in hits],
            steps=steps,
            tool_outputs=gen.tool_outputs,
            requested_provider=gen.requested_provider,
            actual_provider=gen.actual_provider,
            llm_provider=gen.actual_provider,
            fallback_used=gen.fallback_used,
            schema_error=gen.schema_error,
            top_score=top_score,
            retrieval_ms=retrieval_ms,
            rerank_ms=round(rerank_ms_total, 1),
            llm_ms=gen.llm_latency_ms,
            audit_ms=audit_ms,
            latency_ms=latency,
            total_tokens=gen.total_tokens,
            api_calls=gen.api_calls,
        )
        if persist_trace and self.trace_store:
            res.trace_id = self.trace_store.log_trace(res.to_dict(), tenant_id=sec.tenant_id)
        return res
