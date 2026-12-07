# -*- coding: utf-8 -*-
"""K 线裁剪后的 coverage 重算：不能把保留区间内的真实缺口洗白。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stock_data_fetch import coverage as C, db, maintain              # noqa: E402
from stock_data_fetch.calendar import TradingCalendar                # noqa: E402
from stock_data_fetch.config import DEFAULT_CALENDAR, DEFAULT_SCHEMA  # noqa: E402


class KlineRecountTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(os.environ.get("STOCKHUB_TMP")
                    or Path(__file__).resolve().parent.parent / ".testtmp")
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="kline-cov-", dir=root))
        self.db_path = self.tmp / "s.db"
        db.create_db(self.db_path, DEFAULT_SCHEMA)
        self.conn = db.connect(self.db_path)
        self.cal = TradingCalendar.load(DEFAULT_CALENDAR)
        self.days = self.cal.days[-10:]
        self.sym = "sh600519"
        self.missing = self.days[5]
        with db.tx(self.conn):
            for day in self.days:
                if day == self.missing:
                    continue
                self.conn.execute(
                    "INSERT INTO kline(symbol,date,open,high,low,close,volume,amount,src) "
                    "VALUES(?,?,1,1,1,1,100,100,'tdx')", (self.sym, day))
            C.write(self.conn, C.Coverage(
                "kline", self.sym, "fq=raw", start=self.days[0], end=self.days[-1],
                n=len(self.days) - 1, holes=0, detail=[]))

    def tearDown(self) -> None:
        self.conn.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_maintain_audit_is_json_serializable(self):
        """`maintain --json` 的审计结果不能带 sqlite Row（真实库曾因此崩溃）。"""
        payload = maintain.audit(self.conn)
        json.dumps(payload)
        self.assertIsInstance(payload["scan_span"], (tuple, type(None)))
        self.assertIsInstance(payload["kline_bars_per_symbol"], tuple)

    def test_recount_keeps_hole_inside_retained_range(self):
        with db.tx(self.conn):
            C.recount_kline_symbol(self.conn, self.cal, self.sym)
        cov = C.read(self.conn, "kline", self.sym, "fq=raw")
        self.assertEqual(cov.n, len(self.days) - 1)
        self.assertEqual(cov.holes, 1)
        self.assertEqual(cov.detail[0].start, self.missing)
        self.assertEqual(cov.detail[0].end, self.missing)


if __name__ == "__main__":
    unittest.main()
