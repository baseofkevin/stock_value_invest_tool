# -*- coding: utf-8 -*-
"""池子准入：三个判断各自钉几条边界。

最要紧的一条是**ST 用哪个名字**：`stock.name` 里一个 ST 都没有（上游把前缀剥了），
真正带标记的是巨潮清单的 `zwjc`。改回读 `stock.name` 的话，这个测试会先红。
"""
from __future__ import annotations

import unittest

from stock_data_fetch import universe
from stock_super_growth import config, pool


class TestSt(unittest.TestCase):
    def test_st_in_quote_name(self):
        self.assertTrue(pool.is_st("ST信通"))
        self.assertTrue(pool.is_st("*ST天润"))
        self.assertTrue(pool.is_st("ST海王"))

    def test_delisting_mark(self):
        self.assertTrue(pool.is_st("XX退"))

    def test_normal(self):
        self.assertFalse(pool.is_st("贵州茅台"))
        self.assertFalse(pool.is_st(None))
        self.assertFalse(pool.is_st(""))

    def test_falls_back_to_stock_name(self):
        """行情名缺失时看静态名——巨潮那份清单没命中时走这条。"""
        self.assertTrue(pool.is_st(None, "ST节能"))


class TestFinancial(unittest.TestCase):
    def test_flag(self):
        self.assertTrue(pool.is_financial({"is_financial": 1}))

    def test_industry(self):
        for ind in ("银行", "非银金融", "金融"):
            self.assertTrue(pool.is_financial({"industry": ind}), ind)

    def test_name_only(self):
        """`is_financial` 标注不全是已知问题（招商银行 = 0），名称兜一层。"""
        self.assertTrue(pool.is_financial({"name": "招商银行", "is_financial": 0}))

    def test_named_gap(self):
        """**已知漏网**：东方财富这类"名字里没有金融字样、行业也不是金融"的券商。

        这条测试钉的是"我们知道这个洞、并且写进了 README 的已知局限"，
        不是"它应该漏"。要补它得换一份带申万一级行业的名单（`stock.industry`
        是通达信口径，把它标成了信息技术），那是数据层的事。
        """
        self.assertFalse(pool.is_financial({"name": "东方财富", "is_financial": 0}))

    def test_industrial(self):
        self.assertFalse(pool.is_financial({"name": "宝钢股份", "industry": "钢铁",
                                            "is_financial": 0}))


class TestFilter(unittest.TestCase):
    def test_counts(self):
        rows = [
            {"symbol": "sh600519", "name": "贵州茅台"},              # 留
            {"symbol": "sz000010", "quote_name": "*ST美丽"},         # 剔 st
            {"symbol": "sh600036", "name": "招商银行"},              # 剔 financial
            {"symbol": "sh600000", "name": "浦发银行", "is_financial": 1},
        ]
        kept, dropped = pool.filter_rows(rows)
        self.assertEqual([r["symbol"] for r in kept], ["sh600519"])
        self.assertEqual(dropped, {"st": 1, "financial": 2})

    def test_empty(self):
        self.assertEqual(pool.filter_rows(None), ([], {}))

    def test_industry_exclusions(self):
        """与选股共用行业排除名单；医药生物已改为不排除，其余三类仍剔掉。"""
        self.assertEqual(config.EXCLUDE_INDUSTRIES, universe.EXCLUDE_INDUSTRIES)
        rows = [
            {"symbol": "sh600519", "name": "贵州茅台", "industry": "白酒"},
            {"symbol": "sh000001", "name": "医药好票", "industry": "医药生物"},
            {"symbol": "sh000002", "name": "休闲好票",
             "industry": "休闲、生活及专业服务"},
            {"symbol": "sh000003", "name": "商贸好票", "industry": "商贸零售"},
            {"symbol": "sh000004", "name": "地产好票", "industry": "房地产"},
        ]
        kept, dropped = pool.filter_rows(rows)
        self.assertEqual([r["symbol"] for r in kept], ["sh600519", "sh000001"])
        self.assertEqual(dropped, {"industry": 3})

    def test_switch_off(self):
        """关掉开关就该原样放行——配置文件说话，函数不偷偷坚持。"""
        old = config.EXCLUDE_FINANCIAL
        config.EXCLUDE_FINANCIAL = False
        try:
            self.assertIsNone(pool.reason_of({"name": "招商银行"}))
        finally:
            config.EXCLUDE_FINANCIAL = old


if __name__ == "__main__":
    unittest.main()
