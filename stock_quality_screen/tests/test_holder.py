# -*- coding: utf-8 -*-
"""股本股东：季度对齐、断档留空、四句结论。"""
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
        # QFII 同一报告期两家合计 5.0
        latest = sh["charts"]["qfii"]["latest"]
        self.assertAlmostEqual(latest["value"], 5.0)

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

    def test_qfii_zero_when_source_has_rows(self):
        data = raw()
        data["qfii"] = [{"date": "2024-06-30", "name": "A", "ratio": 1.0}]
        sh = build_shareholder(data)
        self.assertAlmostEqual(sh["charts"]["qfii"]["latest"]["value"], 0.0)

    def test_empty_is_unavailable(self):
        sh = build_shareholder({})
        self.assertFalse(sh["available"])
        self.assertEqual(sh["charts"], {})


if __name__ == "__main__":
    unittest.main()
