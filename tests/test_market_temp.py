# -*- coding: utf-8 -*-
"""全市场温度叠加：解析 + 对齐 + 载荷。

温度来自**第三方页面**（有知有行 `/data/market`），这条链路最怕两件事：页面
改版后静默抓空、上游周网格和量能周线错位。所以这里钉三条：

1. `data-history` 只认「全市场」那块面板，属性没了要抛错，不是返回 `[]`；
2. 对齐按**日期精确匹配**，上游缺的周留 `None`，不许拿最近值硬补；
3. `week_payload()` 里温度的日期必须与量能周线逐日一致。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest

from stock_data_fetch import market
from stock_market_trend import series


#: 两块同构面板：只该抓第一块（全市场），第二块（中债）连同 2001 年那行必须被忽略。
FIXTURE = (
    '<section id="panel-market-temp-history">'
    '<canvas data-history="[{&quot;date&quot;:&quot;2026-11-27&quot;,'
    '&quot;degree&quot;:31,&quot;close&quot;:&quot;5423&quot;},'
    '{&quot;date&quot;:&quot;2026-12-04&quot;,&quot;degree&quot;:null,'
    '&quot;close&quot;:5422},'
    '{&quot;date&quot;:&quot;2026-12-11&quot;,&quot;degree&quot;:33,'
    '&quot;close&quot;:&quot;5460&quot;}]"></canvas></section>'
    '<section id="panel-cbond-temp-history">'
    '<canvas data-history="[{&quot;date&quot;:&quot;2001-01-01&quot;,'
    '&quot;degree&quot;:99}]"></canvas></section>'
)


class MarketTemperatureParseTest(unittest.TestCase):
    def test_parses_only_the_market_panel(self):
        rows = market.market_temperature(get=lambda url, **kw: FIXTURE)
        self.assertEqual([r["date"] for r in rows],
                         ["2026-11-27", "2026-12-04", "2026-12-11"])
        self.assertEqual([r["degree"] for r in rows], [31, None, 33])
        self.assertEqual(rows[-1]["wind_all_a"], 5460.0)

    def test_missing_attribute_raises(self):
        """页面改版 → `SourceError`，让调用方降级，而不是静默写一张空表。"""
        with self.assertRaises(market.SourceError):
            market.market_temperature(get=lambda url, **kw: "<html>改版了</html>")

    def test_empty_history_raises(self):
        with self.assertRaises(market.SourceError):
            market.market_temperature(
                get=lambda url, **kw: '<section id="panel-market-temp-history">'
                                      '<canvas data-history="[]"></canvas></section>')


def _make_db(weeks: list[str], temps: dict[str, int]) -> str:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    try:
        conn.execute("create table market_index_week(symbol text, date text, "
                     "turnover real, pct_chg real, close real)")
        conn.executemany(
            "insert into market_index_week values(?,?,?,?,?)",
            [("sh000300", d, 2.5, 0.5, 4000.0) for d in weeks])
        conn.execute("create table market_temp_week(date text primary key, "
                     "degree integer, wind_all_a real, src text, updated_at text)")
        conn.executemany(
            "insert into market_temp_week values(?,?,?,?,?)",
            [(d, deg, 5000.0 + deg, "youzhiyouxing", "2026-12-12")
             for d, deg in temps.items()])
        conn.commit()
    finally:
        conn.close()
    return path


class TemperatureSeriesTest(unittest.TestCase):
    WEEKS = ["2026-11-13", "2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11"]

    def test_aligns_by_date_and_leaves_gaps(self):
        """缺的周（11-20 / 12-04）必须是 `None`，不能拿隔壁周的 40 / 31 顶替。"""
        path = _make_db(self.WEEKS,
                        {"2026-11-13": 40, "2026-11-27": 31, "2026-12-11": 33})
        try:
            out = series.temperature_series(db=path)
        finally:
            os.remove(path)
        self.assertTrue(out["available"])
        self.assertEqual(out["weeks"], self.WEEKS)
        self.assertEqual(out["degree"], [40, None, 31, None, 33])
        self.assertEqual(out["wind_all_a"], [5040.0, None, 5031.0, None, 5033.0])
        self.assertEqual((out["band_low"], out["band_high"]), (30, 70))

    def test_missing_table_is_empty_shell(self):
        path = _make_db(self.WEEKS, {})
        conn = sqlite3.connect(path)
        conn.execute("drop table market_temp_week")
        conn.commit()
        conn.close()
        try:
            out = series.temperature_series(db=path)
        finally:
            os.remove(path)
        self.assertFalse(out["available"])
        self.assertEqual(out["n"], 0)
        self.assertEqual(out["degree"], [])

    def test_latest_temperature_picks_last_non_null(self):
        """标签要的是"最近一期有温度的"，不是"表里最后一行"。"""
        path = _make_db(self.WEEKS,
                        {"2026-11-27": 31, "2026-12-04": 29, "2026-12-11": 33})
        try:
            out = series.latest_temperature(db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["date"], "2026-12-11")
        self.assertEqual(out["degree"], 33)
        self.assertEqual((out["band"], out["band_label"]), ("mid", "中估"))
        self.assertEqual((out["band_low"], out["band_high"]), (30, 70))

    def test_latest_temperature_falls_back_past_a_null_row(self):
        """上游最后一行度数为空（首行 2004-12-31 就是这样）→ 回落到上一期。"""
        path = _make_db(self.WEEKS, {"2026-12-11": 31})
        conn = sqlite3.connect(path)
        conn.execute("insert into market_temp_week values(?,?,?,?,?)",
                     ("2026-12-18", None, 5461.0, "youzhiyouxing", "2026-12-18"))
        conn.commit()
        conn.close()
        try:
            out = series.latest_temperature(db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["date"], "2026-12-11")
        self.assertEqual(out["band_label"], "中估")

    def test_latest_temperature_missing_table_is_none(self):
        path = _make_db(self.WEEKS, {"2026-12-11": 80})
        conn = sqlite3.connect(path)
        conn.execute("drop table market_temp_week")
        conn.commit()
        conn.close()
        try:
            self.assertIsNone(series.latest_temperature(db=path))
        finally:
            os.remove(path)

    def test_week_payload_shares_the_window(self):
        path = _make_db(self.WEEKS,
                        {"2026-11-13": 40, "2026-11-27": 31, "2026-12-11": 33})
        try:
            out = series.week_payload(n=3, db=path)   # n 会被 52 周窗口下限抬起
        finally:
            os.remove(path)
        self.assertEqual(out["temperature"]["weeks"],
                         [w["date"] for w in out["weeks"]])
        self.assertEqual(out["temperature"]["degree"], [40, None, 31, None, 33])
        self.assertEqual(out["temperature"]["n"], out["n"])


if __name__ == "__main__":
    unittest.main()
