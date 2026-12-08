# -*- coding: utf-8 -*-
"""4象限企业发展趋势解读（screen/diagnose.py）的回归。

守三件事：
1. 象限由「营收方向 × 毛利率方向」决定，持平带来自 config，不在测试里写死 5%；
2. 周转天数与长期有息负债派生值的口径（口径一改，报告里那三条说明就错了）；
3. 小基数保护与缺字段必须落到「不解读」，不能拿 0 或空字符串冒充结论。
"""
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
import config
from screen.diagnose import build_diagnosis

_BASE = {
    "revenue": 100e8,
    "gross_margin": 30.0,
    "cash": 30e8,
    "ar": 15e8,
    "receivable_fin": 0.0,
    "inventory": 18e8,
    "payable": 20e8,
    "contract_liability": 5e8,
    "advance_payment": 0.0,
    "short_loan": 3e8,
    "ncl_1y": 1e8,
    "debt": 10e8,
    "fixed_asset": 40e8,
    "construction": 2e8,
    "sell_expense": 8e8,
}


def year(y: int, **over) -> dict:
    row = dict(_BASE)
    row.update({"year": y})
    row.update(over)
    return row


def period(date: str, **over) -> dict:
    """报告期记录（带 date，供「年报没出用半年报」那条规则用）。"""
    row = dict(_BASE)
    row.update({"date": date, "year": int(date[:4])})
    row.update(over)
    return row


def two_years(now: dict | None = None, prev: dict | None = None) -> dict:
    return build_diagnosis([prev or year(2024), now or year(2025)])


def rows_of(diag: dict) -> dict:
    return {r["key"]: r for r in diag["rows"]}


class TestQuadrant(unittest.TestCase):
    def test_up_up(self):
        diag = two_years(year(2025, revenue=120e8, gross_margin=32.0))
        self.assertEqual(diag["quadrant"], "up_up")
        self.assertEqual(diag["label"], "量价齐升")
        self.assertAlmostEqual(diag["metrics"]["rev_yoy"], 0.2)
        self.assertAlmostEqual(diag["metrics"]["gm_delta"], 2.0)

    def test_up_down(self):
        diag = two_years(year(2025, revenue=120e8, gross_margin=20.0))
        self.assertEqual(diag["quadrant"], "up_down")
        self.assertEqual(diag["label"], "增收不增利")

    def test_down_up(self):
        diag = two_years(year(2025, revenue=80e8, gross_margin=36.0))
        self.assertEqual(diag["quadrant"], "down_up")
        self.assertEqual(diag["label"], "收缩提毛利")

    def test_down_down(self):
        diag = two_years(year(2025, revenue=80e8, gross_margin=20.0))
        self.assertEqual(diag["quadrant"], "down_down")
        self.assertEqual(diag["label"], "量价齐跌")

    def test_flat_band_from_config(self):
        """营收/毛利率都在 config 的带内 → 横盘，并且不给象限读法。"""
        eps_rev = config.DIAG_REV_PCT / 100.0 / 2
        diag = two_years(year(2025, revenue=100e8 * (1 + eps_rev),
                              gross_margin=30.0 + config.DIAG_GM_DELTA / 2))
        self.assertEqual(diag["quadrant"], "flat")
        self.assertEqual(diag["label"], "横盘")
        rows = rows_of(diag)
        self.assertTrue(all("变动在阈值内" in r["read"] or "基数过小" in r["read"]
                            or "字段缺失" in r["read"] for r in diag["rows"]))
        self.assertEqual(rows["cash"]["move"], "flat")

    def test_near_flat_marked_when_only_one_side_is_flat(self):
        """只有一侧在带内：按符号归类，但要把「在阈值内」标出来，别装作很确定。"""
        diag = two_years(year(2025, revenue=100e8 * 1.001, gross_margin=35.0))
        self.assertEqual(diag["quadrant"], "up_up")
        self.assertTrue(diag["rev_near_flat"])
        self.assertFalse(diag["gm_near_flat"])

    def test_missing_gross_margin(self):
        diag = two_years(year(2025, gross_margin=None))
        self.assertEqual(diag["quadrant"], "unknown")
        self.assertTrue(diag["available"])


class TestSubjects(unittest.TestCase):
    def test_ar_days_formula(self):
        diag = two_years()
        row = rows_of(diag)["ar_days"]
        self.assertAlmostEqual(row["now"], 15e8 / 100e8 * 365)
        self.assertEqual(row["move"], "flat")

    def test_inventory_days_uses_estimated_cost(self):
        """分母是 营业收入×(1−毛利率)，不是营收本身。"""
        diag = two_years()
        row = rows_of(diag)["inv_days"]
        self.assertAlmostEqual(row["now"], 18e8 / (100e8 * 0.7) * 365)

    def test_money_move_threshold(self):
        """金额科目：变动超 config.DIAG_MOVE_PCT 才判增加/减少。"""
        edge = 1 + config.DIAG_MOVE_PCT / 100.0 / 2
        diag = two_years(year(2025, cash=30e8 * edge))
        self.assertEqual(rows_of(diag)["cash"]["move"], "flat")
        diag = two_years(year(2025, cash=30e8 * 1.30))
        self.assertEqual(rows_of(diag)["cash"]["move"], "up")

    def test_days_move_threshold(self):
        diag = two_years(year(2025, ar=15e8 * 1.03))
        self.assertEqual(rows_of(diag)["ar_days"]["move"], "flat")
        diag = two_years(year(2025, ar=30e8))
        self.assertEqual(rows_of(diag)["ar_days"]["move"], "up")

    def test_long_debt_is_derived(self):
        diag = two_years()
        # 10 亿有息负债 − 3 亿短期 − 1 亿一年内到期 = 6 亿
        self.assertAlmostEqual(rows_of(diag)["long_debt"]["now"], 6e8)

    def test_long_debt_negative_is_not_reported(self):
        """派生值为负说明口径不一致，宁可「数据不足」也不给一个负的长期负债。"""
        diag = two_years(year(2025, debt=2e8))
        row = rows_of(diag)["long_debt"]
        self.assertIsNone(row["now"])
        self.assertEqual(row["move_label"], "数据不足")

    def test_short_term_debt_includes_ncl(self):
        diag = two_years()
        self.assertAlmostEqual(rows_of(diag)["short_debt"]["now"], 4e8)

    def test_thin_receivable_not_interpreted(self):
        """应收不足营收 AR_BASE_RATIO_MIN 时，天数变动不解读（小基数保护）。"""
        diag = two_years(now=year(2025, ar=0.1e8))
        row = rows_of(diag)["ar_days"]
        self.assertIsNone(row["move"])
        self.assertIn("基数过小", row["read"])

    def test_missing_field(self):
        diag = two_years(year(2025, payable=None))
        row = rows_of(diag)["ap_days"]
        self.assertEqual(row["move_label"], "数据不足")
        self.assertIn("字段缺失", row["read"])

    def test_reads_change_with_quadrant(self):
        """同一科目「增加」，在双升与双降下必须是两句话。"""
        up = rows_of(two_years(year(2025, revenue=120e8, gross_margin=32.0,
                                  ar=30e8)))["ar_days"]["read"]
        down = rows_of(two_years(year(2025, revenue=80e8, gross_margin=20.0,
                                   ar=30e8)))["ar_days"]["read"]
        self.assertTrue(up and down)
        self.assertNotEqual(up, down)

    def test_all_reads_covered(self):
        """9 个科目 × 2 个方向 × 4 个象限，一条都不能缺（缺了会显示空解读）。"""
        from screen.diagnose import READS, SUBJECTS
        for key, _name, _kind in SUBJECTS:
            for move in ("up", "down"):
                for quad in ("up_up", "up_down", "down_up", "down_down"):
                    self.assertTrue(READS.get(key, {}).get(move, {}).get(quad),
                                    f"{key}/{move}/{quad} 缺解读")


class TestConflicts(unittest.TestCase):
    def keys(self, diag: dict) -> list[str]:
        return [c["text"] for c in diag["conflicts"]]

    def test_cash_and_debt_both_up(self):
        diag = two_years(year(2025, cash=60e8, short_loan=20e8, debt=30e8))
        hits = [t for t in self.keys(diag) if "存贷双高" in t]
        self.assertTrue(hits)

    def test_inventory_pileup_on_revenue_decline(self):
        diag = two_years(year(2025, revenue=80e8, gross_margin=20.0, inventory=40e8))
        self.assertTrue([t for t in self.keys(diag) if "库存积压" in t])

    def test_receivable_led_growth(self):
        diag = two_years(year(2025, revenue=130e8, gross_margin=32.0, ar=40e8))
        self.assertTrue([t for t in self.keys(diag) if "增长含赊销" in t])

    def test_margin_up_by_squeezing_suppliers(self):
        diag = two_years(year(2025, gross_margin=35.0, payable=40e8))
        self.assertTrue([t for t in self.keys(diag) if "利润含占款" in t])

    def test_prepaid_ahead_of_revenue(self):
        diag = two_years(year(2025, revenue=80e8, gross_margin=36.0,
                              contract_liability=15e8))
        self.assertTrue([t for t in self.keys(diag) if "预收先行" in t])

    def test_no_conflict_is_empty_list(self):
        """全部科目几乎不动，不该硬凑一条。"""
        diag = two_years(year(2025, revenue=100e8 * 1.001, gross_margin=30.2))
        self.assertEqual(diag["conflicts"], [])

    def test_red_before_watch(self):
        diag = two_years(year(2025, revenue=80e8, gross_margin=20.0,
                              inventory=40e8, fixed_asset=60e8))
        levels = [c["level"] for c in diag["conflicts"]]
        self.assertEqual(levels, sorted(levels, key=lambda x: 0 if x == "red" else 1))


class TestPeriodPair(unittest.TestCase):
    """比较期规则：年报已出用年报，年报没出用当年半年报对上年半年报。"""

    def annual_rows(self):
        return [dict(year(2024), date="2024-12-31"),
                dict(year(2025), date="2025-12-31")]

    def test_annual_when_latest_period_is_year_end(self):
        periods = [period("2024-12-31"), period("2025-06-30"), period("2025-12-31")]
        diag = build_diagnosis(self.annual_rows(), periods=periods)
        self.assertEqual(diag["basis"]["kind"], "annual")
        self.assertEqual(diag["basis"]["label"], "2025 年报 vs 2024 年报")
        self.assertFalse(diag["basis"]["fallback"])

    def test_interim_uses_half_year_even_when_q3_is_out(self):
        """2026 年报没出：用 2026 半年报对 2025 半年报，即使三季报已出也不用三季报。"""
        periods = [period("2025-06-30", revenue=50e8),
                   period("2025-09-30"), period("2025-12-31"),
                   period("2026-06-30", revenue=65e8, gross_margin=33.0),
                   period("2026-09-30", revenue=75e8, gross_margin=32.0)]
        diag = build_diagnosis(self.annual_rows(), periods=periods)
        self.assertEqual(diag["basis"]["kind"], "interim")
        self.assertEqual(diag["basis"]["now_date"], "2026-06-30")
        self.assertEqual(diag["basis"]["label"], "2026 半年报 vs 2025 半年报")
        self.assertEqual(diag["basis"]["span_days"], 181.0)
        self.assertAlmostEqual(diag["metrics"]["revenue_now"], 65e8)

    def test_half_year_pair_and_label(self):
        periods = [period("2025-06-30", revenue=50e8, cash=14e8),
                   period("2025-12-31"),
                   period("2026-06-30", revenue=65e8, gross_margin=33.0, cash=16e8)]
        diag = build_diagnosis(self.annual_rows(), periods=periods)
        self.assertEqual(diag["basis"]["label"], "2026 半年报 vs 2025 半年报")
        self.assertEqual(diag["basis"]["span_days"], 181.0)
        self.assertAlmostEqual(diag["metrics"]["rev_yoy"], 0.3)
        self.assertEqual(diag["quadrant"], "up_up")

    def test_days_are_annualized_by_period_length(self):
        """半年报只有半年收入：周转天数必须按 181 天折算，否则天数凭空翻倍。"""
        periods = [period("2025-06-30", revenue=50e8, inventory=20e8),
                   period("2026-06-30", revenue=50e8, inventory=20e8)]
        diag = build_diagnosis(self.annual_rows(), periods=periods)
        row = rows_of(diag)["inv_days"]
        self.assertAlmostEqual(row["now"], 20e8 / (50e8 * 0.7) * 181)

    def test_missing_same_period_falls_back_to_annual(self):
        """最新是 2026 一季报、当年半年报还没出 → 退回年报对年报。"""
        periods = [period("2025-06-30"), period("2026-03-31")]
        diag = build_diagnosis(self.annual_rows(), periods=periods)
        self.assertEqual(diag["basis"]["kind"], "annual")

    def test_old_payload_without_periods_is_marked_fallback(self):
        diag = build_diagnosis(self.annual_rows())
        self.assertEqual(diag["basis"]["kind"], "annual")
        self.assertTrue(diag["basis"]["fallback"])

    def test_never_compares_half_year_with_annual(self):
        """半年报的营收不能和年报的营收比：必须与上年半年报配对。"""
        periods = [period("2025-06-30", revenue=50e8),
                   period("2026-06-30", revenue=60e8)]
        diag = build_diagnosis(self.annual_rows(), periods=periods)
        self.assertAlmostEqual(diag["metrics"]["revenue_now"], 60e8)
        self.assertAlmostEqual(diag["metrics"]["revenue_prev"], 50e8)


class TestAvailability(unittest.TestCase):
    def test_financial_stock_skipped(self):
        diag = build_diagnosis([year(2024), year(2025)], financial=True)
        self.assertFalse(diag["available"])
        self.assertIn("金融股", diag["reason"])

    def test_less_than_two_annual_reports(self):
        diag = build_diagnosis([year(2025)])
        self.assertFalse(diag["available"])
        self.assertIn("只有 1 个年报", diag["reason"])

    def test_empty_input(self):
        self.assertFalse(build_diagnosis([])["available"])

    def test_input_not_mutated(self):
        annual = [year(2024), year(2025)]
        snapshot = [dict(r) for r in annual]
        build_diagnosis(annual)
        self.assertEqual(annual, snapshot)


if __name__ == "__main__":
    unittest.main()
