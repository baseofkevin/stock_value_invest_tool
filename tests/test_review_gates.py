# -*- coding: utf-8 -*-
"""硬门槛（`stock_review_assess.gates`）的规则测试。

    python3 -m unittest discover -s tests -t .

门槛是**否决**，所以这里钉的都是"什么情况下必须判不过"，以及两条刻意
留出来的宽松：

1. **`unknown` 不否决**。工具查不到的事不替人做决定（比如金融股缺营业成本
   相关的字段），要是它也挡买入，整页一只都进不来。
2. **门槛只用数据库里有的数**。没有任何手写备注能改变结论——只看扣非、
   归母、单季同比，不看"提价""交期"这类字段库里根本没有的信息。
3. **扣非/归母 ≥ 80% 比"扣非为正"更关键**。靠补助转正的公司报表不亏。

（原第 ③ 条「供需」2026-12-09 整条下线，判定与用例一并删掉。）
"""

from __future__ import annotations

import unittest

from stock_review_assess import gates


def fin(**kw):
    """一份门槛输入，只写要验的字段；缺的当没有。"""
    base = {"period": "2026-09-30", "rev_yoy_q": None, "cut_yoy_q": None,
            "cut_q": None, "cut_cum": None, "np_cum": None, "cut_ttm": None}
    base.update(kw)
    return base


def state(gates_list, key):
    return next(g for g in gates_list if g["key"] == key)["state"]


class TestProfit(unittest.TestCase):
    def test_all_unknown_without_finance(self):
        g = gates.check(None)
        self.assertEqual([x["state"] for x in g], ["unknown"] * 2)
        self.assertEqual([x["key"] for x in g], ["profit", "growth"])

    def test_losing_company_fails(self):
        g = gates.check(fin(cut_ttm=-1e8, cut_cum=-1e8, np_cum=-2e8))
        self.assertEqual(state(g, "profit"), "fail")
        self.assertIn("亏损", next(x for x in g if x["key"] == "profit")["note"])

    def test_negative_single_quarter_fails_even_if_ttm_positive(self):
        """TTM 是正的、当季转亏：当期在失血，必须挡。"""
        g = gates.check(fin(cut_ttm=5e8, cut_cum=4e8, np_cum=4e8, cut_q=-0.2e8))
        self.assertEqual(state(g, "profit"), "fail")

    def test_nonrecurring_profit_fails(self):
        """扣非只有归母的 50%：利润靠补助/卖资产，不买。"""
        g = gates.check(fin(cut_ttm=5e8, cut_cum=5e8, np_cum=10e8))
        self.assertEqual(state(g, "profit"), "fail")
        self.assertIn("50%", next(x for x in g if x["key"] == "profit")["value"])

    def test_clean_profit_passes(self):
        g = gates.check(fin(cut_ttm=12e8, cut_cum=12e8, np_cum=12.2e8, cut_q=6e8))
        self.assertEqual(state(g, "profit"), "pass")


class TestGrowth(unittest.TestCase):
    """② 增速：单季营收同比 ≥40% **且** 单季扣非同比 ≥40%（2026-12-11 起是「且」）。"""

    def test_both_below_40_fails(self):
        """两条都不到 40%：量（营收）和利润（扣非）都没跑到超级成长的速度。"""
        g = gates.check(fin(rev_yoy_q=39.9, cut_yoy_q=39.9))
        self.assertEqual(state(g, "growth"), "fail")
        self.assertIn("都", next(x for x in g if x["key"] == "growth")["note"])

    def test_revenue_alone_fails(self):
        """营收 +45%、扣非只 +10%：**单腿不算**，这一档要两条腿都跑起来。"""
        g = gates.check(fin(rev_yoy_q=45.0, cut_yoy_q=10.0))
        self.assertEqual(state(g, "growth"), "fail")
        self.assertIn("扣非", next(x for x in g if x["key"] == "growth")["note"])

    def test_cut_alone_fails(self):
        """营收 +10%、扣非 +45%：营收没跑起来，同样不过（2026-12-10 是放行的）。"""
        g = gates.check(fin(rev_yoy_q=10.0, cut_yoy_q=45.0))
        self.assertEqual(state(g, "growth"), "fail")
        self.assertIn("营收", next(x for x in g if x["key"] == "growth")["note"])

    def test_both_on_the_line_passes(self):
        """刚好压 40% 的线也算过（判据是 ≥），两条都要压线。"""
        g = gates.check(fin(rev_yoy_q=40.0, cut_yoy_q=40.0))
        self.assertEqual(state(g, "growth"), "pass")

    def test_one_on_the_line_one_below_fails(self):
        g = gates.check(fin(rev_yoy_q=40.0, cut_yoy_q=39.9))
        self.assertEqual(state(g, "growth"), "fail")

    def test_low_growth_relative_outperformance_fails(self):
        """旧的「扣非增速 > 营收增速」会放行 +2%/+4%，现在两条都不到 40%，必须挡住。"""
        g = gates.check(fin(rev_yoy_q=2.0, cut_yoy_q=4.0))
        self.assertEqual(state(g, "growth"), "fail")

    def test_single_leg_example_now_fails(self):
        """营收 +33%、扣非 +161%：2026-12-10 是「或」所以放行，现在要「且」→ 不过。"""
        g = gates.check(fin(rev_yoy_q=33.0, cut_yoy_q=161.0))
        self.assertEqual(state(g, "growth"), "fail")

    def test_one_missing_other_passing_is_unknown(self):
        """缺营收、扣非 +45%：「且」要求两条都在，缺的那条可能 0% → 未核实。"""
        g = gates.check(fin(rev_yoy_q=None, cut_yoy_q=45.0))
        self.assertEqual(state(g, "growth"), "unknown")

    def test_one_missing_other_below_fails(self):
        """扣非 +30% 已经不到线，「且」已被否掉，营收缺不缺都不改结论 → 不过。"""
        g = gates.check(fin(rev_yoy_q=None, cut_yoy_q=30.0))
        self.assertEqual(state(g, "growth"), "fail")

    def test_both_missing_is_unknown(self):
        g = gates.check(fin(rev_yoy_q=None, cut_yoy_q=None))
        self.assertEqual(state(g, "growth"), "unknown")

    def test_both_lines_are_40(self):
        from stock_review_assess import config
        self.assertEqual(config.GATE2_REV_YOY_MIN, 40.0)
        self.assertEqual(config.GATE2_CUT_YOY_MIN, 40.0)

    def test_rule_text_says_and(self):
        """规则文案要跟判定一致：写「且」，不能留「或」。"""
        from stock_review_assess import config
        rule = config.GATE_RULES["growth"]
        self.assertIn("且", rule)
        self.assertNotIn("或", rule)


class TestIntegration(unittest.TestCase):
    def _row(self, **kw):
        row = {"symbol": "sh600000", "name": "测试",
               "select": {"market_cap_yi": 40.0},
               "cycle": {"is_cycle": True, "position_label": "low"},
               "top": {},
               "quality": {"q": 70.0, "conclusion": "质量中等"},
               "valuation": {"v": 70.0, "conclusion": "观察"}}
        row.update(kw)
        return row

    def test_gate_fail_does_not_change_tier(self):
        """门槛只做标识：**明确不过也不动档位**，原来的名次和现在一样。

        这条是本模块最容易被"顺手改坏"的地方——把门槛接进分档只要一行，
        而用户要的是"先看标识、自己判断"，不是让工具替他排除。
        """
        from stock_review_assess import build
        rows = [self._row(quality={})]
        rep = build(rows, {}, {"sh600000": fin(rev_yoy_q=5.0, cut_yoy_q=3.0)})
        self.assertEqual(rep["rows"][0]["tier"], "nodata")   # 不看门槛，还是缺质量
        self.assertEqual(rep["rows"][0]["gate_state"], "fail")

    def test_gate_fail_keeps_buy_rank(self):
        """一只赔率分够的票，门槛不过也照样留在「优先研究」，名次都不变。"""
        from stock_review_assess import build
        ok = self._row()
        rep = build([ok], {"sh600000": "独家品种"},
                    {"sh600000": fin(rev_yoy_q=5.0, cut_yoy_q=3.0)})
        self.assertEqual(rep["rows"][0]["tier"], "buy")
        self.assertEqual(rep["counts"]["buy"], 1)

    def test_unknown_gate_does_not_block_buy(self):
        """某条算不出来（这里缺单季营收同比）不影响分档：未核实也不挡买入。"""
        from stock_review_assess import build
        rep = build([self._row()], {"sh600000": "独家品种"},
                    {"sh600000": fin(cut_ttm=5e8, cut_cum=5e8,
                                     np_cum=5e8, cut_q=1e8)})   # 没有 rev_yoy_q
        self.assertEqual(rep["rows"][0]["tier"], "buy")
        self.assertEqual(rep["rows"][0]["gate_state"], "unknown")
        # 未核实只出现在「门槛」列，不往「提示」列里塞——那是原有内容。
        self.assertEqual(len(rep["rows"][0]["gates"]), 2)
        self.assertNotIn("门槛", " ".join(g["label"] for g in rep["rows"][0]["notes"]))

    def test_no_financials_keeps_old_behaviour(self):
        """不传财务数据 = 老行为：只有质量硬门槛，订单测试据此稳定。"""
        from stock_review_assess import build
        rep = build([self._row()], {"sh600000": "独家品种"}, None)
        self.assertEqual(rep["rows"][0]["gates"], [])
        self.assertEqual(rep["rows"][0]["tier"], "buy")
        self.assertEqual(rep["gate_stats"], [])


if __name__ == "__main__":
    unittest.main()
