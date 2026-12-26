"""Regression checks for zero prices, table coordinates and calculation precision."""

import unittest

from citeflow.audit import audit_claims_and_derivations
from citeflow.ingest import ChunkRecord
from citeflow.retriever import RetrievedHit


def _audit(text, subject, predicate, value, unit, *, context=None, derivations=None):
    chunk = ChunkRecord(
        chunk_id="pricing", doc_name="费用表.md", doc_code="price",
        section_path="费用表", page=1, content=text, parent_id="section",
        parent_content=context if context is not None else text,
        strategy="hierarchical_parent_child", is_table=text.startswith("|"),
    )
    hit = RetrievedHit(
        chunk=chunk, final_rank=1, final_score=1, dense_score=1, dense_rank=1,
        bm25_score=1, bm25_rank=1, rrf_score=1, rerank_score=1,
        context_text=chunk.parent_content,
    )
    claim = dict(subject=subject, predicate=predicate, value=value, unit=unit, chunk_id=chunk.chunk_id)
    return audit_claims_and_derivations([claim], derivations or [], [hit])["claims"][0]


class CellAuditTest(unittest.TestCase):
    def test_zero_percent_is_not_the_suffix_of_a_nonzero_percentage(self):
        table = (
            "| 类型 | 预付款比例上限 |\n| --- | --- |\n"
            "| 金牌供应商 | 30% |\n| 银牌供应商 | 20% |\n| 试用供应商 | 0%（不支付预付款） |"
        )
        for value in ("0%", 0):
            for i, key in enumerate(["金牌供应商", "银牌供应商", "试用供应商"]):
                with self.subTest(value=value, key=key):
                    item = _audit(table, key, "预付款比例上限", value, "percent")
                    trace = item["cell_trace"]
                    self.assertEqual(trace["target_row"], i)
                    self.assertEqual(trace["total_rows"], 3)
                    if i == 2:
                        self.assertEqual(item["status"], "pass")
                    else:
                        self.assertEqual(item["failure_code"], "subject_mismatch")
                        self.assertEqual(trace["actual_row"], 2)

    def test_free_implementation_requires_a_full_waiver(self):
        for charge, expected in [
            ("免实施费", "pass"), ("免费", "pass"), ("0 元/次", "pass"),
            ("不免实施费", "fail"), ("3,000 元/次（不予减免）", "fail"),
            ("免 10%，实付 90%", "fail"), ("首单免 500 元", "fail"),
            ("免费赠送 1 个连接器", "fail"),
        ]:
            with self.subTest(charge=charge):
                table = f"| 版本 | 实施交付费 |\n| --- | --- |\n| 基础版 | {charge} |"
                item = _audit(table, "基础版", "实施交付费", 0, "CNY/once")
                self.assertEqual(item["status"], expected)

    def test_zero_allowance_requires_the_named_subject_and_benefit(self):
        prose = "同城出差原则：在常驻办公城市不享受住宿补贴，仅可报销交通费。"
        self.assertEqual(_audit(prose, "同城出差", "住宿补贴", 0, "CNY")["status"], "pass")
        for subject, pred in [("同城出差", "交通费"), ("异地出差", "住宿补贴")]:
            self.assertEqual(_audit(prose, subject, pred, 0, "CNY")["status"], "fail")
        self.assertEqual(_audit("首批预付款为 30%。", "首批", "预付款", 0, "percent")["status"], "fail")

    def test_escaped_pipe_and_empty_cells_preserve_column_positions(self):
        table = (
            "|型号|年费|交付费|备注|\n|---|---|---|---|\n"
            "|专业\\|增强|88000 元/年|20000 元/次||\n"
            "||50000 元/年|5000 元/次|待补名称|"
        )
        item = _audit(table, "专业|增强", "交付费", 88000, "CNY")
        self.assertEqual(item["failure_code"], "column_mismatch")
        trace = item["cell_trace"]
        self.assertEqual(trace["rows"][0], ["专业|增强", "88000 元/年", "20000 元/次", ""])
        self.assertEqual(trace["rows"][1][0], "")
        self.assertEqual((trace["target_col"], trace["actual_col"]), (2, 1))
        self.assertEqual(_audit(table, "专业|增强", "交付费", 20000, "CNY")["status"], "pass")

    def test_long_snapshot_includes_both_rows_at_original_coordinates(self):
        table = "| 版本 | 年费 |\n| --- | --- |\n" + "\n".join(
            f"| 方案{i:02} | {1000 + i} 元/年 |" for i in range(20)
        )
        item = _audit(table, "方案19", "年费", 1016, "CNY/year")
        self.assertEqual(item["failure_code"], "subject_mismatch")
        trace = item["cell_trace"]
        self.assertEqual(trace["total_rows"], 20)
        self.assertEqual(len(trace["rows"]), 12)
        self.assertEqual((trace["target_row"], trace["actual_row"]), (19, 16))
        for key in ("target", "actual"):
            idx = trace["row_indices"].index(trace[key + "_row"])
            self.assertEqual(trace["rows"][idx][trace[key + "_col"]], trace[key + "_cell"])

    def test_parent_and_child_do_not_duplicate_rows_and_weaken_binding(self):
        table = "| 版本 | 年费 |\n| --- | --- |\n| 甲型 | 900 元/年 |"
        arithmetic = [dict(operation="sum", inputs=[100, 200], result=300)]
        for parent in [table, "| 版本 | 年费 |\n| --- | --- |\n| 乙型 | 600 元/年 |"]:
            with self.subTest(parent=parent):
                item = _audit(table, "甲型", "年费", 300, "CNY/year", context=parent, derivations=arithmetic)
                self.assertEqual(item["status"], "fail")
                self.assertEqual(item["cell_trace"]["target_cell"], "900 元/年")

    def test_arithmetic_rejects_empty_and_mistyped_inputs_and_cent_errors(self):
        for inputs, result in [
            ([], 0), ("23", 5), ([100, 200], 300.01), ([100.01, 200], 300),
            (["Infinity"], 1), (["NaN"], 0),
        ]:
            with self.subTest(inputs=inputs):
                calc = dict(operation="sum", inputs=inputs, result=result, label="报价合计", unit="CNY")
                self.assertEqual(audit_claims_and_derivations([], [calc], [])["verdict"], "block")

    def test_arithmetic_accepts_exact_cents_half_up_and_integer_lodging_caps(self):
        checks = [
            dict(operation="sum", inputs=[0.1, 0.2], result=0.30, unit="CNY"),
            dict(operation="mul", inputs=[2.01, 0.5], result=1.01, unit="CNY"),
            dict(operation="mul", inputs=[650, 1.15], result=748, unit="CNY/night", label="单晚上限"),
        ]
        self.assertEqual(audit_claims_and_derivations([], checks, [])["verdict"], "pass")
