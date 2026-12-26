"""User quantities and conditional rate eligibility, using only the sample corpus."""

from pathlib import Path
from unittest import TestCase

from citeflow.ingest import build_corpus_chunks, extract_live_policy_params
from citeflow.policy_tools import execute_registered_tool, plan_deterministic_tool_calls


class PolicyConditions(TestCase):
    @classmethod
    def setUpClass(cls):
        chunks = build_corpus_chunks(Path(__file__).resolve().parents[1] / "data" / "corpus")
        cls.policy = extract_live_policy_params(chunks, strict=True)

    def ask(self, query, **fields):
        [(name, args)] = plan_deterministic_tool_calls(query, fields)
        return execute_registered_tool(name, args, self.policy)

    def test_city_grade_is_redundant_only_when_confirmed_by_the_active_policy(self):
        for tier, city in (("二类城市", "成都"), ("一类城市", None)):
            with self.subTest(tier=tier):
                [(name, args)] = plan_deterministic_tool_calls(
                    f"从武汉到成都出差3天住2晚，按{tier}报，伙食全程自行用餐。", live_policy=self.policy
                )
                self.assertEqual(args["destination"], city)
                self.assertEqual(args["covered_meal_days"], 0)
                result = execute_registered_tool(name, args, self.policy)
                self.assertEqual(result["status"], "ok" if city else "clarify")

    def test_delta_needs_explicit_start_and_differs_from_final_target(self):
        absolute = self.ask("企业专享版从 50 QPS 扩容到 70 QPS")["result"]
        self.assertEqual(absolute["annual_extra_cny"], 30_000)
        for q in ("从 50 QPS 增加 20", "当前 50 QPS，再加 20 QPS", "从五十 QPS 增加二十 QPS"):
            with self.subTest(query=q):
                self.assertEqual(self.ask("企业版" + q)["result"], absolute)
        self.assertEqual(self.ask("企业版从五十 QPS 增加二十一 QPS")["result"]["packs_needed"], 3)
        self.assertEqual(self.ask("企业版从五十 QPS 增加到七十一 QPS")["result"]["target_qps"], 71)

    def test_pack_size_or_unanchored_delta_never_sets_a_target(self):
        for q in ("新增 20 QPS", "扩容，每包 10 QPS", "当前 50 QPS，每包增加 10 QPS",
                  "当前 50 QPS，增加 20 或增加 30 QPS", "扩容，增加 15 QPS"):
            with self.subTest(query=q):
                out = self.ask("企业版" + q)
                self.assertEqual(out["status"], "clarify")
                self.assertEqual([f["name"] for f in out["missing_fields"]], ["target_qps"])
                self.assertNotIn("result", out)

    def test_paid_taxi_limited_by_actual_and_daily_cap(self):
        for amount, expected in (("二百六十", 200), ("160.50", 160.50), ("0", 0)):
            out = self.ask(f"同城出差无特殊客户陪同，垫付打车费 {amount} 元，能报多少？")
            self.assertEqual(out["result"]["taxi_daily_cap"], 200)
            self.assertEqual(out["result"]["taxi_reimbursable_cap"], expected)
            self.assertIn("电子发票", out["summary"])
            self.assertIn("完整行程单", out["summary"])

    def test_accompanied_taxi_never_reuses_regular_cap(self):
        q = "成都同城出差，有特殊客户陪同，垫付网约车费260元"
        out = self.ask(q)
        self.assertEqual(out["status"], "unsupported")
        self.assertNotIn("result", out)
        self.assertNotIn("200", str(out))
        self.assertEqual(out["claims"], [])

    def test_unconfirmed_taxi_condition_can_be_supplied(self):
        q = "成都同城出差，打车垫付260元，能报多少？"
        out = self.ask(q)
        self.assertEqual(out["missing_fields"][0]["name"], "special_client_accompanied")
        self.assertNotIn("result", out)
        self.assertEqual(self.ask(q, special_client_accompanied=True)["status"], "unsupported")
        self.assertEqual(self.ask(q, special_client_accompanied=False)["result"]["taxi_reimbursable_cap"], 200)

    def test_chinese_quantities_preserve_zero_and_units(self):
        out = self.ask("去成都出差四天三晚，统一用餐一天")
        self.assertEqual(out["result"]["grand_total"], 1_790)
        quote = self.ask("企业专享版签约三年，需要两个MCP连接器，总价多少？")
        self.assertEqual(quote["result"]["grand_total_cny"], 318_000)
        self.assertEqual(self.ask("企业版扩容到负七十 QPS")["status"], "invalid_args")

    def test_meal_days_are_not_trip_days(self):
        r = self.ask("公司负责一天的全天用餐，去成都出差住三晚，其余自理")
        self.assertEqual([f["name"] for f in r["missing_fields"]], ["travel_days"])
        r = self.ask("南京出差四天三晚，公司包几天的全天三餐，其余自理")
        self.assertEqual([f["name"] for f in r["missing_fields"]], ["covered_meal_days"])
        r = self.ask("南京出差四天三晚，周一、周二两天由客户包三餐，其余自己吃")
        self.assertEqual(r["result"]["meal_total"], 300)

    def test_meal_ordinals_and_same_month_itinerary(self):
        r = self.ask("11月8日至11日去重庆参会，酒店三晚，第一天和最后一天公司安排三餐")
        self.assertEqual(r["result"]["travel_days"], 4)
        self.assertEqual(r["result"]["covered_meal_days"], 2)

    def test_actual_lodging_and_allowance_are_separate(self):
        for paid, total in [("450.50", 901), ("500", 960)]:
            r = self.ask(f"去成都出差三天两晚，每晚实付{paid}元，伙食自理")
            self.assertEqual(r["result"]["nightly_hotel_cap"], 480)
            self.assertEqual(r["result"]["hotel_total"], total)
            self.assertEqual(r["result"]["grand_total"], total + 300)

    def test_geographic_eligibility_and_rounding(self):
        r = self.ask("七月去广州出差两天一夜，全程自理")
        self.assertEqual(r["result"]["nightly_hotel_cap"], 748)
        self.assertIn("比价截图", r["summary"])
        self.assertEqual(self.ask("七月到县级行政区出差三天两晚，吃饭自理")["result"]["hotel_total"], 700)
        self.assertEqual(self.ask("赴巴黎出差三晚，餐食自理")["status"], "unsupported")
        self.assertEqual(self.ask("去青岛出差三天两晚，伙食自理")["status"], "clarify")

    def test_no_client_in_both_word_orders(self):
        for phrase in ("未陪同特殊客户", "不陪同特殊客户", "没有特殊客户陪同"):
            r = self.ask(f"同城出差，{phrase}，垫付车费220元")
            self.assertEqual(r["result"]["taxi_reimbursable_cap"], 200)

    def test_destination_accepts_an_explicit_policy_tier_or_city(self):
        query = "跨城出差两天一晚，餐食自理，住宿和餐补多少钱？"
        self.assertEqual(self.ask(query)["missing_fields"][0]["name"], "destination")
        for city, expected in (("一类城市", 650), ("二类城市", 480), ("三类城市", 350), ("成都", 480)):
            with self.subTest(city=city):
                result = self.ask(query, destination=city)["result"]
                self.assertEqual(result["nightly_hotel_cap"], expected)

    def test_peak_rounding_is_disclosed_without_changing_the_amount(self):
        for role, exact, capped in (("实习生", 747.5, 748), ("总监", 1092.5, 1093)):
            q = f"{role}七月去上海出差三天两晚"
            partial = self.ask(q)
            self.assertEqual(partial["confirmed"]["nightly_hotel_cap_unrounded"], exact)
            full = self.ask(q + "，三餐自理")
            self.assertEqual(full["result"]["nightly_hotel_cap_unrounded"], exact)
            self.assertEqual(full["result"]["hotel_total"], capped * 2)
            for output in (partial, full):
                for term in (str(exact), str(capped), "按元四舍五入", "制度未明确", "需复核"):
                    self.assertIn(term, output["summary"])
        for q in ("七月去成都出差三天两晚", "三月去上海出差三天两晚"):
            output = self.ask(q + "，三餐自理")
            self.assertNotIn("nightly_hotel_cap_unrounded", output["result"])
            self.assertNotIn("取整方式", output["summary"])

    def test_comma_decimal_amounts_labels_and_paid_cents_audit(self):
        from citeflow.audit.engine import audit_claims_and_derivations

        taxi = self.ask("同城出差无特殊客户陪同，当日垫付打车费 1,200.50 元，能报多少？")
        self.assertEqual(taxi["status"], "ok")
        self.assertEqual(taxi["result"]["taxi_paid_cny"], 1200.5)
        self.assertEqual(taxi["result"]["taxi_reimbursable_cap"], 200.0)

        hotel = self.ask("去成都出差三天两晚，每晚酒店实付 1,200.50 元，伙食自理")
        self.assertEqual(hotel["status"], "ok")
        self.assertEqual(hotel["result"]["hotel_total"], 960.0)

        bad_hotel = self.ask("去成都出差三天两晚，每晚酒店实付 300.123 元，伙食自理")
        self.assertEqual(bad_hotel["status"], "invalid_args")
        self.assertIn("每晚酒店实付金额（元）", bad_hotel["reason"])
        self.assertNotIn("hotel_paid_per_night_cny", bad_hotel["reason"])

        cents = self.ask("去成都出差四天三晚，每晚酒店实付 300.40 元，伙食自理")
        self.assertEqual(cents["status"], "ok")
        deriv = next(d for d in cents["derivations"] if d["operation"] == "mul" and d["result"] == 901.2)
        self.assertEqual(deriv["label"], "住宿实付可报总额")
        self.assertEqual(audit_claims_and_derivations([], [deriv], [])["verdict"], "pass")
        tampered = {**deriv, "result": 901}
        self.assertEqual(audit_claims_and_derivations([], [tampered], [])["verdict"], "block")
