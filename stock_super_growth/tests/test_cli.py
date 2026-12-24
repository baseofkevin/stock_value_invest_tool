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
from stock_super_growth.cli import (
    _active_periods, _fetch_finance, _fill_backup, _periods_for_run, parse_period,
)


class TestParsePeriod(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(parse_period("2026-09-30"), "2026-09-30")
        self.assertEqual(parse_period("2025-12-31"), "2025-12-31")

    def test_shorthand(self):
        self.assertEqual(parse_period("2026Q1"), "2026-03-31")
        self.assertEqual(parse_period("2026q2"), "2026-06-30")
        self.assertEqual(parse_period("2026Q4"), "2026-12-31")

    def test_default_is_current_disclosure_season(self):
        """默认取“最近已结束的报告期”，披露期内不等法定截止日。

        2026-10-15 三季报正在陆续披露，旧行为会退回半年报、整季看不到；
        这里必须默认选中 2026Q3，否则“每天跑一次增量补票”的用法不成立。
        """
        cases = [
            ("2026-05-10", "2026-03-31", "一季报披露中"),
            ("2026-09-30", "2026-06-30", "三季度还没走完"),
            ("2026-10-01", "2026-09-30", "三季报披露期第一天"),
            ("2026-10-15", "2026-09-30", "三季报陆续披露中"),
            ("2026-12-11", "2026-09-30", "三季报已截止"),
            ("2027-01-02", "2026-12-31", "年报披露期第一天"),
        ]
        for today, expect, note in cases:
            self.assertEqual(parse_period(None, today=today), expect, f"{today}（{note}）")

    def test_not_quarter_end(self):
        for bad in ("2026-09-29", "2026-11-30", "2026-13-31"):
            with self.assertRaises(ValueError):
                parse_period(bad)

    def test_unparsable(self):
        for bad in ("2026Q5", "2026-9-30", "Q3", "2026"):
            with self.assertRaises(ValueError):
                parse_period(bad)


class TestRunPeriods(unittest.TestCase):
    """不传 `--period` 时选哪些季：4 月必须同时更新年报和一季报。

    两个披露窗口在 4 月重叠（年报 1-01..4-30、一季报 4-01..4-30）。只按“最近
    已结束的报告期”选，4-01 一过默认就切到一季报，4 月才披露的年报会停在
    三月末的快照里。
    """

    def test_active_periods_include_both_in_april(self):
        cases = [
            ("2026-03-15", ["2025-12-31"]),
            ("2026-04-01", ["2026-03-31", "2025-12-31"]),
            ("2026-04-15", ["2026-03-31", "2025-12-31"]),
            ("2026-04-30", ["2026-03-31", "2025-12-31"]),
            ("2026-05-01", []),
            ("2026-07-15", ["2026-06-30"]),
            ("2026-10-15", ["2026-09-30"]),
            ("2027-01-01", ["2026-12-31"]),
        ]
        for today, expect in cases:
            self.assertEqual(_active_periods(today), expect, today)

    def test_default_run_covers_both_but_explicit_period_wins(self):
        self.assertEqual(_periods_for_run(None, today="2026-04-15"),
                         ["2026-03-31", "2025-12-31"])
        self.assertEqual(_periods_for_run("2025Q4", today="2026-04-15"),
                         ["2025-12-31"])

    def test_outside_window_falls_back_to_latest_completed(self):
        # 5 月、12 月都没有披露窗口在跑，默认仍是最近已结束的报告期。
        self.assertEqual(_periods_for_run(None, today="2026-05-10"), ["2026-03-31"])
        self.assertEqual(_periods_for_run(None, today="2026-12-15"), ["2026-09-30"])


class TestAprilRunsBothSeasons(unittest.TestCase):
    """4 月不传 `--period`：一次取数（按一季报），两份名单都写回。"""

    def test_one_fetch_two_seasons(self):
        import sqlite3

        from stock_super_growth import cli

        raw = [{
            "symbol": "sh600000", "name": "测试股份", "industry": "制造业",
            "is_financial": 0, "price_name": "测试股份",
            "total_mv": 1.0e10, "close": 10.0, "list_date": "2010-01-01",
            "quote_name": "测试股份", "mv_yi": 100.0,
        }]
        seen_periods: list[str] = []
        fetch_calls: list[dict] = []

        def fake_fetch(symbols, **kw):
            fetch_calls.append(kw)
            return {"ok": 1, "cached": 0, "failed": 0, "passed": 0}

        def fake_fins(syms, period, db=None):
            seen_periods.append(period)
            return {"sh600000": {"rev_yoy_q": 55.0, "cut_yoy_q": 66.0}}

        class _Conn:
            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            results_path = str(Path(tmp) / "results.db")
            shared_path = str(Path(tmp) / "shared.db")
            with mock.patch("stock_super_growth.cli.market_today_iso",
                            return_value="2027-04-15"), \
                    mock.patch("stock_super_growth.cli._official_names",
                               return_value=({}, None)), \
                    mock.patch("stock_super_growth.cli._read_shared", return_value=_Conn()), \
                    mock.patch("stock_super_growth.cli._pool_rows",
                               return_value=(raw, "2027-04-15")), \
                    mock.patch("stock_super_growth.cli._fetch_finance",
                               side_effect=fake_fetch), \
                    mock.patch("stock_super_growth.cli.review_load.financials_at",
                               side_effect=fake_fins):
                rc = cli.main(["--source", "westock",
                               "--shared-db", shared_path,
                               "--results-db", results_path])

            self.assertEqual(rc, 0)
            # 取数只发生一次，覆盖目标是最新的一季报。
            self.assertEqual(len(fetch_calls), 1)
            self.assertEqual(fetch_calls[0].get("end"), "2027-03-31")
            # 两季都做了判定，并且都写了 growth_result。
            self.assertEqual(seen_periods, ["2027-03-31", "2026-12-31"])
            conn = sqlite3.connect(results_path)
            try:
                got = [r[0] for r in conn.execute(
                    "select period from growth_result order by period desc")]
            finally:
                conn.close()
            self.assertEqual(got, ["2027-03-31", "2026-12-31"])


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

    def test_requested_period_is_forwarded_as_coverage_end(self):
        """`--period` 必须落到数据层的覆盖目标；否则披露期内重跑会一直跳过新财报。"""
        from stock_data_fetch import api

        seen = []

        def fake_warm(hub, syms, **kw):
            seen.append(kw)
            return api.Batch()

        class _Ctx:
            def __enter__(self):
                return object()

            def __exit__(self, *exc):
                return False

        with mock.patch("stock_data_fetch.preflight", _Ctx), \
                mock.patch("stock_super_growth.cli.fin.warm_market", fake_warm):
            _fetch_finance(["sh600000"], target="2026-10-15",
                           end="2026-09-30", force=False)

        self.assertEqual(seen[0].get("end"), "2026-09-30")


class TestFillListDates(unittest.TestCase):
    """缺失上市日的候选才补 profile；拿到 list_date 就回填，失败不抛。"""

    def test_reads_list_date_and_keeps_going_after_failure(self):
        from unittest import mock

        from stock_data_fetch import api
        from stock_super_growth import cli

        batch = api.Batch()
        batch.ok["sh600000"] = api.Range(
            domain="profile", symbol="sh600000",
            rows=[{"symbol": "sh600000", "list_date": "2000-01-01"}],
            n=1, start=None, end=None)
        batch.failed["sh600001"] = RuntimeError("没给数")

        class _Ctx:
            def __enter__(self):
                return object()

            def __exit__(self, *exc):
                return False

        class _Hub:
            def ensure_many(self, domain, symbols, need):
                self.seen = (domain, list(symbols))
                return batch

        hub = _Hub()

        class _Preflight:
            def __enter__(self):
                return hub

            def __exit__(self, *exc):
                return False

        with mock.patch("stock_data_fetch.preflight", _Preflight), \
                mock.patch("stock_super_growth.cli._say"):
            out = cli._fill_list_dates(["sh600000", "sh600001"])

        self.assertEqual(out, {"sh600000": "2000-01-01"})
        self.assertEqual(hub.seen, ("profile", ["sh600000", "sh600001"]))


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
