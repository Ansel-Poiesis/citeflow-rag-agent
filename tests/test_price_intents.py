"""Offline pricing intent checks, independent of the original evaluation prompts."""

from unittest import TestCase

from citeflow.policy_tools import plan_deterministic_tool_calls


class PriceIntentTests(TestCase):
    def args(self, query, **kwargs):
        [(_, args)] = plan_deterministic_tool_calls(query, **kwargs)
        return args

    def test_non_purchase_questions_do_not_request_contract_information(self):
        for query in (
            "云枢西部交付中心在成都哪里？日常办公时间和作息是怎么安排的？",
            "这个项目具体由哪个小组实施？",
            "MCP 工具触发审批超过多少金额需要复核？",
            "企业专享版的默认并发 QPS 是多少？",
            "私有化旗舰版的实施交付费是多少？",
        ):
            with self.subTest(query=query):
                self.assertEqual(plan_deterministic_tool_calls(query), [])

    def test_relative_goals_use_the_selected_policy_only(self):
        policy = {"pricing": {"企业专享版": {"qps": 87}}}
        query = "企业版在自带额度上再加 19 QPS，扩容年费多少？"
        self.assertIsNone(self.args(query)["target_qps"])
        self.assertEqual(self.args(query, live_policy=policy)["target_qps"], 106)
        self.assertEqual(self.args("企业版的基础 QPS 翻一倍", live_policy=policy)["target_qps"], 174)
        self.assertIsNone(self.args("企业版新增 19 QPS", live_policy=policy)["target_qps"])

    def test_request_rates_peak_sums_and_margins(self):
        for query, expected in (
            ("企业版扩容到每秒一百四十次调用", 140),
            ("企业版业务峰值 75 QPS，预留 12 QPS，算扩容价", 87),
            ("企业版两个峰值 71 QPS 和 18 QPS，按峰值之和扩容", 89),
            ("企业版每分钟 7,800 次请求，均匀分到每秒，QPS 扩容年费？", 130),
            ("企业版每分钟 7,800 次请求，各秒不均匀，QPS 扩容年费？", None),
            ("企业版峰值 75 QPS，预留一些余量，算扩容价", None),
            ("企业版目标 100 名坐席，QPS 扩容怎么买？", None),
            ("企业版的峰值 61 或 72 QPS，分别报价", None),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.args(query)["target_qps"], expected)

    def test_whole_years_and_gross_connector_demand(self):
        args = self.args("企业版连签 48 个月，四年的软件费加一次交付和三个白名单内的 MCP 接口合计多少？")
        self.assertEqual(args["contract_years"], 4)
        self.assertEqual(args["custom_mcp_connectors"], 3)
        self.assertTrue(args["include_implementation"])
        args = self.args("私有化旗舰版签两年，不计现场实施，三套系统每套定制两个 MCP 接口多少钱？")
        self.assertEqual(args["custom_mcp_connectors"], 6)
        self.assertFalse(args["include_implementation"])
        args = self.args("企业版连签五年，HR、CRM 和 ERP 各需要两个 MCP 接口，报价？")
        self.assertEqual(args["custom_mcp_connectors"], 6)
        self.assertIsNone(self.args("企业版签 18 个月，含一次交付，合同总价？")["contract_years"])
        self.assertIsNone(self.args("企业版签两年，MCP 接口数量待确认，算软件加实施总价")["custom_mcp_connectors"])

    def test_mount_is_separate_from_development(self):
        development = self.args("标准版签两年，定制两个 MCP 接口，合同报价？")
        self.assertNotIn("require_mcp_mount", development)
        mount = self.args("企业版签两年，定制并挂载 2 个不在白名单的 MCP 接口，合同总价？")
        self.assertTrue(mount["require_mcp_mount"])
        self.assertFalse(mount["mcp_whitelisted"])

    def test_revised_capacity_and_pack_size(self):
        for query in (
            "企业版此前估计 85 QPS，现在改成 103 QPS，扩容年费多少？",
            "企业版从 50 QPS 提到 103 QPS，按每 10 QPS 一包加购",
        ):
            self.assertEqual(self.args(query)["target_qps"], 103)
        self.assertIsNone(self.args("企业版每 10 QPS 一包，扩容要买几包？")["target_qps"])

    def test_subscription_as_context_or_as_an_order(self):
        for context in ("已购基础订阅", "只算扩容，不重算基础订阅", "基础订阅剔除"):
            args = self.args(f"企业版{context}，扩容到 84 QPS，年费多少？")
            self.assertEqual(args, {"edition": "企业专享版", "target_qps": 84})
        plans = plan_deterministic_tool_calls("企业版签两年，基础订阅和扩容到 84 QPS 的费用分别是多少？")
        self.assertEqual(dict(plans)["calc_multiyear_mcp_quote"]["contract_years"], 2)
        self.assertEqual(dict(plans)["calc_qps_expansion"]["target_qps"], 84)

    def test_no_connector_demand_is_distinct_from_no_existing_connectors(self):
        for phrase in ("无须定制 MCP 接口", "没有定制 MCP 连接器需求", "MCP 接口没有定制需求"):
            args = self.args(f"企业版签四年，含实施，{phrase}，报个合同总价")
            self.assertEqual(args["custom_mcp_connectors"], 0)
        args = self.args("企业版签四年，目前没有 MCP 接口，需要定制 2 个 MCP 接口，求总价")
        self.assertEqual(args["custom_mcp_connectors"], 2)
