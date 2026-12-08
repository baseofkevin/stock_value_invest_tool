# -*- coding: utf-8 -*-
"""报告渲染的回归：五节、无估值章节、利润率图与股本股东四图必须在。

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

    def test_shareholder_four_charts(self):
        sh = {"available": True, "as_of": "2026-09-30", "notes": [],
              "series": [], "charts": {}}
        for key, title, color in (
                ("institution", "机构持仓比例", "#1f5f8b"),
                ("holder", "股东户数", "#b45309"),
                ("north", "北向资金持股比例", "#0f766e"),
                ("qfii", "境外大型基金（QFII）持仓比例", "#6d4c9f")):
            sh["charts"][key] = {
                "title": title, "color": color, "conclusion": f"{title}结论",
                "points": [{"date": "2026-06-30", "label": "26Q2", "value": 10.0},
                           {"date": "2026-09-30", "label": "26Q3", "value": 12.0}],
            }
        html = render_html(helpers.render_data(shareholder=sh))
        self.assertIn("四、股本股东", html)
        self.assertEqual(html.count('class="chart-panel"'), 4)
        self.assertIn("机构持仓比例结论", html)
        self.assertIn("北向资金持股比例结论", html)

    def test_old_valuation_decision_is_normalized(self):
        """旧 report_src 里存的是 Q×V 结论，实时渲染必须翻成纯质量结论。"""
        self.assertNotIn("好公司，等价格", self.html)
        self.assertIn("质量良好", self.html)


if __name__ == "__main__":
    unittest.main()
