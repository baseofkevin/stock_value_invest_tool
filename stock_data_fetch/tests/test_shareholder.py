# -*- coding: utf-8 -*-
"""snapshot.shareholder：四组数据打包、北向按季度留最后一条、空表语义。"""
import json
import unittest
from unittest.mock import patch

from stock_data_fetch import need as N
from stock_data_fetch.sources import eastmoney as em


def fake_dc(report, columns, filter_text, *, sort, page_size=1000, stop_before=None):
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

    def test_empty(self):
        need = N.want.shareholder("2026-12-07")
        with patch.object(em, "_datacenter", lambda *a, **k: []):
            got = em._shareholder(["sz999999"], need)
        self.assertEqual(got.empty_reason, "no_data")
        self.assertFalse(got.rows)

    def test_supports(self):
        need = N.want.shareholder("2026-12-07")
        self.assertTrue(em.supports("snapshot", need))


if __name__ == "__main__":
    unittest.main()
