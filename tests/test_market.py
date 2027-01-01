# -*- coding: utf-8 -*-
"""市场级取数（`stock_data_fetch.market`）的离线测试，不联网。"""
from __future__ import annotations

import hashlib
import unittest

from stock_data_fetch import market


class BelowNaTest(unittest.TestCase):
    """乐咕 2027-01-01 换接口后的取数形态：先页面拿 cookie，再带当天 MD5 token 调 API。"""

    def test_token_is_md5_of_market_day(self):
        self.assertEqual(market.below_token("2027-01-01"),
                         hashlib.md5(b"2027-01-01").hexdigest())

    def test_below_na_primes_cookie_then_calls_new_api(self):
        calls = []
        orig_text, orig_json = market._get_text, market._get_json

        def fake_text(url, **kw):
            calls.append(("text", url, kw.get("cookie_jar")))
            return "<html></html>"

        def fake_json(url, params=None, **kw):
            calls.append(("json", url, params, kw.get("cookie_jar")))
            return {"data": [{"date": "2026-12-31",
                              "belowNetAsset": 646, "totalCompany": 5226}]}

        market._get_text, market._get_json = fake_text, fake_json
        try:
            rows = market.below_na()
        finally:
            market._get_text, market._get_json = orig_text, orig_json

        self.assertEqual(rows, [{"date": "2026-12-31", "value": 12.3613,
                                 "below": 646, "total": 5226}])
        self.assertEqual(len(calls), 2)
        kind, page_url, jar = calls[0]
        self.assertEqual(kind, "text")
        self.assertEqual(page_url, market.BELOW_REFERER)
        self.assertIsNotNone(jar, "先访问页面是为了拿会话 cookie")
        kind, api_url, params, api_jar = calls[1]
        self.assertEqual(kind, "json")
        self.assertTrue(api_url.endswith(
            "/api/stock-data/below-net-asset-statistics"), api_url)
        self.assertEqual(params, {"marketId": "1", "token": market.below_token()})
        self.assertIs(api_jar, jar, "页面 cookie 要带进 API 请求")
