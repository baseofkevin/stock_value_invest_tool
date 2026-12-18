# -*- coding: utf-8 -*-
"""config.py 的契约：权重、分位档、决策矩阵必须自洽。"""
import unittest

from tests import helpers  # noqa: F401
import config


class TestValuationWeights(unittest.TestCase):
    def test_sum_to_100(self):
        self.assertEqual(sum(config.VALUATION_WEIGHTS.values()), 100)

    def test_all_positive(self):
        for key, weight in config.VALUATION_WEIGHTS.items():
            with self.subTest(key=key):
                self.assertGreater(weight, 0)

    def test_ranges_have_both_weights(self):
        # 历史分位、换手率分位、扣现金 PE、现金底线用各自的映射，不在 VALUATION_RANGES 里。
        range_keys = set(config.VALUATION_WEIGHTS) - {
            "historical_percentile", "turnover_percentile",
            "ex_cash_pe", "cash_anchor"}
        self.assertEqual(range_keys, set(config.VALUATION_RANGES))
        self.assertEqual(set(config.VALUATION_WEIGHTS),
                         set(config.VALUATION_WEIGHT_TEXT))


class TestValBands(unittest.TestCase):
    def test_start_zero_and_cover_100(self):
        self.assertEqual(config.VAL_BANDS[0][0], 0.0)
        self.assertGreaterEqual(config.VAL_BANDS[-1][1], 100.0)

    def test_contiguous(self):
        for i in range(len(config.VAL_BANDS) - 1):
            self.assertEqual(config.VAL_BANDS[i][1], config.VAL_BANDS[i + 1][0])

    def test_labels_present(self):
        for band in config.VAL_BANDS:
            self.assertEqual(len(band), 4)
            self.assertTrue(band[2])
            self.assertTrue(band[3])

    def test_spread_tolerance_sane(self):
        self.assertLess(config.VAL_SPREAD_TOL, config.VAL_SPREAD_STRONG)


class TestDecisionMatrix(unittest.TestCase):
    def test_descending_by_q_min(self):
        qs = [tier["q_min"] for tier in config.DECISION_MATRIX]
        self.assertEqual(qs, sorted(qs, reverse=True))

    def test_lowest_tier_equals_hard_floor(self):
        self.assertEqual(config.DECISION_MATRIX[-1]["q_min"],
                         config.QUALITY_HARD_FLOOR)

    def test_rules_descending_by_v_min(self):
        for tier in config.DECISION_MATRIX:
            mins = [r["v_min"] for r in tier["rules"]]
            non_null = [v for v in mins if v is not None]
            self.assertEqual(non_null, sorted(non_null, reverse=True))
            self.assertIsNone(mins[-1])

    def test_rules_have_fields(self):
        for tier in config.DECISION_MATRIX:
            for rule in tier["rules"]:
                for key in ("key", "label", "reason", "text"):
                    self.assertTrue(rule[key])
                self.assertIn("v_min", rule)

    def test_buy_keys_exist(self):
        keys = {r["key"] for t in config.DECISION_MATRIX for r in t["rules"]}
        self.assertTrue(set(config.BUY_KEYS) <= keys)

    def test_each_tier_has_fallback(self):
        for tier in config.DECISION_MATRIX:
            self.assertIsNone(tier["rules"][-1]["v_min"])


class TestBuyPreconditions(unittest.TestCase):
    def test_critical_checks_non_empty(self):
        self.assertTrue(config.BUY_CRITICAL_CHECKS)
        for name in config.BUY_CRITICAL_CHECKS:
            self.assertTrue(name.strip())

    def test_thresholds_sane(self):
        self.assertGreater(config.BUY_MIN_INSTITUTION_COVERAGE, 0)
        self.assertGreater(config.BUY_MIN_QUALITY_COVERAGE, 0)
        self.assertLessEqual(config.BUY_MIN_QUALITY_COVERAGE, 100)


class TestWindows(unittest.TestCase):
    def test_valuation_years_positive(self):
        self.assertGreater(config.VALUATION_YEARS, 1)

    def test_cash_anchor_years_ascending(self):
        self.assertEqual(list(config.CASH_ANCHOR_YEARS),
                         sorted(config.CASH_ANCHOR_YEARS))

    def test_val_min_sample_is_one_year(self):
        self.assertEqual(config.VAL_MIN_SAMPLE_WEEKS, 52)


if __name__ == "__main__":
    unittest.main()
