"""Regression cases derived from the two public sample policies, without any model calls."""

from pathlib import Path
from unittest import TestCase

from citeflow.claim_audit import audit_claims_and_derivations
from citeflow.ingest import build_corpus_chunks, extract_live_policy_params
from citeflow.policy_tools import execute_registered_tool, plan_deterministic_tool_calls


class PolicyBoundaries(TestCase):
    @classmethod
    def setUpClass(cls):
        chunks = build_corpus_chunks(Path(__file__).resolve().parents[1] / "data" / "corpus")
        cls.policy = extract_live_policy_params(chunks, strict=True)

    def run_query(self, query, **overrides):
        [(tool, args)] = plan_deterministic_tool_calls(query, overrides)
        out = execute_registered_tool(tool, args, self.policy)
        if out["status"] == "ok":
            audit = audit_claims_and_derivations([], out["derivations"], [])
            self.assertTrue(audit["all_passed"], audit)
        else:
            self.assertNotIn("result", out)
        return out

    def test_qps_target_not_initial_capacity_or_pack_size(self):
        for target, packs in ((50, 0), (51, 1), (60, 1), (61, 2), (71, 3), (2000, 195)):
            with self.subTest(target=target):
                answer = self.run_query(f"企业专享版的流量从 50 QPS 扩容至 {target}，每包 10 QPS，怎么算？")
                result = answer["result"]
                self.assertEqual(result["target_qps"], target)
                self.assertEqual(result["packs_needed"], packs)
                self.assertEqual(result["annual_extra_cny"], 15_000 * packs)
        self.assertEqual(self.run_query("企业专享版的 QPS 从 ５０ 扩到 １，０００")["result"]["packs_needed"], 95)

    def test_no_default_edition_or_target(self):
        question = "客户当前 50 QPS，需要扩容，每年需要多少费用？"
        missing = self.run_query(question)
        self.assertEqual(missing["status"], "clarify")
        self.assertEqual([f["name"] for f in missing["missing_fields"]], ["edition", "target_qps"])
        self.assertTrue(all(f["suggested"] is None for f in missing["missing_fields"]))
        self.assertEqual(self.run_query(question, edition="标准 SaaS 版", target_qps=60)["status"], "unsupported")
        resumed = self.run_query(question, edition="企业专享版", target_qps=60)["result"]
        self.assertEqual(resumed["annual_extra_cny"], 15_000)
        for bad in ("source_doc", "discount_2y", "标准版还是企业版"):
            self.assertEqual(self.run_query(question, edition=bad, target_qps=60)["status"], "clarify")

    def test_invalid_quantities_are_not_truncated_or_made_positive(self):
        for question, field in (
            ("企业专享版扩容到 -70 QPS", "target_qps"),
            ("企业专享版扩容到 ６０．５ ＱＰＳ", "target_qps"),
            ("企业版扩容到 2001 QPS", "target_qps"),
            ("企业版签约 −2 年，软件费多少", "contract_years"),
            ("企业版签约 1.5 年，软件费多少", "contract_years"),
            ("私有化旗舰版签约 3 年，加购 -2 个 MCP 连接器", "custom_mcp_connectors"),
            ("普通员工去成都出差 3 天住 1.5 晚，无统一用餐", "nights"),
        ):
            with self.subTest(question=question):
                out = self.run_query(question)
                self.assertEqual(out["status"], "invalid_args")
                self.assertEqual([f["name"] for f in out["invalid_fields"]], [field])
        self.assertEqual(self.run_query("企业专享版扩容到 70 QPS", target_qps=True)["status"], "invalid_args")
        corrected = self.run_query("企业版扩容到 -50 QPS", target_qps=61)
        self.assertEqual(corrected["result"]["packs_needed"], 2)

    def test_only_one_quote_even_when_software_and_implementation_both_appear(self):
        for years, software in ((1, 120_000), (2, 216_000), (3, 306_000), (4, 408_000)):
            for include, fee in (("不含", 0), ("包含", 30_000)):
                with self.subTest(years=years, include=include):
                    q = f"企业专享版签约 {years} 年，软件费{include}一次性实施交付费，求报价"
                    result = self.run_query(q)["result"]
                    self.assertEqual(result["software_total_cny"], software)
                    self.assertEqual(result["grand_total_cny"], software + fee)

    def test_connector_quota_is_applied_once(self):
        for text in ("3 个定制 MCP 业务连接器", "定制 MCP 业务连接器 3 个"):
            with self.subTest(text=text):
                q = "私有化旗舰版签约 4 年，含实施费，" + text
                result = self.run_query(q)["result"]
                self.assertEqual(result["requested_mcp"], 3)
                self.assertEqual(result["billable_mcp"], 2)
                self.assertEqual(result["grand_total_cny"], 1_396_000)
        two_year = self.run_query("企业专享版签约 2 年，定制 MCP 连接器 3 个")
        self.assertEqual(two_year["result"]["grand_total_cny"], 252_000)

    def test_quote_clarification_does_not_suggest_paid_options(self):
        q = "签约 3 年，需要定制 MCP 连接器，报价是多少？"
        result = self.run_query(q)
        self.assertEqual([f["name"] for f in result["missing_fields"]], ["edition", "custom_mcp_connectors"])
        self.assertTrue(all(f["suggested"] is None for f in result["missing_fields"]))
        result = self.run_query(q, edition="标准 SaaS 版", custom_mcp_connectors=1)
        self.assertEqual(result["result"]["grand_total_cny"], 61_200)

    def test_destination_and_explicit_off_season(self):
        q = "普通员工从北京到成都出差 3 天住 2 晚，非旺季，无统一用餐"
        self.assertEqual(self.run_query(q)["result"]["grand_total"], 1260)
        q = "公司安排去苏州出差 3 天，住宿及伙食共多少？"
        self.assertEqual(self.run_query(q)["missing_fields"][0]["name"], "nights")
        self.assertEqual(self.run_query(q, nights=2, covered_meal_days=0)["result"]["grand_total"], 1260)

    def test_same_day_does_not_imply_no_meals_or_same_city(self):
        q = "普通员工去成都出差当天返回，伙食补助多少？"
        out = self.run_query(q)
        self.assertEqual(out["confirmed"]["travel_days"], 1)
        self.assertEqual([f["name"] for f in out["missing_fields"]], ["covered_meal_days"])
        self.assertEqual(self.run_query(q, covered_meal_days=0)["result"]["grand_total"], 100)
        out = self.run_query("成都驻地员工同城出差拜访客户当天返回")
        self.assertTrue(out["result"]["is_same_city"])
        self.assertEqual(out["result"]["taxi_daily_cap"], 200)
        self.assertIn("无特殊客户陪同", out["summary"])
        self.assertIn("无特殊客户陪同", out["claims"][1]["predicate"])

    def test_multiple_targets_require_a_choice_before_quoting(self):
        for query, field in (
            ("企业版从 50 QPS 扩容到 70 QPS 或者扩容到 90 QPS，分别报价", "target_qps"),
            ("企业版扩容至 70 或 90 QPS，多少钱", "target_qps"),
            ("企业版签约 2 年和签约 3 年，软件费各是多少", "contract_years"),
            ("企业版签约 2 年或 3 年，报价多少", "contract_years"),
        ):
            with self.subTest(query=query):
                out = self.run_query(query)
                self.assertEqual([f["name"] for f in out["missing_fields"]], [field])
        out = self.run_query("企业版签约 2 年或 3 年，报价多少", contract_years=3)
        self.assertEqual(out["result"]["grand_total_cny"], 306_000)

    def test_connector_exclusion_and_user_stated_gift_are_not_orders(self):
        q = "企业专享版签约 3 年，"
        excluded = self.run_query(q + "不含 MCP 连接器，软件费多少？")
        self.assertEqual(excluded["result"]["requested_mcp"], 0)
        requested = self.run_query(q + "赠送 2 个 MCP 连接器，我实际需要 5 个 MCP 连接器，合计多少？")
        self.assertEqual(requested["result"]["requested_mcp"], 5)
        self.assertEqual(requested["result"]["free_mcp"], 1)
        self.assertEqual(requested["result"]["grand_total_cny"], 354_000)

    def test_home_city_and_travel_origin_do_not_override_the_destination(self):
        trip = "出差 4 天住 3 晚，不是同城，无统一用餐"
        self.assertEqual(self.run_query("从北京出发到成都" + trip)["result"]["grand_total"], 1840)
        unknown = self.run_query("从北京出发去青岛" + trip)
        self.assertEqual([f["name"] for f in unknown["missing_fields"]], ["destination"])
        local = self.run_query("成都驻地员工到园区拜访当天返回，住宿费和市内交通如何报销？")
        self.assertTrue(local["result"]["is_same_city"])
        foreign = self.run_query("从成都去东京出差，住宿标准是多少？")
        self.assertEqual(foreign["status"], "unsupported")
        self.assertEqual(self.run_query("海外差旅的报销标准是什么？")["status"], "unsupported")

    def test_adjusted_policy_rate_and_odd_half_meal_match_display(self):
        travel = self.policy["travel"]
        tiers = travel["tiers"]
        adjusted = {
            "peak_uplift_ratio": 0.125,
            "tiers": tiers | {"二类城市": tiers["二类城市"] | {"meal": 115}},
        }
        out = execute_registered_tool(
            "calc_travel_reimbursement",
            dict(destination="成都", nights=1, travel_days=2, covered_meal_days=1, is_peak_season=True),
            {"travel": travel | adjusted},
        )
        self.assertIn("12.5%", out["summary"])
        self.assertIn("57.5 元", out["summary"])
        self.assertEqual(out["result"]["grand_total"], 713)
        self.assertTrue(audit_claims_and_derivations([], out["derivations"], [])["all_passed"])
