"""Extraction chooses among the authorized candidates without changing the retriever."""

import unittest

from citeflow.ingest import ChunkRecord
from citeflow.llm_client import build_extractive_result
from citeflow.retriever import RetrievedHit


def hit(code, text, section="条款"):
    chunk = ChunkRecord(
        chunk_id=code, doc_name=code + ".md", doc_code=code, section_path=section,
        page=None, content=text, parent_id=code, parent_content=text, strategy="hierarchical_parent_child",
    )
    return RetrievedHit(chunk, 1, 0.6, 0.6, 1, 0.6, 1, 0.6, None, text)


class ExtractiveCoverageTest(unittest.TestCase):
    def check_quotes(self, result, candidates):
        texts = {h.chunk.chunk_id: h.context_text for h in candidates}
        self.assertLessEqual(len(result.citations), 3)
        for item in result.citations:
            self.assertTrue(item["quote"])
            self.assertIn(item["quote"], texts[item["chunk_id"]])

    def test_prices_after_similar_plan_names_and_sla(self):
        hits = [
            hit("sla", "共享版和独立版的可用性承诺为 99%。"),
            hit("trial", "共享版和独立版都可试用七日。"),
            hit("training", "共享版和独立版均可参加培训。"),
            hit("prices", "| 版本 | 季度许可费 |\n| --- | --- |\n| 共享版 | 360 元 |\n| 独立版 | 780 元 |\n| 试验版 | 950 元 |"),
        ]
        result = build_extractive_result("共享版和独立版的季度许可费各是多少？", hits, [])
        self.check_quotes(result, hits)
        self.assertIn("季度许可费", result.answer)
        self.assertIn("360 元", result.citations[0]["quote"])
        self.assertIn("780 元", result.citations[0]["quote"])
        self.assertIn("360 元", result.answer)
        self.assertIn("780 元", result.answer)
        self.assertNotIn("950 元", result.answer)
        self.assertNotIn("99%", result.answer)
        self.assertEqual([c["chunk_id"] for c in result.citations], ["prices"])

    def test_complementary_clause_from_last_candidate(self):
        hits = [hit(str(i), "仓库卸货的预约时间为周三上午。") for i in range(4)]
        hits.append(hit("dock", "冷藏车靠台前必须完成消毒。"))
        result = build_extractive_result("仓库卸货的预约时间？冷藏车靠台前必须做什么？", hits, [])
        self.check_quotes(result, hits)
        self.assertIn("周三上午", result.answer)
        self.assertIn("完成消毒", result.answer)
        self.assertEqual(len(result.citations), 2)
        self.assertEqual(hits[-1].chunk.chunk_id, "dock")

    def test_tool_source_prioritized_without_quoting_the_tool(self):
        hits = [hit(str(i), "网约车报销上限按市内规定执行。") for i in range(4)]
        hits.append(hit("policy", "常规住宿单日上限 600 元。\n市内网约车单日上限 250 元。"))
        tools = [{
            "status": "ok", "source_doc": "policy", "summary": "这句只有工具才会返回。",
            "claims": [{"subject": "市内网约车", "value": 250}],
        }]
        result = build_extractive_result("网约车报销上限？", hits, tools)
        self.check_quotes(result, hits)
        self.assertIn("250 元", result.citations[0]["quote"])
        self.assertNotIn("只有工具", result.citations[0]["quote"])

    def test_section_title_disambiguates_a_short_clause(self):
        hits = [hit("tickets", "夜间巡检不参与工单响应计时。", "工单响应")]
        hits += [hit("procedure", "[夜间巡检]\n须由两名值班员共同签字。", "现场手册 > 夜间巡检")]
        result = build_extractive_result("夜间巡检有哪些规定？", hits, [])
        self.check_quotes(result, hits)
        self.assertIn("共同签字", result.answer)

    def test_unrelated_template_and_bare_heading_are_not_evidence(self):
        hits = [hit("notice", "节日值班表已更新。"), hit("empty", "[节日津贴]","节日津贴")]
        result = build_extractive_result("驻场餐补能领多少？", hits, [])
        self.assertEqual(result.citations, [])
        self.assertNotIn("值班表", result.answer)

    def test_fixed_window_control_preserves_its_original_order(self):
        hits = [hit(str(i), "这段固定窗口没有结构标记，供独立基线比对。") for i in range(4)]
        for h in hits:
            h.chunk.strategy = "fixed_naive"
        result = build_extractive_result("固定窗口", hits, [])
        self.assertEqual([c["chunk_id"] for c in result.citations], ["0", "1", "2"])


if __name__ == "__main__":
    unittest.main()
