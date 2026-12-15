# -*- coding: utf-8 -*-
"""领先信号（screen/leading.py）的回归。

守三件事：
1. 六类 + 其他只由行业/主营文本规则初判，不连库、不引入外部数据；
2. 图片里的 17 个信号只能映射到现有财报字段，缺的必须标 missing，不能补 0；
3. 代理读数复用 diagnose 的同口径 now/change，不另造一套同比。
"""
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
from screen.leading import build_leading, classify


def _meta(industry: str, business: str) -> dict:
    meta = dict(helpers.render_data()["meta"])
    meta.update({"industry": industry, "business": business})
    return meta


def _data(industry: str, business: str, *, annual=None, periods=None,
          products=None) -> dict:
    return helpers.render_data(
        meta=_meta(industry, business),
        financials={"annual": annual or [], "periods": periods or []},
        mainop={"available": bool(products), "products": products or []},
    )


def _annual(year: int, date: str, **over) -> dict:
    row = helpers.annual_row(year=year, date=date)
    row.update({
        "contract_liability": 5e8,
        "advance_payment": 0.0,
        "fixed_asset": 40e8,
        "construction": 2e8,
        "sell_expense": 8e8,
    })
    row.update(over)
    return row


class TestClassify(unittest.TestCase):
    def test_six_types(self):
        cases = (
            ("食品饮料", "白酒的生产与销售", "brand"),
            ("商贸零售", "医药零售连锁和医药批发", "chain"),
            ("机械设备", "齿轮、精密减速器及零部件研发生产", "industrial"),
            ("电子", "半导体分立器件和电源管理芯片研发", "semiconductor"),
            ("计算机", "计算机软件开发及产品销售", "software"),
            ("农林牧渔", "生猪养殖、肉品销售以及饲料加工", "cyclical"),
        )
        for industry, business, expected in cases:
            with self.subTest(industry=industry):
                self.assertEqual(classify(_meta(industry, business))["type_key"],
                                 expected)

    def test_other_when_not_covered(self):
        got = classify(_meta("医药生物", "中成药的研发、生产与销售"))
        self.assertEqual(got["type_key"], "other")
        self.assertIn("未命中", got["evidence"])

    def test_brand_avoids_ingredient_suppliers(self):
        # 美容护理行业 + “化妆品原料”不是品牌消费；负向词必须压住行业基础分。
        got = classify(_meta("美容护理", "日用化学品原料的研发、生产和销售"))
        self.assertEqual(got["type_key"], "other")

    def test_business_empty_falls_back_to_products(self):
        data = _data("计算机", "", products=[{"name": "软件开发及服务"}])
        # 行业基础分 2 + 产品名“软件” 4 → 软件
        lead = build_leading(data)
        self.assertEqual(lead["type_key"], "software")


class TestSignals(unittest.TestCase):
    def test_cycle_inventory_is_direct_and_price_is_proxy(self):
        annual = [
            _annual(2024, "2024-12-31", inventory=18e8),
            _annual(2025, "2025-12-31", inventory=15e8, revenue=120e8,
                    gross_margin=32.0),
        ]
        lead = build_leading(_data("农林牧渔", "生猪养殖", annual=annual))
        rows = {r["name"]: r for r in lead["signals"]}
        self.assertEqual(rows["供需缺口"]["status"], "missing")
        self.assertEqual(rows["价格上涨"]["status"], "proxy")
        self.assertIn("+2.00pct", rows["价格上涨"]["value"])
        self.assertEqual(rows["库存下降"]["status"], "direct")
        self.assertIn("18.00→15.00", rows["库存下降"]["value"])
        self.assertIn("-16.7%", rows["库存下降"]["value"])
        self.assertEqual({s["label"] for s in lead["supplements"]},
                         {"营收同比", "存货周转天数"})

    def test_brand_has_only_gross_margin_as_price_proxy(self):
        annual = [
            _annual(2024, "2024-12-31"),
            _annual(2025, "2025-12-31", revenue=120e8, gross_margin=32.0),
        ]
        lead = build_leading(_data("食品饮料", "白酒生产销售", annual=annual))
        rows = {r["name"]: r for r in lead["signals"]}
        self.assertEqual(rows["渠道渗透率"]["status"], "missing")
        self.assertEqual(rows["销量增长"]["status"], "missing")
        self.assertEqual(rows["提价能力"]["status"], "proxy")
        self.assertIn("30.0%→32.0%", rows["提价能力"]["value"])
        self.assertIn("合同负债+预收", {s["label"] for s in lead["supplements"]})

    def test_industrial_contract_is_only_weak_order_proxy(self):
        annual = [
            _annual(2024, "2024-12-31", contract_liability=5e8),
            _annual(2025, "2025-12-31", contract_liability=6e8),
        ]
        lead = build_leading(_data("机械设备", "工业设备及零部件", annual=annual))
        rows = {r["name"]: r for r in lead["signals"]}
        order = rows["新增订单、在手订单"]
        self.assertEqual(order["status"], "proxy")
        self.assertIn("+20.0%", order["value"])
        self.assertIn("不是订单", order["note"])
        self.assertEqual(rows["客户扩产"]["status"], "missing")

    def test_software_has_no_user_or_renewal_fields(self):
        annual = [
            _annual(2024, "2024-12-31"),
            _annual(2025, "2025-12-31", contract_liability=6e8),
        ]
        lead = build_leading(_data("计算机", "软件开发与销售", annual=annual))
        rows = {r["name"]: r for r in lead["signals"]}
        self.assertEqual(rows["付费用户增长"]["status"], "missing")
        self.assertEqual(rows["续费率"]["status"], "missing")
        self.assertIn("合同负债+预收", {s["label"] for s in lead["supplements"]})

    def test_missing_financials_does_not_crash(self):
        lead = build_leading(_data("计算机", "软件开发与销售"))
        self.assertTrue(lead["available"])
        self.assertFalse(lead["data_available"])
        self.assertTrue(all(s["status"] == "missing" for s in lead["signals"]))
        self.assertEqual(lead["supplements"], [])
        self.assertIn("财报数据不足", lead["summary"])

    def test_summary_brand_uses_quadrant_and_missing_limits(self):
        annual = [
            _annual(2024, "2024-12-31"),
            _annual(2025, "2025-12-31", revenue=120e8, gross_margin=32.0),
        ]
        lead = build_leading(_data("食品饮料", "白酒生产销售", annual=annual))
        summary = lead["summary"]
        self.assertIn("营收增长且毛利率改善", summary)
        self.assertIn("提价能力有代理迹象", summary)
        self.assertIn("渠道渗透率、销量增长仍缺失", summary)

    def test_summary_cycle_down_inventory_down_margin(self):
        annual = [
            _annual(2024, "2024-12-31", revenue=100e8, gross_margin=30.0,
                    inventory=18e8),
            _annual(2025, "2025-12-31", revenue=90e8, gross_margin=28.0,
                    inventory=15e8),
        ]
        lead = build_leading(_data("农林牧渔", "生猪养殖", annual=annual))
        summary = lead["summary"]
        self.assertIn("总存货同比 -16.7%", summary)
        self.assertIn("营收与毛利率同时下降", summary)
        self.assertIn("以价换量或需求偏弱", summary)
        self.assertIn("供需缺口", summary)

    def test_summary_semiconductor_lists_all_missing_signals(self):
        annual = [
            _annual(2024, "2024-12-31", fixed_asset=40e8),
            _annual(2025, "2025-12-31", revenue=120e8, gross_margin=32.0,
                    fixed_asset=45e8),
        ]
        lead = build_leading(_data("电子", "半导体分立器件研发", annual=annual))
        summary = lead["summary"]
        self.assertIn("客户认证、批量采购、产能利用率三项均缺失", summary)
        self.assertIn("补充代理", summary)
        self.assertIn("不能判断客户导入、放量或产能利用率", summary)

    def test_other_has_no_type_specific_signals(self):
        lead = build_leading(_data("医药生物", "中成药的研发、生产与销售"))
        self.assertFalse(lead["available"])
        self.assertEqual(lead["signals"], [])
        self.assertIn("六类未覆盖", lead["note"])
        self.assertIn("未归入六类", lead["summary"])


if __name__ == "__main__":
    unittest.main()
