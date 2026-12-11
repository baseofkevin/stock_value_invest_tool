# -*- coding: utf-8 -*-
"""CLI 的参数解析：`--period` 的三种写法与两类错误。

为什么值得单测：报告期是这一整套东西的坐标系。`2026Q3` 与 `2026-09-30`
一旦解析成不同的东西（比如有人手敲 `2026-9-30`），表现不是报错，而是
"这一季名单是空的"——那会被当成"没有高增长股"。
"""
from __future__ import annotations

import unittest

from stock_super_growth.cli import parse_period


class TestParsePeriod(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(parse_period("2026-09-30"), "2026-09-30")
        self.assertEqual(parse_period("2025-12-31"), "2025-12-31")

    def test_shorthand(self):
        self.assertEqual(parse_period("2026Q1"), "2026-03-31")
        self.assertEqual(parse_period("2026q2"), "2026-06-30")
        self.assertEqual(parse_period("2026Q4"), "2026-12-31")

    def test_default_follows_disclosure_deadline(self):
        """10 月底之后默认是最新三季报；4 月底之后是一季报（不是上年年报）。"""
        self.assertEqual(parse_period(None, today="2026-12-11"), "2026-09-30")
        self.assertEqual(parse_period(None, today="2026-05-10"), "2026-03-31")

    def test_not_quarter_end(self):
        for bad in ("2026-09-29", "2026-11-30", "2026-13-31"):
            with self.assertRaises(ValueError):
                parse_period(bad)

    def test_unparsable(self):
        for bad in ("2026Q5", "2026-9-30", "Q3", "2026"):
            with self.assertRaises(ValueError):
                parse_period(bad)


if __name__ == "__main__":
    unittest.main()
