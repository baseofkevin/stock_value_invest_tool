# -*- coding: utf-8 -*-
"""CLI 的参数解析：`--period` 的三种写法与两类错误。

为什么值得单测：报告期是这一整套东西的坐标系。`2026Q3` 与 `2026-09-30`
一旦解析成不同的东西（比如有人手敲 `2026-9-30`），表现不是报错，而是
"这一季名单是空的"——那会被当成"没有高增长股"。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from stock_super_growth import store
from stock_super_growth.cli import _fetch_finance, _fill_backup, parse_period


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


class TestFillBackup(unittest.TestCase):
    """备用源合流的三条边界：**只碰本轮池子、force 会重取缓存、空缓存行不算数**。

    这三条都不会写错库，但写错任意一条都会让 CLI 的统计骗人：`--limit 20` 打印
    "补了 1800 只"、或者一只早就该重问的票永远停在"未核实"。
    """

    PERIOD = "2026-09-30"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = store.connect(Path(self.tmp.name) / "results.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _row(self, sym, rev=55.0, cut=66.0):
        return {"period": self.PERIOD, "rev_yoy_q": rev, "cut_yoy_q": cut,
                "rev_cum": 1e9, "cut_cum": 2e8, "rev_q": 5e8, "cut_q": 1e8,
                "cut_ttm": None, "src": "eastmoney_derived"}

    def _cache(self, sym, **kw):
        store.save_backup(self.conn, {sym: {self.PERIOD: self._row(sym, **kw)}})

    def _calls(self):
        """打桩 `backup.fetch`，返回 `(返回值, 被问到的票列表)`。"""
        calls: list[list[str]] = []
        data = {sym: {self.PERIOD: self._row(sym)}
                for sym in self.syms_to_return}

        def fake(symbols, **kw):
            calls.append(list(symbols))
            return data, {"ok": len(data), "failed": 0, "busy": 0, "size": 8}

        return mock.patch("stock_super_growth.backup.fetch", side_effect=fake), calls

    def test_cache_fills_missing_and_saves_only_this_period(self):
        self.syms_to_return = ["sh600000"]
        patcher, calls = self._calls()
        with patcher:
            merged, filled = _fill_backup(self.conn, ["sh600000"], self.PERIOD, {},
                                          source="eastmoney", dry_run=False)
        self.assertEqual(calls, [["sh600000"]])
        self.assertEqual(filled, ["sh600000"])
        self.assertEqual(merged["sh600000"]["rev_yoy_q"], 55.0)
        # 只存本轮报告期：一只票一行，不是 6 行。
        self.assertEqual(store.backup_stat(self.conn, self.PERIOD)["n"], 1)

    def test_cache_rows_outside_pool_are_ignored(self):
        """池子只有一只时，缓存里全市场的票不能算进 `filled`/`fins`。"""
        self._cache("sh600519")
        self.syms_to_return = []
        patcher, _ = self._calls()
        with patcher:
            merged, filled = _fill_backup(self.conn, ["sz000001"], self.PERIOD, {},
                                          source="auto", dry_run=True)
        self.assertEqual(merged, {})
        self.assertEqual(filled, [])

    def test_force_refetches_cached(self):
        self._cache("sh600000", rev=1.0, cut=2.0)
        self.syms_to_return = ["sh600000"]
        patcher, calls = self._calls()
        with patcher:
            merged, filled = _fill_backup(self.conn, ["sh600000"], self.PERIOD, {},
                                          source="auto", dry_run=False, force=True)
        self.assertEqual(calls, [["sh600000"]])
        self.assertAlmostEqual(merged["sh600000"]["rev_yoy_q"], 55.0)
        self.assertAlmostEqual(store.backup_at(self.conn, self.PERIOD)["sh600000"]["rev_yoy_q"], 55.0)

    def test_row_without_yoy_is_refetched(self):
        """两条同比都缺的缓存行不算"已有"——否则这只票永远停在未核实。"""
        self._cache("sh600000", rev=None, cut=None)
        self.syms_to_return = ["sh600000"]
        patcher, calls = self._calls()
        with patcher:
            merged, _ = _fill_backup(self.conn, ["sh600000"], self.PERIOD, {},
                                     source="auto", dry_run=False)
        self.assertEqual(calls, [["sh600000"]])
        self.assertAlmostEqual(merged["sh600000"]["rev_yoy_q"], 55.0)

    def test_no_conn_means_no_cache(self):
        """dry-run 且库不存在时 `conn=None`：不读不写缓存，但照常合流。"""
        self.syms_to_return = ["sh600000"]
        patcher, calls = self._calls()
        with patcher:
            merged, filled = _fill_backup(None, ["sh600000"], self.PERIOD, {},
                                          source="auto", dry_run=True)
        self.assertEqual(calls, [["sh600000"]])
        self.assertEqual(filled, ["sh600000"])
        self.assertEqual(merged["sh600000"]["rev_yoy_q"], 55.0)


if __name__ == "__main__":
    unittest.main()
