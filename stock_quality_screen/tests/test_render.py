# -*- coding: utf-8 -*-
"""报告渲染的回归：五节、无估值章节、利润率图与股本股东三图必须在。

2026-12-07 拆分时删掉了 V 相关渲染，却漏了 `_margin_chart` 和
`QUALITY_WEIGHT_TEXT`。看板的实时渲染子进程因此报错，路由静默退回
`report_html` 快照——旧快照里还带着「三、企业估值与机构预期」。
这个测试用当前代码直接渲染，失败就说明实时渲染又断了。
"""
import re
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
from screen.compute import _margin_trend
from screen.render import render_html


class TestQualityRender(unittest.TestCase):
    def setUp(self):
        self.html = render_html(helpers.render_data())

    def test_five_sections(self):
        heads = re.findall(r"<h2>(.*?)</h2>", self.html)
        self.assertEqual(heads, ["一、生意本身", "二、经营质量与风险",
                                 "三、综合评分", "四、股本股东", "五、后续跟踪"])

    def test_no_old_valuation_section(self):
        self.assertNotIn("企业估值与机构预期", self.html)
        self.assertNotIn("<h2>三、综合评分：", self.html)

    def test_margin_chart_rendered(self):
        data = helpers.render_data(financials={
            "annual": [], "structure": {},
            "margin_trend": {"points": [
                {"label": "2025Q1", "gross": 40.0, "net": 18.0,
                 "revenue": 4e8, "ocf": 1e8},
                {"label": "2025Q2", "gross": 41.0, "net": 19.0,
                 "revenue": 4.4e8, "ocf": 1.2e8},
            ]},
        })
        html = render_html(data)
        self.assertIn("近 5 年季度毛利率/净利率/营业收入/经营现金流净额趋势", html)
        self.assertIn("单季口径", html)
        self.assertIn("<svg", html)
        self.assertIn("营业收入（右轴，亿元）", html)
        self.assertIn("经营现金流净额（右轴，亿元）", html)

    def test_margin_ocf_backfill_for_old_payload(self):
        """旧 report_src 的 margin_trend 没 ocf，但 quarter_series 有 ocf_q。"""
        data = helpers.render_data(financials={
            "annual": [], "structure": {},
            "margin_trend": {"points": [
                {"date": "2026-06-30", "label": "26Q2", "revenue": 4e8,
                 "gross": 40.0, "net": 18.0},
            ]},
            "quarter_series": {"points": [
                {"date": "2026-06-30", "ocf_q": 1.5e8},
            ]},
        })
        html = render_html(data)
        self.assertIn('stroke="#7B1FA2"', html)
        self.assertIn("stroke-dasharray", html)
        self.assertIn("经营现金流净额 1.50 亿", html)

    def test_margin_trend_includes_ocf(self):
        merged = {
            "2026-06-30": {
                "income": {"OperatingRevenue_Q": 100.0, "OperatingCost_Q": 40.0,
                           "NPParentCompanyOwners_Q": 20.0},
                "cashflow": {"NetOperateCashFlow_Q": 30.0},
            },
        }
        trend = _margin_trend(merged)
        point = trend["points"][0]
        self.assertEqual(point["revenue"], 100.0)
        self.assertEqual(point["ocf"], 30.0)
        self.assertAlmostEqual(point["gross"], 60.0)

    def test_footer_uses_quality_weight_text(self):
        self.assertIn("质量分 Q：", self.html)

    def test_shareholder_three_charts_without_qfii(self):
        """2026-12-09 需求方要求：删掉 QFII 图，只留三张。"""
        sh = {"available": True, "as_of": "2026-09-30", "notes": [],
              "series": [{"date": "2026-09-30", "label": "26Q3"}], "charts": {}}
        for key, title, color in (
                ("institution", "机构持仓比例", "#1f5f8b"),
                ("holder", "股东户数", "#b45309"),
                ("north", "北向资金持股比例", "#0f766e")):
            sh["charts"][key] = {
                "title": title, "color": color, "conclusion": f"{title}结论",
                "points": [{"date": "2026-06-30", "label": "26Q2", "value": 10.0},
                           {"date": "2026-09-30", "label": "26Q3", "value": 12.0}],
            }
        html = render_html(helpers.render_data(shareholder=sh))
        self.assertIn("四、股本股东", html)
        self.assertEqual(html.count('class="chart-panel"'), 3)
        self.assertIn("机构持仓比例结论", html)
        self.assertIn("北向资金持股比例结论", html)
        self.assertNotIn("QFII", html)

    def test_shareholder_charts_stack_one_per_row(self):
        """2026-12-09 需求：三张柱状图改成上下三行，不再两列并排。

        季度动辄上百根，两列并排会把柱子压成一条线；这里钉的是容器类名
        （`.chart-grid.one` 是单列，`.two` 才是两列），换回两列就会红。
        """
        sh = {"available": True, "as_of": "2026-09-30", "notes": [],
              "series": [{"date": "2026-09-30", "label": "26Q3"}], "charts": {}}
        for key, title, color in (
                ("institution", "机构持仓比例", "#1f5f8b"),
                ("holder", "股东户数", "#b45309"),
                ("north", "北向资金持股比例", "#0f766e")):
            sh["charts"][key] = {
                "title": title, "color": color, "conclusion": f"{title}结论",
                "points": [{"date": "2026-09-30", "label": "26Q3", "value": 12.0}],
            }
        html = render_html(helpers.render_data(shareholder=sh))
        self.assertIn('class="chart-grid one"', html)
        self.assertNotIn('class="chart-grid two"', html)

    def test_axis_labels_never_collide(self):
        """100 个季度时角标不能叠：「每隔 k 根画一个」会取整到 3 造成 00Q202Q3。"""
        points = [{"date": f"20{2000 + i // 4}-{(i % 4 + 1) * 3:02d}-30",
                   "label": f"{(2000 + i // 4) % 100:02d}Q{i % 4 + 1}",
                   "value": 10.0 + i % 7} for i in range(100)]
        sh = {"available": True, "as_of": "2026-09-30", "notes": [], "series": [],
              "charts": {"holder": {"title": "股东户数", "color": "#b45309",
                                    "conclusion": "户数结论", "points": points}}}
        html = render_html(helpers.render_data(shareholder=sh))
        labels = [float(x) for x in re.findall(
            r'<text class="tick" x="([\d.]+)" y="[\d.]+" text-anchor="middle"', html)]
        self.assertGreater(len(labels), 5)
        gaps = [b - a for a, b in zip(sorted(labels), sorted(labels)[1:])]
        self.assertGreaterEqual(min(gaps), 30.0)     # viewBox 单位，宽度约 22

    def test_shareholder_mentions_all_quarters(self):
        sh = {"available": True, "as_of": "2026-09-30", "notes": [],
              "series": [{"date": f"20{i}-09-30", "label": f"{i}Q3"} for i in range(10, 27)],
              "charts": {"holder": {
                  "title": "股东户数", "color": "#b45309", "conclusion": "户数结论",
                  "points": [{"date": f"20{i}-09-30", "label": f"{i}Q3", "value": 10.0}
                             for i in range(10, 27)]}}}
        html = render_html(helpers.render_data(shareholder=sh))
        self.assertIn("全部季度（共 17 季）", html)

    def test_old_valuation_decision_is_normalized(self):
        """旧 report_src 里存的是 Q×V 结论，实时渲染必须翻成纯质量结论。"""
        self.assertNotIn("好公司，等价格", self.html)
        self.assertIn("质量良好", self.html)


class TestDiagnosisBlock(unittest.TestCase):
    """第二节第 2 块「4象限企业发展趋势解读」：有两年年报就画，没有就降级成一句。"""

    ANNUAL = [
        helpers.annual_row(year=2024, revenue=100e8, gross_margin=30.0, ar=15e8,
                           cash=30e8, inventory=18e8, payable=20e8, debt=10e8,
                           fixed_asset=40e8, construction=2e8, sell_expense=8e8),
        helpers.annual_row(year=2025, revenue=130e8, gross_margin=33.0, ar=45e8,
                           cash=40e8, inventory=20e8, payable=22e8, debt=14e8,
                           fixed_asset=42e8, construction=2e8, sell_expense=9e8),
    ]

    def test_block_rendered(self):
        html = render_html(helpers.render_data(
            financials={"annual": self.ANNUAL, "structure": {}}))
        self.assertIn("2、4象限企业发展趋势解读（2025 年报 vs 2024 年报）", html)
        self.assertIn("量价齐升", html)
        self.assertIn('<table class="diag">', html)
        self.assertIn("增长含赊销", html)
        self.assertIn("收入增长伴随账期拉长", html)
        self.assertIn("不进 Q 分", html)

    def test_block_is_inside_section_two(self):
        html = render_html(helpers.render_data(
            financials={"annual": self.ANNUAL, "structure": {}}))
        two = html.split("<h2>二、经营质量与风险")[1].split("<h2>三、综合评分")[0]
        self.assertIn("4象限企业发展趋势解读", two)

    def test_two_blocks_are_numbered_in_order(self):
        """第二节必须明确分成 1（14 项信号检查）与 2（4象限趋势解读）两块。"""
        html = render_html(helpers.render_data(
            financials={"annual": self.ANNUAL, "structure": {}}))
        two = html.split("<h2>二、经营质量与风险")[1].split("<h2>三、综合评分")[0]
        first = two.find("<h3>1、14 项企业质量信号检查</h3>")
        second = two.find("<h3>2、4象限企业发展趋势解读")
        self.assertGreaterEqual(first, 0)
        self.assertGreater(second, first)
        # 一票否决位的脚注属于第 1 块，不能被挪到第 2 块之后
        self.assertLess(two.find("一票否决位"), second)

    def test_check_block_shows_period_basis(self):
        """第 1 块要把比较期写在表上方，否则“同比”会被读成年报同比。"""
        html = render_html(helpers.render_data(financials={
            "annual": self.ANNUAL, "structure": {},
            "check": {"kind": "interim", "label": "2026 半年报 vs 2025 半年报"},
        }))
        self.assertIn("按 <b>2026 半年报 vs 2025 半年报</b> 口径计算", html)

    def test_score_section_labels_annual_span_and_check_basis(self):
        """第三节要同时写明 Q 的年报区间与第二节检查口径，避免两个期别被读混。"""
        html = render_html(helpers.render_data(
            financials={"annual": [{"year": y} for y in range(2021, 2026)],
                        "check": {"label": "2026 半年报 vs 2025 半年报"}},
            quality={"score": 72.3, "grade": "良好", "coverage": 100.0,
                     "period": "2021–2025 年报"},
            risks={"checks": []},
        ))
        self.assertIn("按 <b>2021–2025 年报</b> 计算", html)
        self.assertIn("风险检查 0/0 已知（2026 半年报 vs 2025 半年报 口径）", html)
        self.assertIn("风险命中不直接扣 Q", html)

    def test_fallback_without_annual(self):
        html = render_html(helpers.render_data())
        self.assertIn("4象限企业发展趋势解读", html)
        self.assertIn("无法做「本期 vs 上期」", html)

    def test_financial_stock_skipped(self):
        html = render_html(helpers.render_data(
            financials={"annual": self.ANNUAL, "structure": {}},
            quality={"score": None, "not_applicable": True}))
        self.assertIn("金融股口径不适用", html)

    def test_half_year_used_when_annual_not_out(self):
        """年报没出：标题要写半年报，并说明天数按 181 天折算。"""
        periods = [
            helpers.annual_row(date="2025-06-30", revenue=50e8, gross_margin=30.0,
                               cash=14e8),
            helpers.annual_row(date="2026-06-30", revenue=65e8, gross_margin=33.0,
                               cash=16e8),
        ]
        html = render_html(helpers.render_data(
            financials={"annual": self.ANNUAL, "structure": {}, "periods": periods}))
        self.assertIn("2、4象限企业发展趋势解读（2026 半年报 vs 2025 半年报）", html)
        self.assertIn("按 181 天折算", html)


if __name__ == "__main__":
    unittest.main()
