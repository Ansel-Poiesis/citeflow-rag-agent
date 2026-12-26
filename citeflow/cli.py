"""Unified CiteFlow v3.0 CLI: serve | ingest | eval | mcp | diff | status."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

from citeflow.auth import BearerAuthConfig
from citeflow.config import load_config
from citeflow.embedder import LocalNeuralModels
from citeflow.ingest import parse_document_file
from citeflow.parsers import SUPPORTED_EXTENSIONS
from citeflow.policy_pack import PolicyPackRegistry
from citeflow.store_backend import PersistentCorpusStore


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    from citeflow.server import create_app

    mode = args.auth_mode or os.getenv("CITEFLOW_AUTH_MODE", "dev_local").strip().lower()
    auth_cfg: BearerAuthConfig | None = None
    if mode == "required":
        secret = (args.jwt_secret or os.getenv("CITEFLOW_JWT_SECRET", "")).encode("utf-8")
        if not secret:
            print("ERROR: CITEFLOW_JWT_SECRET (or --jwt-secret) is required when --auth-mode=required.", file=sys.stderr)
            return 2
        kid = os.getenv("CITEFLOW_JWT_KID", "k1").strip() or "k1"
        auth_cfg = BearerAuthConfig(
            secret_keys={kid: secret},
            issuer=os.getenv("CITEFLOW_JWT_ISSUER", "citeflow-auth"),
            audience=os.getenv("CITEFLOW_JWT_AUDIENCE", "citeflow-api"),
        )
    app = create_app(
        root_dir=args.root,
        use_lexical_stub=args.lexical_stub,
        auth_mode=mode,
        auth_config=auth_cfg,
        use_persistent_store=(not args.in_memory),
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _cmd_ingest(args: argparse.Namespace) -> int:
    cfg = load_config(args.root)
    target = Path(args.path).resolve()
    if not target.exists():
        print(f"ERROR: path not found: {target}", file=sys.stderr)
        return 2

    files: list[Path] = []
    if target.is_file():
        files.append(target)
    else:
        for p in sorted(target.rglob("*")):
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS:
                files.append(p)

    if not files:
        print(f"No supported documents ({', '.join(sorted(SUPPORTED_EXTENSIONS))}) found in {target}")
        return 0

    models = LocalNeuralModels(
        embedding_model=cfg.embedding_model,
        embedding_fallback=cfg.embedding_fallback,
        reranker_model=cfg.reranker_model,
        device=cfg.device,
        use_lexical_stub=args.lexical_stub,
        embed_backend=cfg.embed_backend,
        embedding_api_base=cfg.embedding_api_base,
        embedding_api_key=cfg.embedding_api_key,
        embedding_api_model=cfg.embedding_api_model,
    )
    db_path = Path(args.db) if args.db else (cfg.root_dir / ".runtime" / "citeflow_corpus.db")
    store = PersistentCorpusStore(db_path)
    roles = tuple(r.strip() for r in args.roles.split(",") if r.strip()) or ("employee", "admin")

    summary: list[dict[str, Any]] = []
    for f in files:
        chunks, warnings = parse_document_file(
            f,
            tenant_id=args.tenant,
            acl_roles=roles,
            security_level=args.level.upper(),
            source_type=args.source_type,
            trust_level=args.trust_level,
        )
        if not chunks:
            summary.append({"file": f.name, "action": "skipped_empty", "warnings": warnings})
            continue
        doc_id = hashlib.blake2b(f"{args.tenant}::{chunks[0].doc_name}".encode("utf-8"), digest_size=8).hexdigest()
        agg_hash = hashlib.blake2b(
            "|".join(f"{c.chunk_id}:{c.content_hash}" for c in chunks).encode("utf-8"),
            digest_size=12,
        ).hexdigest()
        embs = models.encode_documents([c.content for c in chunks])
        res = store.upsert_document(
            doc_id=doc_id,
            doc_name=chunks[0].doc_name,
            doc_code=chunks[0].doc_code,
            tenant_id=args.tenant,
            acl_roles=roles,
            security_level=args.level.upper(),
            source_type=args.source_type,
            trust_level=args.trust_level,
            content_hash=agg_hash,
            chunks=chunks,
            embeddings=embs,
        )
        summary.append({**res, "file": f.name})

    print(json.dumps({"db": str(db_path), "ingested": len(summary), "items": summary}, ensure_ascii=False, indent=2))
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    cfg = load_config(args.root)
    db_path = Path(args.db) if args.db else (cfg.root_dir / ".runtime" / "citeflow_corpus.db")
    if not db_path.exists():
        print(f"ERROR: corpus database not found: {db_path}", file=sys.stderr)
        return 2
    store = PersistentCorpusStore(db_path)
    reg = PolicyPackRegistry()
    packs_dir = cfg.root_dir / "data" / "policy_packs"
    if not packs_dir.exists():
        packaged_packs = Path(__file__).resolve().parent / "data" / "policy_packs"
        if packaged_packs.exists():
            packs_dir = packaged_packs
    reg.load_directory(packs_dir)
    try:
        out = store.diff_document_versions(
            args.doc_id,
            args.tenant,
            from_version=args.from_version,
            to_version=args.to_version,
            policy_registry=reg,
        )
    except LookupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(
            f"Document: {out['doc_name']} ({out['doc_id']}) | v{out['from_version']} -> v{out['to_version']} "
            f"| +{out['added_count']} / -{out['removed_count']}"
        )
        if out["impacted_rules"]:
            print("Impacted Policy Rules:")
            for r in out["impacted_rules"]:
                print(f"  - [{r['concept_key']}] {r['concept_label']} ({r['display']})")
        for ln in out["diff_lines"]:
            print(ln)
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    from citeflow.eval_runner import run_benchmark

    pipelines = [p.strip() for p in args.pipelines.split(",") if p.strip()] or None
    rep = run_benchmark(
        root_dir=args.root,
        llm_provider=args.provider,
        llm_model=args.model,
        allow_fallback=(not args.strict),
        pipelines_to_run=pipelines,
        use_lexical_stub=args.lexical_stub,
        run_tag=args.tag,
        dataset_path=args.dataset or None,
        corpus_dir=args.corpus or None,
        use_persistent_store=args.persistent,
        update_latest=(not args.no_update_latest),
    )
    print(json.dumps(
        {
            "run_id": rep["run_id"],
            "dataset": rep["dataset_file"],
            "case_count": rep["case_count"],
            "variants": {
                k: {
                    "passed": f"{v['passed_cases']}/{v['total_cases']}",
                    "pass_rate": v["overall_pass_rate"],
                    "p50_ms": v["latency_p50_ms"],
                    "stage_timings_p50_ms": v.get("stage_timings_p50_ms"),
                }
                for k, v in rep["variants"].items()
            },
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from citeflow.mcp_server import create_mcp_server

    server = create_mcp_server(
        root_dir=args.root,
        use_persistent_store=(not args.in_memory),
        use_lexical_stub=args.lexical_stub,
    )
    server.run(transport="stdio")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = load_config(args.root)
    corpus_db = cfg.root_dir / ".runtime" / "citeflow_corpus.db"
    reg = PolicyPackRegistry()
    packs_dir = cfg.root_dir / "data" / "policy_packs"
    if not packs_dir.exists():
        packaged_packs = Path(__file__).resolve().parent / "data" / "policy_packs"
        if packaged_packs.exists():
            packs_dir = packaged_packs
    reg.load_directory(packs_dir)
    docs_count = 0
    if corpus_db.exists():
        docs_count = len(PersistentCorpusStore(corpus_db).list_documents())
    info = {
        "service": "citeflow",
        "version": "3.0.0",
        "root_dir": str(cfg.root_dir),
        "corpus_dir": str(cfg.corpus_dir),
        "corpus_db_exists": corpus_db.exists(),
        "persistent_documents": docs_count,
        "policy_packs": len(reg.packs),
        "policy_rules": len(reg.rules),
        "embed_backend": cfg.embed_backend,
        "embedding_model": cfg.embedding_api_model or cfg.embedding_model,
        "remote_embedding_configured": bool(cfg.embedding_api_base),
        "remote_rerank_configured": bool(cfg.rerank_api_base),
        "cache_size": cfg.cache_size,
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="citeflow", description="CiteFlow v3.0 Enterprise Auditable RAG Runtime CLI")
    p.add_argument("--root", default=None, help="Project root override")
    sub = p.add_subparsers(dest="command", required=True)

    sp_serve = sub.add_parser("serve", help="Start FastAPI Zero-Trust Web & SSE server")
    sp_serve.add_argument("--host", default=os.getenv("CITEFLOW_HOST", "127.0.0.1"))
    sp_serve.add_argument("--port", type=int, default=int(os.getenv("CITEFLOW_PORT", "8790")))
    sp_serve.add_argument("--auth-mode", choices=["dev_local", "required"], default=None)
    sp_serve.add_argument("--jwt-secret", default=None)
    sp_serve.add_argument("--lexical-stub", action="store_true")
    sp_serve.add_argument("--in-memory", action="store_true")
    sp_serve.set_defaults(func=_cmd_serve)

    sp_ing = sub.add_parser("ingest", help="Ingest a document or directory into SQLite FTS5 corpus")
    sp_ing.add_argument("path", help="File or directory (.md/.txt/.pdf/.docx/.xlsx/.csv)")
    sp_ing.add_argument("--tenant", default="default")
    sp_ing.add_argument("--level", default="L2")
    sp_ing.add_argument("--roles", default="public,employee,admin")
    sp_ing.add_argument("--source-type", default="official_policy")
    sp_ing.add_argument("--trust-level", default="verified")
    sp_ing.add_argument("--db", default=None, help="Target SQLite corpus DB path")
    sp_ing.add_argument("--lexical-stub", action="store_true")
    sp_ing.set_defaults(func=_cmd_ingest)

    sp_diff = sub.add_parser("diff", help="Diff two archived versions of a document and check impacted policy rules")
    sp_diff.add_argument("doc_id", help="Document ID")
    sp_diff.add_argument("--tenant", default="default")
    sp_diff.add_argument("--from-version", type=int, default=None)
    sp_diff.add_argument("--to-version", type=int, default=None)
    sp_diff.add_argument("--db", default=None)
    sp_diff.add_argument("--json", action="store_true")
    sp_diff.set_defaults(func=_cmd_diff)

    sp_eval = sub.add_parser("eval", help="Run Golden or Holdout benchmark ablation")
    sp_eval.add_argument("--provider", default="extractive")
    sp_eval.add_argument("--model", default="")
    sp_eval.add_argument("--pipelines", default="v3_agent_rerank")
    sp_eval.add_argument("--dataset", default="")
    sp_eval.add_argument("--corpus", default="")
    sp_eval.add_argument("--tag", default="")
    sp_eval.add_argument("--strict", action="store_true")
    sp_eval.add_argument("--persistent", action="store_true")
    sp_eval.add_argument("--lexical-stub", action="store_true")
    sp_eval.add_argument("--no-update-latest", action="store_true")
    sp_eval.set_defaults(func=_cmd_eval)

    sp_mcp = sub.add_parser("mcp", help="Run native CiteFlow MCP stdio server")
    sp_mcp.add_argument("--lexical-stub", action="store_true")
    sp_mcp.add_argument("--in-memory", action="store_true")
    sp_mcp.set_defaults(func=_cmd_mcp)

    sp_st = sub.add_parser("status", help="Inspect CiteFlow runtime configuration & corpus stats")
    sp_st.set_defaults(func=_cmd_status)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
