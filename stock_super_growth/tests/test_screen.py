# -*- coding: utf-8 -*-
"""命中判定：四种结局 + 排序 + 计数。

这一层是"同一个 40% 两种关系"里的**「且」**那一半（评估页的「或」在
`stock_review_assess/gates.py`）。所以边界必须钉死：刚好 40.0 要过，
39.9 不过，缺一条是未核实而不是不过。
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


class TestScreen(unittest.TestCase):
    def test_counts_and_pool_fields(self):
        fins = {
            "sh600519": _fin(80.0, 90.0),
            "sz000858": _fin(10.0, 10.0),
            "sz000762": _fin(None, 90.0),
        }
        pool = {"sh600519": {"name": "贵州茅台", "industry": "食品饮料", "mv_yi": 20000.0}}
        hits, stat = screen.screen(["sh600519", "sz000858", "sz000762", "sh600000"],
                                   fins, pool, "2026-09-30")
        self.assertEqual(stat, {"hit": 1, "miss": 1, "unknown": 2})
        self.assertEqual(len(hits), 1)
        row = hits[0]
        self.assertEqual((row["symbol"], row["name"], row["mv_yi"]),
                         ("sh600519", "贵州茅台", 20000.0))

    def test_hit_without_pool_meta_still_listed(self):
        """池子表里没有它（并发删改 / 手工塞数据）也要出行，只是名称空着。"""
        hits, _ = screen.screen(["sh600519"], {"sh600519": _fin()}, {}, "2026-09-30")
        self.assertEqual(hits[0]["symbol"], "sh600519")
        self.assertEqual(hits[0]["name"], "")

    def test_sorted_by_combined_growth(self):
        fins = {
            "a": _fin(45.0, 50.0),      # 合计 95
            "b": _fin(300.0, 400.0),    # 合计 700
            "c": _fin(41.0, 41.0),      # 合计 82
        }
        hits, _ = screen.screen(["a", "b", "c"], fins, {}, "2026-09-30")
        self.assertEqual([h["symbol"] for h in hits], ["b", "a", "c"])

    def test_empty_input(self):
        self.assertEqual(screen.screen([], {}, {}, "2026-09-30"), ([], {"hit": 0, "miss": 0, "unknown": 0}))


if __name__ == "__main__":
    unittest.main()
