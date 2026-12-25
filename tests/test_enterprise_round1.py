"""Enterprise Round 1 regression & adversarial tests for CiteFlow.

Covers:
  1. All 24 pricing table audit cases on 06-云枢部署规格与硬件报价表.pdf (5/5 pass, 19/19 block)
     plus general table checks on add-on pricing and column-oriented capability matrix.
  2. All 8 travel reimbursement scenarios (including invalid_args when covered_meal_days > travel_days
     and full-width １２８ 元／天 -> grand_total=1280) plus end-to-end Agent/FastAPI surfacing.
  3. extract_live_policy_params NFKC normalization, parse_warnings, and strict=True ValueError.
  4. Narrative numeric token boundaries, discount equivalence, threshold/negation/condition risk flags,
     and tri-state verdict (pass / needs_review / block).
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from citeflow.claim_audit import audit_claims_and_derivations
from citeflow.ingest import ChunkRecord, build_corpus_chunks, extract_live_policy_params
from citeflow.llm_client import build_extractive_result
from citeflow.mcp_server import build_runtime
from citeflow.policy_tools import execute_registered_tool
from citeflow.retriever import RetrievedHit
from citeflow.server import create_app


def _make_hit(chunk: ChunkRecord, rank: int = 1, context_text: str | None = None) -> RetrievedHit:
    return RetrievedHit(
        chunk=chunk,
        final_rank=rank,
        final_score=0.95,
        dense_score=0.90,
        dense_rank=rank,
        bm25_score=10.0,
        bm25_rank=rank,
        rrf_score=0.03,
        rerank_score=0.95,
        context_text=chunk.parent_content if context_text is None else context_text,
    )


def _make_synthetic_hit(
    chunk_id: str,
    content: str,
    *,
    doc_name: str = "synthetic_policy.md",
    doc_code: str = "DOC-SYNTH-001",
    section_path: str = "合成条款",
    is_table: bool = False,
) -> RetrievedHit:
    chunk = ChunkRecord(
        chunk_id=chunk_id,
        doc_name=doc_name,
        doc_code=doc_code,
        section_path=section_path,
        page=1,
        content=content,
        parent_id=f"par-{chunk_id}",
        parent_content=content,
        strategy="hierarchical_parent_child",
        is_table=is_table,
    )
    return _make_hit(chunk, rank=1, context_text=content)


class EnterpriseRound1Test(unittest.TestCase):
    def setUp(self) -> None:
        self.src_root = Path(__file__).resolve().parent.parent
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="citeflow_r1_test_"))
        shutil.copytree(self.src_root / "data", self.tmp_dir / "data")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. All 24 pricing table audit cases on 06-云枢部署规格与硬件报价表.pdf
    # ------------------------------------------------------------------
    def test_pricing_table_24_cases_exact_cell_grounding(self) -> None:
        chunks = build_corpus_chunks(self.tmp_dir / "data" / "corpus")
        pdf_chunks = [c for c in chunks if c.doc_name == "06-云枢部署规格与硬件报价表.pdf"]
        pdf_hits = [_make_hit(c, rank=i) for i, c in enumerate(pdf_chunks, 1)]
        table1_hit = next(h for h in pdf_hits if h.chunk.is_table and "120,000 元/年" in h.context_text)

        # 5 correct cases
        correct_cases = [
            ("标准 SaaS 版", "年度软件费", 24000, "CNY/year"),
            ("企业专享版", "年度软件费", 120000, "CNY/year"),
            ("企业专享版", "实施交付费", 30000, "CNY/once"),
            ("私有化旗舰版", "年度软件费", 380000, "CNY/year"),
            ("私有化旗舰版", "实施交付费", 80000, "CNY/once"),
        ]

        # 5 wrong-product cases -> subject_mismatch
        wrong_product_cases = [
            ("标准 SaaS 版", "年度软件费", 120000, "CNY/year", "subject_mismatch"),
            ("企业专享版", "年度软件费", 380000, "CNY/year", "subject_mismatch"),
            ("企业专享版", "实施交付费", 80000, "CNY/once", "subject_mismatch"),
            ("私有化旗舰版", "年度软件费", 24000, "CNY/year", "subject_mismatch"),
            ("私有化旗舰版", "实施交付费", 30000, "CNY/once", "subject_mismatch"),
        ]

        # 4 same-product cross-column cases -> column_mismatch
        cross_column_cases = [
            ("企业专享版", "年度软件费", 30000, "CNY/year", "column_mismatch"),
            ("企业专享版", "实施交付费", 120000, "CNY/once", "column_mismatch"),
            ("私有化旗舰版", "年度软件费", 80000, "CNY/year", "column_mismatch"),
            ("私有化旗舰版", "实施交付费", 380000, "CNY/once", "column_mismatch"),
        ]

        # 5 omit-trailing-zero cases -> numeric_boundary_mismatch
        omit_zero_cases = [
            ("标准 SaaS 版", "年度软件费", 2400, "CNY/year", "numeric_boundary_mismatch"),
            ("企业专享版", "年度软件费", 12000, "CNY/year", "numeric_boundary_mismatch"),
            ("企业专享版", "实施交付费", 3000, "CNY/once", "numeric_boundary_mismatch"),
            ("私有化旗舰版", "年度软件费", 38000, "CNY/year", "numeric_boundary_mismatch"),
            ("私有化旗舰版", "实施交付费", 8000, "CNY/once", "numeric_boundary_mismatch"),
        ]

        # 5 wrong-unit cases -> unit_mismatch
        wrong_unit_cases = [
            ("标准 SaaS 版", "年度软件费", 24000, "CNY/once", "unit_mismatch"),
            ("企业专享版", "年度软件费", 120000, "CNY/once", "unit_mismatch"),
            ("企业专享版", "实施交付费", 30000, "CNY/year", "unit_mismatch"),
            ("私有化旗舰版", "年度软件费", 380000, "CNY/once", "unit_mismatch"),
            ("私有化旗舰版", "实施交付费", 80000, "CNY/year", "unit_mismatch"),
        ]

        self.assertEqual(
            len(correct_cases)
            + len(wrong_product_cases)
            + len(cross_column_cases)
            + len(omit_zero_cases)
            + len(wrong_unit_cases),
            24,
        )

        # Verify both with explicit chunk_id AND without chunk_id across ALL PDF chunks
        # (ensuring Page 2's 12,000 元/次 MCP row never falsely approves Page 1's 12000 claim!)
        for use_chunk_id in (True, False):
            accepted = 0
            for subj, pred, val, unit in correct_cases:
                claim = {"subject": subj, "predicate": pred, "value": val, "unit": unit}
                if use_chunk_id:
                    claim["chunk_id"] = table1_hit.chunk.chunk_id
                res = audit_claims_and_derivations([claim], [], pdf_hits)
                with self.subTest(group="correct", use_chunk_id=use_chunk_id, claim=claim):
                    self.assertTrue(res["all_passed"], res)
                    self.assertEqual(res["verdict"], "pass")
                    self.assertEqual(res["claims"][0]["status"], "pass")
                    self.assertIsNone(res["claims"][0]["failure_code"])
                accepted += 1
            self.assertEqual(accepted, 5)

            blocked = 0
            all_wrong = wrong_product_cases + cross_column_cases + omit_zero_cases + wrong_unit_cases
            for subj, pred, val, unit, expected_code in all_wrong:
                claim = {"subject": subj, "predicate": pred, "value": val, "unit": unit}
                if use_chunk_id:
                    claim["chunk_id"] = table1_hit.chunk.chunk_id
                res = audit_claims_and_derivations([claim], [], pdf_hits)
                with self.subTest(group=expected_code, use_chunk_id=use_chunk_id, claim=claim):
                    self.assertFalse(res["all_passed"], res)
                    self.assertEqual(res["verdict"], "block")
                    self.assertEqual(res["claims"][0]["status"], "fail")
                    self.assertEqual(res["claims"][0]["failure_code"], expected_code, res["claims"][0])
                blocked += 1
            self.assertEqual(blocked, 19)

    def test_general_table_grounding_across_other_tables(self) -> None:
        """Confirm exact cell grounding works on Table 3 add-ons and column-oriented capability matrix."""
        chunks = build_corpus_chunks(self.tmp_dir / "data" / "corpus")
        all_hits = [_make_hit(c, rank=i) for i, c in enumerate(chunks, 1)]

        # Table 3 (add-on modules, NOT in EXCLUSIVE_COHORTS): wrong product & wrong unit & omit-zero
        t3_hit = next(h for h in all_hits if h.chunk.is_table and "知识库文档扩容包" in h.context_text)
        ok_t3 = audit_claims_and_derivations(
            [{"subject": "定制 MCP 业务连接器开发", "predicate": "标准单价", "value": 12000, "unit": "CNY/once", "chunk_id": t3_hit.chunk.chunk_id}],
            [],
            [t3_hit],
        )
        self.assertEqual(ok_t3["verdict"], "pass")

        bad_t3_subj = audit_claims_and_derivations(
            [{"subject": "知识库文档扩容包", "predicate": "标准单价", "value": 15000, "unit": "CNY/year", "chunk_id": t3_hit.chunk.chunk_id}],
            [],
            [t3_hit],
        )
        self.assertEqual(bad_t3_subj["claims"][0]["failure_code"], "subject_mismatch")

        bad_t3_unit = audit_claims_and_derivations(
            [{"subject": "定制 MCP 业务连接器开发", "predicate": "标准单价", "value": 12000, "unit": "CNY/year", "chunk_id": t3_hit.chunk.chunk_id}],
            [],
            [t3_hit],
        )
        self.assertEqual(bad_t3_unit["claims"][0]["failure_code"], "unit_mismatch")

        bad_t3_zero = audit_claims_and_derivations(
            [{"subject": "专属 QPS 弹性扩容", "predicate": "标准单价", "value": 1500, "unit": "CNY/year", "chunk_id": t3_hit.chunk.chunk_id}],
            [],
            [t3_hit],
        )
        self.assertEqual(bad_t3_zero["claims"][0]["failure_code"], "numeric_boundary_mismatch")

        # Column-oriented table (1.1 版本能力矩阵): cross-attribute same-column mix-up blocked
        mat_hit = next(h for h in all_hits if h.chunk.is_table and "审计日志留存周期" in h.context_text)
        bad_mat_attr = audit_claims_and_derivations(
            [{"subject": "私有化旗舰版", "predicate": "单文档体积上限", "value": 365, "unit": "MB", "chunk_id": mat_hit.chunk.chunk_id}],
            [],
            [mat_hit],
        )
        self.assertEqual(bad_mat_attr["verdict"], "block")
        self.assertEqual(bad_mat_attr["claims"][0]["failure_code"], "column_mismatch")

        # Non-free edition cannot falsely pass with value=0 via Step C zero-value fallback
        t1_hit = next(h for h in all_hits if h.chunk.is_table and "120,000 元/年" in h.context_text)
        bad_zero_impl = audit_claims_and_derivations(
            [{"subject": "企业专享版", "predicate": "实施交付费", "value": 0, "unit": "CNY/once", "chunk_id": t1_hit.chunk.chunk_id}],
            [],
            [t1_hit],
        )
        self.assertEqual(bad_zero_impl["verdict"], "block")
        ok_free_impl = audit_claims_and_derivations(
            [{"subject": "标准 SaaS 版", "predicate": "实施交付费", "value": 0, "unit": "CNY/once", "chunk_id": t1_hit.chunk.chunk_id}],
            [],
            [t1_hit],
        )
        self.assertEqual(ok_free_impl["verdict"], "pass")

    # ------------------------------------------------------------------
    # 2. All 8 travel scenarios (including invalid_args & full-width 128)
    # ------------------------------------------------------------------
    def test_travel_8_scenarios_including_invalid_args_and_fullwidth(self) -> None:
        chunks = build_corpus_chunks(self.tmp_dir / "data" / "corpus")
        policy = extract_live_policy_params(chunks, strict=True)
        self.assertEqual(policy["parse_warnings"], [])

        # Scenario 1: missing both travel_days and covered_meal_days -> clarify
        s1 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 3, "is_peak_season": True},
            policy,
        )
        self.assertEqual(s1["status"], "clarify")
        self.assertEqual([f["name"] for f in s1["missing_fields"]], ["travel_days", "covered_meal_days"])
        self.assertNotIn("result", s1)

        # Scenario 2: missing covered_meal_days only -> clarify
        s2 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 3, "travel_days": 4, "is_peak_season": True},
            policy,
        )
        self.assertEqual(s2["status"], "clarify")
        self.assertEqual([f["name"] for f in s2["missing_fields"]], ["covered_meal_days"])
        self.assertNotIn("result", s2)

        # Scenario 3: missing travel_days only -> clarify
        s3 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 3, "covered_meal_days": 1, "is_peak_season": True},
            policy,
        )
        self.assertEqual(s3["status"], "clarify")
        self.assertEqual([f["name"] for f in s3["missing_fields"]], ["travel_days"])
        self.assertNotIn("result", s3)

        # Scenario 4: Chengdu peak, 3 nights, 4 days, 0 covered -> 552*3 + 100*4 = 2056
        s4 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 3, "travel_days": 4, "covered_meal_days": 0, "is_peak_season": True},
            policy,
        )
        self.assertEqual(s4["status"], "ok")
        self.assertEqual(s4["result"]["hotel_total"], 1656)
        self.assertEqual(s4["result"]["meal_total"], 400)
        self.assertEqual(s4["result"]["grand_total"], 2056)

        # Scenario 5: Shanghai peak, 3 nights, 4 days, 1 covered -> 748*3 + (3*120 + 1*60) = 2664
        s5 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "上海", "employee_level": "普通员工", "nights": 3, "travel_days": 4, "covered_meal_days": 1, "is_peak_season": True},
            policy,
        )
        self.assertEqual(s5["status"], "ok")
        self.assertEqual(s5["result"]["hotel_total"], 2244)
        self.assertEqual(s5["result"]["meal_total"], 420)
        self.assertEqual(s5["result"]["grand_total"], 2664)

        # Scenario 6: Same-city travel -> ok, hotel=0, meal=0, taxi_daily_cap=200
        s6 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 0, "is_same_city": True},
            policy,
        )
        self.assertEqual(s6["status"], "ok")
        self.assertEqual(s6["result"]["hotel_total"], 0)
        self.assertEqual(s6["result"]["meal_total"], 0)
        self.assertEqual(s6["result"]["taxi_daily_cap"], 200)

        # Scenario 7: Contradictory covered_meal_days=4 > travel_days=3 -> invalid_args, NO grand_total
        s7 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 2, "travel_days": 3, "covered_meal_days": 4, "is_peak_season": False},
            policy,
        )
        self.assertEqual(s7["status"], "invalid_args")
        self.assertTrue(s7.get("reason"))
        self.assertEqual([f["name"] for f in s7["invalid_fields"]], ["covered_meal_days"])
        self.assertNotIn("result", s7)
        self.assertNotIn("grand_total", s7)
        self.assertEqual(s7["claims"], [])
        self.assertEqual(s7["derivations"], [])

        # Scenario 8: Full-width policy edit '１２８ 元／天' -> Chengdu off-peak 2 nights, 3 days, 1 covered
        # hotel_total = 480 * 2 = 960; meal_total = 2 * 128 + 1 * 64 = 320; grand_total = 1280
        fin_doc = self.tmp_dir / "data" / "corpus" / "02-企业差旅与费用报销制度-2026修订版.md"
        txt = fin_doc.read_text(encoding="utf-8").replace("二类城市：**100 元/天**", "二类城市：**１２８ 元／天**")
        fin_doc.write_text(txt, encoding="utf-8")
        fw_policy = extract_live_policy_params(build_corpus_chunks(self.tmp_dir / "data" / "corpus"), strict=True)
        self.assertEqual(fw_policy["travel"]["tiers"]["二类城市"]["meal"], 128)

        s8 = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "employee_level": "普通员工", "nights": 2, "travel_days": 3, "covered_meal_days": 1, "is_peak_season": False},
            fw_policy,
        )
        self.assertEqual(s8["status"], "ok")
        self.assertEqual(s8["result"]["meal_daily_rate"], 128)
        self.assertEqual(s8["result"]["hotel_total"], 960)
        self.assertEqual(s8["result"]["meal_total"], 320)
        self.assertEqual(s8["result"]["grand_total"], 1280)

    def test_invalid_args_surfaces_cleanly_through_agent_and_api(self) -> None:
        """Ensure invalid_args never throws an exception in extractive synthesis, Agent, or FastAPI."""
        app = create_app(root_dir=self.tmp_dir, use_lexical_stub=True)
        client = TestClient(app)

        # Case A: Clarify continuation where user enters contradictory covered_meal_days=4 for 3-day trip
        resp = client.post(
            "/api/query",
            json={
                "query": "普通员工 8 月去成都出差 3 天住 2 晚，住宿和伙食能报多少？",
                "pipeline_mode": "v3_agent_rerank",
                "clarify_overrides": {"covered_meal_days": 4},
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["decision"], "clarify")
        self.assertTrue(any(t.get("status") == "invalid_args" for t in data["tool_outputs"]))
        self.assertEqual([f["name"] for f in data["clarify_fields"]], ["covered_meal_days"])
        self.assertIn("不能大于实际出差自然日", data["answer"])
        self.assertNotIn("合计报销上限", data["answer"])

        # Case B: Direct single-turn query with contradictory meal days
        resp_single = client.post(
            "/api/query",
            json={
                "query": "普通员工 8 月去成都出差 3 天住 2 晚，统一用餐 4 天，住宿和伙食能报多少？",
                "pipeline_mode": "v3_agent_rerank",
            },
        )
        self.assertEqual(resp_single.status_code, 200)
        data_single = resp_single.json()
        self.assertEqual(data_single["decision"], "clarify")
        self.assertTrue(any(t.get("status") == "invalid_args" for t in data_single["tool_outputs"]))
        self.assertEqual([f["name"] for f in data_single["clarify_fields"]], ["covered_meal_days"])

        # Also verify build_extractive_result handles invalid_args directly without errors
        rt = build_runtime(root_dir=self.tmp_dir, use_lexical_stub=True)
        hits, _ = rt["retriever_hier"].search("成都 出差 伙食", mode="v3_hybrid_rerank", top_k=3)
        bad_tool = execute_registered_tool(
            "calc_travel_reimbursement",
            {"destination": "成都", "nights": 2, "travel_days": 3, "covered_meal_days": 4},
            rt["live_policy"],
        )
        ext = build_extractive_result("成都出差 3 天 4 天统一用餐", hits, [bad_tool])
        self.assertEqual(ext.decision, "clarify")
        self.assertEqual([f["name"] for f in ext.clarify_fields], ["covered_meal_days"])

    # ------------------------------------------------------------------
    # 3. extract_live_policy_params: NFKC, parse_warnings & strict=True
    # ------------------------------------------------------------------
    def test_extract_live_policy_params_nfkc_warnings_and_strict_mode(self) -> None:
        # 3a) Full-width digits, slashes, percents, commas, colons parse identically to ASCII
        fin_doc = self.tmp_dir / "data" / "corpus" / "02-企业差旅与费用报销制度-2026修订版.md"
        txt = fin_doc.read_text(encoding="utf-8")
        txt = txt.replace("一类城市：**120 元/天**", "一类城市：**１３５ 元／天**")
        txt = txt.replace("二类城市：**100 元/天**", "二类城市：**１２８ 元／天**")
        txt = txt.replace("允许上浮 **15%**", "允许上浮 **１８％**")
        txt = txt.replace("上限 **200 元**", "上限 **２５０ 元**")
        fin_doc.write_text(txt, encoding="utf-8")

        chunks = build_corpus_chunks(self.tmp_dir / "data" / "corpus")
        pol = extract_live_policy_params(chunks, strict=True)
        self.assertEqual(pol["parse_warnings"], [])
        self.assertEqual(pol["travel"]["tiers"]["一类城市"]["meal"], 135)
        self.assertEqual(pol["travel"]["tiers"]["二类城市"]["meal"], 128)
        self.assertAlmostEqual(pol["travel"]["peak_uplift_ratio"], 0.18, places=4)
        self.assertEqual(pol["travel"]["taxi_daily_cap"], 250)

        # Also test full-width commas & pipes in synthetic verified chunks
        fw_chunk = ChunkRecord(
            chunk_id="fw-01",
            doc_name="fw_price.md",
            doc_code="DOC-FW",
            section_path="fw",
            page=1,
            content=(
                "｜一类城市｜北京｜７００｜１，０００｜\n"
                "｜二类城市｜成都｜５００｜７５０｜\n"
                "｜三类城市｜贵阳｜３６０｜５４０｜\n"
                "一类城市：１３０ 元／天\n二类城市：１１０ 元／天\n三类城市：９０ 元／天\n"
                "允许上浮 ２０％\n单日无特殊客户陪同上限 ２２０ 元\n"
                "｜标准 SaaS 版｜２６，０００ 元／年｜１２ QPS｜免实施费｜\n"
                "｜企业专享版｜１３０，０００ 元／年｜６０ QPS｜３５，０００ 元／次｜\n"
                "｜私有化旗舰版｜４００，０００ 元／年｜２２０ QPS｜９０，０００ 元／次｜\n"
                "｜专属 QPS 弹性扩容｜每增 10 QPS｜１６，０００ 元／年｜\n"
                "｜定制 MCP 业务连接器开发｜每个接口｜１４，０００ 元／次｜\n"
                "连续签约 ２ 年可享软件费 ９．２ 折\n"
                "连续签约 ３ 年及以上可享软件费 ８．２ 折，并免费赠送 １ 个定制 MCP 业务连接器名额\n"
            ),
            parent_id="p-fw-01",
            parent_content="",
            strategy="hierarchical_parent_child",
        )
        pol_fw = extract_live_policy_params([fw_chunk], strict=True)
        self.assertEqual(pol_fw["parse_warnings"], [])
        self.assertEqual(pol_fw["travel"]["tiers"]["一类城市"]["director"], 1000)
        self.assertEqual(pol_fw["pricing"]["企业专享版"]["annual"], 130000)
        self.assertEqual(pol_fw["pricing"]["企业专享版"]["qps"], 60)
        self.assertEqual(pol_fw["pricing"]["mcp_connector_price"], 14000)
        self.assertAlmostEqual(pol_fw["pricing"]["discount_3y"], 0.82, places=4)

        # 3b) Missing fields populate parse_warnings when strict=False, and raise ValueError when strict=True
        only_travel = [c for c in chunks if c.doc_code == "DOC-FIN-002"]
        partial_pol = extract_live_policy_params(only_travel, strict=False)
        warns = partial_pol["parse_warnings"]
        warn_fields = {w["field"] for w in warns}
        self.assertGreaterEqual(len(warns), 10)
        self.assertIn("pricing.企业专享版.annual", warn_fields)
        self.assertIn("pricing.mcp_connector_price", warn_fields)
        self.assertIn("pricing.discount_3y", warn_fields)
        for w in warns:
            self.assertIn("field", w)
            self.assertIn("reason", w)
            self.assertIn("fallback_value", w)

        with self.assertRaises(ValueError) as ctx:
            extract_live_policy_params(only_travel, strict=True)
        err_msg = str(ctx.exception)
        self.assertIn("pricing.企业专享版.annual", err_msg)
        self.assertIn("pricing.mcp_connector_price", err_msg)
        self.assertIn("pricing.discount_3y", err_msg)

    # ------------------------------------------------------------------
    # 4. Narrative numeric boundaries, risk flags & tri-state verdict
    # ------------------------------------------------------------------
    def test_narrative_numeric_boundaries_and_discount_equivalence(self) -> None:
        hit = _make_synthetic_hit(
            "narr-01",
            "企业专享版年度软件费为 120000 元/年，实施交付费为 30,000 元/次。\n"
            "连续签约 3 年及以上可享软件费 8.5 折优惠，连续签约 2 年可享软件费 9 折优惠。",
        )

        # Substring 12000 MUST NOT match 120000; 3000 MUST NOT match 30,000
        bad_12k = audit_claims_and_derivations(
            [{"subject": "企业专享版", "predicate": "年度软件费", "value": 12000, "unit": "CNY/year", "chunk_id": "narr-01"}],
            [],
            [hit],
        )
        self.assertEqual(bad_12k["verdict"], "block")
        self.assertEqual(bad_12k["claims"][0]["failure_code"], "numeric_boundary_mismatch")

        bad_3k = audit_claims_and_derivations(
            [{"subject": "企业专享版", "predicate": "实施交付费", "value": 3000, "unit": "CNY/once", "chunk_id": "narr-01"}],
            [],
            [hit],
        )
        self.assertEqual(bad_3k["verdict"], "block")
        self.assertEqual(bad_3k["claims"][0]["failure_code"], "numeric_boundary_mismatch")

        # Exact 120000 & discount equivalence 0.85 <-> 8.5折 and 0.9 <-> 9折 MUST PASS
        good_res = audit_claims_and_derivations(
            [
                {"subject": "企业专享版", "predicate": "年度软件费", "value": 120000, "unit": "CNY/year", "chunk_id": "narr-01"},
                {"subject": "企业专享版", "predicate": "三年续约折扣", "value": 0.85, "unit": "percent", "chunk_id": "narr-01"},
                {"subject": "企业专享版", "predicate": "两年续约折扣", "value": 0.9, "unit": "percent", "chunk_id": "narr-01"},
            ],
            [],
            [hit],
        )
        self.assertTrue(good_res["all_passed"], good_res)
        self.assertEqual(good_res["verdict"], "pass")
        self.assertEqual(good_res["review_items"], [])
        self.assertEqual(good_res["failed_items"], [])

    def test_tri_state_risk_flags_threshold_negation_and_condition_omitted(self) -> None:
        # 4a) Threshold mismatch: opposite direction (>= vs <=) -> fail / block
        hit_sla = _make_synthetic_hit(
            "risk-sla",
            "P1 致命故障首次响应时限不超过 15 分钟。\n"
            "高可用集群版支持双活主备容灾，MTTR 小于 180 秒。",
        )
        opp_thresh = audit_claims_and_derivations(
            [{
                "subject": "P1",
                "predicate": "首次响应时限",
                "value": 15,
                "unit": "minutes",
                "statement": "P1 致命故障首次响应时限至少 15 分钟",
                "chunk_id": "risk-sla",
            }],
            [],
            [hit_sla],
        )
        self.assertEqual(opp_thresh["verdict"], "block")
        self.assertEqual(opp_thresh["claims"][0]["status"], "fail")
        self.assertEqual(opp_thresh["claims"][0]["failure_code"], "threshold_mismatch")
        self.assertTrue(any(f["code"] == "threshold_mismatch" for f in opp_thresh["claims"][0]["risk_flags"]))

        # 4b) Threshold mismatch: strict vs inclusive (< vs <=) -> needs_review
        strict_thresh = audit_claims_and_derivations(
            [{
                "subject": "高可用集群版",
                "predicate": "MTTR",
                "value": 180,
                "unit": "seconds",
                "statement": "高可用集群版 MTTR <= 180 秒",
                "chunk_id": "risk-sla",
            }],
            [],
            [hit_sla],
        )
        self.assertEqual(strict_thresh["verdict"], "needs_review")
        self.assertEqual(strict_thresh["claims"][0]["status"], "needs_review")
        self.assertEqual(strict_thresh["failed_items"], [])
        self.assertEqual(len(strict_thresh["review_items"]), 1)
        self.assertTrue(any(f["code"] == "threshold_mismatch" for f in strict_thresh["claims"][0]["risk_flags"]))

        # 4c) Negation mismatch (polarity flip) -> fail / block
        hit_pol = _make_synthetic_hit(
            "risk-pol",
            "同城出差原则：员工在常驻办公城市不享受住宿补贴。\n"
            "标准 SaaS 版支持 7 天试退。\n"
            "连续签约 2 年可享软件费 9 折优惠（仅限年度软件费，实施交付费与定制开发费不参与折扣）。",
        )
        neg_flip_1 = audit_claims_and_derivations(
            [{
                "subject": "同城出差",
                "predicate": "住宿补贴",
                "value": "享受住宿补贴",
                "statement": "同城出差享受住宿补贴",
                "chunk_id": "risk-pol",
            }],
            [],
            [hit_pol],
        )
        self.assertEqual(neg_flip_1["verdict"], "block")
        self.assertEqual(neg_flip_1["claims"][0]["failure_code"], "negation_mismatch")

        neg_flip_2 = audit_claims_and_derivations(
            [{
                "subject": "标准 SaaS 版",
                "predicate": "试退政策",
                "value": 7,
                "unit": "days",
                "statement": "标准 SaaS 版不支持 7 天试退",
                "chunk_id": "risk-pol",
            }],
            [],
            [hit_pol],
        )
        self.assertEqual(neg_flip_2["verdict"], "block")
        self.assertEqual(neg_flip_2["claims"][0]["failure_code"], "negation_mismatch")

        neg_flip_3 = audit_claims_and_derivations(
            [{
                "subject": "实施交付费",
                "predicate": "续约折扣",
                "value": 0.9,
                "unit": "percent",
                "statement": "连续签约 2 年时实施交付费参与 9 折优惠",
                "chunk_id": "risk-pol",
            }],
            [],
            [hit_pol],
        )
        self.assertEqual(neg_flip_3["verdict"], "block")
        self.assertEqual(neg_flip_3["claims"][0]["failure_code"], "negation_mismatch")

        # 4d) Condition omitted (statement drops 仅限 / 除外 / 除非 / 前提) -> needs_review
        hit_cond = _make_synthetic_hit(
            "risk-cond",
            "专属 QPS 弹性扩容单价 15,000 元/年，仅限企业专享版按年加购。\n"
            "单月限额 500 元，前提是经主管书面立项审批。\n"
            "严禁报销超额行李托运费（随身携带演示设备除外）。",
        )
        omitted_only = audit_claims_and_derivations(
            [{
                "subject": "专属 QPS 弹性扩容",
                "predicate": "单价",
                "value": 15000,
                "unit": "CNY/year",
                "statement": "专属 QPS 弹性扩容单价为 15,000 元/年",
                "chunk_id": "risk-cond",
            }],
            [],
            [hit_cond],
        )
        self.assertEqual(omitted_only["verdict"], "needs_review")
        self.assertEqual(omitted_only["claims"][0]["status"], "needs_review")
        self.assertEqual(omitted_only["failed_items"], [])
        self.assertEqual(len(omitted_only["review_items"]), 1)
        self.assertTrue(any(f["code"] == "condition_omitted" for f in omitted_only["claims"][0]["risk_flags"]))

        # Keeping the qualifier passes cleanly!
        preserved_only = audit_claims_and_derivations(
            [{
                "subject": "专属 QPS 弹性扩容",
                "predicate": "单价",
                "value": 15000,
                "unit": "CNY/year",
                "statement": "专属 QPS 弹性扩容单价为 15,000 元/年，仅限企业专享版按年加购",
                "chunk_id": "risk-cond",
            }],
            [],
            [hit_cond],
        )
        self.assertEqual(preserved_only["verdict"], "pass")
        self.assertTrue(preserved_only["all_passed"])
        self.assertEqual(preserved_only["claims"][0]["risk_flags"], [])

        # Structured claim WITHOUT statement does NOT falsely trigger condition_omitted (backward compat)
        no_stmt = audit_claims_and_derivations(
            [{
                "subject": "专属 QPS 弹性扩容",
                "predicate": "单价",
                "value": 15000,
                "unit": "CNY/year",
                "chunk_id": "risk-cond",
            }],
            [],
            [hit_cond],
        )
        self.assertEqual(no_stmt["verdict"], "pass")
        self.assertTrue(no_stmt["all_passed"])

        # Dropping 前提 -> needs_review
        omitted_pre = audit_claims_and_derivations(
            [{
                "subject": "API 充值",
                "predicate": "单月限额",
                "value": 500,
                "unit": "CNY",
                "quote": "单月限额 500 元",
                "chunk_id": "risk-cond",
            }],
            [],
            [hit_cond],
        )
        self.assertEqual(omitted_pre["verdict"], "needs_review")
        self.assertTrue(any(f["code"] == "condition_omitted" for f in omitted_pre["claims"][0]["risk_flags"]))

        # 4e) Verdict precedence: needs_review + fail -> block
        mixed_block = audit_claims_and_derivations(
            [
                {
                    "subject": "专属 QPS 弹性扩容",
                    "predicate": "单价",
                    "value": 15000,
                    "unit": "CNY/year",
                    "statement": "专属 QPS 弹性扩容单价为 15,000 元/年",
                    "chunk_id": "risk-cond",
                },
                {
                    "subject": "专属 QPS 弹性扩容",
                    "predicate": "单价",
                    "value": 1500,
                    "unit": "CNY/year",
                    "chunk_id": "risk-cond",
                },
            ],
            [],
            [hit_cond],
        )
        self.assertEqual(mixed_block["verdict"], "block")
        self.assertEqual(len(mixed_block["review_items"]), 1)
        self.assertEqual(len(mixed_block["failed_items"]), 1)
        self.assertFalse(mixed_block["all_passed"])


if __name__ == "__main__":
    unittest.main()
