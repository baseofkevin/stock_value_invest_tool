"""涨因拆解的纯计算测试（`cycle/rise.py`）。

这里**不连库、不联网**：入参全是手写的行，出参是结论。这样断言的才是口径本身
（四段恒等、四档边界、披露日对齐），而不是"今天这只票恰好算出来是多少"。
"""

import datetime as dt
import unittest

import tests.helpers  # noqa: F401  （注入 sys.path）
from cycle import rise


def fridays(count, start="2018-01-05"):
    day = dt.date.fromisoformat(start)
    return [(day + dt.timedelta(days=7 * i)).isoformat() for i in range(count)]


def row(day, mv, *, rev=None, ded=None, cf=None, npt=None, pe=20.0, pb=2.0,
        ps=2.0, idx=4000.0, px=None):
    margin = (ded / rev) if (ded is not None and rev) else None
    return {"d": day, "mv": mv, "rev": rev, "ded": ded, "cf": cf, "npt": npt,
            "margin": margin, "pe": pe, "pb": pb, "ps": ps, "idx": idx, "px": px}


class TestTtm(unittest.TestCase):
    """累计 → TTM 的还原：这一步错了，后面所有对数都是错的，而且不报错。"""

    def test_annual_is_itself(self):
        cumulative = {"2023-12-31": 100.0}
        self.assertEqual(rise.ttm(cumulative, "2023-12-31"), 100.0)

    def test_interim_is_rolling(self):
        cumulative = {
            "2023-03-31": 20.0, "2023-06-30": 45.0, "2023-12-31": 100.0,
            "2024-03-31": 30.0,
        }
        # 2024Q1 TTM = 30 - 20 + 100
        self.assertAlmostEqual(rise.ttm(cumulative, "2024-03-31"), 110.0)

    def test_missing_last_year_returns_none(self):
        self.assertIsNone(rise.ttm({"2024-03-31": 30.0}, "2024-03-31"))


class TestAttribute(unittest.TestCase):
    """四段分解：相加恒等于总涨幅，不许有残差。"""

    def test_identity_holds(self):
        series = [
            row("2019-01-04", 1e9, rev=1e9, ded=1e8, cf=1e8, npt=1e8, idx=3000.0),
            row("2020-01-03", 1e9 * 2.718281828, rev=2e9, ded=2e8, cf=2e8, npt=2e8, idx=3600.0),
        ]
        item = rise.attribute(series, 1, 0)
        total = item["revenue"] + item["margin"] + item["market"] + item["mood"]
        self.assertAlmostEqual(total, item["total"], places=12)

    def test_revenue_and_margin_split(self):
        series = [
            row("2019-01-04", 1e9, rev=1e9, ded=1e8, npt=1e8),
            row("2020-01-03", 2e9, rev=2e9, ded=4e8, npt=4e8),
        ]
        item = rise.attribute(series, 1, 0)
        self.assertAlmostEqual(item["revenue"], 0.6931, places=3)      # 营收翻倍
        self.assertAlmostEqual(item["margin"], 0.6931, places=3)       # 净利率 10% → 20%
        self.assertEqual(item["basis"], "扣非")

    def test_negative_profit_falls_back_to_parent(self):
        series = [
            row("2019-01-04", 1e9, rev=1e9, ded=-5e7, npt=2e7),
            row("2020-01-03", 2e9, rev=1e9, ded=-5e7, npt=4e7),
        ]
        item = rise.attribute(series, 1, 0)
        self.assertEqual(item["basis"], "归母")

    def test_both_negative_gives_no_share(self):
        series = [
            row("2019-01-04", 1e9, rev=1e9, ded=-5e7, npt=-1e7),
            row("2020-01-03", 2e9, rev=9e8, ded=-5e7, npt=-1e7),
        ]
        item = rise.attribute(series, 1, 0)
        self.assertIsNone(item["share"])
        self.assertEqual(rise.tier(item)[0], "口径受限")



class TestTier(unittest.TestCase):
    """四档的边界：0.6 / 0.2 是设计值，改这里等于改口径。"""

    def base(self, share, revenue, margin, verify=None):
        return {"share": share, "revenue": revenue, "margin": margin,
                "total": 1.0, "verify": verify}

    def test_revenue_led(self):
        self.assertEqual(rise.tier(self.base(0.8, 0.6, 0.1))[0], "Ⅰ 景气扩张")

    def test_margin_led(self):
        self.assertEqual(rise.tier(self.base(0.8, 0.1, 0.6))[0], "Ⅱ 弹性兑现")

    def test_partial(self):
        self.assertEqual(rise.tier(self.base(0.4, 0.3, 0.1))[0], "Ⅲ 估值先行")

    def test_pure_mood_unverified(self):
        self.assertEqual(rise.tier(self.base(0.05, 0.03, 0.01, verify=0.3))[0],
                         "Ⅳ 纯情绪·未兑现")

    def test_pure_mood_verified(self):
        self.assertEqual(rise.tier(self.base(0.05, 0.03, 0.01, verify=0.9))[0],
                         "Ⅳ 纯情绪·已兑现")


class TestPeaks(unittest.TestCase):
    """找顶：涨 1.5 倍、回撤 25%、间隔 26 周，三条都要满足。"""

    def series_of(self, values):
        days = fridays(len(values) + 40)
        return [row(d, v, rev=1e9) for d, v in zip(days, values)]

    def test_single_spike_is_found(self):
        values = [1e9] * 20 + [1e9 * (1 + i / 10) for i in range(1, 11)] + [8e8] * 30
        series = self.series_of(values)
        peaks = rise.find_peaks(series)
        self.assertEqual(len(peaks), 1)

    def test_flat_series_has_no_peak(self):
        series = self.series_of([1e9] * 60)
        self.assertEqual(rise.find_peaks(series), [])

    def test_base_is_minimum_before_peak(self):
        days = fridays(60)
        values = [1e9] * 30 + [3e9] + [4e9] * 10 + [2e9] * 19
        series = [row(d, v, rev=1e9) for d, v in zip(days, values)]
        peak = rise.find_peaks(series)[0]
        base = rise.base_of(series, peak)
        self.assertLess(series[base]["mv"], series[peak]["mv"] / 1.5)

    def test_top_n_caps_at_eight(self):
        """候选多于 8 段时只留 8 段（2026-12-05 由 4 改 8）。

        改的理由：31 只实测里 14 只的候选超过 4 段，按 4 截断会把早年真高点
        从图上抹掉。9 个等距、都够格的顶 → 只留 8 段。
        """
        cycle = ([1e9] * 6 + [1.4e9, 2.0e9, 2.6e9, 2.6e9, 2.0e9, 1.4e9]
                 + [1e9] * 18)
        series = self.series_of(cycle * 9)
        self.assertEqual(rise.PEAK_TOP_N, 8)
        self.assertEqual(len(rise.find_peaks(series)), 8)

    def test_unmarked_marks_peak_at_series_start(self):
        """序列开头 13 周内的高点选不出来（左窗无可比），但要给灰点。

        它就是"历史最高价"，只是没有左侧数据判断局部最高——图上留个灰点，
        免得人以为程序把最高点看漏了。
        """
        values = [1e9] * 5 + [3e9] + [1.6e9] * 54
        series = self.series_of(values)
        self.assertEqual(rise.find_peaks(series), [])          # 选顶确实选不到
        greys = rise.unmarked_highs(series, [])
        self.assertEqual([g["d"] for g in greys], [series[5]["d"]])
        self.assertIn("开头", greys[0]["why"])

    def test_unmarked_never_duplicates_a_chosen_peak(self):
        """已入表的顶不再点灰点；同一段的次高点也不点（那一带有竖虚线了）。"""
        values = [1e9] * 20 + [2.6e9] + [3e9] * 3 + [1.2e9] * 40
        series = self.series_of(values)
        peaks = rise.find_peaks(series)
        self.assertTrue(peaks)
        chosen = [series[i]["d"] for i in peaks]
        greys = rise.unmarked_highs(series, chosen)
        self.assertEqual([g["d"] for g in greys if g["d"] in chosen], [])


class TestBuild(unittest.TestCase):
    """端到端：估值 + 财报 + 指数 → payload。"""

    def make(self, **kw):
        days = fridays(60)
        valuation, index = [], []
        for i, day in enumerate(days):
            mv = 1e9 * (1 + 0.04 * i)
            valuation.append({"trade_date": day, "pe_ttm": kw.get("pe", 20.0),
                              "pb_mrq": 2.0, "ps_ttm": 2.0, "total_mv": mv})
            index.append({"date": day, "close": 3000.0 + 5 * i})
        income = [
            {"period": "2017-12-31", "OperatingRevenue": 1e9, "OperatingCost": 6e8,
             "NPDeductNonRecurringPL": 1e8, "NPParentCompanyOwners": 1e8,
             "BasicEPS": 1.0, "InfoPublDate": "2018-04-20 00:00:00 +0800 CST"},
            {"period": "2018-12-31", "OperatingRevenue": 1.2e9, "OperatingCost": 7.2e8,
             "NPDeductNonRecurringPL": 1.4e8, "NPParentCompanyOwners": 1.4e8,
             "BasicEPS": 1.4, "InfoPublDate": "2019-04-20 00:00:00 +0800 CST"},
        ]
        cashflow = [
            {"period": "2018-12-31", "NetOperateCashFlow": 1.1e8,
             "InfoPublDate": "2019-04-20 00:00:00 +0800 CST"},
        ]
        balance = [{"period": "2018-12-31", "PaidInCapital": 1e8}]
        return rise.build(valuation, {"income": income, "balance": balance,
                                      "cashflow": cashflow}, index)

    def test_payload_shape(self):
        payload = self.make()
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["series"]), 60)
        self.assertTrue(payload["meta"]["weeks"])

    def test_empty_valuation_is_not_ok(self):
        payload = rise.build([], {}, [])
        self.assertFalse(payload["ok"])
        self.assertIn("不足", payload["reason"])

    def test_series_carries_all_ten_lanes(self):
        series = self.make()["series"][-1]
        for key in ("idx", "px", "rev", "gm", "ded", "cf", "eps", "pe", "pb", "ps"):
            self.assertIn(key, series)

    def test_gross_margin_and_basic_eps_ttm(self):
        # 60 周窗口止于 2018 年报披露前，图上仍是 2017 年报那期
        series = self.make()["series"][-1]
        self.assertAlmostEqual(series["gm"], 0.4)
        self.assertAlmostEqual(series["eps"], 1.0)


class TestDisclosureAlignment(unittest.TestCase):
    """财报按**披露日**生效，不是报告期末：否则回看时凭空多出"业绩先行"。"""

    def test_uses_publish_date(self):
        finance = {
            "income": [{"period": "2018-12-31", "OperatingRevenue": 1e9,
                        "NPDeductNonRecurringPL": 1e8, "NPParentCompanyOwners": 1e8,
                        "InfoPublDate": "2019-04-20 00:00:00 +0800 CST"}],
            "balance": [{"period": "2018-12-31", "PaidInCapital": 1e8}],
            "cashflow": [],
        }
        fundamentals = rise._fundamentals(finance)
        self.assertEqual(fundamentals[0]["pub"], "2019-04-20")

        valuation = [{"trade_date": d, "pe_ttm": 20, "pb_mrq": 2, "ps_ttm": 2,
                      "total_mv": 1e9} for d in ("2019-03-29", "2019-04-19", "2019-04-26")]
        series, _, _ = rise.weekly_series(valuation, finance, [])
        self.assertIsNone(series[1]["rev"])       # 披露前一天仍看不到
        self.assertAlmostEqual(series[2]["rev"], 1e9)

    def test_missing_publish_date_falls_back(self):
        finance = {
            "income": [{"period": "2018-12-31", "OperatingRevenue": 1e9,
                        "NPDeductNonRecurringPL": 1e8, "NPParentCompanyOwners": 1e8}],
            "balance": [], "cashflow": [],
        }
        fundamentals = rise._fundamentals(finance)
        self.assertEqual(fundamentals[0]["pub"], "2019-02-14")   # 期末 + 45 天

    def test_gross_margin_and_basic_eps_are_ttm(self):
        finance = {
            "income": [
                {"period": "2017-03-31", "OperatingRevenue": 2.5e8,
                 "OperatingCost": 1.5e8, "BasicEPS": 0.25,
                 "InfoPublDate": "2017-04-20"},
                {"period": "2017-12-31", "OperatingRevenue": 1e9,
                 "OperatingCost": 6e8, "BasicEPS": 1.0,
                 "InfoPublDate": "2018-04-20"},
                {"period": "2018-03-31", "OperatingRevenue": 3e8,
                 "OperatingCost": 1.8e8, "BasicEPS": 0.3,
                 "InfoPublDate": "2018-04-25"},
            ],
            "balance": [], "cashflow": [],
        }
        got = {f["period"]: f for f in rise._fundamentals(finance)}
        q1 = got["2018-03-31"]
        # 营收TTM = 3 - 2.5 + 10 = 10.5 亿；成本TTM = 1.8 - 1.5 + 6 = 6.3 亿
        self.assertAlmostEqual(q1["rev"], 1.05e9)
        self.assertAlmostEqual(q1["gm"], 0.4)
        self.assertAlmostEqual(q1["eps"], 1.05)


if __name__ == "__main__":
    unittest.main()


class TestFetchRise(unittest.TestCase):
    """涨因拆解的取数门槛：只要求 40 周，不能沿用估值分位的 430 周。

    sh688388（2019-07 上市，379 周）2026-12-13 的单只报告就栽在这里：
    `ensure` 把 379 周写进库后仍按 430 周抛 `InsufficientDepth`，外层 except
    又把数据丢掉，页面于是显示「估值序列不足 40 周」。
    """

    def test_uses_40_week_gate_not_430(self):
        from types import SimpleNamespace
        from unittest import mock
        from cycle import fetch

        rows = [{"trade_date": "2026-12-11", "total_mv": 1.2e10}]
        fake = SimpleNamespace(
            target="2026-12-11",
            cal=None,
            ensured=False,
            need=None,
            rows=rows,
            read=lambda domain, symbol, need: SimpleNamespace(
                rows=rows if fake.ensured and domain == "valuation" else []),
            ensure=lambda domain, symbol, need: (
                setattr(fake, "ensured", True), setattr(fake, "need", need)),
            finance_full=lambda symbol, need: {"income": [], "balance": [], "cashflow": []},
            conn=SimpleNamespace(execute=lambda *a, **kw: []),
        )
        with mock.patch.object(fetch, "hub", return_value=fake):
            got = fetch.fetch_rise("688388")
        self.assertEqual(fake.need.min_points, 40)
        self.assertEqual(len(got["valuation"]), 1)
