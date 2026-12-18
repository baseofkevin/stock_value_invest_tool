# -*- coding: utf-8 -*-
"""报告渲染：第二节只摆估值分与估值结论，不重复质量分 Q。"""
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
from screen import render


class TestValuationSection(unittest.TestCase):
    def _section(self, **extra):
        data = helpers.render_data(
            quality_ref={"q": 48.5, "q_grade": "偏弱", "available": True},
            valuation_score={"score": None, "grade": "数据不足",
                             "parts": [], "historical": {}},
            decision={"key": "unknown", "label": "数据不足，不下结论",
                      "reason": "估值分无法计算：缺机构目标价/预测 PE 或未来净利增速"},
            **extra,
        )
        html = render.render_html(data)
        return html.split("二、估值分与结论", 1)[1].split("</section>", 1)[0]

    def test_only_v_and_conclusion_cards(self):
        section = self._section()
        self.assertIn("估值分 V", section)
        self.assertIn("结论", section)
        self.assertNotIn("质量分 Q", section)
        self.assertNotIn("48.5", section)          # Q 不在这一节重复展示
        self.assertNotIn("决策规则", section)       # 矩阵说明不占报告正文
        self.assertNotIn("一致性闸门", section)

    def test_missing_v_explains_itself(self):
        self.assertIn("估值分无法计算", self._section())

    def test_legacy_generic_reason_is_clarified(self):
        data = helpers.render_data(
            quality_ref={"q": 48.5, "q_grade": "偏弱", "available": True},
            valuation_score={"score": None, "grade": "数据不足",
                             "parts": [], "historical": {}},
            decision={"key": "unknown", "label": "数据不足，不下结论",
                      "reason": "质量分或估值分无法计算"},
        )
        section = render.render_html(data).split("二、估值分与结论", 1)[1]
        self.assertNotIn("质量分或估值分无法计算", section)
        self.assertIn("估值分无法计算", section)

    def test_no_tracking_section(self):
        """2026-12-09 需求方要求删掉「三、后续跟踪」——报告只留两节。"""
        html = render.render_html(helpers.render_data(
            tracking=[{"metric": "PE 分位", "current": "20%",
                       "threshold": "< 80%", "frequency": "每月"}]))
        self.assertNotIn("后续跟踪", html)
        self.assertEqual(html.count("<section>"), 2)
        self.assertNotIn("PE 分位", html)


class TestValuationOnlyConclusion(unittest.TestCase):
    """2026-12-09 需求方确认：结论只回答「贵不贵」，不得出现质量/买卖口径。"""

    CHEAP_PARTS = [
        {"label": "PE/PB/PS 历史分位", "score": 70.0, "max": 50,
         "raw": "PB P20 · PS P40 → 中位 P30"},
        {"label": "机构目标价空间", "score": 100.0, "max": 10,
         "raw": "目标价 13.00 元（+30.0%）"},
        {"label": "3 年现金底线（市值/底线）", "score": 60.0, "max": 10,
         "raw": "市值/底线 1.20x"},
    ]

    def _html(self, score, grade, parts=None, vscore=None, **extra):
        if vscore is None:
            vscore = {"score": score, "grade": grade,
                      "parts": parts if parts is not None else self.CHEAP_PARTS,
                      "method": "combined", "method_label": "综合口径"}
        data = helpers.render_data(
            valuation_score=vscore,
            # 决策矩阵的结论仍在 data 里（要写库），但页面上不许出现
            decision={"key": "buy", "label": "推荐买入",
                      "reason": "质量好且估值便宜"},
            **extra,
        )
        return render.render_html(data)

    def test_badge_and_section_use_valuation_verdict(self):
        html = self._html(77.7, "低估")
        section = html.split("二、估值分与结论", 1)[1].split("</section>", 1)[0]
        self.assertIn('<span class="badge cheap"', html)      # 页首徽章同步
        self.assertIn("估值低估", html)
        self.assertIn("估值结论", section)
        self.assertIn("估值低估", section)

    def test_no_quality_or_buy_words_anywhere(self):
        html = self._html(77.7, "低估")
        for word in ("推荐买入", "质量好", "好公司", "小仓", "回避", "质量分 Q"):
            with self.subTest(word=word):
                self.assertNotIn(word, html)

    def test_reason_names_the_driver_and_scopes_itself(self):
        section = self._html(77.7, "低估").split("二、估值分与结论", 1)[1]
        self.assertIn("最便宜的一项是机构目标价空间", section)
        self.assertIn("只看估值分，不含企业质量", section)

    def test_expensive_side_names_the_worst_part(self):
        html = self._html(30.0, "明显高估")
        self.assertIn('<span class="badge pricey"', html)
        self.assertIn("最贵的一项是", html)

    def test_fair_band_says_it_sits_in_the_middle(self):
        section = self._html(58.0, "合理").split("二、估值分与结论", 1)[1]
        self.assertIn("综合落在中段", section)

    def test_financial_stock_has_no_valuation_conclusion(self):
        html = self._html(None, "金融股不适用", vscore={
            "score": None, "grade": "金融股不适用", "parts": [],
            "not_applicable": True, "historical": {}})
        self.assertIn('<span class="badge unknown"', html)
        self.assertIn("金融股不适用估值分", html)


class TestPriceRangeSection(unittest.TestCase):
    """第一节第 5 小节：只展示，排在现金估值之后、第二节结论之前。"""

    def _html(self, pr):
        return render.render_html(helpers.render_data(price_range=pr))

    def test_shows_check_and_actual_window(self):
        html = self._html({
            "available": True, "current": 12.34, "high": 30.0,
            "high_date": "2024-05-10", "low": 10.0,
            "low_date": "2025-01-02", "span": 20.0, "threshold": 16.67,
            "below": True, "bars": 755, "start": "2023-10-26",
            "end": "2026-12-04", "years": 3.2, "covers_10y": False,
            "basis": "raw",
        })
        self.assertIn("5、股价在过去几年区间位置", html)
        self.assertIn("股价区间位置", html)
        self.assertIn("可用历史约 3.2 年", html)
        self.assertIn("库内历史不足 10 年，按全部可用数据计算", html)
        self.assertIn("下三分之一上沿 = 最低价 + 差 × 1/3", html)
        self.assertIn("<b>满足</b>「当前价位于区间下三分之一」", html)
        self.assertIn("只展示，不进入 V 与结论", html)
        self.assertGreater(html.index("5、股价在过去几年区间位置"),
                           html.index("3、用现金扣除与底线估值方式对企业进行估值"))
        self.assertLess(html.index("5、股价在过去几年区间位置"),
                        html.index("二、估值分与结论"))

    def test_false_case_says_not_satisfied(self):
        html = self._html({
            "available": True, "current": 25.0, "high": 30.0,
            "high_date": "2024-05-10", "low": 10.0,
            "low_date": "2025-01-02", "span": 20.0, "threshold": 16.67,
            "below": False, "bars": 755, "start": "2023-10-26",
            "end": "2026-12-04", "years": 3.2, "covers_10y": False,
        })
        self.assertIn("<b>不满足</b>「当前价位于区间下三分之一」", html)

    def test_unavailable_degrades_with_reason(self):
        html = self._html({"available": False, "reason": "库里没有日 K 数据"})
        self.assertIn("5、股价在过去几年区间位置", html)
        self.assertIn("股价区间位置", html)
        self.assertIn("不适用", html)
        self.assertIn("库里没有日 K 数据", html)

    def test_old_data_without_key_is_silent(self):
        self.assertNotIn("股价区间位置", render.render_html(helpers.render_data()))


class TestTurnoverSection(unittest.TestCase):
    """第一节第 1 小节增加历史换手率曲线；曲线只展示，分位按 10 分进 V。"""

    def _html(self, turnover):
        return render.render_html(helpers.render_data(turnover=turnover))

    def test_curve_and_current_percentile_are_shown(self):
        html = self._html({
            "available": True, "current": 0.31, "percentile": 68.8,
            "score": 31.2, "sample_weeks": 150, "points": 150,
            "chart": {
                "points": [{"date": "2026-11-28", "turnover": 0.29},
                           {"date": "2026-12-04", "turnover": 0.33}],
                "start": "2026-11-28", "end": "2026-12-04",
                "count": 2, "span_years": 0.02,
            },
        })
        self.assertIn("历史换手率（周均）", html)
        self.assertIn("当前 20 日均换手 0.310%", html)
        self.assertIn("历史分位 P69", html)
        self.assertIn("已按 10 分权重进入 V", html)
        self.assertIn("<svg", html)

    def test_unavailable_degrades_with_reason(self):
        html = self._html({"available": False, "reason": "历史换手率样本仅 20 周"})
        self.assertIn("历史换手率（周均）", html)
        self.assertIn("不适用", html)
        self.assertIn("样本仅 20 周", html)


class TestCombinedSection(unittest.TestCase):
    """综合口径要摆出六项权重与三块门槛，不能只说一句总分。"""

    def test_composition_table_lists_weights_and_criteria(self):
        parts = [
            {"label": "PE/PB/PS 历史分位", "score": 70.0, "max": 50,
             "raw": "PB P20 · PS P40 → 中位 P30"},
            {"label": "机构目标价空间", "score": 100.0, "max": 10,
             "raw": "目标价 13.00 元（+30.0%）"},
            {"label": "预测 PE 相对当前 PE", "score": 100.0, "max": 10,
             "raw": "当前 20.00x → 2026E 16.00x"},
            {"label": "预期未来净利增速", "score": 81.7, "max": 10,
             "raw": "未来 3 年均值 +17.7%"},
            {"label": "扣现金 PE", "score": 75.0, "max": 10,
             "raw": "扣现金 PE 10.00x（市值 − 货币资金）"},
            {"label": "3 年现金底线（市值/底线）", "score": 70.0, "max": 10,
             "raw": "市值/底线 0.80x（安全边际 +20.0%）"},
        ]
        data = helpers.render_data(
            valuation_score={
                "score": 77.7, "grade": "明显低估", "coverage": 100.0,
                "parts": parts, "method": "combined",
                "method_label": "综合口径", "fallback": False,
                "historical": {"available": True, "score": 70.0,
                               "median_percentile": 30.0},
            },
            decision={"key": "buy", "label": "推荐买入",
                      "reason": "质量好且估值便宜"},
        )
        html = render.render_html(data)
        section = html.split("二、估值分与结论", 1)[1].split("</section>", 1)[0]
        for text in ("估值分构成（综合口径）", "历史估值位置 50%",
                     "机构预期 30%", "现金底线 20%", "扣现金 PE 10",
                     "3 年现金底线 10：市值/底线 1x→100", "<th>权重</th>",
                     "历史分位要求至少 2 个口径"):
            with self.subTest(text=text):
                self.assertIn(text, section)


class TestFallbackSection(unittest.TestCase):
    """没有机构预期时，第二节要说明 V 用的是历史分位还是现金底线。"""

    def _html(self, **v):
        base = {
            "score": 45.0, "grade": "偏高", "coverage": 0.0,
            "parts": [{"label": "PE/PB/PS 历史分位中位数",
                       "score": 45.0, "raw": "PB P44 · PS P66 → 中位 P55"}],
            "method": "historical_percentile",
            "method_label": "PE/PB/PS 历史分位",
            "fallback": True,
            "historical": {"available": True, "score": 45.0,
                           "grade": "中偏高", "verdict": "略偏贵",
                           "median_percentile": 55.0, "sample_weeks": 252,
                           "metrics": [{"label": "PB", "percentile": 44.0},
                                       {"label": "PS(TTM)", "percentile": 66.0}]},
        }
        base.update(v)
        data = helpers.render_data(
            valuation_score=base,
            decision={"key": "expensive", "label": "好公司，但偏贵，等价格",
                      "reason": "质量通过，估值偏贵"},
        )
        html = render.render_html(data)
        return html.split("二、估值分与结论", 1)[1].split("</section>", 1)[0]

    def test_historical_fallback_is_marked_as_used(self):
        section = self._html()
        self.assertIn("估值分 V（PE/PB/PS 历史分位）", section)
        self.assertIn("历史分位已直接用于计算 V", section)
        self.assertNotIn("只展示，不进入 V 与结论", section)
        self.assertIn("100 − PE/PB/PS 历史分位中位数", section)

    def test_cash_fallback_explains_the_anchor(self):
        section = self._html(
            method="cash_anchor", method_label="3 年现金底线",
            parts=[{"label": "3 年现金底线安全边际", "score": 70.0,
                    "raw": "安全边际 +20.0%；市值/底线 0.80x"}],
            historical={"available": False, "reason": "样本不足"},
        )
        self.assertIn("估值分 V（3 年现金底线）", section)
        self.assertIn("现金底线安全边际", section)
        self.assertIn("可计分项不足两项", section)


if __name__ == "__main__":
    unittest.main()
