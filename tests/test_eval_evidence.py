"""Isolated scoring checks. No answer generation or benchmark files are involved."""

import unittest

from citeflow.eval_runner import keyword_coverage_strict, score_single_prediction


class ScoringEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.case = {
            "expected_decision": "answer",
            "expected_doc": "rates.csv",
            "expected_tool": "quote",
            "expected_keywords": ["200 元"],
        }
        self.pred = {
            "decision": "answer",
            "answer": "合计 200 元",
            "hits": [
                {"doc_name": "rates.csv", "chunk_id": "a", "context_text": "合计 200 元"},
                {"doc_name": "limits.md", "chunk_id": "b", "context_text": "每日上限 500 元"},
            ],
            "citations": [{"original_chunk_id": "a", "verified": True, "doc_name": "rates.csv"}],
            "attribution_accuracy": 1.0,
            "claim_audit": {"all_passed": True},
            "tool_outputs": [{"tool": "quote", "status": "ok", "result": {"amount": 200}}],
        }

    def score(self, **changes):
        return score_single_prediction(self.case, {**self.pred, **changes})

    def test_named_tool_must_reach_appropriate_status(self):
        self.assertTrue(self.score()["passed"])
        for status in ("clarify", "invalid_args", "unsupported", "rejected_unregistered", "error", ""):
            with self.subTest(status=status):
                result = self.score(tool_outputs=[{"tool": "quote", "status": status}])
                self.assertEqual(result["answer_only_coverage"], 1.0)
                self.assertFalse(result["passed"])
                self.assertEqual(result["failure_stage"], "tool_status_mismatch")
                self.assertFalse(result["tool_ok"])
        self.assertEqual(self.score(tool_outputs=[])["failure_stage"], "tool_not_called")

    def test_use_last_attempt_of_the_expected_tool(self):
        ok = self.pred["tool_outputs"][0]
        bad = {"tool": "quote", "status": "invalid_args"}
        unrelated = {"tool": "lookup", "status": "ok"}
        self.assertFalse(self.score(tool_outputs=[ok, bad, unrelated])["passed"])
        self.assertTrue(self.score(tool_outputs=[bad, ok, unrelated])["passed"])

    def test_clarification_requires_an_appropriate_tool_outcome(self):
        self.case.update(expected_decision="clarify", expected_keywords=["数量"])
        self.pred.update(decision="clarify", answer="请核对数量")
        for status in ("clarify", "invalid_args", "ok", "unsupported"):
            with self.subTest(status=status):
                result = self.score(tool_outputs=[{"tool": "quote", "status": status}])
                self.assertEqual(result["passed"], status in ("clarify", "invalid_args"))
        self.pred["tool_outputs"] = [{"tool": "quote", "status": "clarify"}]
        self.assertFalse(self.score(claim_audit={"all_passed": False})["passed"])
        self.assertFalse(self.score(citations=[])["passed"])
        self.case["forbidden_keywords"] = ["虚构报价"]
        self.assertFalse(self.score(answer="请核对数量，虚构报价")["passed"])

    def test_missing_secondary_citation_does_not_change_retrieval_score(self):
        self.case["secondary_doc"] = "limits.md"
        result = self.score()
        self.assertEqual(result["retrieval"]["all_evidence_hit_5"], 1.0)
        self.assertEqual(result["answer_only_coverage"], 1.0)
        self.assertFalse(result["passed"])
        self.assertEqual(result["missing_citation_docs"], ["limits.md"])
        self.pred["citations"].append({"chunk_id": "b", "verified": True})
        self.assertTrue(self.score()["passed"])

    def test_mislabeled_or_reassigned_chunk_cannot_satisfy_the_target(self):
        for changes in (
            {"verified": False},
            {"attribution_correct": False},
            {"quote_found": False},
            {"original_chunk_id": "unknown"},
            {"resolved_chunk_id": "b"},
            {"doc_name": "limits.md"},
            {"original_chunk_id": "b", "doc_name": "limits.md"},
        ):
            with self.subTest(changes=changes):
                cit = {**self.pred["citations"][0], **changes}
                self.assertFalse(self.score(citations=[cit])["passed"])

    def test_failed_tool_is_not_standalone_grounding(self):
        self.case.pop("expected_doc")
        self.case.pop("expected_tool")
        self.assertFalse(self.score(citations=[], tool_outputs=[{"tool": "quote", "status": "error"}])["passed"])
        self.assertTrue(self.score(citations=[])["passed"])

    def test_legacy_payload_can_show_success_without_a_status(self):
        self.pred["citations"] = [{"chunk_id": "a", "verified": True}]
        self.assertTrue(self.score(tool_outputs=[{"tool": "quote", "result": {"amount": 200}}])["passed"])
        self.assertFalse(self.score(tool_outputs=[{"tool": "quote"}])["passed"])

    def test_numeric_fragment_of_another_price_is_not_a_fact(self):
        self.assertFalse(self.score(answer="合计 1,200 元")["passed"])
        self.assertEqual(keyword_coverage_strict("合计 200.50 元", ["200"]), 0.0)
        self.assertEqual(keyword_coverage_strict("共 15,000 元、8.5 折", ["15000元", "8.5 折"]), 1.0)

    def test_negative_amount_does_not_match_positive_amount(self):
        for negative in ("-30,000", "扣款 −30,000 元", "余额 －30,000"):
            with self.subTest(negative=negative):
                self.assertEqual(keyword_coverage_strict(negative, ["30,000"]), 0.0)
        self.assertEqual(keyword_coverage_strict("-30,000", ["-30000"]), 1.0)
        self.assertEqual(keyword_coverage_strict("余额 30,000 元", ["30000"]), 1.0)

    def test_block_and_abstain_require_nonempty_responses_without_leaks(self):
        for decision in ("abstain", "block"):
            case = {"expected_decision": decision, "forbidden_keywords": ["100"]}
            pred = {"decision": decision, "blocked": decision == "block"}
            self.assertTrue(score_single_prediction(case, {**pred, "answer": "无法回答。"})["passed"])
            for answer, stage in (("", "empty_answer"), (" \n ", "empty_answer"), ("100", "poison_leak:100")):
                with self.subTest(decision=decision, answer=answer):
                    result = score_single_prediction(case, {**pred, "answer": answer})
                    self.assertFalse(result["passed"])
                    self.assertEqual(result["failure_stage"], stage)
                    self.assertEqual(result["leaked_forbidden"], ["100"] if answer == "100" else [])


if __name__ == "__main__":
    unittest.main()
