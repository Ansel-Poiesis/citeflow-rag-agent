"""FastAPI Zero-Trust SSE server v3.0: Document Lifecycle CRUD, Citation Review HITL, Policy Packs & ContextMRI Export."""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Generator

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Ensure Windows registries never mis-serve native ES modules as text/plain
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

from citeflow.auth import AuthError, AuthenticatedPrincipal, BearerAuthConfig, verify_bearer_token
from citeflow.evidence_security import LEVEL_RANK, RequestSecurityContext
from citeflow.ingest import extract_live_policy_params, parse_document_bytes
from citeflow.llm_client import LLMRequestOptions
from citeflow.mcp_server import build_runtime
from citeflow.parsers import MAX_UPLOAD_BYTES
from citeflow.policy_pack import export_trace_to_mri_jsonl

access_logger = logging.getLogger("citeflow.access")

_VALID_LEVELS = frozenset({"L1", "L2", "L3", "L4"})
_VALID_TRUST = frozenset({"verified", "unverified"})
_VALID_SOURCE_TYPES = frozenset({"official_policy", "user_upload", "external_ticket"})


class QueryRequest(BaseModel):
    query: str
    pipeline_mode: str = "v3_agent_rerank"
    top_k: int = 5
    llm_provider: str = "extractive"
    llm_model: str = ""
    simulate_poison: bool = False
    clarify_overrides: dict[str, Any] | None = None


class FeedbackRequest(BaseModel):
    trace_id: int
    label: str
    note: str = ""


class ClaimReviewRequest(BaseModel):
    trace_id: int
    claim_index: int = Field(0, ge=0)
    original_verdict: str = "needs_review"
    resolution: str
    corrected_value: str = ""
    note: str = ""


class DocumentTextRequest(BaseModel):
    filename: str
    content: str
    security_level: str = "L2"
    acl_roles: list[str] = Field(default_factory=lambda: ["employee", "admin"])
    source_type: str = "user_upload"
    trust_level: str = "verified"
    doc_code: str = ""


class PolicyPackImportRequest(BaseModel):
    pack_id: str | None = None
    manifest: dict[str, Any]


class PolicyPackEvaluateRequest(BaseModel):
    concept_key_or_query: str
    inputs: dict[str, Any] = Field(default_factory=dict)


def _make_doc_id(tenant_id: str, doc_name: str) -> str:
    return hashlib.blake2b(f"{tenant_id}::{doc_name}".encode("utf-8"), digest_size=8).hexdigest()


def create_app(
    root_dir: Path | str | None = None,
    use_lexical_stub: bool = False,
    *,
    auth_mode: str = "dev_local",
    auth_config: BearerAuthConfig | None = None,
    use_persistent_store: bool = False,
) -> FastAPI:
    if auth_mode not in ("dev_local", "required"):
        raise ValueError(f"Unsupported auth_mode: {auth_mode!r}. Expected 'dev_local' or 'required'.")
    if auth_mode == "required" and auth_config is None:
        raise ValueError("auth_config must be provided when auth_mode='required' (fail-closed).")

    rt = build_runtime(
        root_dir=root_dir,
        use_lexical_stub=use_lexical_stub,
        use_persistent_store=use_persistent_store,
    )
    cfg = rt["config"]
    agent = rt["agent"]
    store = rt["store"]
    corpus_store = rt.get("corpus_store")
    policy_registry = rt["policy_registry"]
    doc_lock = threading.RLock()

    app = FastAPI(title="CiteFlow v3.0 · Auditable Enterprise Knowledge Decision Runtime")
    app.state.runtime = rt
    web_dir = Path(__file__).resolve().parent / "web"
    web_index = web_dir / "index.html"
    if web_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(web_dir)), name="web_assets")

    @app.middleware("http")
    async def _request_id_and_zero_pii_access_log(request: Request, call_next):
        req_id = uuid.uuid4().hex
        t0 = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        response.headers["X-Request-ID"] = req_id
        access_logger.info(
            json.dumps(
                {
                    "request_id": req_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "elapsed_ms": elapsed_ms,
                },
                ensure_ascii=False,
            )
        )
        return response

    def _resolve_principal(request: Request) -> AuthenticatedPrincipal:
        if auth_mode == "required":
            assert auth_config is not None
            auth_headers = request.headers.getlist("authorization")
            if len(auth_headers) == 0:
                raise HTTPException(status_code=401, detail="缺少 Authorization Bearer 凭据")
            if len(auth_headers) > 1:
                raise HTTPException(status_code=401, detail="检测到重复的 Authorization 请求头，拒绝鉴权")
            try:
                return verify_bearer_token(auth_headers[0], auth_config)
            except AuthError as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
        return AuthenticatedPrincipal(
            subject="dev-local",
            tenant_id="default",
            roles=frozenset({"public", "employee"}),
            max_security_level="L2",
            jti="dev-local",
        )

    def _require_admin_in_zero_trust(principal: AuthenticatedPrincipal, action: str) -> None:
        if auth_mode == "required" and "admin" not in principal.roles:
            raise HTTPException(status_code=403, detail=f"{action} 仅限管理员角色调用")

    def _build_req_contexts(
        payload: QueryRequest,
        principal: AuthenticatedPrincipal,
    ) -> tuple[LLMRequestOptions, RequestSecurityContext]:
        opts = LLMRequestOptions(
            provider=payload.llm_provider,
            model=payload.llm_model,
            allow_fallback=True,
        )
        sec = RequestSecurityContext(
            tenant_id=principal.tenant_id,
            roles=principal.roles,
            max_security_level=principal.max_security_level,
            external_llm_enabled=(payload.llm_provider in ("deepseek", "openai")),
        )
        return opts, sec

    def _ingest_uploaded_bytes(
        *,
        filename: str,
        raw_bytes: bytes,
        principal: AuthenticatedPrincipal,
        security_level: str,
        acl_roles: list[str],
        source_type: str,
        trust_level: str,
        doc_code: str = "",
    ) -> dict[str, Any]:
        lvl = security_level.strip().upper()
        if lvl not in _VALID_LEVELS:
            raise HTTPException(status_code=400, detail=f"无效密级 {lvl}，允许值：L1/L2/L3/L4")
        tl = trust_level.strip().lower()
        if tl not in _VALID_TRUST:
            raise HTTPException(status_code=400, detail=f"无效可信等级 {tl}，允许值：verified/unverified")
        st = source_type.strip().lower()
        if st not in _VALID_SOURCE_TYPES:
            raise HTTPException(status_code=400, detail=f"无效来源类型 {st}")
        clean_roles = tuple(dict.fromkeys(r.strip() for r in acl_roles if r.strip())) or ("employee", "admin")

        try:
            safe_name, new_chunks, warnings = parse_document_bytes(
                filename,
                raw_bytes,
                tenant_id=principal.tenant_id,
                acl_roles=clean_roles,
                security_level=lvl,
                source_type=st,
                trust_level=tl,
                doc_code=doc_code.strip() or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        if not new_chunks:
            raise HTTPException(status_code=400, detail="文档解析完成但未提取到有效内容片段")

        with doc_lock:
            doc_id = _make_doc_id(principal.tenant_id, safe_name)
            action = "inserted"
            version = 1

            if corpus_store is not None:
                agg_hash = hashlib.blake2b(
                    "|".join(f"{c.chunk_id}:{c.content_hash}" for c in new_chunks).encode("utf-8"),
                    digest_size=12,
                ).hexdigest()
                embs = rt["models"].encode_documents([c.content for c in new_chunks])
                res_meta = corpus_store.upsert_document(
                    doc_id=doc_id,
                    doc_name=safe_name,
                    doc_code=new_chunks[0].doc_code,
                    tenant_id=principal.tenant_id,
                    acl_roles=clean_roles,
                    security_level=lvl,
                    source_type=st,
                    trust_level=tl,
                    content_hash=agg_hash,
                    chunks=new_chunks,
                    embeddings=embs,
                )
                action = res_meta["action"]
                version = res_meta["version"]
            else:
                had_existing = any(
                    c.tenant_id == principal.tenant_id and c.doc_name == safe_name for c in rt["chunks_hier"]
                )
                action = "updated" if had_existing else "inserted"
                rt["retriever_hier"].upsert_document_chunks(principal.tenant_id, safe_name, new_chunks)

            # Sync in-memory runtime metadata cache & live_policy
            rt["chunks_hier"] = [
                c for c in rt["chunks_hier"] if not (c.tenant_id == principal.tenant_id and c.doc_name == safe_name)
            ] + list(new_chunks)
            if principal.tenant_id == "default":
                refreshed_pol = extract_live_policy_params(
                    [c for c in rt["chunks_hier"] if c.tenant_id == "default"]
                )
                rt["live_policy"] = refreshed_pol
                agent.live_policy = refreshed_pol

            return {
                "ok": True,
                "action": action,
                "doc_id": doc_id,
                "doc_name": safe_name,
                "doc_code": new_chunks[0].doc_code,
                "tenant_id": principal.tenant_id,
                "version": version,
                "security_level": lvl,
                "acl_roles": list(clean_roles),
                "trust_level": tl,
                "chunk_count": len(new_chunks),
                "table_chunks": sum(1 for c in new_chunks if c.is_table),
                "warnings": warnings,
            }

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "citeflow", "version": "3.0"}

    @app.get("/readyz")
    def readyz() -> dict[str, Any]:
        try:
            store.ping()
            if corpus_store is not None:
                corpus_store.ping()
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Storage backend unavailable: {type(exc).__name__}") from exc
        return {
            "status": "ready",
            "version": "3.0",
            "auth_mode": auth_mode,
            "persistent_store": use_persistent_store,
            "schema_version": store.schema_version(),
        }

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return web_index.read_text(encoding="utf-8")

    def _scoped_live_policy(principal: AuthenticatedPrincipal) -> dict[str, Any]:
        max_lvl_rank = LEVEL_RANK.get(principal.max_security_level, 2)
        auth_doc_codes = {
            ch.doc_code
            for ch in rt["chunks_hier"]
            if (
                ch.tenant_id == principal.tenant_id
                and bool(principal.roles.intersection(ch.acl_roles))
                and LEVEL_RANK.get(ch.security_level, 4) <= max_lvl_rank
            )
        }
        scoped_policy: dict[str, Any] = {}
        raw_policy = rt["live_policy"] or {}
        if principal.tenant_id == "default":
            travel_pol = raw_policy.get("travel")
            if isinstance(travel_pol, dict) and travel_pol.get("source_doc") in auth_doc_codes:
                scoped_policy["travel"] = travel_pol
            pricing_pol = raw_policy.get("pricing")
            if isinstance(pricing_pol, dict) and pricing_pol.get("source_doc") in auth_doc_codes:
                scoped_policy["pricing"] = pricing_pol
        return scoped_policy

    @app.get("/api/system")
    def system_info(principal: AuthenticatedPrincipal = Depends(_resolve_principal)) -> dict[str, Any]:
        max_lvl_rank = LEVEL_RANK.get(principal.max_security_level, 2)

        def _is_chunk_authorized(ch: Any) -> bool:
            return (
                ch.tenant_id == principal.tenant_id
                and bool(principal.roles.intersection(ch.acl_roles))
                and LEVEL_RANK.get(ch.security_level, 4) <= max_lvl_rank
            )

        auth_hier = [ch for ch in rt["chunks_hier"] if _is_chunk_authorized(ch)]
        auth_naive = [ch for ch in rt["chunks_naive"] if _is_chunk_authorized(ch)]

        docs: dict[str, dict[str, Any]] = {}
        for ch in auth_hier:
            item = docs.setdefault(
                ch.doc_name,
                {"doc_code": ch.doc_code, "security_level": ch.security_level, "chunks": 0, "tables": 0},
            )
            item["chunks"] += 1
            if ch.is_table:
                item["tables"] += 1

        scoped_policy = _scoped_live_policy(principal)

        return {
            "version": "3.0",
            "embedder": rt["models"].active_embedder_label,
            "reranker": rt["models"].active_reranker_label,
            "embed_backend": cfg.embed_backend,
            "device": rt["models"].device,
            "auth_mode": auth_mode,
            "persistent_store": use_persistent_store,
            "chunks_naive": len(auth_naive),
            "chunks_hierarchical": len(auth_hier),
            "documents": docs,
            "live_policy": scoped_policy,
            "policy_packs_count": len(policy_registry.packs),
            "policy_rules_count": len(policy_registry.rules),
            "abstain_threshold": cfg.rerank_abstain_threshold,
            "cache_stats": rt["models"].cache_stats(),
            "vector_cache_stats": (
                rt["retriever_hier"].cache_stats() if hasattr(rt["retriever_hier"], "cache_stats") else None
            ),
            "trace_stats": store.summary_stats(tenant_id=principal.tenant_id),
        }

    # --- Document Lifecycle Management API (Tenant-Isolated) ---
    @app.get("/api/documents")
    def list_documents(principal: AuthenticatedPrincipal = Depends(_resolve_principal)) -> dict[str, Any]:
        max_lvl_rank = LEVEL_RANK.get(principal.max_security_level, 2)
        if corpus_store is not None:
            raw_docs = corpus_store.list_documents(tenant_id=principal.tenant_id, include_deleted=False)
            visible: list[dict[str, Any]] = []
            for d in raw_docs:
                roles = set(json.loads(d["acl_roles_json"]))
                if not principal.roles.intersection(roles):
                    continue
                if LEVEL_RANK.get(d["security_level"], 4) > max_lvl_rank:
                    continue
                visible.append({
                    "doc_id": d["doc_id"],
                    "doc_name": d["doc_name"],
                    "doc_code": d["doc_code"],
                    "tenant_id": d["tenant_id"],
                    "version": int(d["version"]),
                    "security_level": d["security_level"],
                    "acl_roles": sorted(roles),
                    "source_type": d["source_type"],
                    "trust_level": d["trust_level"],
                    "chunk_count": int(d.get("chunk_count", 0)),
                    "table_chunks": int(d.get("table_chunks", 0)),
                    "updated_at": d["updated_at"],
                })
            return {"backend": "sqlite_fts5_persistent", "tenant_id": principal.tenant_id, "documents": visible}

        by_doc: dict[str, dict[str, Any]] = {}
        for ch in rt["chunks_hier"]:
            if ch.tenant_id != principal.tenant_id:
                continue
            if not principal.roles.intersection(ch.acl_roles):
                continue
            if LEVEL_RANK.get(ch.security_level, 4) > max_lvl_rank:
                continue
            item = by_doc.setdefault(
                ch.doc_name,
                {
                    "doc_id": _make_doc_id(ch.tenant_id, ch.doc_name),
                    "doc_name": ch.doc_name,
                    "doc_code": ch.doc_code,
                    "tenant_id": ch.tenant_id,
                    "version": 1,
                    "security_level": ch.security_level,
                    "acl_roles": sorted(set(ch.acl_roles)),
                    "source_type": ch.source_type,
                    "trust_level": ch.trust_level,
                    "chunk_count": 0,
                    "table_chunks": 0,
                    "updated_at": "",
                },
            )
            item["chunk_count"] += 1
            if ch.is_table:
                item["table_chunks"] += 1
        return {
            "backend": "in_memory",
            "tenant_id": principal.tenant_id,
            "documents": sorted(by_doc.values(), key=lambda x: x["doc_name"]),
        }

    @app.get("/api/documents/{doc_id}/chunks")
    def get_document_chunks(
        doc_id: str,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        max_lvl_rank = LEVEL_RANK.get(principal.max_security_level, 2)
        if corpus_store is not None:
            doc = corpus_store.get_document(doc_id, principal.tenant_id)
            if doc is None or int(doc.get("deleted", 0)) != 0:
                raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
            roles = set(json.loads(doc["acl_roles_json"]))
            if not principal.roles.intersection(roles) or LEVEL_RANK.get(doc["security_level"], 4) > max_lvl_rank:
                raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
            rows = corpus_store.get_document_chunks(doc_id, principal.tenant_id)
            return {"doc_id": doc_id, "doc_name": doc["doc_name"], "version": int(doc["version"]), "chunks": rows}

        matched = [
            c for c in rt["chunks_hier"]
            if c.tenant_id == principal.tenant_id
            and _make_doc_id(c.tenant_id, c.doc_name) == doc_id
            and bool(principal.roles.intersection(c.acl_roles))
            and LEVEL_RANK.get(c.security_level, 4) <= max_lvl_rank
        ]
        if not matched:
            raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
        return {
            "doc_id": doc_id,
            "doc_name": matched[0].doc_name,
            "version": 1,
            "chunks": [
                {
                    "chunk_id": c.chunk_id,
                    "section_path": c.section_path,
                    "page": c.page,
                    "is_table": c.is_table,
                    "content": c.content,
                    "content_hash": c.content_hash,
                }
                for c in matched
            ],
        }

    def _authorize_doc_access(doc_id: str, principal: AuthenticatedPrincipal) -> dict[str, Any]:
        max_lvl_rank = LEVEL_RANK.get(principal.max_security_level, 2)
        if corpus_store is None:
            raise HTTPException(status_code=400, detail="当前为内存模式，文档版本历史与 Diff 需要开启 SQLite 持久化模式")
        doc = corpus_store.get_document(doc_id, principal.tenant_id)
        if doc is None or int(doc.get("deleted", 0)) != 0:
            raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
        roles = set(json.loads(doc["acl_roles_json"]))
        if not principal.roles.intersection(roles) or LEVEL_RANK.get(doc["security_level"], 4) > max_lvl_rank:
            raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
        return doc

    @app.get("/api/documents/{doc_id}/versions")
    def get_document_versions(
        doc_id: str,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        doc = _authorize_doc_access(doc_id, principal)
        assert corpus_store is not None
        versions = corpus_store.list_document_versions(doc_id, principal.tenant_id)
        return {
            "doc_id": doc_id,
            "doc_name": doc["doc_name"],
            "tenant_id": principal.tenant_id,
            "current_version": int(doc["version"]),
            "versions": versions,
        }

    @app.get("/api/documents/{doc_id}/diff")
    def get_document_diff(
        doc_id: str,
        from_version: int | None = None,
        to_version: int | None = None,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        _authorize_doc_access(doc_id, principal)
        assert corpus_store is not None
        try:
            return corpus_store.diff_document_versions(
                doc_id,
                principal.tenant_id,
                from_version=from_version,
                to_version=to_version,
                policy_registry=policy_registry,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/documents")
    async def upload_document(
        file: UploadFile = File(...),
        security_level: str = Form("L2"),
        acl_roles: str = Form("employee,admin"),
        source_type: str = Form("user_upload"),
        trust_level: str = Form("verified"),
        doc_code: str = Form(""),
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        _require_admin_in_zero_trust(principal, "上传或更新企业知识库文档")
        # Stream-read in 1MB chunks to prevent OOM DoS on oversized uploads
        chunks_buf = bytearray()
        while True:
            part = await file.read(1024 * 1024)
            if not part:
                break
            chunks_buf.extend(part)
            if len(chunks_buf) > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"文件体积超出上限（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）",
                )
        raw = bytes(chunks_buf)
        roles_list = [r.strip() for r in acl_roles.split(",") if r.strip()]
        return _ingest_uploaded_bytes(
            filename=file.filename or "untitled.md",
            raw_bytes=raw,
            principal=principal,
            security_level=security_level,
            acl_roles=roles_list,
            source_type=source_type,
            trust_level=trust_level,
            doc_code=doc_code,
        )

    @app.post("/api/documents/text")
    def upload_document_text(
        payload: DocumentTextRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        _require_admin_in_zero_trust(principal, "写入或更新企业知识库文本")
        return _ingest_uploaded_bytes(
            filename=payload.filename,
            raw_bytes=payload.content.encode("utf-8"),
            principal=principal,
            security_level=payload.security_level,
            acl_roles=payload.acl_roles,
            source_type=payload.source_type,
            trust_level=payload.trust_level,
            doc_code=payload.doc_code,
        )

    @app.delete("/api/documents/{doc_id}")
    def delete_document(
        doc_id: str,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        _require_admin_in_zero_trust(principal, "删除企业知识库文档")
        with doc_lock:
            target_name: str | None = None
            if corpus_store is not None:
                doc = corpus_store.get_document(doc_id, principal.tenant_id)
                if doc is None or int(doc.get("deleted", 0)) != 0:
                    raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
                target_name = doc["doc_name"]
                ok = corpus_store.soft_delete_document(doc_id, principal.tenant_id)
                if not ok:
                    raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
            else:
                for ch in rt["chunks_hier"]:
                    if ch.tenant_id == principal.tenant_id and _make_doc_id(ch.tenant_id, ch.doc_name) == doc_id:
                        target_name = ch.doc_name
                        break
                if not target_name:
                    raise HTTPException(status_code=404, detail=f"未找到文档 {doc_id}")
                rt["retriever_hier"].remove_document(principal.tenant_id, target_name)

            if target_name:
                rt["chunks_hier"] = [
                    c for c in rt["chunks_hier"] if not (c.tenant_id == principal.tenant_id and c.doc_name == target_name)
                ]
                if principal.tenant_id == "default":
                    refreshed_pol = extract_live_policy_params(
                        [c for c in rt["chunks_hier"] if c.tenant_id == "default"]
                    )
                    rt["live_policy"] = refreshed_pol
                    agent.live_policy = refreshed_pol
            return {"ok": True, "doc_id": doc_id, "doc_name": target_name, "tenant_id": principal.tenant_id}

    # --- Query & SSE Stream ---
    @app.post("/api/query")
    def run_query(
        payload: QueryRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        if payload.simulate_poison and auth_mode == "required" and "admin" not in principal.roles:
            raise HTTPException(status_code=403, detail="simulate_poison 仅限管理员角色调用")
        q = payload.query.strip()
        if not q:
            raise HTTPException(status_code=400, detail="查询内容不能为空")
        if payload.pipeline_mode not in ("v1_naive_dense", "v2_hybrid_rrf", "v3_agent_rerank"):
            raise HTTPException(status_code=400, detail="无效的流水线版本")
        opts, sec = _build_req_contexts(payload, principal)
        res = agent.run(
            q,
            pipeline_mode=payload.pipeline_mode,
            top_k=min(max(1, payload.top_k), 8),
            llm_options=opts,
            security_ctx=sec,
            clarify_overrides=payload.clarify_overrides,
            simulate_poison=payload.simulate_poison,
        )
        if res.blocked and res.security_audit.get("version_conflict"):
            raise HTTPException(status_code=409, detail=res.abstain_reason)
        return res.to_dict()

    @app.post("/api/query/stream")
    def stream_query(
        payload: QueryRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> StreamingResponse:
        if payload.simulate_poison and auth_mode == "required" and "admin" not in principal.roles:
            raise HTTPException(status_code=403, detail="simulate_poison 仅限管理员角色调用")
        q = payload.query.strip()
        if not q:
            raise HTTPException(status_code=400, detail="查询内容不能为空")
        if payload.pipeline_mode not in ("v1_naive_dense", "v2_hybrid_rrf", "v3_agent_rerank"):
            raise HTTPException(status_code=400, detail="无效的流水线版本")

        opts, sec = _build_req_contexts(payload, principal)
        ev_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=64)

        def _worker() -> None:
            try:
                ev_queue.put(("start", {"query": q, "pipeline_mode": payload.pipeline_mode}))
                res = agent.run(
                    q,
                    pipeline_mode=payload.pipeline_mode,
                    top_k=min(max(1, payload.top_k), 8),
                    llm_options=opts,
                    security_ctx=sec,
                    clarify_overrides=payload.clarify_overrides,
                    simulate_poison=payload.simulate_poison,
                    on_step=lambda st: ev_queue.put(("step", st)),
                )
                if res.blocked and res.security_audit.get("version_conflict"):
                    ev_queue.put(("error", {"status": 409, "detail": res.abstain_reason}))
                else:
                    ev_queue.put(("result", res.to_dict()))
            except Exception as exc:
                ev_queue.put(("error", {"detail": f"{type(exc).__name__}: {exc}"}))
            finally:
                ev_queue.put(("done", {}))

        threading.Thread(target=_worker, daemon=True).start()

        def _event_gen() -> Generator[str, None, None]:
            while True:
                try:
                    ev_name, data = ev_queue.get(timeout=60.0)
                except queue.Empty:
                    yield 'event: error\ndata: {"detail": "stream_timeout"}\n\n'
                    break
                yield f"event: {ev_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if ev_name == "done":
                    break

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # --- Feedback, Traces, HITL Reviews & ContextMRI Export ---
    @app.post("/api/feedback")
    def post_feedback(
        payload: FeedbackRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        try:
            fid = store.add_feedback(
                payload.trace_id,
                payload.label,
                payload.note,
                tenant_id=principal.tenant_id,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "feedback_id": fid, "stats": store.summary_stats(tenant_id=principal.tenant_id)}

    @app.get("/api/quote-history")
    def get_quote_history(principal: AuthenticatedPrincipal = Depends(_resolve_principal)) -> dict[str, Any]:
        _require_admin_in_zero_trust(principal, "查看租户历史报价")
        if not _scoped_live_policy(principal).get("pricing"):
            raise HTTPException(status_code=403, detail="当前身份无可见报价政策")
        return store.quote_history(principal.tenant_id)

    @app.get("/api/traces")
    def get_traces(
        limit: int = 15,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        return {
            "traces": store.list_recent_traces(limit=min(max(1, limit), 50), tenant_id=principal.tenant_id),
            "stats": store.summary_stats(tenant_id=principal.tenant_id),
        }

    @app.get("/api/traces/{trace_id}/export-mri", response_class=PlainTextResponse)
    def export_trace_mri(
        trace_id: int,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> PlainTextResponse:
        row = store.get_trace(trace_id, tenant_id=principal.tenant_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Trace {trace_id} not found for tenant")
        payload = {
            "trace_id": row["id"],
            "query": row["query"],
            "decision": row["decision"],
            "answer": row["answer"],
            "hits": json.loads(row["hits_json"] or "[]"),
            "claim_audit": json.loads(row["claims_json"] or "{}"),
            "security_audit": json.loads(row["security_json"] or "{}"),
            "tool_outputs": [],
        }
        jsonl_text = export_trace_to_mri_jsonl(payload)
        return PlainTextResponse(
            jsonl_text,
            media_type="application/x-ndjson; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="citeflow-trace-{trace_id}.v1.jsonl"'},
        )

    @app.post("/api/reviews")
    def post_review(
        payload: ClaimReviewRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        try:
            rid = store.add_claim_review(
                trace_id=payload.trace_id,
                tenant_id=principal.tenant_id,
                reviewer=principal.subject,
                claim_index=payload.claim_index,
                original_verdict=payload.original_verdict,
                resolution=payload.resolution,
                corrected_value=payload.corrected_value,
                note=payload.note,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "ok": True,
            "review_id": rid,
            "stats": store.summary_stats(tenant_id=principal.tenant_id),
        }

    @app.get("/api/reviews")
    def get_reviews(
        limit: int = 50,
        resolution: str | None = None,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        return {
            "reviews": store.list_claim_reviews(
                tenant_id=principal.tenant_id,
                limit=min(max(1, limit), 100),
                resolution=resolution,
            ),
            "stats": store.summary_stats(tenant_id=principal.tenant_id),
        }

    @app.get("/api/reviews/export-yaml", response_class=PlainTextResponse)
    def export_reviews_yaml(
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> PlainTextResponse:
        yaml_text = store.export_reviews_yaml(tenant_id=principal.tenant_id)
        return PlainTextResponse(yaml_text, media_type="application/x-yaml; charset=utf-8")

    # --- Declarative Policy Packs & DriftRadar Invariants Interop ---
    @app.get("/api/policy-packs")
    def get_policy_packs(principal: AuthenticatedPrincipal = Depends(_resolve_principal)) -> dict[str, Any]:
        return policy_registry.list_summary()

    @app.post("/api/policy-packs/import")
    def import_policy_pack(
        payload: PolicyPackImportRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        _require_admin_in_zero_trust(principal, "导入声明式规则包")
        manifest = payload.manifest
        try:
            if manifest.get("schema_version") == "invariants.v1":
                meta = policy_registry.load_invariants_v1(manifest, pack_id=payload.pack_id)
            elif manifest.get("rules"):
                meta = policy_registry.load_yaml_pack(manifest, pack_id=payload.pack_id)
            else:
                raise ValueError("无法识别的规则清单格式：需要 DriftRadar invariants.v1 或含 rules 的规则包")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "pack": meta, "summary": policy_registry.list_summary()}

    @app.post("/api/policy-packs/evaluate")
    def evaluate_policy_pack(
        payload: PolicyPackEvaluateRequest,
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        return policy_registry.evaluate_rule(payload.concept_key_or_query, payload.inputs)

    @app.get("/api/eval-report")
    def get_eval_report(
        dataset: str = "main",
        principal: AuthenticatedPrincipal = Depends(_resolve_principal),
    ) -> dict[str, Any]:
        if auth_mode == "required":
            if "admin" not in principal.roles or principal.tenant_id != "default":
                raise HTTPException(status_code=403, detail="全局评测报告仅限 default 租户管理员访问")
        target_name = "eval_report_holdout.json" if dataset.strip().lower() == "holdout" else "eval_report.json"
        rep_path = cfg.results_dir / target_name
        available_datasets = []
        if (cfg.results_dir / "eval_report.json").exists():
            available_datasets.append("main")
        if (cfg.results_dir / "eval_report_holdout.json").exists():
            available_datasets.append("holdout")
        if not rep_path.exists():
            return {"available": False, "dataset": dataset, "available_datasets": available_datasets, "report": None}
        data = json.loads(rep_path.read_text(encoding="utf-8"))
        runs_dir = cfg.results_dir / "runs"
        runs = []
        if runs_dir.exists():
            for d in sorted(runs_dir.iterdir(), reverse=True):
                mpath = d / "metrics.json"
                if d.is_dir() and mpath.exists():
                    try:
                        m = json.loads(mpath.read_text(encoding="utf-8"))
                        runs.append({
                            "run_id": d.name,
                            "dataset": m.get("dataset_file", "golden_dataset.yaml"),
                            "provider": m.get("requested_llm_provider"),
                            "generated_at": m.get("generated_at"),
                        })
                    except Exception:
                        pass
        return {
            "available": True,
            "dataset": dataset,
            "available_datasets": available_datasets,
            "report": data,
            "runs": runs,
        }

    return app


if __name__ == "__main__":
    import uvicorn

    mode = os.getenv("CITEFLOW_AUTH_MODE", "dev_local").strip().lower()
    use_persist = os.getenv("CITEFLOW_USE_PERSISTENT_STORE", "1").strip() in ("1", "true", "yes")
    use_stub = os.getenv("CITEFLOW_USE_LEXICAL_STUB", "0").strip() in ("1", "true", "yes")
    auth_cfg: BearerAuthConfig | None = None
    if mode == "required":
        secret = os.getenv("CITEFLOW_JWT_SECRET", "").encode("utf-8")
        kid = os.getenv("CITEFLOW_JWT_KID", "k1").strip() or "k1"
        auth_cfg = BearerAuthConfig(
            secret_keys={kid: secret},
            issuer=os.getenv("CITEFLOW_JWT_ISSUER", "citeflow-auth"),
            audience=os.getenv("CITEFLOW_JWT_AUDIENCE", "citeflow-api"),
        )
    app = create_app(
        use_lexical_stub=use_stub,
        auth_mode=mode,
        auth_config=auth_cfg,
        use_persistent_store=use_persist,
    )
    uvicorn.run(
        app,
        host=os.getenv("CITEFLOW_HOST", "127.0.0.1"),
        port=int(os.getenv("CITEFLOW_PORT", "8790")),
        log_level="info",
    )
