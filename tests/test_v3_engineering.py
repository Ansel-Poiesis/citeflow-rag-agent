"""Engineering verification tests: vector/LRU cache, remote OpenAI-compatible adapters, doc version diff, SSE stream, static ESM & CLI."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import httpx
import numpy as np
from fastapi.testclient import TestClient

from citeflow.auth import BearerAuthConfig, issue_token
from citeflow.cli import main as cli_main
from citeflow.embedder import LocalNeuralModels
from citeflow.ingest import parse_document_bytes
from citeflow.server import create_app
from citeflow.store_backend import PersistentCorpusStore, PersistentHybridRetriever


class CiteFlowV3EngineeringTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project_root = Path(__file__).resolve().parent.parent
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="citeflow_v3_eng_"))
        shutil.copytree(self.project_root / "data", self.tmp_dir / "data")
        (self.tmp_dir / "results").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # 1. Persistent vector snapshot cache hits & auto-invalidates on upsert/delete
    def test_persistent_vector_snapshot_cache_and_invalidation(self) -> None:
        db_path = self.tmp_dir / ".runtime" / "cache_test.db"
        store = PersistentCorpusStore(db_path)
        models = LocalNeuralModels(use_lexical_stub=True, cache_size=64)
        retriever = PersistentHybridRetriever(store, models)

        _, chunks_v1, _ = parse_document_bytes(
            "预算制度.md",
            "# 研发预算\n2026 年度基础云资源预算上限为 320,000 元。".encode("utf-8"),
            tenant_id="default",
            acl_roles=("public", "employee", "admin"),
            security_level="L2",
        )
        store.ingest_chunk_records(chunks_v1, models)

        hits1, meta1 = retriever.search("基础云资源预算上限是多少", mode="v3_hybrid_rerank", top_k=3)
        self.assertEqual(len(hits1), 1)
        self.assertFalse(meta1["vector_cache_hit"])
        self.assertIn("rerank_ms", meta1)
        self.assertEqual(retriever.cache_misses, 1)

        # Second search hits in-memory vector snapshot cache (zero SQLite full-table reload)
        hits2, meta2 = retriever.search("基础云资源预算上限是多少", mode="v3_hybrid_rerank", top_k=3)
        self.assertEqual(len(hits2), 1)
        self.assertTrue(meta2["vector_cache_hit"])
        self.assertGreaterEqual(retriever.cache_hits, 1)
        self.assertGreaterEqual(models.cache_stats()["query_hits"], 1)
        self.assertGreaterEqual(models.cache_stats()["rerank_hits"], 1)

        # Upsert new doc -> cache MUST invalidate and surface new doc immediately
        _, chunks_new, _ = parse_document_bytes(
            "硬件补贴.md",
            "# 硬件补贴\n开发者自购笔记本年度补贴标准为 4,500 元。".encode("utf-8"),
            tenant_id="default",
            acl_roles=("public", "employee", "admin"),
            security_level="L2",
        )
        store.ingest_chunk_records(chunks_new, models)
        hits3, meta3 = retriever.search("开发者自购笔记本年度补贴标准", mode="v3_hybrid_rerank", top_k=3)
        self.assertFalse(meta3["vector_cache_hit"])
        self.assertTrue(any("4,500" in h.chunk.content for h in hits3))

        # Soft-delete -> cache invalidates and doc disappears
        doc_id = hashlib.blake2b("default::硬件补贴.md".encode("utf-8"), digest_size=8).hexdigest()
        self.assertTrue(store.soft_delete_document(doc_id, "default"))
        hits4, meta4 = retriever.search("开发者自购笔记本年度补贴标准", mode="v3_hybrid_rerank", top_k=3)
        self.assertFalse(meta4["vector_cache_hit"])
        self.assertFalse(any("4,500" in h.chunk.content for h in hits4))

    # 2. Remote OpenAI-compatible Embedding & Rerank API adapter + LRU dedup
    def test_remote_openai_compatible_embedding_and_rerank_adapters(self) -> None:
        calls = {"embed": 0, "rerank": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/embeddings"):
                calls["embed"] += 1
                body = json.loads(request.content.decode("utf-8"))
                self.assertEqual(request.headers.get("authorization"), "Bearer test-key-123")
                inp = body["input"]
                data = [
                    {"index": idx, "embedding": [float(len(t) % 7 + 1), 0.5, 0.25, 1.0]}
                    for idx, t in enumerate(inp)
                ]
                return httpx.Response(200, json={"object": "list", "data": data})
            if request.url.path.endswith("/rerank"):
                calls["rerank"] += 1
                body = json.loads(request.content.decode("utf-8"))
                docs = body["documents"]
                # Include a raw logit > 1.0 to verify automatic Sigmoid normalization into [0, 1]
                results = [
                    {"index": idx, "relevance_score": (2.5 if "目标" in d else 0.2)}
                    for idx, d in enumerate(docs)
                ]
                return httpx.Response(200, json={"results": results})
            return httpx.Response(404, json={"detail": "not found"})

        transport = httpx.MockTransport(_handler)
        models = LocalNeuralModels(
            use_lexical_stub=False,
            embedding_api_base="https://mock-ai.local/v1",
            embedding_api_key="test-key-123",
            embedding_api_model="bge-m3-remote",
            rerank_api_base="https://mock-ai.local/v1",
            rerank_api_key="test-key-123",
            rerank_api_model="bge-reranker-remote",
            cache_size=32,
            http_transport=transport,
        )

        # Document & query embeddings are L2-normalized and query is LRU-cached
        d_vecs = models.encode_documents(["文档A", "文档B"])
        self.assertEqual(d_vecs.shape, (2, 4))
        self.assertAlmostEqual(float(np.linalg.norm(d_vecs[0])), 1.0, places=4)
        self.assertEqual(calls["embed"], 1)

        q1 = models.encode_queries(["测试查询"])
        q2 = models.encode_queries(["测试查询"])
        self.assertEqual(calls["embed"], 2)  # 2nd identical query served from LRU cache!
        np.testing.assert_allclose(q1, q2)

        # Remote rerank normalizes raw logit > 1.0 into (0, 1] and caches passage pairs
        s1 = models.rerank("查找目标条款", ["无关内容", "这是目标条款正文"])
        self.assertEqual(len(s1), 2)
        self.assertTrue(0.0 <= s1[0] <= 1.0 and 0.9 <= s1[1] <= 1.0)
        self.assertEqual(calls["rerank"], 1)

        s2 = models.rerank("查找目标条款", ["无关内容", "这是目标条款正文"])
        self.assertEqual(s1, s2)
        self.assertEqual(calls["rerank"], 1)  # 100% cache hit!
        self.assertIn("remote-api:bge-m3-remote", models.active_embedder_label)
        self.assertIn("remote-api:bge-reranker-remote", models.active_reranker_label)

    # 3. Document Version History, Diff, Impacted Policy Rules & Cross-Tenant 404 Isolation
    def test_document_version_diff_impacted_rules_and_tenant_isolation(self) -> None:
        auth_cfg = BearerAuthConfig(
            secret_keys={"k1": b"eng-secret-key-0123456789abcdef"},
            issuer="citeflow-auth",
            audience="citeflow-api",
        )
        app = create_app(
            root_dir=self.tmp_dir,
            use_lexical_stub=True,
            auth_mode="required",
            auth_config=auth_cfg,
            use_persistent_store=True,
        )
        client = TestClient(app)

        tok_alpha = issue_token(
            auth_cfg,
            subject="alice",
            tenant_id="tenant_alpha",
            roles=["employee", "admin"],
            max_security_level="L3",
        )
        tok_beta = issue_token(
            auth_cfg,
            subject="bob",
            tenant_id="tenant_beta",
            roles=["employee", "admin"],
            max_security_level="L3",
        )

        # Upload v1 and v2 modifying a threshold tied to procurement_holdout.yaml rule
        r1 = client.post(
            "/api/documents/text",
            headers={"Authorization": f"Bearer {tok_alpha}"},
            json={
                "filename": "采购审批细则.md",
                "content": "# 紧急抢修采购\n紧急抢修先执行后补单的单笔费用上限为 30,000 元，需 24 小时内补单。",
                "security_level": "L2",
            },
        )
        self.assertEqual(r1.status_code, 200, r1.text)
        doc_id = r1.json()["doc_id"]
        self.assertEqual(r1.json()["version"], 1)

        r2 = client.post(
            "/api/documents/text",
            headers={"Authorization": f"Bearer {tok_alpha}"},
            json={
                "filename": "采购审批细则.md",
                "content": "# 紧急抢修采购\n紧急抢修先执行后补单的单笔费用上限调整为 45,000 元，需 48 小时内补单。",
                "security_level": "L2",
            },
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["version"], 2)

        # Version list for tenant_alpha has v2 and v1
        rv = client.get(f"/api/documents/{doc_id}/versions", headers={"Authorization": f"Bearer {tok_alpha}"})
        self.assertEqual(rv.status_code, 200, rv.text)
        self.assertEqual([v["version"] for v in rv.json()["versions"]], [2, 1])

        # Diff detects numeric delta & impacted declarative policy rule
        rd = client.get(f"/api/documents/{doc_id}/diff", headers={"Authorization": f"Bearer {tok_alpha}"})
        self.assertEqual(rd.status_code, 200, rd.text)
        diff_out = rd.json()
        self.assertTrue(diff_out["changed"])
        self.assertEqual(diff_out["from_version"], 1)
        self.assertEqual(diff_out["to_version"], 2)
        self.assertGreaterEqual(len(diff_out["numeric_changes"]), 1)
        impacted_keys = [r["concept_key"] for r in diff_out["impacted_rules"]]
        self.assertIn("procurement.emergency_repair_cap", impacted_keys)

        # Cross-tenant isolation: tenant_beta gets 404 on versions and diff
        self.assertEqual(
            client.get(f"/api/documents/{doc_id}/versions", headers={"Authorization": f"Bearer {tok_beta}"}).status_code,
            404,
        )
        self.assertEqual(
            client.get(f"/api/documents/{doc_id}/diff", headers={"Authorization": f"Bearer {tok_beta}"}).status_code,
            404,
        )

    # 4. Native ESM Static Assets + SSE /api/query/stream + stage_timings_ms + /api/system cache telemetry
    def test_static_esm_assets_sse_stream_and_stage_timings(self) -> None:
        app = create_app(root_dir=self.tmp_dir, use_lexical_stub=True, use_persistent_store=True)
        client = TestClient(app)

        # Zero-build static ES modules & CSS served with correct MIME types
        r_html = client.get("/")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("/assets/js/app.js", r_html.text)

        r_css = client.get("/assets/styles.css")
        self.assertEqual(r_css.status_code, 200)
        self.assertIn("text/css", r_css.headers.get("content-type", ""))

        r_js = client.get("/assets/js/workbench.js")
        self.assertEqual(r_js.status_code, 200)
        self.assertIn("javascript", r_js.headers.get("content-type", ""))

        # SSE stream emits start -> step -> result (with stage_timings_ms) -> done
        r_sse = client.post(
            "/api/query/stream",
            json={"query": "云枢企业专享版的年度软件费和一次性实施交付费分别是多少？", "pipeline_mode": "v3_agent_rerank"},
        )
        self.assertEqual(r_sse.status_code, 200)
        events = []
        result_payload = None
        for block in r_sse.text.strip().split("\n\n"):
            ev_line = next((l for l in block.splitlines() if l.startswith("event:")), "")
            dt_line = next((l for l in block.splitlines() if l.startswith("data:")), "")
            if ev_line and dt_line:
                ev = ev_line.split(":", 1)[1].strip()
                events.append(ev)
                if ev == "result":
                    result_payload = json.loads(dt_line.split(":", 1)[1].strip())
        self.assertIn("start", events)
        self.assertIn("step", events)
        self.assertIn("result", events)
        self.assertIn("done", events)
        self.assertIsNotNone(result_payload)
        st = result_payload["stage_timings_ms"]
        for k in ("retrieval_ms", "rerank_ms", "generation_ms", "audit_ms", "total_ms"):
            self.assertIn(k, st)
            self.assertGreaterEqual(st[k], 0.0)

        # /api/system exposes cache_stats & vector_cache_stats
        sys_out = client.get("/api/system").json()
        self.assertIn("cache_stats", sys_out)
        self.assertIn("vector_cache_stats", sys_out)
        self.assertGreaterEqual(sys_out["vector_cache_stats"]["cached_chunks"], 1)

    # 5. Unified CLI commands: status, ingest, diff
    def test_unified_cli_status_ingest_and_diff(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--root", str(self.tmp_dir), "status"])
        self.assertEqual(rc, 0)
        st = json.loads(buf.getvalue())
        self.assertEqual(st["service"], "citeflow")
        self.assertGreaterEqual(st["policy_rules"], 3)

        db_file = self.tmp_dir / ".runtime" / "cli_corpus.db"
        doc_file = self.tmp_dir / "temp_policy.md"
        doc_file.write_text("# 差旅规定\n一线城市住宿标准上限 650 元/晚。\n", encoding="utf-8")

        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            rc1 = cli_main(["--root", str(self.tmp_dir), "ingest", str(doc_file), "--lexical-stub", "--db", str(db_file)])
        self.assertEqual(rc1, 0)
        ing1 = json.loads(buf1.getvalue())
        doc_id = ing1["items"][0]["doc_id"]

        doc_file.write_text("# 差旅规定\n一线城市住宿标准上限调整为 780 元/晚。\n", encoding="utf-8")
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(["--root", str(self.tmp_dir), "ingest", str(doc_file), "--lexical-stub", "--db", str(db_file)])
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(buf2.getvalue())["items"][0]["version"], 2)

        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            rc3 = cli_main(["--root", str(self.tmp_dir), "diff", doc_id, "--db", str(db_file), "--json"])
        self.assertEqual(rc3, 0)
        diff_json = json.loads(buf3.getvalue())
        self.assertTrue(diff_json["changed"])
        self.assertEqual(diff_json["from_version"], 1)
        self.assertEqual(diff_json["to_version"], 2)


if __name__ == "__main__":
    unittest.main()
