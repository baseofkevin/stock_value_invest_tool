# -*- coding: utf-8 -*-
"""股价区间位置：口径、10 年窗口、样本不足与边界值。

需求方 2026-12-08 确认：
- 价格用不复权 raw；
- 最高/最低取日 K 的 high/low，窗口最多 10 年；
- 判定式是 `当前价 ≤ 最低价 + (最高价 − 最低价) × 1/3`；
- 只展示，不参与 V / 结论。
"""
import datetime as dt
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
import config
from screen import compute


def _calls(rows):
    return [{"tool": "data_kline",
             "response": {"result": {"data": rows, "pages": 1}}}]


def _daily_rows(n=300, end="2026-12-04", high=20.0, low=15.0):
    end_day = dt.date.fromisoformat(end)
    rows = []
    for i in range(n - 1, -1, -1):
        day = (end_day - dt.timedelta(days=i)).isoformat()
        rows.append({"date": day, "open": low, "close": (high + low) / 2,
                     "high": high, "low": low})
    return rows


class TestPriceRangeFormula(unittest.TestCase):
    def test_lower_third_boundary(self):
        rows = _daily_rows()
        rows[10].update({"high": 100.0, "low": 10.0})
        # 最高 100、最低 10 → 下三分之一上沿 = 10 + 90/3 = 40
        out = compute._price_range(_calls(rows), 40.0, "2026-12-04")
        self.assertTrue(out["available"])
        self.assertAlmostEqual(out["high"], 100.0)
        self.assertAlmostEqual(out["low"], 10.0)
        self.assertAlmostEqual(out["threshold"], 40.0)
        self.assertTrue(out["below"])
        self.assertFalse(out["covers_10y"])

    def test_above_boundary_is_not_below(self):
        rows = _daily_rows()
        rows[10].update({"high": 100.0, "low": 10.0})
        out = compute._price_range(_calls(rows), 40.01, "2026-12-04")
        self.assertTrue(out["available"])
        self.assertFalse(out["below"])

    def test_ten_year_window_drops_older_bars(self):
        rows = _daily_rows()
        rows[10].update({"high": 100.0, "low": 10.0})
        rows.append({"date": "2010-01-04", "open": 1.0, "close": 1.0,
                     "high": 1000.0, "low": 1.0})
        out = compute._price_range(_calls(rows), 50.0, "2026-12-04")
        self.assertTrue(out["available"])
        self.assertAlmostEqual(out["high"], 100.0)
        self.assertAlmostEqual(out["low"], 10.0)


class TestPriceRangeDegrades(unittest.TestCase):
    def test_insufficient_history(self):
        rows = _daily_rows(n=100)
        out = compute._price_range(_calls(rows), 18.0, "2026-12-04")
        self.assertFalse(out["available"])
        self.assertIn("不足", out["reason"])
        self.assertEqual(out["bars"], 100)

    def test_no_kline(self):
        out = compute._price_range([], 18.0, "2026-12-04")
        self.assertFalse(out["available"])
        self.assertIn("没有日 K", out["reason"])

    def test_no_current_price(self):
        out = compute._price_range(_calls(_daily_rows()), None, "2026-12-04")
        self.assertFalse(out["available"])
        self.assertIn("当前价", out["reason"])

    def test_fraction_constant_is_one_third(self):
        self.assertAlmostEqual(config.PRICE_RANGE_LOWER_FRACTION, 1 / 3)


if __name__ == "__main__":
    unittest.main()
