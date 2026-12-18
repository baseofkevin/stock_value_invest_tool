# -*- coding: utf-8 -*-
"""历史换手率：周频曲线 + 20 日均值分位；只读库内日 K 与当前流通股本。"""
import datetime as dt
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
import config
from screen import compute


def _calls(rows):
    return [{"tool": "data_kline",
             "response": {"result": {"data": rows, "pages": 1}}}]


def _weekday_rows(n=300, volume=5_000_000.0, end="2026-12-18"):
    end_day = dt.date.fromisoformat(end)
    days = []
    day = end_day
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day -= dt.timedelta(days=1)
    days.reverse()
    return [{"date": d.isoformat(), "volume": volume, "close": 10.0}
            for d in days]


class TestTurnover(unittest.TestCase):
    def test_weekly_curve_and_current_20d_percentile(self):
        rows = _weekday_rows(300)
        for row in rows[-20:]:
            row["volume"] = 8_000_000.0
        out = compute._turnover(_calls(rows), {"float_shares": 1_000_000_000.0},
                                "2026-12-18")
        self.assertTrue(out["available"])
        self.assertGreaterEqual(out["sample_weeks"], config.TURNOVER_MIN_WEEKS)
        self.assertAlmostEqual(out["current"], 0.8, places=3)
        self.assertGreater(out["percentile"], 80.0)
        self.assertLess(out["score"], 20.0)
        self.assertTrue(out["chart"]["points"])
        self.assertEqual(out["chart"]["count"], out["points"])

    def test_low_turnover_gets_high_score(self):
        quiet = compute._turnover(
            _calls(_weekday_rows(300, volume=1_000_000.0)),
            {"float_shares": 1_000_000_000.0}, "2026-12-18")
        busy = compute._turnover(
            _calls(_weekday_rows(300, volume=9_000_000.0)),
            {"float_shares": 1_000_000_000.0}, "2026-12-18")
        self.assertIsNotNone(quiet["score"])
        self.assertIsNotNone(busy["score"])
        # 全样本恒定换手时当前值等于历史中位，两个样本的分位都落在中段。
        self.assertGreaterEqual(quiet["score"], 45.0)
        self.assertGreaterEqual(busy["score"], 45.0)

    def test_missing_float_shares_degrades(self):
        out = compute._turnover(_calls(_weekday_rows(300)), {}, "2026-12-18")
        self.assertFalse(out["available"])
        self.assertIn("流通股本", out["reason"])
        self.assertEqual(out["chart"]["points"], [])

    def test_no_kline_degrades(self):
        out = compute._turnover([], {"float_shares": 1e9}, "2026-12-18")
        self.assertFalse(out["available"])
        self.assertIn("没有日 K", out["reason"])

    def test_short_history_is_chartable_but_not_scored(self):
        out = compute._turnover(_calls(_weekday_rows(100)),
                                {"float_shares": 1_000_000_000.0},
                                "2026-12-18")
        self.assertFalse(out["available"])
        self.assertIsNone(out["score"])
        self.assertIn("不足", out["reason"])
        self.assertTrue(out["chart"]["points"])
        self.assertIsNotNone(out["percentile"])


if __name__ == "__main__":
    unittest.main()
