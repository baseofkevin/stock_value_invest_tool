# -*- coding: utf-8 -*-
"""合同负债 → 订单方向（`stock_review_assess.demand`）与它在 `/review` 提示列里的落点。

    python3 -m unittest tests.test_review_demand

这一层钉三件事：

1. **口径**：同比 ≥ +20% 才算回升、≤ −10% 才算走弱，中间当作平稳不说；
   占年化营收不到 2% 就不谈订单（占比太小，百分比再大也只是噪声）。
2. **措辞跟位置走**：低位、高位、中性的说法不同，`/cycle` 页与 `/review`
   提示列共用同一份映射，**两页不能说两套话**。
3. **只做提示**：订单那条不会改变赔率分、不会改变分档——加完这条，
   名次和档位与原来一模一样。
"""

from __future__ import annotations

import unittest

from stock_review_assess import config, demand, review


def info(yoy=None, share=0.05, value=1e8, prev=None):
    """直接给同比/占比，绕开原始字段（那部分由 `metrics()` 单独验）。"""
    return {"value": value, "prev": prev, "yoy": yoy, "share": share}


class TestMetrics(unittest.TestCase):
    def test_yoy_and_share(self):
        m = demand.metrics(3e8, 2e8, 2.5e8)
        self.assertAlmostEqual(m["yoy"], 0.5)          # 3 亿 / 2 亿 - 1
        self.assertAlmostEqual(m["share"], 0.30)       # 3 亿 / (2.5 亿 × 4)

    def test_missing_pieces_are_none(self):
        """缺任一期就算不出来——不猜。"""
        self.assertIsNone(demand.metrics(None, 2e8, 2.5e8)["yoy"])
        self.assertIsNone(demand.metrics(3e8, None, 2.5e8)["yoy"])
        self.assertIsNone(demand.metrics(3e8, 0, 2.5e8)["yoy"])
        self.assertIsNone(demand.metrics(3e8, 2e8, None)["share"])


class TestJudge(unittest.TestCase):
    def test_up_and_down(self):
        self.assertEqual(demand.judge(info(0.50), "low")["label"], "订单回升")
        self.assertEqual(demand.judge(info(-0.30), "low")["label"], "订单仍弱")
        self.assertEqual(demand.judge(info(0.50), "low")["tone"], "good")
        self.assertEqual(demand.judge(info(-0.30), "low")["tone"], "warn")

    def test_wording_follows_position(self):
        """同一组数，位置不同说法就不同——低位问"起来了吗"，高位问"还撑着吗"。"""
        self.assertEqual(demand.judge(info(0.50), "high")["label"], "订单仍强")
        self.assertEqual(demand.judge(info(-0.30), "high")["label"], "需求转弱")
        self.assertEqual(demand.judge(info(0.50), "neutral")["label"], "订单回升")
        self.assertEqual(demand.judge(info(-0.30), "neutral")["label"], "订单走弱")

    def test_no_position_falls_back_to_neutral(self):
        """非周期股没有位置：按中性措辞，不硬套「低位」。"""
        self.assertEqual(demand.judge(info(0.50), None)["label"], "订单回升")
        self.assertEqual(demand.judge(info(0.50), "")["label"], "订单回升")

    def test_flat_is_silent(self):
        """同比 +3%：没说清变厚还是变薄，不如不说。"""
        self.assertIsNone(demand.judge(info(0.03), "low"))
        self.assertIsNone(demand.judge(info(-0.05), "low"))

    def test_immaterial_is_silent(self):
        """占年化营收 1%：同比 +200% 也只是噪声。"""
        self.assertIsNone(demand.judge(info(2.0, share=0.01), "low"))

    def test_missing_is_silent(self):
        self.assertIsNone(demand.judge(None, "low"))
        self.assertIsNone(demand.judge(info(None), "low"))
        self.assertIsNone(demand.judge(info(0.5, share=None), "low"))

    def test_thresholds_come_from_config(self):
        """门限就是 config 里的那三个数，别在函数里另写一份。"""
        edge = config.GATE3_CL_YOY_MIN
        self.assertIsNotNone(demand.judge(info(edge, share=config.CL_SHARE_MIN), "low"))
        self.assertIsNone(demand.judge(info(edge - 0.01,
                                            share=config.CL_SHARE_MIN), "low"))

    def test_detail_has_the_numbers(self):
        d = demand.judge(info(0.5, share=0.3, value=3e8, prev=2e8), "low")
        self.assertIn("合同负债 3.0 亿", d["detail"])
        self.assertIn("去年同季 2.0 亿", d["detail"])
        self.assertIn("+50%", d["detail"])
        self.assertIn("30.0%", d["detail"])


def row(**kw):
    base = {"symbol": "sh600000", "name": "测试",
            "select": {"market_cap_yi": 40.0},
            "cycle": {"is_cycle": True, "position_label": "low"},
            "top": {},
            "quality": {"q": 70.0, "conclusion": "质量中等"},
            "valuation": {"v": 70.0, "conclusion": "观察"}}
    base.update(kw)
    return base


def fin(**kw):
    base = {"period": "2026-09-30", "rev_yoy_q": 12.0, "cut_yoy_q": 150.0,
            "cut_q": 1e8, "cut_cum": 1e8, "np_cum": 1e8, "cut_ttm": 1e8,
            "rev_q": 2.5e8, "cl": 3e8, "cl_prev": 1.5e8}
    base.update(kw)
    return base


def order_note(item):
    return next((n for n in item["notes"] if n["key"] == "order"), None)


class TestReviewNote(unittest.TestCase):
    """提示列里的那一条：有没有、说什么、以及不许改分。"""

    def test_note_appears_with_detail(self):
        it = review.evaluate(row(), fin=fin())
        n = order_note(it)
        self.assertIsNotNone(n)
        self.assertEqual(n["label"], "订单回升")
        self.assertIn("合同负债 3.0 亿", n["text"])       # 悬停里要有明细
        self.assertIn("同比 +100%", n["text"])
        self.assertIn("只做提示", n["text"])

    def test_wording_matches_position(self):
        """同一只票在 /cycle 与 /review 应该说同一句话。"""
        it = review.evaluate(row(cycle={"is_cycle": True, "position_label": "high"}),
                             fin=fin())
        self.assertEqual(order_note(it)["label"], "订单仍强")

    def test_non_cycle_uses_neutral_wording(self):
        it = review.evaluate(row(cycle={"is_cycle": False, "position_label": ""}),
                             fin=fin())
        self.assertEqual(order_note(it)["label"], "订单回升")

    def test_no_financials_no_note(self):
        """不传财务字典 = 老行为：提示列里不出现订单那条。"""
        self.assertIsNone(order_note(review.evaluate(row())))

    def test_immaterial_or_flat_is_absent(self):
        self.assertIsNone(order_note(review.evaluate(row(), fin=fin(cl=1e8, cl_prev=9.9e7))))
        self.assertIsNone(order_note(review.evaluate(row(), fin=fin(cl=None, cl_prev=None))))

    def test_order_note_does_not_touch_score_or_tier(self):
        """只做提示：加不加财务字典，赔率分与档位完全一样。"""
        plain = review.evaluate(row())
        with_fin = review.evaluate(row(), fin=fin())
        self.assertEqual(plain["score"], with_fin["score"])
        self.assertEqual(plain["tier"], with_fin["tier"])
        self.assertEqual(plain["rank"] if "rank" in plain else None,
                         with_fin.get("rank"))

    def test_build_passes_financials_through(self):
        """`build()` 手里已经有 financials，提示列那条要能出来——不额外查库。"""
        sym = "sh600000"
        rep = review.build([row()], {sym: "独家品种"},
                           {sym: fin(rev_yoy_q=5.0, cut_yoy_q=3.0)})
        n = order_note(rep["rows"][0])
        self.assertIsNotNone(n)
        self.assertEqual(n["label"], "订单回升")


if __name__ == "__main__":
    unittest.main()
