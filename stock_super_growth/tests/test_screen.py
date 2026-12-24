# -*- coding: utf-8 -*-
"""命中判定：五条线（营收同比 / 扣非同比 / 市值上限 / 上市年限）+ 排序 + 计数。

这一层判的是"两条同比都过 40%"（`/review` 的标识 2026-12-11 起也是同一条口径，
在 `stock_review_assess/gates.py`），外加本包特有的市值闸。边界必须钉死：刚好 40.0 要过，39.9 不过，
缺一条是未核实而不是不过；市值同理——**刚好 300.0 亿要过**，300.01 不算，
市值缺失是 `mv_unknown` 而不是"超市值"、也不是"不过"；上市日缺失是
`listing_unknown`、上市不满 5 年是 `listing_young`——都不并在 `miss` 里。
"""
from __future__ import annotations

import unittest

from stock_super_growth import screen


def _fin(rev=50.0, cut=50.0, **kw):
    out = {"period": "2026-09-30", "rev_yoy_q": rev, "cut_yoy_q": cut,
           "rev_q": 1e9, "cut_q": 8e7, "cut_cum": 2e8, "cut_ttm": 3e8}
    out.update(kw)
    return out


class TestJudge(unittest.TestCase):
    def test_hit(self):
        out = screen.judge(_fin())
        self.assertEqual(out["state"], screen.STATE_HIT)

    def test_exact_threshold_passes(self):
        """**刚好 40.0 必须算过**：门槛写的是"大于等于"，用 `>` 会让边界票消失。"""
        self.assertEqual(screen.judge(_fin(40.0, 40.0))["state"], screen.STATE_HIT)

    def test_just_below_fails(self):
        self.assertEqual(screen.judge(_fin(39.9, 80.0))["state"], screen.STATE_MISS)

    def test_one_leg_short_is_miss_not_hit(self):
        """营收 200% 但扣非 10% → 不过。这一档要的是两条腿，一条长短腿不算。"""
        out = screen.judge(_fin(200.0, 10.0))
        self.assertEqual(out["state"], screen.STATE_MISS)
        self.assertIn("扣非", out["note"])

    def test_missing_leg_is_unknown(self):
        for rev, cut in ((None, 80.0), (80.0, None), (None, None)):
            out = screen.judge(_fin(rev, cut))
            self.assertEqual(out["state"], screen.STATE_UNKNOWN, (rev, cut))

    def test_no_row(self):
        self.assertEqual(screen.judge(None)["state"], screen.STATE_UNKNOWN)

    def test_note_names_the_missing_one(self):
        self.assertIn("扣非", screen.judge(_fin(80.0, None))["note"])
        self.assertIn("营收", screen.judge(_fin(None, 80.0))["note"])


class TestMvGate(unittest.TestCase):
    """市值那道闸：≤ 300 亿过，> 300 亿不过，None 是第三档。"""

    def test_under_and_exact_pass(self):
        for mv in (0.5, 299.9, 300.0):
            self.assertEqual(screen.mv_gate(mv)["state"], screen.STATE_MV_OK, mv)

    def test_just_over_fails(self):
        out = screen.mv_gate(300.01)
        self.assertEqual(out["state"], screen.STATE_MV_OVER)
        self.assertIn("300", out["note"])

    def test_missing_is_its_own_state(self):
        """None 是"库里没有市值"，既不是 0 也不是"超了"。"""
        out = screen.mv_gate(None)
        self.assertEqual(out["state"], screen.STATE_MV_UNKNOWN)
        self.assertIn("市值", out["note"])


class TestListingGate(unittest.TestCase):
    """上市年限那道闸：按报告期末算，满 5 年过，缺日期/脏日期是第三档。"""

    def test_exact_five_years_passes(self):
        out = screen.listing_gate("2021-09-30", "2026-09-30")
        self.assertEqual(out["state"], screen.STATE_LISTING_OK, out)

    def test_one_day_after_is_young(self):
        out = screen.listing_gate("2021-10-01", "2026-09-30")
        self.assertEqual(out["state"], screen.STATE_LISTING_YOUNG, out)
        self.assertIn("5", out["note"])

    def test_uses_report_period_not_today(self):
        # 以 2026-09-30 那季算，2021-12-01 上市还差两个月满 5 年；今天已是 2026-12-24
        # 也不能把它放进那一季——同一季重跑的结果不能随运行日期漂。
        self.assertEqual(screen.listing_gate("2021-12-01", "2026-09-30")["state"],
                         screen.STATE_LISTING_YOUNG)

    def test_missing_or_bad_date_is_unknown(self):
        for value in (None, "", "not-a-date"):
            out = screen.listing_gate(value, "2026-09-30")
            self.assertEqual(out["state"], screen.STATE_LISTING_UNKNOWN, value)
            self.assertIn("上市日", out["note"])


class TestListingCandidates(unittest.TestCase):
    def test_only_hits_missing_listing_are_returned(self):
        fins = {"old": _fin(), "young": _fin(), "miss": _fin(10.0, 10.0),
                "big": _fin(), "nodate": _fin()}
        pool = {"old": {"mv_yi": 100.0, "list_date": "2001-01-01"},
                "young": {"mv_yi": 100.0, "list_date": "2024-01-01"},
                "miss": {"mv_yi": 100.0, "list_date": "2001-01-01"},
                "big": {"mv_yi": 500.0, "list_date": "2001-01-01"},
                "nodate": {"mv_yi": 100.0}}
        self.assertEqual(
            screen.listing_candidates(list(fins), fins, pool, "2026-09-30"),
            ["nodate"])


class TestScreen(unittest.TestCase):
    def test_counts_and_pool_fields(self):
        fins = {
            "sh600519": _fin(80.0, 90.0),      # 两条都过，但 2 万亿 → 超市值
            "sz000858": _fin(10.0, 10.0),      # 两条都不到
            "sz000762": _fin(None, 90.0),      # 缺营收
            "sz300001": _fin(80.0, 90.0),      # 两条都过 + 180 亿 → 命中
        }
        pool = {"sh600519": {"name": "贵州茅台", "industry": "食品饮料", "mv_yi": 20000.0,
                             "list_date": "2001-08-27"},
                "sz300001": {"name": "特锐德", "industry": "电力设备", "mv_yi": 180.0,
                             "list_date": "2010-01-01"}}
        hits, stat = screen.screen(["sh600519", "sz000858", "sz000762", "sz300001"],
                                   fins, pool, "2026-09-30")
        self.assertEqual(stat, {"hit": 1, "miss": 1, "unknown": 1,
                                "mv_over": 1, "mv_unknown": 0,
                                "listing_young": 0, "listing_unknown": 0})
        self.assertEqual([h["symbol"] for h in hits], ["sz300001"])
        row = hits[0]
        self.assertEqual((row["name"], row["mv_yi"]), ("特锐德", 180.0))

    def test_hit_without_pool_meta_is_mv_unknown(self):
        """池子表里没有它 = 没有市值快照 → **不进名单**，记 mv_unknown。

        这条以前是"照样出行、名称空着"（市值那时只用来展示）。市值参与判定后，
        没有它就不能声称"≤ 300 亿"，否则名单会混进没核实过的票。
        """
        hits, stat = screen.screen(["sh600519"], {"sh600519": _fin()}, {}, "2026-09-30")
        self.assertEqual(hits, [])
        self.assertEqual(stat["mv_unknown"], 1)

    def test_sorted_by_combined_growth(self):
        fins = {
            "a": _fin(45.0, 50.0),      # 合计 95
            "b": _fin(300.0, 400.0),    # 合计 700
            "c": _fin(41.0, 41.0),      # 合计 82
        }
        pool = {k: {"mv_yi": 50.0, "list_date": "2010-01-01"} for k in fins}
        hits, _ = screen.screen(["a", "b", "c"], fins, pool, "2026-09-30")
        self.assertEqual([h["symbol"] for h in hits], ["b", "a", "c"])

    def test_listing_young_and_unknown_are_counted(self):
        fins = {"old": _fin(), "young": _fin(), "nodate": _fin()}
        pool = {"old": {"mv_yi": 100.0, "list_date": "2010-01-01"},
                "young": {"mv_yi": 100.0, "list_date": "2024-01-01"},
                "nodate": {"mv_yi": 100.0}}
        hits, stat = screen.screen(list(fins), fins, pool, "2026-09-30")
        self.assertEqual([h["symbol"] for h in hits], ["old"])
        self.assertEqual(stat["hit"], 1)
        self.assertEqual(stat["listing_young"], 1)
        self.assertEqual(stat["listing_unknown"], 1)

    def test_empty_input(self):
        self.assertEqual(screen.screen([], {}, {}, "2026-09-30"),
                         ([], {"hit": 0, "miss": 0, "unknown": 0,
                               "mv_over": 0, "mv_unknown": 0,
                               "listing_young": 0, "listing_unknown": 0}))


if __name__ == "__main__":
    unittest.main()
