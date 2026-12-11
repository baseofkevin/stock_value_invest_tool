# -*- coding: utf-8 -*-
"""CLI 的参数解析：`--period` 的三种写法与两类错误。

为什么值得单测：报告期是这一整套东西的坐标系。`2026Q3` 与 `2026-09-30`
一旦解析成不同的东西（比如有人手敲 `2026-9-30`），表现不是报错，而是
"这一季名单是空的"——那会被当成"没有高增长股"。
"""
from __future__ import annotations

import unittest

from stock_super_growth.cli import _fetch_finance, parse_period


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


class TestFetchAbort(unittest.TestCase):
    """上游整段限频时：熔断后不再补第二轮，并把 aborted 交给 CLI 说清楚。"""

    def test_aborted_batch_skips_second_round(self):
        from unittest import mock

        from stock_data_fetch import api

        batch = api.Batch(aborted=True)
        for i in range(3):
            batch.failed[f"sh60000{i}"] = RuntimeError("上游限频")
        calls = []

        def fake_warm(hub, syms, **kw):
            calls.append(list(syms))
            return batch

        class _Ctx:
            def __enter__(self):
                return object()

            def __exit__(self, *exc):
                return False

        with mock.patch("stock_data_fetch.preflight", _Ctx), \
                mock.patch("stock_super_growth.cli.fin.warm_market", fake_warm), \
                mock.patch("stock_super_growth.cli.time.sleep",
                           side_effect=AssertionError("熔断后不该再补一轮")):
            stats = _fetch_finance(["sh600000", "sh600001", "sh600002"],
                                   target="2026-09-30", force=False)

        self.assertTrue(stats["aborted"])
        self.assertEqual(stats["failed"], 3)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
