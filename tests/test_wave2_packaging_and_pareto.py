"""Wave 2 regression tests: wheel-packaged data integrity, UTC timestamps & abstain_threshold Pareto check."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from citeflow.agent import _default_synonyms_candidates, load_domain_synonyms
from citeflow.audit.cohorts import load_exclusive_cohorts
from citeflow.evidence_security import RequestSecurityContext
from citeflow.guardrails import should_abstain_from_evidence
from citeflow.llm_client import LLMRequestOptions
from citeflow.mcp_server import build_runtime
from citeflow.retriever import RetrievedHit
from citeflow.storage import TraceStore

_UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class TestWave2PackagingAndPareto(unittest.TestCase):
    def setUp(self) -> None:
        self.repo_root = Path(__file__).resolve().parent.parent
        self.pkg_dir = self.repo_root / "citeflow"

    def test_packaged_synonyms_match_repo_and_load_full_35(self) -> None:
        repo_yaml = self.repo_root / "data" / "domain_synonyms.yaml"
        pkg_yaml = self.pkg_dir / "data" / "domain_synonyms.yaml"
        self.assertTrue(repo_yaml.exists())
        self.assertTrue(pkg_yaml.exists(), "citeflow/data/domain_synonyms.yaml must be packaged in wheel")
        self.assertEqual(
            repo_yaml.read_text(encoding="utf-8"),
            pkg_yaml.read_text(encoding="utf-8"),
            "Packaged synonyms drifted from data/domain_synonyms.yaml",
        )
        repo_entries = load_domain_synonyms(repo_yaml)
        pkg_entries = load_domain_synonyms(pkg_yaml)
        self.assertEqual(len(repo_entries), 35)
        self.assertEqual(len(pkg_entries), 35)

    def test_wheel_fallback_without_repo_data_still_loads_35_synonyms(self) -> None:
        pkg_yaml = self.pkg_dir / "data" / "domain_synonyms.yaml"
        missing_repo_yaml = self.repo_root / "data" / "__nonexistent_wheel_check__.yaml"
        with patch("citeflow.agent._default_synonyms_candidates", return_value=(missing_repo_yaml, pkg_yaml)):
            loaded = load_domain_synonyms()
        self.assertEqual(len(loaded), 35, "Wheel install must not silently fall back to 15 stale entries")
        triggers = {t for t, _ in loaded}
        self.assertIn("房费", triggers)
        self.assertIn("餐补", triggers)
        self.assertIn("打车", triggers)

    def test_packaged_cohorts_and_policy_packs_synced(self) -> None:
        repo_cohorts = self.repo_root / "data" / "exclusive_cohorts.yaml"
        pkg_cohorts = self.pkg_dir / "data" / "exclusive_cohorts.yaml"
        self.assertTrue(pkg_cohorts.exists())
        self.assertEqual(repo_cohorts.read_text(encoding="utf-8"), pkg_cohorts.read_text(encoding="utf-8"))
        self.assertEqual(load_exclusive_cohorts(repo_cohorts), load_exclusive_cohorts(pkg_cohorts))

        repo_pack = self.repo_root / "data" / "policy_packs" / "procurement_holdout.yaml"
        pkg_pack = self.pkg_dir / "data" / "policy_packs" / "procurement_holdout.yaml"
        self.assertTrue(pkg_pack.exists())
        self.assertEqual(repo_pack.read_text(encoding="utf-8"), pkg_pack.read_text(encoding="utf-8"))

    def test_storage_timestamps_are_utc_iso8601(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp) / "traces.db")
            tid = store.log_trace(
                {
                    "query": "测试 UTC 时间戳",
                    "pipeline_mode": "v3_agent_rerank",
                    "decision": "answer",
                    "answer": "ok",
                    "latency_ms": 1.2,
                },
                tenant_id="default",
            )
            row = store.get_trace(tid, "default")
            self.assertIsNotNone(row)
            assert row is not None
            self.assertRegex(row["created_at"], _UTC_ISO_RE)

            fb_id = store.add_feedback(tid, "good", note="ok", tenant_id="default")
            rev_id = store.add_claim_review(
                trace_id=tid,
                tenant_id="default",
                reviewer="auditor",
                resolution="approved",
            )
            with store._connect() as conn:
                fb_row = conn.execute("SELECT created_at FROM bad_case_feedback WHERE id = ?", (fb_id,)).fetchone()
                rv_row = conn.execute("SELECT created_at FROM claim_reviews WHERE id = ?", (rev_id,)).fetchone()
            self.assertRegex(fb_row["created_at"], _UTC_ISO_RE)
            self.assertRegex(rv_row["created_at"], _UTC_ISO_RE)

    def test_abstain_threshold_pareto_frontier_dominates_default_035(self) -> None:
        """Verify continuous abstain_threshold Pareto dominance on golden + holdout score-gated cases."""
        # 1) Unit monotonicity check at threshold boundary
        hit = RetrievedHit(
            chunk=SimpleNamespace(chunk_id="c1"),  # type: ignore[arg-type]
            final_rank=1,
            final_score=0.42,
            dense_score=0.42,
            dense_rank=1,
            bm25_score=2.0,
            bm25_rank=1,
            rrf_score=0.02,
            rerank_score=0.42,
            context_text="测试文本",
        )
        ab_035, _ = should_abstain_from_evidence("测试", [hit], fallback_threshold=0.35, reranker_is_fallback=True)
        ab_045, _ = should_abstain_from_evidence("测试", [hit], fallback_threshold=0.45, reranker_is_fallback=True)
        self.assertFalse(ab_035)
        self.assertTrue(ab_045)

        # 2) Golden + holdout dataset Pareto cost verification under asymmetric FN/FP ratio lambda=10
        rt_main = build_runtime(root_dir=self.repo_root, use_lexical_stub=True, use_persistent_store=False)
        rt_hold = build_runtime(
            root_dir=self.repo_root,
            use_lexical_stub=True,
            use_persistent_store=False,
            corpus_dir=self.repo_root / "data" / "corpus_holdout",
        )
        opts = LLMRequestOptions(provider="extractive", allow_fallback=False)
        samples: list[tuple[str, float]] = []
        for ds_path, rt in (
            (self.repo_root / "data" / "eval" / "golden_dataset.yaml", rt_main),
            (self.repo_root / "data" / "eval" / "holdout_dataset.yaml", rt_hold),
        ):
            ds = yaml.safe_load(ds_path.read_text(encoding="utf-8"))
            for case in ds["cases"]:
                if "SEC-" in str(case.get("id", "")):
                    continue
                exp = str(case.get("expected_decision") or "answer")
                if exp not in {"answer", "abstain"}:
                    continue
                sec_ctx = RequestSecurityContext(
                    tenant_id=str(case.get("tenant_id") or "default"),
                    roles=frozenset(case.get("roles") or ("public", "employee")),
                    max_security_level=str(case.get("max_security_level") or "L2"),
                    external_llm_enabled=False,
                )
                res = rt["agent"].run(
                    case["query"],
                    pipeline_mode="v3_agent_rerank",
                    top_k=5,
                    llm_options=opts,
                    security_ctx=sec_ctx,
                    simulate_poison=bool(case.get("simulate_poison", False)),
                    persist_trace=False,
                )
                d = res.to_dict()
                if d.get("tool_outputs") or d.get("guardrail_triggered") or d.get("decision") == "refuse":
                    continue
                hits = d.get("hits") or []
                sc = float(hits[0].get("rerank_score", 0.0) or hits[0].get("score", 0.0)) if hits else 0.0
                samples.append((exp, sc))

        def eval_cost(threshold: float, lam: float) -> tuple[float, int, int]:
            fp = fn = 0
            for exp, sc in samples:
                pred_abstain = sc < threshold
                if exp == "abstain" and not pred_abstain:
                    fn += 1
                elif exp == "answer" and pred_abstain:
                    fp += 1
            return fp + lam * fn, fp, fn

        cost_035, _, fn_035 = eval_cost(0.35, lam=10.0)
        cost_040, _, _ = eval_cost(0.40, lam=10.0)
        cost_045, _, fn_045 = eval_cost(0.45, lam=10.0)
        cost_055, fp_055, _ = eval_cost(0.55, lam=10.0)
        self.assertGreaterEqual(len(samples), 45)
        self.assertEqual(fn_045, 0, "Pareto point t=0.45 should eliminate score-gated hallucination FN")
        self.assertLess(cost_045, cost_035, "t=0.45 must strictly dominate default 0.35 at lambda=10")
        self.assertLess(cost_045, cost_055, "t=0.45 must strictly dominate over-conservative 0.55 at lambda=10")
        self.assertLess(cost_040, cost_035, "t=0.40 must strictly dominate default 0.35")
        self.assertGreater(fn_035, 0)
        self.assertGreater(fp_055, 10)


if __name__ == "__main__":
    unittest.main()
