# -*- coding: utf-8 -*-
"""股本股东：季度对齐、断档留空、全部季度不截断、三句结论。"""
import unittest

from tests import helpers  # noqa: F401  —— 把项目根塞进 sys.path
from screen.holder import build_shareholder


def raw():
    return {
        "as_of": "2026-09-30",
        "holder_num": [
            {"date": "2026-09-30", "holder_num": 90000},
            {"date": "2026-06-30", "holder_num": 100000},
            # 同一季度的临时披露：只能留一条，不能出现两个 24Q2
            {"date": "2024-05-31", "holder_num": 110000},
            {"date": "2024-06-30", "holder_num": 105000},
        ],
        "institution": [
            {"date": "2026-09-30", "ratio": 55.0},
            {"date": "2026-06-30", "ratio": 50.0},
            {"date": "2024-06-30", "ratio": 48.0},
            {"date": "2024-09-30", "ratio": 49.0},
        ],
        "qfii": [
            {"date": "2026-09-30", "name": "A", "ratio": 3.0},
            {"date": "2026-09-30", "name": "B", "ratio": 2.0},
        ],
        "north": [
            {"date": "2024-08-16", "ratio": 6.0, "kind": "daily"},
            {"date": "2026-09-30", "ratio": 4.0, "kind": "quarterly"},
        ],
        "north_note": "北向逐日披露止于 2024-08-16",
    }


class TestShareholder(unittest.TestCase):
    def test_quarter_alignment_and_dedup(self):
        sh = build_shareholder(raw())
        labels = [p["label"] for p in sh["series"]]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertIn("24Q2", labels)
        # 24Q2 的户数取季度内最后一条（06-30 的 105000），不是 05-31 的 110000
        p = next(x for x in sh["series"] if x["label"] == "24Q2")
        self.assertAlmostEqual(p["holder_num"], 10.5)

    def test_qfii_chart_is_gone(self):
        """2026-12-09 需求方要求删掉 QFII 柱状图，数据仍可留在原始 payload 里。"""
        sh = build_shareholder(raw())
        self.assertNotIn("qfii", sh["charts"])
        self.assertEqual(set(sh["charts"]), {"institution", "holder", "north"})

    def test_institution_and_holder_conclusions(self):
        sh = build_shareholder(raw())
        self.assertIn("筹码向机构集中", sh["charts"]["institution"]["conclusion"])
        self.assertIn("筹码集中", sh["charts"]["holder"]["conclusion"])

    def test_north_gap_is_not_filled(self):
        sh = build_shareholder(raw())
        pts = sh["charts"]["north"]["points"]
        # 24Q3、26Q2 之间没有披露：中间季度必须是 None，不能复制旧值
        gaps = [p for p in pts if p["value"] is None]
        self.assertTrue(gaps)
        self.assertIn("留空", sh["charts"]["north"]["conclusion"])

    def test_interim_holder_date_does_not_create_extra_quarter(self):
        data = raw()
        data["holder_num"].append({"date": "2026-11-05", "holder_num": 80000})
        sh = build_shareholder(data)
        labels = [p["label"] for p in sh["series"]]
        self.assertEqual(labels[-1], "26Q3")
        self.assertNotIn("26Q4", labels)
        self.assertEqual(sh["as_of"], "2026-09-30")

    def test_all_quarters_are_kept_not_just_twelve(self):
        """2026-12-09：库里有多少季度画多少，不再截到 12 个。"""
        inst, holder = [], []
        for year in range(2012, 2027):
            for month in (3, 6, 9, 12):
                day = f"{year}-{month:02d}-{'31' if month == 12 else '30'}"
                inst.append({"date": day, "ratio": 40.0})
                holder.append({"date": day, "holder_num": 100000})
        sh = build_shareholder({"institution": inst, "holder_num": holder})
        self.assertEqual(len(sh["series"]), 15 * 4)

    def test_holder_history_longer_than_institution_is_kept(self):
        """股东户数能追到 20 年、机构持仓只有 6 年：早年的户数季度也要留下。"""
        data = {
            "holder_num": [{"date": f"{y}-09-30", "holder_num": 100000}
                           for y in range(2010, 2027)],
            "institution": [{"date": f"{y}-09-30", "ratio": 40.0}
                            for y in range(2020, 2027)],
        }
        sh = build_shareholder(data)
        self.assertEqual(sh["series"][0]["date"], "2010-09-30")
        self.assertEqual(len(sh["series"]), 17)
        # 早年只有户数，机构那几根是空的
        self.assertIsNone(sh["series"][0]["institution_ratio"])
        self.assertAlmostEqual(sh["series"][0]["holder_num"], 10.0)

    def test_empty_is_unavailable(self):
        sh = build_shareholder({})
        self.assertFalse(sh["available"])
        self.assertEqual(sh["charts"], {})
        self.assertIsNone(sh["top10"])
        self.assertIsNone(sh["equity"])
        self.assertIsNone(sh["pledge"])

    # ---------------------------------------------------------------- 2026-12-14 新增块

    def _with_extras(self):
        data = raw()
        data["top10"] = {"date": "2026-09-30", "rows": [
            {"rank": 1, "name": "大股东A", "hold_num": 433423393,
             "ratio": 28.75, "change": "不变",
             "shares_type": "流通A股,限售流通A股", "limited": True},
            {"rank": 2, "name": "大股东B", "hold_num": 50927900,
             "ratio": 3.38, "change": "-440300",
             "shares_type": "流通A股", "limited": False},
        ]}
        data["equity"] = {"date": "2026-06-30", "total_shares": 1507589677,
                          "limited_shares": 326290193,
                          "limited_ratio": 21.6432}
        data["pledge"] = {"date": "2026-12-11", "ratio": 0.84,
                          "shares_wan": 1260.0, "deal_num": 1}
        return data

    def test_top10_names_ratios_and_limited_markers(self):
        sh = build_shareholder(self._with_extras())
        top = sh["top10"]
        self.assertEqual(top["date"], "2026-09-30")
        self.assertEqual([r["rank"] for r in top["rows"]], [1, 2])
        self.assertEqual(top["rows"][0]["name"], "大股东A")
        self.assertAlmostEqual(top["rows"][0]["ratio"], 28.75)
        self.assertAlmostEqual(top["rows"][1]["hold_wan"], 5092.79)
        self.assertTrue(top["rows"][0]["limited"])
        self.assertFalse(top["rows"][1]["limited"])
        self.assertEqual(top["limited_count"], 1)
        self.assertAlmostEqual(top["total_ratio"], 32.13)
        self.assertTrue(sh["available"])

    def test_equity_and_pledge_units(self):
        sh = build_shareholder(self._with_extras())
        self.assertAlmostEqual(sh["equity"]["limited_yi"], 3.26290193)
        self.assertAlmostEqual(sh["equity"]["limited_ratio"], 21.6432)
        self.assertAlmostEqual(sh["pledge"]["ratio"], 0.84)
        self.assertAlmostEqual(sh["pledge"]["shares_wan"], 1260.0)
        self.assertEqual(sh["pledge"]["deal_num"], 1)

    def test_zero_pledge_is_not_missing(self):
        """质押比例 0 = 查过没质押；取不到才是 None。两者不能混。"""
        data = self._with_extras()
        data["pledge"] = {"date": "2026-12-11", "ratio": 0.0,
                          "shares_wan": 0.0, "deal_num": 0}
        sh = build_shareholder(data)
        self.assertEqual(sh["pledge"]["ratio"], 0.0)
        self.assertIsNotNone(sh["pledge"])

    def test_extras_survive_without_quarter_series(self):
        """只有十名股东快照、没有季度序列时也要 available，报告不能当没数据。"""
        sh = build_shareholder({"top10": {"date": "2026-09-30", "rows": [
            {"rank": 1, "name": "A", "hold_num": 1, "ratio": 10.0,
             "change": "", "shares_type": "流通A股", "limited": False}]}})
        self.assertTrue(sh["available"])
        self.assertEqual(sh["charts"], {})
        self.assertEqual(len(sh["top10"]["rows"]), 1)

    def test_old_payload_without_extras_still_works(self):
        """旧 report_src 没有 top10/equity/pledge 三键：渲染不能炸。"""
        sh = build_shareholder(raw())
        self.assertIsNone(sh["top10"])
        self.assertIsNone(sh["equity"])
        self.assertIsNone(sh["pledge"])
        self.assertTrue(sh["available"])


if __name__ == "__main__":
    unittest.main()
