# -*- coding: utf-8 -*-
"""市场时钟：所有“现在”都必须是 Asia/Shanghai，而不是宿主时区。"""

from __future__ import annotations

import datetime as dt
import unittest

from stock_data_fetch.clock import (MARKET_TZ, market_now, market_now_iso,
                                    market_today, market_today_iso)


class ClockTest(unittest.TestCase):
    def test_market_now_is_shanghai(self):
        now = market_now()
        self.assertEqual(now.utcoffset(), dt.timedelta(hours=8))
        self.assertEqual(now.date(), market_today())

    def test_market_today_is_derived_from_same_clock(self):
        self.assertEqual(market_today_iso(), market_today().isoformat())

    def test_iso_carries_offset(self):
        self.assertTrue(market_now_iso().endswith("+08:00"))

    def test_market_tz_is_asia_shanghai_or_fixed_offset(self):
        # 精简镜像没有 tzdata 时退化为固定 +08:00，仍是同一个市场时区。
        self.assertIn(str(MARKET_TZ), ("Asia/Shanghai", "UTC+08:00"))


if __name__ == "__main__":
    unittest.main()
