# -*- coding: utf-8 -*-
"""snapshot.shareholder：七组数据打包、北向按季度留最后一条、空表语义。

2026-12-14 新增三组只给最新一期的快照（十大股东 / 股本结构 / 质押），
它们必须是**可选**的：任何一组失败都不能把四组历史一起丢掉。
"""
import json
import unittest
from unittest.mock import patch

from stock_data_fetch import need as N
from stock_data_fetch.errors import SourceUnavailable
from stock_data_fetch.sources import eastmoney as em


def fake_dc(report, columns, filter_text, *, sort, page_size=1000, stop_before=None,
            max_pages=None):
    if report == "RPT_HOLDERNUM_DET":
        return [{"END_DATE": "2026-09-30 00:00:00", "HOLDER_NUM": 90000,
                 "HOLDER_NUM_RATIO": -10.0},
                {"END_DATE": "2026-06-30 00:00:00", "HOLDER_NUM": 100000,
                 "HOLDER_NUM_RATIO": 20.0}]
    if report == "RPT_F10_MAIN_ORGHOLD":
        return [{"REPORT_DATE": "2026-09-30 00:00:00", "TOTAL_SHARES_RATIO": 55.0,
                 "TOTAL_ORG_NUM": 10},
                {"REPORT_DATE": "2026-06-30 00:00:00", "TOTAL_SHARES_RATIO": 50.0,
                 "TOTAL_ORG_NUM": 9}]
    if report == "RPT_MAIN_ORGHOLDDETAIL":
        return [{"REPORT_DATE": "2026-09-30 00:00:00", "HOLDER_NAME": "QFII A",
                 "TOTALSHARES_RATIO": 1.5}]
    if report == "RPT_MUTUAL_HOLDSTOCKNDATE_STA":
        return [{"TRADE_DATE": "2024-08-16 00:00:00", "TOTAL_SHARES_RATIO": 6.0},
                {"TRADE_DATE": "2024-08-15 00:00:00", "TOTAL_SHARES_RATIO": 5.9},
                {"TRADE_DATE": "2024-06-28 00:00:00", "TOTAL_SHARES_RATIO": 5.8},
                {"TRADE_DATE": "2024-06-27 00:00:00", "TOTAL_SHARES_RATIO": 5.7}]
    if report == "RPT_MUTUAL_HOLDSTOCKNORTH_STA":
        return [{"TRADE_DATE": "2026-09-30 00:00:00", "TOTAL_SHARES_RATIO": 4.0}]
    if report == "RPT_F10_EH_HOLDERS":
        # 两个报告期：只留 2026-09-30；10 行之外的名次（11）要丢掉
        return [{"END_DATE": "2026-09-30 00:00:00", "HOLDER_RANK": 1,
                 "HOLDER_NAME": "大股东A", "HOLD_NUM": 50000000,
                 "HOLD_NUM_RATIO": 30.0, "HOLD_NUM_CHANGE": "不变",
                 "SHARES_TYPE": "流通A股,限售流通A股"},
                {"END_DATE": "2026-09-30 00:00:00", "HOLDER_RANK": 2,
                 "HOLDER_NAME": "大股东B", "HOLD_NUM": 10000000,
                 "HOLD_NUM_RATIO": 6.0, "HOLD_NUM_CHANGE": "-100000",
                 "SHARES_TYPE": "流通A股"},
                {"END_DATE": "2026-09-30 00:00:00", "HOLDER_RANK": 11,
                 "HOLDER_NAME": "第11名", "HOLD_NUM": 100,
                 "HOLD_NUM_RATIO": 0.01, "HOLD_NUM_CHANGE": "不变",
                 "SHARES_TYPE": "流通A股"},
                {"END_DATE": "2026-06-30 00:00:00", "HOLDER_RANK": 1,
                 "HOLDER_NAME": "旧报告期", "HOLD_NUM": 1,
                 "HOLD_NUM_RATIO": 1.0, "HOLD_NUM_CHANGE": "不变",
                 "SHARES_TYPE": "流通A股"}]
    if report == "RPT_F10_EH_EQUITY":
        return [{"END_DATE": "2026-06-30 00:00:00", "TOTAL_SHARES": 1000000000,
                 "LIMITED_SHARES": 326290193, "UNLIMITED_SHARES": 673709807,
                 "LIMITED_SHARES_RATIO": 32.63},
                {"END_DATE": "2025-12-31 00:00:00", "TOTAL_SHARES": 1000000000,
                 "LIMITED_SHARES": 1, "LIMITED_SHARES_RATIO": 0.1}]
    if report == "RPT_CSDC_LIST_NEWEST":
        return [{"TRADE_DATE": "2026-12-11 00:00:00", "PLEDGE_RATIO": 0.84,
                 "REPURCHASE_BALANCE": 1260.0, "PLEDGE_DEAL_NUM": 1}]
    return []


class TestShareholderFetch(unittest.TestCase):
    def test_payload(self):
        need = N.want.shareholder("2026-12-07")
        with patch.object(em, "_datacenter", fake_dc):
            got = em._shareholder(["sh600519"], need)
        row = got.rows["sh600519"][0]
        self.assertEqual(row["domain"], "shareholder")
        self.assertEqual(row["as_of"], "2026-09-30")
        payload = json.loads(row["payload"])
        self.assertEqual(len(payload["holder_num"]), 2)
        self.assertEqual(len(payload["institution"]), 2)
        self.assertEqual(payload["qfii"][0]["ratio"], 1.5)
        # 北向按季度只留最后一条：2024Q2 应是 06-28（不是 06-27），2024Q3 是 08-16
        north = {x["date"]: x for x in payload["north"]}
        self.assertIn("2024-06-28", north)
        self.assertIn("2024-08-16", north)
        self.assertNotIn("2024-06-27", north)
        self.assertEqual(north["2026-09-30"]["kind"], "quarterly")

    def test_top10_keeps_only_latest_period_and_marks_limited(self):
        need = N.want.shareholder("2026-12-07")
        with patch.object(em, "_datacenter", fake_dc):
            got = em._shareholder(["sh600519"], need)
        payload = json.loads(got.rows["sh600519"][0]["payload"])
        top = payload["top10"]
        self.assertEqual(top["date"], "2026-09-30")
        self.assertEqual([r["rank"] for r in top["rows"]], [1, 2])
        self.assertEqual(top["rows"][0]["name"], "大股东A")
        self.assertTrue(top["rows"][0]["limited"])
        self.assertFalse(top["rows"][1]["limited"])
        self.assertEqual(top["rows"][0]["hold_num"], 50000000)

    def test_equity_and_pledge(self):
        need = N.want.shareholder("2026-12-07")
        with patch.object(em, "_datacenter", fake_dc):
            got = em._shareholder(["sh600519"], need)
        payload = json.loads(got.rows["sh600519"][0]["payload"])
        self.assertEqual(payload["equity"]["date"], "2026-06-30")
        self.assertEqual(payload["equity"]["limited_shares"], 326290193)
        self.assertAlmostEqual(payload["equity"]["limited_ratio"], 32.63)
        self.assertEqual(payload["pledge"]["date"], "2026-12-11")
        self.assertAlmostEqual(payload["pledge"]["ratio"], 0.84)
        self.assertAlmostEqual(payload["pledge"]["shares_wan"], 1260.0)
        self.assertEqual(payload["pledge"]["deal_num"], 1)

    def test_optional_blocks_fail_soft(self):
        """三组新快照是可选补丁：任一接口报错只留 None，四组历史照常返回。"""
        def flaky(report, *args, **kwargs):
            if report in ("RPT_F10_EH_HOLDERS", "RPT_F10_EH_EQUITY",
                          "RPT_CSDC_LIST_NEWEST"):
                raise SourceUnavailable(f"{report} 改名了")
            return fake_dc(report, *args, **kwargs)

        need = N.want.shareholder("2026-12-07")
        with patch.object(em, "_datacenter", flaky):
            got = em._shareholder(["sh600519"], need)
        payload = json.loads(got.rows["sh600519"][0]["payload"])
        self.assertIsNone(payload["top10"])
        self.assertIsNone(payload["equity"])
        self.assertIsNone(payload["pledge"])
        self.assertEqual(len(payload["holder_num"]), 2)

    def test_empty(self):
        need = N.want.shareholder("2026-12-07")
        with patch.object(em, "_datacenter", lambda *a, **k: []):
            got = em._shareholder(["sz999999"], need)
        self.assertEqual(got.empty_reason, "no_data")
        self.assertFalse(got.rows)

    def test_supports(self):
        need = N.want.shareholder("2026-12-07")
        self.assertTrue(em.supports("snapshot", need))
        self.assertEqual(need.fp, "sub=shareholder;v=2")


if __name__ == "__main__":
    unittest.main()
