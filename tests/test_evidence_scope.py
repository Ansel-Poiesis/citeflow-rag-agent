"""Direct tests of evidence scope and rate boundaries without benchmark labels."""
from types import SimpleNamespace
from unittest import TestCase

from citeflow.agent import decompose_query_clean
from citeflow.guardrails import should_abstain_from_evidence
from citeflow.llm_client import _pick_relevant_lines


class EvidenceScopeTests(TestCase):
    def gate(self, query, *texts):
        hits = [SimpleNamespace(context_text=t, rerank_score=0.97) for t in texts]
        return should_abstain_from_evidence(query, hits)[0]

    def test_release_scope(self):
        for query in ("v4.9 可用吗", "4.9 版本的年费", "版本号 4.9 支持吗"):
            with self.subTest(query=query):
                self.assertTrue(self.gate(query, "本手册 v4.90"))
                self.assertFalse(self.gate(query, "产品 v4.8", "版本号 4.9 已发布"))

    def test_requested_device(self):
        self.assertTrue(self.gate("GPU A600 支持吗", "支持 A6000"))
        self.assertTrue(self.gate("910B 芯片兼容吗", "仅有 H20"))
        self.assertFalse(self.gate("GPU A600 支持吗", "支持 a600"))
        self.assertFalse(self.gate("GPU 显存要求多少", "GPU 方案"))
        self.assertFalse(self.gate("私有化部署 GPU 显存 128G 够不够用？", "GPU 推荐配置 80GB"))
        self.assertFalse(self.gate("GPU 硬件型号支持 fp16 精度吗？", "GPU 硬件配置支持混合精度"))

    def test_distinct_units(self):
        self.assertTrue(self.gate("上传图片最大像素", "服务限额 10 × 200 次"))
        self.assertFalse(self.gate("上传图片最大像素", "分辨率 2048 × 1024"))
        self.assertFalse(self.gate("扩容到 71 QPS", "扩容按包收取"))

    def test_compound_retrieval_expands_with_column_names(self):
        parts = decompose_query_clean("企业专享版的年度软件费是多少？连续使用时如何认定服务可用性？")
        self.assertTrue(any("版本形态" in p and "实施交付费" in p for p in parts))
        self.assertFalse(any("元" in p or "%" in p for p in parts))

    def test_compensation_bounds_read_from_evidence(self):
        text = ("可用性低于 99.4% 但不低于 98.1%：抵扣 7%\n"
                "可用性低于 98.1% 但不低于 90%：抵扣 18%\n"
                "可用性低于 90%：抵扣 27%")
        for rate, row in [("99.4", None), ("98.1", 0), ("98.09", 1), ("90", 1), ("89.99", 2)]:
            with self.subTest(rate=rate):
                picked = _pick_relevant_lines(f"可用性为 {rate}%，如何抵扣？", text)
                self.assertEqual(picked, [text.splitlines()[row]] if row is not None else [])

    def test_overlapping_intervals_do_not_decide(self):
        text = "可用性低于 98%：补偿 5%\n可用性低于 97%：补偿 8%"
        self.assertEqual(_pick_relevant_lines("可用性为 96% 的补偿", text), [])

    def test_compliant_rate_keeps_commitment_prose_without_penalty_bands(self):
        mixed = (
            "月度服务可用性承诺：企业专享版不低于 99.9%，达标无需赔付。\n"
            "可用性低于 99.9% 但不低于 99.5%：抵扣月费 10%\n"
            "可用性低于 99.5%：抵扣月费 25%"
        )
        picked = _pick_relevant_lines("月度可用性达到 99.9% 会赔付吗？", mixed)
        self.assertEqual(picked, ["月度服务可用性承诺：企业专享版不低于 99.9%，达标无需赔付。"])
