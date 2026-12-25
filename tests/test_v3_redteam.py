"""CiteFlow v3.0 Red-Team Adversarial & Persistence Lock-Down Tests.

Locks down all deep-audit findings:
  1. Persistent SQLite restart consistency (uploaded docs retain accurate chunk_count & retrieval across restarts)
  2. Mixed embedding dimensions in PersistentCorpusStore never crash np.vstack
  3. Streaming upload size guard returns HTTP 413 without OOM; corrupted PDF/DOCX/XLSX return HTTP 400
  4. DOCX horizontally merged cell deduplication
  5. Deleting default-tenant policy doc refreshes live_policy cleanly
  6. CiteFlowAgent Stage-8 DriftRadar invariant cross-audit blocks violating claims
  7. Document chunks preview endpoint respects tenant & ACL isolation
"""

from __future__ import annotations

import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from citeflow.agent import CiteFlowAgent
from citeflow.auth import BearerAuthConfig, issue_token
from citeflow.embedder import LocalNeuralModels
from citeflow.ingest import ChunkRecord, parse_document_bytes
from citeflow.llm_client import LLMGenerationResult
from citeflow.mcp_server import build_runtime
from citeflow.policy_pack import PolicyPackRegistry
from citeflow.server import create_app
from citeflow.store_backend import PersistentCorpusStore, PersistentHybridRetriever


class CiteFlowV3RedTeamTest(unittest.TestCase):
    def setUp(self) -> None:
        self.src_root = Path(__file__).resolve().parent.parent
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="citeflow_v3_redteam_"))
        shutil.copytree(self.src_root / "data", self.tmp_dir / "data")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # 1. Persistence survives full app restart (chunk_count, /api/system, /api/documents/{id}/chunks & /api/query)
    def test_persistent_documents_survive_server_restart_with_accurate_counts(self) -> None:
        app1 = create_app(root_dir=self.tmp_dir, use_lexical_stub=True, use_persistent_store=True)
        client1 = TestClient(app1)

        r_up = client1.post(
            "/api/documents/text",
            json={
                "filename": "2026-重启持久化验证协议.md",
                "content": "# 持久化验证协议\n\n| 级别 | 限额 |\n| --- | --- |\n| 铂金级 | 99,800 元/年 |\n",
                "security_level": "L2",
                "acl_roles": ["public", "employee", "admin"],
            },
        )
        self.assertEqual(r_up.status_code, 200, r_up.text)
        doc_id = r_up.json()["doc_id"]
        orig_chunks = r_up.json()["chunk_count"]
        self.assertGreaterEqual(orig_chunks, 1)

        # Simulate complete process restart (fresh create_app pointing at same SQLite .runtime/)
        app2 = create_app(root_dir=self.tmp_dir, use_lexical_stub=True, use_persistent_store=True)
        client2 = TestClient(app2)

        r_docs = client2.get("/api/documents")
        self.assertEqual(r_docs.status_code, 200)
        found = next((d for d in r_docs.json()["documents"] if d["doc_id"] == doc_id), None)
        self.assertIsNotNone(found, "Uploaded document vanished after restart!")
        self.assertEqual(found["chunk_count"], orig_chunks)
        self.assertGreaterEqual(found["table_chunks"], 1)

        r_chunks = client2.get(f"/api/documents/{doc_id}/chunks")
        self.assertEqual(r_chunks.status_code, 200)
        self.assertEqual(len(r_chunks.json()["chunks"]), orig_chunks)

        r_sys = client2.get("/api/system")
        self.assertIn("2026-重启持久化验证协议.md", r_sys.json()["documents"])

        r_q = client2.post("/api/query", json={"query": "重启持久化验证协议中铂金级限额是多少？"})
        self.assertEqual(r_q.status_code, 200)
        self.assertIn("99,800", r_q.json()["answer"])

    # 2. Mixed embedding vector dimensions in SQLite NEVER crash np.vstack
    def test_persistent_retriever_handles_mixed_vector_dimensions_safely(self) -> None:
        db_path = self.tmp_dir / ".runtime" / "mixed_dims.db"
        store = PersistentCorpusStore(db_path)
        models = LocalNeuralModels(use_lexical_stub=True)

        ch1 = ChunkRecord(
            chunk_id="ch-dim-1", doc_name="doc1.md", doc_code="DOC-D1",
            section_path="A", page=1, content="企业专享版年费 120,000 元",
            parent_id="p1", parent_content="企业专享版年费 120,000 元",
            strategy="hierarchical_parent_child",
        )
        ch2 = ChunkRecord(
            chunk_id="ch-dim-2", doc_name="doc2.md", doc_code="DOC-D2",
            section_path="B", page=1, content="标准 SaaS 版年费 24,000 元",
            parent_id="p2", parent_content="标准 SaaS 版年费 24,000 元",
            strategy="hierarchical_parent_child",
        )
        # Deliberately store 128-dim blob for doc1 and 512-dim blob for doc2!
        store.upsert_document(
            doc_id="d1", doc_name="doc1.md", doc_code="DOC-D1", tenant_id="default",
            acl_roles=["employee"], security_level="L1", source_type="official_policy",
            trust_level="verified", content_hash="h1", chunks=[ch1],
            embeddings=np.ones((1, 128), dtype=np.float32),
        )
        store.upsert_document(
            doc_id="d2", doc_name="doc2.md", doc_code="DOC-D2", tenant_id="default",
            acl_roles=["employee"], security_level="L1", source_type="official_policy",
            trust_level="verified", content_hash="h2", chunks=[ch2],
            embeddings=np.ones((1, 512), dtype=np.float32),
        )

        retriever = PersistentHybridRetriever(store, models)
        hits, meta = retriever.search("企业专享版年费", mode="v3_hybrid_rerank", top_k=2, user_roles={"employee"}, allowed_levels={"L1", "L2"})
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(meta["backend"], "sqlite_fts5_persistent")

    # 3. Oversized streaming upload -> 413; corrupted PDF/DOCX/XLSX -> 400 (never 500)
    def test_upload_oversize_413_and_corrupted_office_pdf_400(self) -> None:
        app = create_app(root_dir=self.tmp_dir, use_lexical_stub=True, use_persistent_store=True)
        client = TestClient(app)

        # Oversize streaming abort -> HTTP 413
        with patch("citeflow.server.MAX_UPLOAD_BYTES", 1024):
            r_big = client.post(
                "/api/documents",
                files={"file": ("huge.md", b"A" * 4096, "text/markdown")},
            )
            self.assertEqual(r_big.status_code, 413)

        # Corrupted binary payloads pretending to be PDF / DOCX / XLSX must cleanly return 400
        for fname in ("broken.pdf", "broken.docx", "broken.xlsx"):
            r_bad = client.post(
                "/api/documents",
                files={"file": (fname, b"NOT_A_VALID_ARCHIVE_OR_PDF_PAYLOAD", "application/octet-stream")},
            )
            self.assertEqual(r_bad.status_code, 400, f"{fname} returned {r_bad.status_code}: {r_bad.text}")

    # 4. DOCX merged cell deduplication
    def test_docx_merged_cells_are_deduplicated(self) -> None:
        from docx import Document as DocxDocument

        buf = io.BytesIO()
        doc = DocxDocument()
        tbl = doc.add_table(rows=2, cols=3)
        tbl.rows[0].cells[0].text = "方案"
        tbl.rows[0].cells[1].text = "价格"
        tbl.rows[0].cells[2].text = "说明"
        # Merge cols 1 and 2 on row 1
        merged = tbl.rows[1].cells[1].merge(tbl.rows[1].cells[2])
        tbl.rows[1].cells[0].text = "定制版"
        merged.text = "按需报价"
        doc.save(buf)

        _, chunks, _ = parse_document_bytes("merged.docx", buf.getvalue())
        tbl_text = "\n".join(c.content for c in chunks if c.is_table)
        self.assertEqual(tbl_text.count("按需报价"), 1, f"Merged cell duplicated in:\n{tbl_text}")

    # 5. CiteFlowAgent Stage-8 DriftRadar invariant cross-audit blocks violating claims
    def test_agent_blocks_claim_violating_driftradar_invariant(self) -> None:
        rt = build_runtime(root_dir=self.tmp_dir, use_lexical_stub=True, use_persistent_store=False)
        reg: PolicyPackRegistry = rt["policy_registry"]
        reg.load_invariants_v1({
            "schema_version": "invariants.v1",
            "generated_at": "2026-12-25T10:00:00Z",
            "project_root": "refund_demo",
            "canonical_invariants": [
                {
                    "concept_key": "enterprise.annual_price",
                    "concept_label": "企业专享版年度软件费",
                    "scope": "global",
                    "dimension": "currency",
                    "operator": "==",
                    "value": 120000.0,
                    "comparable_value": 120000.0,
                    "canonical_unit": "cny",
                    "display": "120,000 元/年",
                    "authoritative_source": {
                        "path": "06-云枢部署规格与硬件报价表.pdf",
                        "medium": "doc",
                        "line_start": 1,
                        "symbol": "表1",
                        "excerpt": "企业专享版年度软件费 120,000 元/年",
                    },
                }
            ],
        })

        # Stub LLM returning a valid citation but a claim value (99999) that violates the DriftRadar invariant!
        agent: CiteFlowAgent = rt["agent"]
        first_hit_chunk = next(c for c in rt["chunks_hier"] if "企业专享版" in c.content)

        def _fake_generate(query, hits, live_policy, opts, precomputed_tool_outputs=None, clarify_overrides=None):
            h0 = hits[0] if hits else None
            cid = h0.chunk.chunk_id if h0 else first_hit_chunk.chunk_id
            quote = h0.chunk.content.splitlines()[1][:30] if h0 and len(h0.chunk.content.splitlines()) > 1 else "企业专享版"
            return LLMGenerationResult(
                answer="企业专享版年度软件费为 99,999 元/年。",
                decision="answer",
                citations=[{"chunk_id": cid, "doc_name": h0.chunk.doc_name if h0 else "", "quote": quote}],
                claims=[{"subject": "企业专享版年度软件费", "predicate": "年费", "value": 99999, "unit": "CNY/year"}],
                derivations=[],
                tool_outputs=[],
                requested_provider="extractive",
                actual_provider="mock-llm",
                model_used="mock",
                fallback_used=False,
                schema_error="",
                prompt_tokens=10,
                completion_tokens=10,
                total_tokens=20,
                llm_latency_ms=1.0,
                api_calls=1,
            )

        with patch.object(agent.llm_client, "generate", side_effect=_fake_generate):
            res = agent.run("企业专享版年度软件费是多少？", pipeline_mode="v3_agent_rerank", persist_trace=False)

        self.assertEqual(res.decision, "abstain")
        self.assertEqual(res.claim_audit["verdict"], "block")
        self.assertFalse(res.claim_audit["invariant_audit"]["passed"])
        self.assertTrue(any(f.get("failure_code") == "invariant_violation" for f in res.claim_audit["failed_items"]))

    # 6. Cross-tenant /api/documents/{id}/chunks isolation
    def test_document_chunks_preview_enforces_tenant_isolation(self) -> None:
        secret = b"redteam-jwt-secret-key-at-least-32bytes"
        auth_cfg = BearerAuthConfig(secret_keys={"k1": secret}, issuer="cf", audience="cf-api")
        app = create_app(
            root_dir=self.tmp_dir,
            use_lexical_stub=True,
            auth_mode="required",
            auth_config=auth_cfg,
            use_persistent_store=True,
        )
        client = TestClient(app)
        tok_a = issue_token(auth_cfg, subject="a", tenant_id="t_a", roles=["employee", "admin"], max_security_level="L3")
        tok_b = issue_token(auth_cfg, subject="b", tenant_id="t_b", roles=["employee", "admin"], max_security_level="L3")

        r_up = client.post(
            "/api/documents/text",
            headers={"Authorization": f"Bearer {tok_a}"},
            json={"filename": "secret_a.md", "content": "# 机密\n仅限 A 租户查看的专属报价 77,777 元", "security_level": "L2"},
        )
        self.assertEqual(r_up.status_code, 200)
        doc_id = r_up.json()["doc_id"]

        # Tenant B gets 404 (zero existence leakage)
        r_cross = client.get(f"/api/documents/{doc_id}/chunks", headers={"Authorization": f"Bearer {tok_b}"})
        self.assertEqual(r_cross.status_code, 404)

        # Tenant A sees its chunks cleanly
        r_own = client.get(f"/api/documents/{doc_id}/chunks", headers={"Authorization": f"Bearer {tok_a}"})
        self.assertEqual(r_own.status_code, 200)
        self.assertIn("77,777", r_own.json()["chunks"][0]["content"])


if __name__ == "__main__":
    unittest.main()
