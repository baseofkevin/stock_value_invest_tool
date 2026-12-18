# -*- coding: utf-8 -*-
"""报告第一节第 4 小节「企业的基本面底」：口径、降级、渲染与看板明细的回归测试。

这里最该守住的不是某个数字，而是三条口径边界：

1. **单季 vs 累计**：累计扣非/累计 ROE 年内自然递增，拿它跨季比会读出
   一串永远在涨的假改善。所以只认 `_Q` / TTM 字段，缺失时用同年累计差分
   补单季，绝不拿归母净利冒充扣非。
2. **同比按上年同季**：财报可能缺某一季，用 `i-4` 会错位，必须按日期找
   同月同日。
3. **判的是「还在不在恶化」**：同比为正但增速小幅回落只能算企稳，不能
   叫「边际改善」；只有增速明确连续抬升才叫改善。

另外守住展示边界：④ 护城河整条删除（三组观察、页面不出现），旧数据没有
明细时静默/降级，以及这一块不进 Q/V/结论。
"""
import unittest

from tests import helpers
from screen import compute, detail, fundamental_bottom as fb, render, score
import config


def _dates(n: int = 12) -> list[str]:
    """连续 n 个报告期，日期是真实的季末（03-31 / 06-30 / 09-30 / 12-31）。"""
    out = []
    for i in range(n):
        y, q = 2021 + i // 4, i % 4 + 1
        out.append(f"{y}-{q * 3:02d}-{31 if q in (1, 4) else 30}")
    return out


def _points(n: int = 12, **over) -> list[dict]:
    points = []
    for i, d in enumerate(_dates(n)):
        points.append({
            "date": d, "label": f"{d[2:4]}Q{int(d[5:7]) // 3}",
            "revenue_q": 10e8 * (1 + 0.02 * i),
            "deducted_q": 1e8 * (1 + 0.05 * i),
            "ocf_q": 0.8e8 * (1 + 0.05 * i),
            "ocf_ttm": 4e8 * (1 + 0.04 * i),
            "np_ttm": 3e8 * (1 + 0.03 * i),
            "revenue_ttm": 40e8 * (1 + 0.02 * i),
            "roe_ttm": 12.0 + 0.1 * i,
            "gross_q": 40.0 + 0.2 * i,
            "net_q": 10.0 + 0.1 * i,
            "ar": 1.5e8, "receivable_fin": 0.0, "inventory": 2e8,
        })
    for key, seq in over.items():
        for i, v in enumerate(list(seq)[:n]):
            points[i][key] = v
    return points


def _annual() -> list[dict]:
    return [{"year": 2021 + i, "roe": 11.0 + 0.5 * i,
             "ocf": 1.4e8, "net_profit": 1.2e8} for i in range(5)]


def _data(points: list[dict] | None = None, **extra) -> dict:
    data = {
        "meta": {"code": "sh600519", "name": "测试公司", "industry": "白酒"},
        "quality": {"not_applicable": False},
        "financials": {"quarter_series": {"points": points or []},
                       "annual": _annual(), "structure": {},
                       "margin_trend": {"points": [], "count": 0}},
    }
    data.update(extra)
    return data


class TestDegrade(unittest.TestCase):
    """任何输入缺口都返回结构完整的降级结果，不能让整只股票出不了报告。"""

    def test_none_data(self):
        r = fb.build(None)
        self.assertTrue(r["available"])
        self.assertEqual(len(r["groups"]), 3)
        self.assertEqual(r["rows"], [])

    def test_missing_quarter_series(self):
        r = fb.build(_data([]))
        self.assertEqual(r["rows"], [])
        self.assertIn("季度序列仅 0 期", r["reason"])
        self.assertEqual([g["tone"] for g in r["groups"]], ["unknown"] * 3)

    def test_too_few_quarters(self):
        r = fb.build(_data(_points(5)))
        self.assertEqual(r["rows"], [])
        self.assertIn(f"少于 {config.FB_MIN_QUARTERS} 期", r["reason"])

    def test_financial_not_applicable(self):
        data = _data(_points())
        data["quality"] = {"not_applicable": True}
        r = fb.build(data)
        self.assertTrue(r["not_applicable"])
        self.assertEqual(r["verdict_tone"], "na")

    def test_partial_fields_do_not_raise(self):
        points = _points()
        for p in points:
            p["deducted_q"] = None
            p["ocf_ttm"] = None
            p["roe_ttm"] = None
        r = fb.build(_data(points))
        self.assertEqual(len(r["rows"]), config.FB_SHOW_QUARTERS)
        c0 = {c["label"]: c["status"] for c in r["groups"][0]["checks"]}
        c1 = {c["label"]: c["status"] for c in r["groups"][1]["checks"]}
        self.assertEqual(c0["单季扣非净利同比"], "unknown")
        self.assertEqual(c0["经营现金流(TTM)同比"], "unknown")
        self.assertEqual(c1["ROE(TTM)"], "unknown")


class TestQuarterSeries(unittest.TestCase):
    """compute._quarter_series：只放单季/TTM，缺失时用同年累计差分。"""

    def test_single_quarter_field_wins(self):
        merged = {
            "2025-03-31": {"income": {"NPDeductNonRecurringPL": 1e8},
                           "cashflow": {"NPDeductNonRecurringPL_Q": 1e8}},
            "2025-06-30": {"income": {"NPDeductNonRecurringPL": 2.5e8},
                           "cashflow": {"NPDeductNonRecurringPL_Q": 1.5e8}},
        }
        pts = compute._quarter_series(merged)["points"]
        self.assertEqual(pts[1]["deducted_q"], 1.5e8)
        # 累计值 2.5 亿不能被当成单季值
        self.assertNotEqual(pts[1]["deducted_q"], 2.5e8)

    def test_cumulative_diff_fallback(self):
        """没有 _Q 时用同年累计差分，Q2 单季 = 累计Q2 − 累计Q1。"""
        merged = {
            "2025-03-31": {"income": {"NPDeductNonRecurringPL": 1e8}},
            "2025-06-30": {"income": {"NPDeductNonRecurringPL": 2.5e8}},
            "2025-09-30": {"income": {"NPDeductNonRecurringPL": 4.0e8}},
        }
        pts = compute._quarter_series(merged)["points"]
        self.assertEqual(pts[0]["deducted_q"], 1e8)
        self.assertEqual(pts[1]["deducted_q"], 1.5e8)
        self.assertEqual(pts[2]["deducted_q"], 1.5e8)

    def test_cross_year_no_diff(self):
        """跨年不差分：年初累计已重置，Q1 的累计就是单季。"""
        merged = {
            "2024-12-31": {"income": {"NPDeductNonRecurringPL": 8e8}},
            "2025-03-31": {"income": {"NPDeductNonRecurringPL": 2e8}},
        }
        pts = compute._quarter_series(merged)["points"]
        self.assertEqual(pts[-1]["deducted_q"], 2e8)

    def test_margin_trend_shape_unchanged(self):
        """新序列是另一个键，不能污染第一节画图用的 margin_trend。"""
        row = {"EndDate": "2025-03-31", "OperatingRevenue_Q": 10e8,
               "OperatingCost_Q": 6e8, "NPParentCompanyOwners_Q": 1e8}
        bundle = {"tool": "data_finance", "params": {"code": "sh600519"},
                  "response": {"data": {"sh600519": {
                      "income": [row], "balance": [], "cashflow": []}}}}
        fin = compute.build_financials([bundle], "sh600519")
        self.assertEqual(set(["revenue", "gross", "net", "date", "label"]),
                         set(fin["margin_trend"]["points"][0]))
        self.assertIn("quarter_series", fin)


class TestDirection(unittest.TestCase):
    """方向判定与同比匹配。"""

    def test_clear_rebound_is_improving(self):
        st, _ = fb._direction([-30.0, -10.0, 10.0],
                              "improving", "deteriorating")
        self.assertEqual(st, "improving")

    def test_narrowing_loss_is_bottomed(self):
        st, _ = fb._direction([-30.0, -20.0, -10.0],
                              "improving", "deteriorating")
        self.assertEqual(st, "bottomed")

    def test_positive_but_slowing_is_not_improving(self):
        """+16%→+15.4%→+14.8% 是企稳，不是「边际改善」。"""
        st, _ = fb._direction([16.0, 15.4, 14.8],
                              "improving", "deteriorating")
        self.assertEqual(st, "bottomed")

    def test_one_up_one_down_is_mixed(self):
        """+24pct 后 -13pct：只有一季改善，不够「连续 2 季」。"""
        st, _ = fb._direction([-35.5, -11.5, -25.1],
                              "improving", "deteriorating")
        self.assertEqual(st, "mixed")

    def test_flat_then_up_is_not_two_consecutive(self):
        st, _ = fb._direction([0.0, 10.0, 10.0],
                              "improving", "deteriorating")
        self.assertEqual(st, "mixed")

    def test_continuing_decline_is_deteriorating(self):
        st, _ = fb._direction([-10.0, -20.0, -30.0],
                              "improving", "deteriorating")
        self.assertEqual(st, "deteriorating")

    def test_hole_in_last_three_is_unknown(self):
        st, note = fb._direction([1.0, 2.0, 3.0, None, 5.0],
                                 "improving", "deteriorating")
        self.assertEqual(st, "unknown")
        self.assertIn("不完整", note)

    def test_too_few_points_is_unknown(self):
        st, note = fb._direction([1.0, 2.0], "improving", "deteriorating")
        self.assertEqual(st, "unknown")
        self.assertIn("不完整", note)

    def test_yoy_matches_same_quarter_not_i_minus_4(self):
        """缺一季时按日期找上年同季，不能错位成 i-4。"""
        pts = [p for p in _points(16) if p["date"] != "2023-06-30"]
        i = next(k for k, p in enumerate(pts) if p["date"] == "2024-06-30")
        self.assertIsNone(fb._same_quarter_index(pts, i))
        j = next(k for k, p in enumerate(pts) if p["date"] == "2024-09-30")
        self.assertEqual(pts[fb._same_quarter_index(pts, j)]["date"], "2023-09-30")

    def test_yoy_negative_base_treats_narrowing_loss_as_positive(self):
        self.assertGreater(fb._yoy(-1e8, -2e8), 0)
        self.assertLess(fb._yoy(-3e8, -2e8), 0)
        self.assertIsNone(fb._yoy(1e8, 0))


class TestGroups(unittest.TestCase):
    """三组判定与「④ 已删除」。"""

    def test_exactly_three_groups_and_no_moat(self):
        r = fb.build(_data(_points()))
        self.assertEqual(len(r["groups"]), 3)
        text = repr(r)
        self.assertNotIn("护城河", text)
        self.assertNotIn("市场份额", text)
        self.assertNotIn("客户留存", text)

    def test_roe_check_uses_ttm_value(self):
        pts = _points()
        pts[-1]["roe_ttm"] = 9.9
        r = fb.build(_data(pts))
        checks = r["groups"][1]["checks"]
        self.assertEqual(checks[0]["value_text"], "9.9%")

    def test_dropped_rows_are_gone(self):
        """2026-12-09 删掉四行：归母同比、年报 ROE 趋势、应收/存货增速差。"""
        r = fb.build(_data(_points()))
        labels = [c["label"] for g in r["groups"] for c in g["checks"]]
        self.assertNotIn("单季归母净利同比", labels)
        self.assertNotIn("年报 ROE 趋势", labels)
        self.assertNotIn("应收增速差", labels)
        self.assertNotIn("存货增速差", labels)
        self.assertEqual(len(r["groups"][0]["checks"]), 2)
        self.assertEqual(len(r["groups"][1]["checks"]), 3)
        self.assertEqual(len(r["groups"][2]["checks"]), 3)

    def test_low_ttm_cash_ni_marks_abnormal(self):
        pts = _points()
        pts[-1]["ocf_ttm"] = 0.2e8
        pts[-1]["np_ttm"] = 3e8
        r = fb.build(_data(pts))
        self.assertEqual(r["groups"][2]["tone"], "hit")
        self.assertEqual(r["verdict_tone"], "hit")

    def test_group_needs_two_confirmed_checks(self):
        """① 只有 2 项：一项确认、一项未知时不能显示「止跌」。"""
        pts = _points()
        for p in pts:
            p["ocf_ttm"] = None
        r = fb.build(_data(pts))
        g = r["groups"][0]
        self.assertEqual(g["status"], "unknown")
        self.assertIn("仅 1 项", g["headline"])

    def test_unknown_is_not_a_positive_vote(self):
        """② ROE 稳住、但毛利率/净利率都缺 → 只算 1 项确认，仍是数据不足。"""
        pts = _points()
        for p in pts:
            p["gross_q"] = None
            p["net_q"] = None
        r = fb.build(_data(pts))
        self.assertEqual(r["groups"][1]["status"], "unknown")

    def test_aggregate_requires_two_confirmations(self):
        self.assertEqual(fb._aggregate(["clean", "clean"], "clean")[0], "clean")
        st, note = fb._aggregate(["clean", "unknown"], "clean")
        self.assertEqual(st, "unknown")
        self.assertIn("需 ≥2 项", note)

    def test_ar_inventory_requires_two_of_three_quarters(self):
        """单季尖峰不算膨胀：最近 3 季只有 1 季超阈值时判 clean。"""
        pts = _points()
        # 让最后一个同比点差超阈值，前两个点差为 0（同比基数同步抬高）
        for i, p in enumerate(pts):
            p["revenue_ttm"] = 100.0
            p["ar"] = 0.0
            p["inventory"] = 0.0
        # i=9/10/11 的同比对象是 i=5/6/7；只让 i=11 的占比跳升
        pts[11]["ar"] = 10.0
        r = fb.build(_data(pts))
        self.assertEqual(r["groups"][2]["checks"][0]["status"], "clean")

    def test_ratio_excludes_receivables_financing(self):
        pts = _points(4)
        for p in pts:
            p["ar"] = 0.0
            p["inventory"] = 0.0
            p["receivable_fin"] = 1e8
        self.assertEqual(fb._ratio_series(pts), [0.0] * 4)

    def test_long_cash_ni_handles_loss_years(self):
        data = _data(_points())
        annual = data["financials"]["annual"]
        annual[0]["net_profit"] = -1e8
        annual[1]["net_profit"] = 0.0
        annual[2]["net_profit"] = -2e8
        r = fb.build(data)
        check = r["groups"][2]["checks"][1]
        self.assertEqual(check["status"], "unknown")
        self.assertIn("亏损", check["detail"])
        self.assertIn("需 ≥3 年", check["detail"])

    def test_long_cash_ni_notes_ocf_scope(self):
        r = fb.build(_data(_points()))
        check = r["groups"][2]["checks"][1]
        self.assertIn("OCF 为合并口径", check["detail"])
        self.assertIn("目标 1", check["threshold_text"])

    def test_long_cash_ni_below_threshold_marks_alert(self):
        data = _data(_points())
        for y in data["financials"]["annual"]:
            y["ocf"] = 0.4e8
            y["net_profit"] = 1.2e8
        r = fb.build(data)
        self.assertIn(r["groups"][2]["tone"], ("hit", "watch"))


class TestVerdict(unittest.TestCase):
    """小结必须由①②③的当前状态合成，不能另写一套旧结论。"""

    @staticmethod
    def _g(label, tone, headline=""):
        return {"label": label, "tone": tone, "headline": headline}

    def test_watch_names_the_group(self):
        text, tone = fb._verdict([
            self._g("① 盈利与现金流止跌", "watch", "部分指标走弱或方向不明"),
            self._g("② ROE 与利润率稳住", "clear", "稳住"),
            self._g("③ 应收存货与现金含量", "clear", "未见异常"),
        ])
        self.assertEqual(tone, "watch")
        self.assertIn("① 盈利与现金流止跌", text)
        self.assertIn("尚未确认止跌", text)

    def test_hit_names_the_group(self):
        text, tone = fb._verdict([
            self._g("① 盈利与现金流止跌", "clear", "止跌"),
            self._g("② ROE 与利润率稳住", "hit", "仍在恶化 / 有异常"),
            self._g("③ 应收存货与现金含量", "clear", "未见异常"),
        ])
        self.assertEqual(tone, "hit")
        self.assertIn("② ROE 与利润率稳住", text)

    def test_partial_data_is_not_swallowed(self):
        text, tone = fb._verdict([
            self._g("① 盈利与现金流止跌", "clear", "部分指标数据不足"),
            self._g("② ROE 与利润率稳住", "clear", "稳住"),
            self._g("③ 应收存货与现金含量", "clear", "未见异常"),
        ])
        self.assertEqual(tone, "clear")
        self.assertIn("① 盈利与现金流止跌", text)
        self.assertIn("尚不能视为完全确认", text)

    def test_unknown_names_the_group(self):
        text, tone = fb._verdict([
            self._g("① 盈利与现金流止跌", "unknown", "数据不足"),
            self._g("② ROE 与利润率稳住", "clear", "稳住"),
            self._g("③ 应收存货与现金含量", "clear", "未见异常"),
        ])
        self.assertEqual(tone, "unknown")
        self.assertIn("① 盈利与现金流止跌", text)


class TestIntegration(unittest.TestCase):
    """报告页、看板明细与计算链的挂接。"""

    def test_compute_scores_attaches_block(self):
        data = helpers.data_with_annual(helpers.annual_series(5))
        data["financials"]["quarter_series"] = {"points": _points()}
        out = score.compute_valuation(data, {"available": True, "q": 70.0})
        self.assertTrue(out["fundamental_bottom"]["available"])
        self.assertEqual(len(out["fundamental_bottom"]["groups"]), 3)

    def test_compute_scores_without_series_degrades(self):
        out = score.compute_valuation(helpers.data_with_annual(helpers.annual_series(5)), {"available": True, "q": 70.0})
        self.assertTrue(out["fundamental_bottom"]["available"])
        self.assertEqual(out["fundamental_bottom"]["rows"], [])

    def test_render_has_section(self):
        data = helpers.render_data(fundamental_bottom=fb.build(_data(_points())))
        html = render.render_html(data)
        self.assertIn("企业的基本面底", html)
        self.assertIn("单季扣非", html)
        self.assertIn("小结", html)
        self.assertNotIn("护城河", html)
        # 第三章四个子节：同为 18px、阿拉伯数字编号 1/2/3/4 连续
        style = 'style="font-size:18px;margin:26px 0 10px"'
        self.assertEqual(html.count(style), 4)
        for no, text in (("1", "PE/PB/PS/换手率 历史分位及走势图"),
                         ("2", "机构对企业未来盈利的预期"),
                         ("3", "用现金扣除与底线估值方式对企业进行估值"),
                         ("4", "企业的基本面底：盈利和现金流是否不再恶化")):
            self.assertIn(f"{style}>{no}、{text}</h3>", html)

    def test_render_footnote_matches_current_rules(self):
        """个股估值页脚注要写清 2/3 季、应收口径、亏损年剔除与 OCF 口径。"""
        html = render.render_html(helpers.render_data(
            fundamental_bottom=fb.build(_data(_points()))))
        self.assertIn("看近 3 季至少 2 季的同比点差", html)
        self.assertIn("单季尖峰不算膨胀", html)
        self.assertIn("不含应收款项融资", html)
        self.assertIn("亏损年剔除", html)
        self.assertIn("OCF 是合并口径、净利润是归母口径", html)

    def test_render_without_block_is_silent(self):
        """旧 data 没有这个键时不摆空表，也不破坏原有的三节报告。"""
        html = render.render_html(helpers.render_data())
        self.assertNotIn("企业的基本面底", html)
        self.assertIn("一、估值与机构预期", html)
        # 旧 data 不出现「幽灵 4、」，但原有三个子节仍是 18px 编号标题
        self.assertNotIn("4、企业的基本面底", html)
        self.assertEqual(html.count('style="font-size:18px;margin:26px 0 10px"'), 3)

    def test_price_state_summary(self):
        """3、末尾的股价状态小结：复述现成数值、口径限定、位置正确。"""
        anchors = [
            {"years": 3, "value_yi": 17.63, "per_share": 0.59,
             "margin_pct": -418.1, "cap_times": 5.2},
            {"years": 20, "value_yi": 21.41, "per_share": 0.71,
             "margin_pct": -326.6, "cap_times": 4.3},
        ]
        cv = {"market_cap_yi": 91.33, "cash_yi": 16.96,
              "cash_ratio_pct": 18.6, "anchors": anchors}
        html = render.render_html(helpers.render_data(
            cash_valuation=cv, forecast={"target_price": 2.99},
            fundamental_bottom=fb.build(_data(_points()))))
        self.assertIn("股价状态小结", html)
        self.assertIn("¥ 12.34", html)
        self.assertIn("总市值 91.33 亿元", html)
        self.assertIn("货币资金 16.96 亿元（占市值 18.6%）", html)
        self.assertIn("N=3~20 年对应底线价值 17.63~21.41 亿元", html)
        self.assertIn("每股底线 0.59~0.71 元", html)
        self.assertIn("市值为底线的 4.3~5.2 倍", html)
        self.assertIn("安全边际 -418.1%~-326.6%", html)
        self.assertIn("股价尚未进入现金底线区间", html)
        self.assertIn("现金底线与扣现金 PE 已按合计 20% 权重进入 V", html)
        # 位置：3、锚表之后、4、新块之前
        self.assertLess(html.index("3、用现金扣除"), html.index("股价状态小结"))
        self.assertLess(html.index("股价状态小结"), html.index("4、企业的基本面底"))

    def test_price_state_below_floor_and_degrade(self):
        """市值低于底线时状态词反向；无锚点时给降级句而不是空段。"""
        below = {"market_cap_yi": 91.33,
                 "anchors": [{"years": 3, "value_yi": 2000.0,
                              "per_share": 20.0, "margin_pct": 38.3,
                              "cap_times": 0.62}]}
        html = render.render_html(helpers.render_data(cash_valuation=below))
        self.assertIn("股价落在现金底线之下", html)
        self.assertIn("现价 12.34 元低于每股底线下沿 20.00 元", html)
        none = render.render_html(helpers.render_data(
            cash_valuation={"anchors": []}))
        self.assertIn("股价状态小结", none)
        self.assertIn("不适用（股价、市值或现金底线数据不足）", none)

    def test_render_refreshes_stored_block(self):
        """实时渲染不能照抄入库时那份派生块，要按当前代码重算。"""
        data = _data(_points())
        data["fundamental_bottom"] = {
            "available": True, "not_applicable": False, "rows": [],
            "groups": [{"label": "旧块", "checks": [
                {"label": "单季归母净利同比"},
                {"label": "年报 ROE 趋势"},
                {"label": "应收增速差"},
                {"label": "存货增速差"},
            ]}],
            "verdict": "旧结论",
        }
        out = render.refresh_derived(data)
        labels = [c["label"] for g in out["fundamental_bottom"]["groups"]
                  for c in g["checks"]]
        self.assertNotIn("单季归母净利同比", labels)
        self.assertNotIn("年报 ROE 趋势", labels)
        self.assertNotIn("应收增速差", labels)
        self.assertNotIn("存货增速差", labels)
        self.assertIn("应收+存货/营收(TTM)", labels)
        self.assertEqual(data["fundamental_bottom"]["groups"][0]["label"], "旧块")

    def test_render_refresh_without_series_keeps_stored_block(self):
        """旧入参没有季度序列：不动它，渲染器照旧降级。"""
        data = {"meta": {}, "fundamental_bottom": {"available": False}}
        self.assertIs(render.refresh_derived(data), data)

    def test_detail_has_block_and_degrades(self):
        full = detail.build_detail(_data(_points(), fundamental_bottom=fb.build(_data(_points()))))
        self.assertTrue(full["fundamental_bottom"]["available"])
        self.assertEqual(len(full["fundamental_bottom"]["rows"]), config.FB_SHOW_QUARTERS)
        self.assertEqual(len(full["fundamental_bottom"]["groups"]), 3)
        old = detail.build_detail({"meta": {}, "quality": {}, "valuation_score": {},
                                   "risks": {}, "data_quality": {}, "decision": {},
                                   "tracking": []})
        self.assertEqual(old.get("fundamental_bottom"), {})


if __name__ == "__main__":
    unittest.main()
