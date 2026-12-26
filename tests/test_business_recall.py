"""Exercise actual parent-child retrieval without a server, persisted traces or API calls."""
import unittest
from pathlib import Path

from citeflow.agent import CiteFlowAgent, decompose_query_clean
from citeflow.embedder import LocalNeuralModels
from citeflow.evidence_security import RequestSecurityContext
from citeflow.ingest import build_corpus_chunks, extract_live_policy_params
from citeflow.llm_client import DualTrackLLMClient
from citeflow.retriever import HybridRetriever


class BusinessRecallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        chunks = build_corpus_chunks(Path(__file__).resolve().parents[1] / "data" / "corpus")
        retriever = HybridRetriever(chunks, LocalNeuralModels(use_lexical_stub=True))
        cls.agent = CiteFlowAgent(retriever, retriever, extract_live_policy_params(chunks), DualTrackLLMClient())

    def test_long_requests_retrieve_separate_rules(self):
        requests = [
            ("我们刚把下季度的现场安排敲定。团队的同事会分别出发。"
             "总监跨城出差三天住两晚，旺季有比价图。房费和餐补分别如何核定？",
             ("代表城市", "伙食补助定额", "旺季浮动条款")),
            ("采购让我重新整理费用明细。销售让先把自备硬件排除。"
             "企业专享版连签几年能有折扣？一次实施和定制 MCP 连接器怎么算？",
             ("年度软件费", "阶梯优惠", "业务连接器开发")),
            ("月底要把新增的预算提交给部门负责人。我们暂时没有计划升级版本。"
             "企业专享版提高峰值到 87 qps，按年加购几包，费用多少？",
             ("含并发", "弹性扩容")),
        ]
        for query, clauses in requests:
            with self.subTest(query=query):
                hops = decompose_query_clean(query)
                self.assertEqual(hops[0], query)
                self.assertLessEqual(len(hops), 4)
                self.assertEqual(len(hops), len(set(hops)))
                self.assertNotRegex(" ".join(hops[1:]), r"\d|%")
                result = self.agent.run(query)
                self.assertGreaterEqual(result.top_score, self.agent.fallback_threshold)
                context = "\n".join(h["context_text"] for h in result.hits)
                for clause in clauses:
                    self.assertIn(clause, context)

    def test_colloquial_words_alone_do_not_trigger_price_or_travel_rules(self):
        for query in (
            "周末加班的餐补怎么核算？",
            "MCP 接口签名校验失败怎么办？",
            "如何记录 qps 波动？",
            "周末网约车打折吗？",
            "推荐一家住宿好的民宿",
            "食堂伙食怎么样",
            "公司签约了新大楼吗？",
        ):
            with self.subTest(query=query):
                self.assertEqual(decompose_query_clean(query), [query])

    def test_contract_total_needs_base_rate_even_without_explicit_subscription_terms(self):
        for term in ("续约", "连签"):
            query = f"采购准备给企业专享版{term}两年，预算要把实施也算进去，折后合计多少？"
            with self.subTest(term=term):
                hops = decompose_query_clean(query)
                self.assertTrue(any("年度软件费" in h and "实施交付费" in h for h in hops))
                result = self.agent.run(query)
                self.assertTrue(any(
                    "版本形态" in h["context_text"] and "年度软件费" in h["context_text"]
                    for h in result.hits
                ))
                self.assertEqual(result.claim_audit["verdict"], "pass")

    def test_expansions_cannot_cross_tenant_boundary(self):
        result = self.agent.run("出差的住宿与餐补如何报销？", security_ctx=RequestSecurityContext(tenant_id="other"))
        self.assertEqual(result.decision, "abstain")
        self.assertEqual(result.hits, [])
        self.assertEqual(result.tool_outputs, [])

