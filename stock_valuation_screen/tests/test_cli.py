# -*- coding: utf-8 -*-
"""CLI 测试：参数、Q 上下文读取、落库与退出码。"""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from tests import helpers  # noqa: F401
import valuation_report
from screen.validate import SkipStock
from stock_data_fetch import results as results_db


def parse(argv):
    return valuation_report.build_parser().parse_args(argv)


class TestParser(unittest.TestCase):
    def test_stock_code(self):
        self.assertEqual(parse(["--stock-code", "600519"]).stock_code, "600519")

    def test_csv_alias(self):
        self.assertEqual(parse(["--csv-input", "a.csv"]).csv_input, "a.csv")

    def test_from_select_without_date(self):
        self.assertEqual(parse(["--from-select"]).from_select, "")

    def test_source_required(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse([])

    def test_two_sources_rejected(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse(["--stock-code", "600519", "--csv", "a.csv"])


class TestQualityCtx(unittest.TestCase):
    def test_reads_q_risks_and_blockers(self):
        row = {
            "q": 78.0, "q_grade": "良好",
            "payload": {"detail": {
                "q": {"grade": "良好"},
                "risks": [{"key": "cash_flow", "name": "现金流质量",
                           "status": "clear"}],
                "fatal": [],
                "data_quality": {"coverage": 91.0, "blockers": ["Q 覆盖不足"]},
            }},
        }
        ctx = valuation_report._quality_ctx(row)
        self.assertTrue(ctx["available"])
        self.assertEqual(ctx["q"], 78.0)
        self.assertEqual(ctx["risks"][0]["key"], "cash_flow")
        self.assertEqual(ctx["blockers"], ["Q 覆盖不足"])

    def test_missing_row(self):
        ctx = valuation_report._quality_ctx(None)
        self.assertFalse(ctx["available"])
        self.assertIsNone(ctx["q"])

    def test_nested_payload_unwrapped(self):
        row = {"q": 60.0, "payload": {"payload": {"detail": {"q": {"grade": "中等"}}}}}
        ctx = valuation_report._quality_ctx(row)
        self.assertEqual(ctx["q_grade"], "中等")


class TestRows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="val_cli_")
        self.db = os.path.join(self.tmp, "results.db")
        self.env = mock.patch.dict(os.environ, {"STOCK_RESULTS_DB": self.db})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_row_fields_from_fresh_payload(self):
        fields = valuation_report._row_fields({
            "q": 70.0, "q_grade": "良好", "v": 66.0, "v_grade": "低估",
            "label": "可买", "reason": "r", "target_price": 12.0, "coverage": 6})
        self.assertEqual(fields["v"], 66.0)
        self.assertEqual(fields["conclusion"], "可买")
        self.assertEqual(fields["coverage"], 6)

    def test_score_line_has_q_and_v(self):
        text = valuation_report._score_line({
            "valuation_score": {"score": 58.0}, "quality_ref": {"q": 72.0}})
        self.assertIn("58.0 / 100", text)
        self.assertIn("72.0 / 100", text)

    def test_save_writes_valuation_table(self):
        data = {
            "meta": {"code": "sh600519", "name": "贵州茅台"},
            "valuation_score": {"score": 66.0, "grade": "低估"},
            "decision": {"label": "可买", "reason": "测试"},
            "quality_ref": {"q": 80.0, "q_grade": "良好"},
            "forecast": {"target_price": 12.0, "coverage": 6},
            "tracking": [], "valuation": {"metrics": {}},
            "financials": {"annual": []},
        }
        r = valuation_report.ReportResult(code="sh600519", name="贵州茅台",
                                          data=data, quality_ctx=data["quality_ref"])
        valuation_report._save_results({"sh600519": r}, "2026-12-07")
        row = results_db.latest_for("valuation", "2026-12-07")[0]
        self.assertEqual(row["symbol"], "sh600519")
        self.assertEqual(row["v"], 66.0)
        self.assertEqual(row["q"], 80.0)
        self.assertEqual(row["conclusion"], "可买")


class TestBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="val_batch_")
        self.db = os.path.join(self.tmp, "results.db")
        self.env = mock.patch.dict(os.environ, {"STOCK_RESULTS_DB": self.db})
        self.env.start()
        self.names = []

    def tearDown(self):
        self.env.stop()

    def fake_generate(self, code, **kwargs):
        self.names.append(code)
        data = {
            "meta": {"code": code, "name": code, "price": 10.0,
                     "industry": "白酒"},
            "valuation_score": {"score": 70.0, "grade": "低估", "parts": [],
                                "historical": {}},
            "decision": {"label": "可买", "reason": "测试"},
            "quality_ref": {"q": 80.0, "q_grade": "良好"},
            "forecast": {"target_price": 12.0, "coverage": 6, "rows": []},
            "tracking": [], "valuation": {"metrics": {}, "sample": {}},
            "cash_valuation": {}, "fundamental_bottom": {},
        }
        return valuation_report.ReportResult(code=code, name=code, data=data,
                                             quality_ctx=data["quality_ref"])

    def run_batch(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(valuation_report, "_generate",
                               side_effect=self.fake_generate), \
                redirect_stdout(out), redirect_stderr(err):
            code = valuation_report.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_from_select_reads_selection(self):
        results_db.save("select", [{"symbol": "600519", "name": "贵州茅台"}],
                        "2026-12-07", argv="test")
        code, out, _ = self.run_batch(["--from-select", "2026-12-07"])
        self.assertEqual(code, 0)
        self.assertEqual(self.names, ["sh600519"])
        self.assertIn("结果库 选股 2026-12-07", out)

    def test_empty_list_returns_2(self):
        code, _, err = self.run_batch(["--from-select", "2020-01-02"])
        self.assertEqual(code, 2)
        self.assertIn("名单是空的", err)

    def test_second_run_reuses(self):
        results_db.save("select", [{"symbol": "600519", "name": "贵州茅台"}],
                        "2026-12-06", argv="test")
        self.run_batch(["--from-select", "2026-12-06"])
        self.names.clear()
        code, out, _ = self.run_batch(["--from-select", "2026-12-06"])
        self.assertEqual(code, 0)
        self.assertEqual(self.names, [])
        self.assertIn("复用 1 只", out)

    def test_skip_stock_is_not_failure(self):
        results_db.save("select", [{"symbol": "600519", "name": "贵州茅台"}],
                        "2026-12-05", argv="test")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(valuation_report, "_generate",
                               side_effect=SkipStock("上市不足 3 年")), \
                redirect_stdout(out), redirect_stderr(err):
            code = valuation_report.main(["--from-select", "2026-12-05"])
        self.assertEqual(code, 0)
        self.assertIn("跳过", err.getvalue())


if __name__ == "__main__":
    unittest.main()
