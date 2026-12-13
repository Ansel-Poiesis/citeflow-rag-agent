"""FastAPI real-time SSE server (zero shared mutable request state, live poison replay & CLARIFY continuation)."""

from __future__ import annotations

import json
import queue
import threading
from pathlib import Path
from typing import Any, Generator

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from citeflow.evidence_security import RequestSecurityContext
from citeflow.llm_client import LLMRequestOptions
from citeflow.mcp_server import build_runtime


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


def create_app(root_dir: Path | str | None = None, use_lexical_stub: bool = False) -> FastAPI:
    rt = build_runtime(root_dir=root_dir, use_lexical_stub=use_lexical_stub)
    cfg = rt["config"]
    agent = rt["agent"]
    store = rt["store"]

    app = FastAPI(title="CiteFlow v2.0 · Auditable Enterprise Knowledge Decision System")
    web_index = Path(__file__).resolve().parent / "web" / "index.html"

    def _build_req_contexts(payload: QueryRequest) -> tuple[LLMRequestOptions, RequestSecurityContext]:
        opts = LLMRequestOptions(
            provider=payload.llm_provider,
            model=payload.llm_model,
            allow_fallback=True,
        )
        sec = RequestSecurityContext(
            tenant_id="default",
            roles=frozenset({"public", "employee"}),
            max_security_level="L2",
            external_llm_enabled=(payload.llm_provider in ("deepseek", "openai")),
        )
        return opts, sec

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return web_index.read_text(encoding="utf-8")

    @app.get("/api/system")
    def system_info() -> dict[str, Any]:
        docs: dict[str, dict[str, Any]] = {}
        for ch in rt["chunks_hier"]:
            item = docs.setdefault(
                ch.doc_name,
                {"doc_code": ch.doc_code, "security_level": ch.security_level, "chunks": 0, "tables": 0},
            )
            item["chunks"] += 1
            if ch.is_table:
                item["tables"] += 1
        return {
            "embedder": rt["models"].active_embedder_label,
            "reranker": rt["models"].active_reranker_label,
            "device": rt["models"].device,
            "chunks_naive": len(rt["chunks_naive"]),
            "chunks_hierarchical": len(rt["chunks_hier"]),
            "documents": docs,
            "live_policy": rt["live_policy"],
            "abstain_threshold": cfg.rerank_abstain_threshold,
            "trace_stats": store.summary_stats(),
        }

    @app.post("/api/query")
    def run_query(payload: QueryRequest) -> dict[str, Any]:
        q = payload.query.strip()
        if not q:
            raise HTTPException(status_code=400, detail="查询内容不能为空")
        if payload.pipeline_mode not in ("v1_naive_dense", "v2_hybrid_rrf", "v3_agent_rerank"):
            raise HTTPException(status_code=400, detail="无效的流水线版本")
        opts, sec = _build_req_contexts(payload)
        res = agent.run(
            q,
            pipeline_mode=payload.pipeline_mode,
            top_k=min(max(1, payload.top_k), 8),
            llm_options=opts,
            security_ctx=sec,
            clarify_overrides=payload.clarify_overrides,
            simulate_poison=payload.simulate_poison,
        )
        return res.to_dict()

    @app.post("/api/query/stream")
    def stream_query(payload: QueryRequest) -> StreamingResponse:
        """True real-time SSE via bounded queue + worker thread (events flush immediately as each step completes)."""
        q = payload.query.strip()
        if not q:
            raise HTTPException(status_code=400, detail="查询内容不能为空")
        if payload.pipeline_mode not in ("v1_naive_dense", "v2_hybrid_rrf", "v3_agent_rerank"):
            raise HTTPException(status_code=400, detail="无效的流水线版本")

        opts, sec = _build_req_contexts(payload)
        ev_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=64)

        def _worker() -> None:
            try:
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

    @app.post("/api/feedback")
    def post_feedback(payload: FeedbackRequest) -> dict[str, Any]:
        try:
            fid = store.add_feedback(payload.trace_id, payload.label, payload.note)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "feedback_id": fid, "stats": store.summary_stats()}

    @app.get("/api/traces")
    def get_traces(limit: int = 15) -> dict[str, Any]:
        return {
            "traces": store.list_recent_traces(limit=min(max(1, limit), 50)),
            "stats": store.summary_stats(),
        }

    @app.get("/api/eval-report")
    def get_eval_report() -> dict[str, Any]:
        rep_path = cfg.results_dir / "eval_report.json"
        if not rep_path.exists():
            return {"available": False, "report": None}
        data = json.loads(rep_path.read_text(encoding="utf-8"))
        # Also list available historical run folders (e.g., offline vs deepseek-flash)
        runs_dir = cfg.results_dir / "runs"
        runs = []
        if runs_dir.exists():
            for d in sorted(runs_dir.iterdir(), reverse=True):
                mpath = d / "metrics.json"
                if d.is_dir() and mpath.exists():
                    try:
                        m = json.loads(mpath.read_text(encoding="utf-8"))
                        runs.append({"run_id": d.name, "provider": m.get("requested_llm_provider"), "generated_at": m.get("generated_at")})
                    except Exception:
                        pass
        return {"available": True, "report": data, "runs": runs}

    return app


if __name__ == "__main__":
    import uvicorn

    app = create_app()
    uvicorn.run(app, host="127.0.0.1", port=8790, log_level="info")
