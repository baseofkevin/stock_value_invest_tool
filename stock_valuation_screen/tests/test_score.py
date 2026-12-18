# -*- coding: utf-8 -*-
"""V 分、历史分位、决策矩阵与数据前置条件。"""
import unittest

from tests import helpers
import config
import screen.score as score


def _data(*, price=10.0, pe=20.0, target=13.0, forecast_pe=16.0,
          growth=(20.0, 18.0, 15.0), net_profit=12e8, annual=None, **extra):
    data = helpers.data_with_annual(
        annual if annual is not None else helpers.annual_series(5),
        meta={"code": "sh600519", "name": "测试公司", "industry": "白酒",
              "price": price, "pe": pe},
        forecast={
            "available": True,
            "target_price": target,
            "coverage": 8,
            "forecasts": [
                {"year": 2026, "pe": forecast_pe,
                 "net_profit_yoy": growth[0], "net_profit_yi": 14.4},
                {"year": 2027, "pe": 13.5,
                 "net_profit_yoy": growth[1], "net_profit_yi": 17.0},
                {"year": 2028, "pe": 11.8,
                 "net_profit_yoy": growth[2], "net_profit_yi": 19.5},
            ],
        },
        valuation={"metrics": {}, "sample": {"points": 252}},
        **extra,
    )
    # forecast metrics needs financial base net_profit
    data["financials"]["annual"][0]["net_profit"] = net_profit
    return data


def _ctx(q=80.0, *, fatal=None, risks=None, blockers=None, coverage=8,
         available=True, not_applicable=False):
    return {
        "available": available,
        "q": q,
        "q_grade": "良好",
        "fatal": fatal or [],
        "risks": risks or [],
        "blockers": blockers or [],
        "institution_coverage": coverage,
        "not_applicable": not_applicable,
    }


class TestForecastMetrics(unittest.TestCase):
    def test_target_upside_pe_change_and_growth(self):
        m = score._forecast_metrics(_data())
        self.assertAlmostEqual(m["target_upside"], 30.0)
        self.assertAlmostEqual(m["pe_change"], 25.0)
        self.assertAlmostEqual(m["growth"], (20 + 18 + 15) / 3)
        self.assertEqual(m["growth_count"], 3)

    def test_missing_price_means_no_upside(self):
        m = score._forecast_metrics(_data(price=None))
        self.assertIsNone(m["target_upside"])

    def test_negative_base_profit_does_not_score_growth(self):
        m = score._forecast_metrics(_data(net_profit=-1e8))
        self.assertIsNone(m["growth"])
        self.assertIn("亏损", m["growth_reason"])

    def test_missing_forecast_pe(self):
        d = _data(forecast_pe=None)
        for f in d["forecast"]["forecasts"]:
            f.pop("pe", None)
        m = score._forecast_metrics(d)
        self.assertIsNone(m["pe_change"])


class TestValuationScore(unittest.TestCase):
    def test_all_inputs_gives_score_and_grade(self):
        v = score._valuation_score(_data())
        self.assertIsNotNone(v["score"])
        self.assertIn(v["grade"], ("明显低估", "低估", "合理", "偏高", "明显高估"))
        # 这份 fixture 只有机构三项目；历史/现金缺失，按可用权重归一。
        self.assertEqual(v["coverage"], 30.0)
        self.assertEqual(len(v["parts"]), 7)
        self.assertEqual(v["method_label"], "机构预期")
        self.assertFalse(v["fallback"])

    def test_no_target_and_no_pe_means_no_v(self):
        d = _data(target=None, forecast_pe=None)
        for f in d["forecast"]["forecasts"]:
            f.pop("pe", None)
        v = score._valuation_score(d)
        self.assertIsNone(v["score"])
        self.assertEqual(v["grade"], "数据不足")

    def test_missing_growth_means_no_v(self):
        d = _data(net_profit=-1e8)
        v = score._valuation_score(d)
        self.assertIsNone(v["score"])
        self.assertEqual(v["grade"], "数据不足")

    def test_high_growth_scores_higher(self):
        low = score._valuation_score(_data(growth=(-5, -5, -5)))
        high = score._valuation_score(_data(growth=(30, 30, 30)))
        self.assertGreater(high["score"], low["score"])


class TestFallbackValuation(unittest.TestCase):
    """没有机构未来盈利预期时：历史分位优先，现金底线兜底。"""

    @staticmethod
    def _no_institution(**kw):
        d = _data(target=None, forecast_pe=None, net_profit=-1e8, **kw)
        for f in d["forecast"]["forecasts"]:
            f.pop("pe", None)
        return d

    @staticmethod
    def _m(label, pct):
        return {"label": label, "percentile": pct, "current": 1.0, "points": 252}

    def test_historical_percentile_becomes_v(self):
        d = self._no_institution()
        d["valuation"] = {"metrics": {"pb": self._m("PB", 44.0),
                                      "ps": self._m("PS(TTM)", 66.0)},
                          "sample": {"points": 252}}
        v = score._valuation_score(d)
        self.assertEqual(v["method"], "historical_percentile")
        self.assertTrue(v["fallback"])
        self.assertEqual(v["score"], 45.0)
        self.assertEqual(len(v["parts"]), 1)
        self.assertIn("中位 P55", v["parts"][0]["raw"])

    def test_historical_fallback_reaches_decision(self):
        d = self._no_institution()
        d["valuation"] = {"metrics": {"pb": self._m("PB", 44.0),
                                      "ps": self._m("PS(TTM)", 66.0)},
                          "sample": {"points": 252}}
        r = score.compute_valuation(d, _ctx(q=80.0))
        self.assertEqual(r["valuation_score"]["score"], 45.0)
        self.assertNotEqual(r["decision"]["key"], "unknown")

    def test_wide_spread_still_usable_as_fallback(self):
        """严格参考分会因跨度大拒绝；机构预期缺失时仍按中位数兜底。"""
        d = self._no_institution()
        d["valuation"] = {"metrics": {"pb": self._m("PB", 1.4),
                                      "ps": self._m("PS(TTM)", 84.4)},
                          "sample": {"points": 458}}
        v = score._valuation_score(d)
        self.assertEqual(v["method"], "historical_percentile")
        self.assertEqual(v["score"], 57.1)
        self.assertIn("兜底", v["fallback_reason"])
        self.assertIn("兜底", v["parts"][0]["raw"])

    def test_cash_anchor_when_history_unavailable(self):
        d = self._no_institution()
        d["valuation"] = {"metrics": {}, "sample": {"points": 0}}
        d["cash_valuation"] = {
            "applicable": True,
            "anchors": [{"years": 3, "margin_pct": 20.0, "cap_times": 0.8,
                         "value_yi": 100.0, "per_share": 10.0}],
        }
        v = score._valuation_score(d)
        self.assertEqual(v["method"], "cash_anchor")
        self.assertTrue(v["fallback"])
        self.assertEqual(v["score"], 70.0)
        self.assertEqual(v["grade"], "低估")
        self.assertIn("3 年现金底线", v["parts"][0]["label"])

    def test_history_and_cash_are_combined_not_preferred(self):
        d = self._no_institution()
        d["valuation"] = {"metrics": {"pb": self._m("PB", 20.0),
                                      "ps": self._m("PS(TTM)", 40.0)},
                          "sample": {"points": 252}}
        d["cash_valuation"] = {
            "applicable": True,
            "anchors": [{"years": 3, "margin_pct": 20.0, "cap_times": 0.8}],
        }
        v = score._valuation_score(d)
        self.assertEqual(v["method"], "combined")
        self.assertEqual(v["method_label"], "综合口径")
        self.assertEqual(v["score"], 76.0)
        self.assertEqual(v["coverage"], 50.0)

    def test_all_alternatives_missing_still_no_v(self):
        d = self._no_institution()
        d["valuation"] = {"metrics": {}, "sample": {"points": 0}}
        d["cash_valuation"] = {"applicable": False, "anchors": []}
        v = score._valuation_score(d)
        self.assertIsNone(v["score"])
        self.assertEqual(v["method"], "combined")
        self.assertEqual(v["grade"], "数据不足")


class TestCombinedValuation(unittest.TestCase):
    """V 现在由报告第一节的三块证据合成，不再只认机构口径。"""

    @staticmethod
    def _m(label, pct):
        return {"label": label, "percentile": pct, "current": 1.0, "points": 252}

    def _combined(self):
        d = _data()
        d["valuation"] = {"metrics": {"pb": self._m("PB", 20.0),
                                      "ps": self._m("PS(TTM)", 40.0)},
                          "sample": {"points": 252}}
        d["cash_valuation"] = {
            "ex_cash_pe": 10.0,
            "negative_ex_cash": False,
            "anchors": [{"years": 3, "margin_pct": 20.0, "cap_times": 0.8}],
        }
        d["turnover"] = {"available": True, "score": 80.0, "percentile": 20.0,
                         "current": 0.5, "sample_weeks": 150}
        return d

    def test_three_blocks_are_all_counted(self):
        v = score._valuation_score(self._combined())
        self.assertEqual(v["method"], "combined")
        self.assertEqual(v["method_label"], "综合口径")
        self.assertEqual(v["coverage"], 100.0)
        self.assertEqual(v["score"], 81.7)
        labels = [p["label"] for p in v["parts"]]
        for label in ("PE/PB/PS 历史分位", "换手率历史分位", "机构目标价空间",
                      "预测 PE 相对当前 PE", "预期未来净利增速",
                      "扣现金 PE", "3 年现金底线（市值/底线）"):
            self.assertIn(label, labels)
        self.assertEqual([p["max"] for p in v["parts"]],
                         [40, 10, 10, 10, 10, 10, 10])

    def test_ex_cash_pe_is_lower_better(self):
        d = self._combined()
        cheap_part = next(p for p in score._valuation_score(d)["parts"]
                          if p["key"] == "ex_cash_pe")
        d["cash_valuation"]["ex_cash_pe"] = 30.0
        expensive_part = next(p for p in score._valuation_score(d)["parts"]
                              if p["key"] == "ex_cash_pe")
        self.assertEqual(cheap_part["score"], 75.0)
        self.assertEqual(expensive_part["score"], 25.0)

    def test_negative_ex_cash_gets_full_marks(self):
        d = self._combined()
        d["cash_valuation"]["negative_ex_cash"] = True
        d["cash_valuation"]["ex_cash_pe"] = None
        part = next(p for p in score._valuation_score(d)["parts"]
                    if p["key"] == "ex_cash_pe")
        self.assertEqual(part["score"], 100.0)

    def test_cash_anchor_uses_cap_times(self):
        d = self._combined()
        d["cash_valuation"]["anchors"][0] = {"years": 3, "cap_times": 10.0}
        part = next(p for p in score._valuation_score(d)["parts"]
                    if p["key"] == "cash_anchor")
        self.assertEqual(part["score"], 0.0)
        d["cash_valuation"]["anchors"][0] = {"years": 3, "cap_times": 1.0}
        part = next(p for p in score._valuation_score(d)["parts"]
                    if p["key"] == "cash_anchor")
        self.assertEqual(part["score"], 100.0)

    def test_display_parts_merges_history_block(self):
        v = score._valuation_score(self._combined())
        disp = v["display_parts"]
        hist = disp[0]
        self.assertEqual(hist["label"], "PE/PB/PS/换手率 历史分位")
        self.assertEqual(hist["max"], 50)
        self.assertAlmostEqual(hist["score"], (70.0 * 40 + 80.0 * 10) / 50)
        self.assertNotIn("换手率历史分位", [p["label"] for p in disp])
        self.assertEqual([p["max"] for p in disp], [50, 10, 10, 10, 10, 10])

    def test_missing_parts_are_renormalised_not_zero(self):
        d = self._combined()
        d["cash_valuation"] = {"ex_cash_pe": None, "anchors": []}
        v = score._valuation_score(d)
        self.assertFalse(v["fallback"])
        self.assertEqual(v["coverage"], 80.0)     # 历史 40 + 换手 10 + 机构 30
        self.assertGreater(v["score"], 50)


class TestHistoricalV(unittest.TestCase):
    @staticmethod
    def _with_metrics(metrics, points=252):
        d = _data()
        d["valuation"] = {"metrics": metrics, "sample": {"points": points}}
        return d

    @staticmethod
    def _m(label, pct, points=252):
        return {"label": label, "percentile": pct, "current": 1.0, "points": points}

    def test_median_of_two_metrics(self):
        v = score._valuation_score(self._with_metrics({
            "pb": self._m("PB", 44.0), "ps": self._m("PS(TTM)", 66.0)}))
        h = v["historical"]
        self.assertTrue(h["available"])
        self.assertEqual(h["score"], 45.0)
        self.assertEqual(h["median_percentile"], 55.0)
        self.assertEqual(h["grade"], "中偏高")

    def test_short_sample_does_not_score(self):
        h = score._valuation_score(self._with_metrics({
            "pb": self._m("PB", 20.0, 30), "ps": self._m("PS(TTM)", 30.0, 30)},
            points=30))["historical"]
        self.assertFalse(h["available"])
        self.assertIn("样本仅 30 周", h["reason"])

    def test_one_metric_does_not_score(self):
        h = score._valuation_score(self._with_metrics({
            "pb": self._m("PB", 20.0)}))["historical"]
        self.assertFalse(h["available"])
        self.assertIn("只有 1 个口径", h["reason"])

    def test_negative_pe_is_ignored(self):
        h = score._valuation_score(self._with_metrics({
            "pe": {"label": "PE(TTM)", "percentile": None, "current": None,
                   "points": 252},
            "pb": self._m("PB", 40.0), "ps": self._m("PS(TTM)", 60.0)}))["historical"]
        self.assertTrue(h["available"])
        self.assertEqual([m["key"] for m in h["metrics"]], ["pb", "ps"])
        self.assertEqual(h["score"], 50.0)

    def test_wide_spread_does_not_score(self):
        h = score._valuation_score(self._with_metrics({
            "pe": self._m("PE(TTM)", 5.0), "pb": self._m("PB", 10.0),
            "ps": self._m("PS(TTM)", 80.0)}))["historical"]
        self.assertFalse(h["available"])
        self.assertIn("分歧过大", h["reason"])

    def test_financial_stock_has_no_historical(self):
        d = _data()
        d["meta"]["industry"] = "银行"
        v = score.compute_valuation(d, _ctx())["valuation_score"]
        self.assertTrue(v.get("not_applicable"))
        self.assertFalse(v["historical"]["available"])


class TestTurnoverScore(unittest.TestCase):
    def test_low_turnover_scores_higher(self):
        d = _data()
        d["turnover"] = {"available": True, "score": 90.0, "percentile": 10.0,
                         "current": 0.3, "sample_weeks": 150}
        low = next(p for p in score._valuation_score(d)["parts"]
                   if p["key"] == "turnover_percentile")
        d["turnover"] = {"available": True, "score": 20.0, "percentile": 80.0,
                         "current": 2.0, "sample_weeks": 150}
        high = next(p for p in score._valuation_score(d)["parts"]
                    if p["key"] == "turnover_percentile")
        self.assertEqual(low["score"], 90.0)
        self.assertEqual(high["score"], 20.0)
        self.assertEqual(low["max"], 10)

    def test_insufficient_turnover_sample_is_not_scored(self):
        d = _data()
        d["turnover"] = {"available": False, "score": None, "percentile": 65.0,
                         "current": 0.4, "sample_weeks": 20,
                         "reason": "历史换手率样本仅 20 周"}
        v = score._valuation_score(d)
        part = next(p for p in v["parts"] if p["key"] == "turnover_percentile")
        self.assertIsNone(part["score"])
        self.assertIn("样本仅 20 周", part["raw"])


class TestDecision(unittest.TestCase):
    def _decide(self, q, v, **kw):
        return score._decision(q, {"score": v}, _ctx(q=q, **kw))

    def test_below_hard_floor_always_avoid(self):
        self.assertEqual(self._decide(44.9, 100.0)["key"], "avoid")

    def test_top_tier_high_v_buys(self):
        self.assertEqual(self._decide(80.0, 70.0)["key"], "buy")

    def test_top_tier_low_v_waits(self):
        self.assertIn(self._decide(80.0, 30.0)["key"], ("watch_price", "expensive"))

    def test_fatal_forces_avoid(self):
        d = self._decide(90.0, 95.0, fatal=["利息保障不足"])
        self.assertEqual(d["key"], "avoid")
        self.assertIn("利息保障不足", d["reason"])

    def test_missing_v_is_unknown(self):
        d = self._decide(90.0, None)
        self.assertEqual(d["key"], "unknown")
        self.assertIn("估值分无法计算", d["reason"])

    def test_missing_q_is_unknown(self):
        d = self._decide(None, 95.0)
        self.assertEqual(d["key"], "unknown")
        self.assertIn("质量分", d["reason"])

    def test_missing_quality_result_is_unknown(self):
        d = score._decision(None, {"score": 90.0}, _ctx(available=False))
        self.assertEqual(d["key"], "unknown")
        self.assertIn("质量", d["reason"])

    def test_financial_not_applicable(self):
        d = score._decision(None, {"score": None}, _ctx(not_applicable=True))
        self.assertEqual(d["key"], "unknown")
        self.assertIn("金融股", d["label"])

    def test_buy_blockers_downgrade_to_watch(self):
        d = self._decide(90.0, 95.0, blockers=["Q 数据覆盖不足"])
        self.assertEqual(d["key"], "watch")
        self.assertIn("Q 数据覆盖", d["reason"])

    def test_low_institution_coverage_downgrades(self):
        d = self._decide(90.0, 95.0, coverage=2)
        self.assertEqual(d["key"], "watch")
        self.assertIn("机构覆盖", d["reason"])

    def test_risk_gate_hit_downgrades_buy(self):
        risks = [{"key": "cash_flow", "name": "现金流质量", "status": "hit"}]
        d = self._decide(90.0, 95.0, risks=risks)
        self.assertEqual(d["key"], "avoid")
        self.assertIn("第二节", d["reason"])

    def test_risk_gate_does_not_touch_avoid(self):
        risks = [{"key": "cash_debt", "name": "现金短债比", "status": "hit"}]
        d = self._decide(50.0, 20.0, risks=risks)
        self.assertEqual(d["key"], "avoid")
        self.assertIsNone(d.get("note"))

    def test_matrix_outcomes_reachable(self):
        reached = set()
        for tier in config.DECISION_MATRIX:
            q = tier["q_min"] + 1.0
            for rule in tier["rules"]:
                v = rule["v_min"] if rule["v_min"] is not None else 0.0
                reached.add(self._decide(q, v)["key"])
        expected = {r["key"] for t in config.DECISION_MATRIX for r in t["rules"]}
        self.assertEqual(reached, expected)


class TestComputeValuation(unittest.TestCase):
    def test_writes_valuation_decision_and_tracking(self):
        d = score.compute_valuation(_data(), _ctx())
        self.assertIn("valuation_score", d)
        self.assertIn("decision", d)
        self.assertIn("tracking", d)
        self.assertIn("fundamental_bottom", d)

    def test_financial_stock_not_applicable(self):
        d = _data()
        d["meta"]["industry"] = "银行"
        r = score.compute_valuation(d, _ctx(not_applicable=True, q=None))
        self.assertTrue(r["valuation_score"]["not_applicable"])
        self.assertIn("金融股", r["decision"]["label"])


class TestFlags(unittest.TestCase):
    def test_optimistic_growth_flag(self):
        d = _data(growth=(60.0, 20.0, 20.0))
        v = score._valuation_score(d)
        flags = score._expectation_flags(d, v)
        self.assertTrue(any("预期偏乐观" in f for f in flags))

    def test_no_flags_without_forecast(self):
        d = _data(target=None)
        d["forecast"] = {"available": False, "forecasts": []}
        v = score._valuation_score(d)
        self.assertEqual(score._expectation_flags(d, v), [])


if __name__ == "__main__":
    unittest.main()
