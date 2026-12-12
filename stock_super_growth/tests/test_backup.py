# -*- coding: utf-8 -*-
"""备用源（东财 F10）的三件事：**解析口径、差分边界、合流优先级**。

最值得钉的三条：

* `rev_yoy_q` / `cut_yoy_q` 必须是上游原值（`DJD_*`），**不许自己算**——
  判 40% 那条线用的就是它们，算错了名单会静默偏移；
* 单季金额是相邻两期累计相减，**缺上期就给 None**，不许拿去年同期顶替
  （那是同比的分母，不是减法的减数）；
* 合流时 `fins`（库里那份完整三表）优先，备份只补空缺——反过来的话，
  页面上那些只有备份的票会突然少了单季扣非与 TTM 两列。

不联网：这里只喂手写的上游行给 `parse()`。
"""
from __future__ import annotations

import unittest

from stock_super_growth import backup


def _raw(code, date, toi=None, ded=None, rev=None, cut=None):
    return {"SECUCODE": code, "REPORT_DATE": f"{date} 00:00:00",
            "REPORT_TYPE": "三季报", "DJD_TOI_YOY": toi,
            "DJD_DEDUCTDPNP_YOY": ded, "OPERATE_INCOME_PK": rev,
            "KCFJCXSYJLR": cut}


SIX = [
    _raw("600519.SH", "2026-09-30", 3.0, 2.96, 1309.7e8, 643.2e8),
    _raw("600519.SH", "2026-06-30", -5.23, -7.10, 907.0e8, 444.6e8),
    _raw("600519.SH", "2026-03-31", 6.34, 1.45, 514.4e8, 281.0e8),
    _raw("600519.SH", "2025-12-31", -19.3, -30.8, 1709.0e8, 850.0e8),
    _raw("600519.SH", "2025-09-30", 0.35, 0.95, 1280.0e8, 620.0e8),
    _raw("600519.SH", "2025-06-30", 7.26, 5.23, 880.0e8, 420.0e8),
]


class TestParse(unittest.TestCase):
    def test_symbol_shape(self):
        """`600519.SH` → `sh600519`，与库里其它表同一个写法。"""
        got = backup.parse(SIX)
        self.assertEqual(list(got), ["sh600519"])

    def test_yoy_is_upstream(self):
        """两条同比**原样透传**，不做任何加工。"""
        row = backup.parse(SIX)["sh600519"]["2026-09-30"]
        self.assertAlmostEqual(row["rev_yoy_q"], 3.0)
        self.assertAlmostEqual(row["cut_yoy_q"], 2.96)

    def test_single_quarter_diff(self):
        """单季 = 本期累计 − 上期累计；一季报本身就是单季。"""
        got = backup.parse(SIX)["sh600519"]
        self.assertAlmostEqual(got["2026-09-30"]["rev_q"], (1309.7 - 907.0) * 1e8, places=0)
        self.assertAlmostEqual(got["2026-03-31"]["rev_q"], 514.4e8, places=0)

    def test_missing_prev_is_none(self):
        """缺上期 → None，**不拿去年同期顶替**。"""
        got = backup.parse(SIX[:1])["sh600519"]        # 只有三季报那一期
        self.assertIsNone(got["2026-09-30"]["rev_q"])
        self.assertIsNone(got["2026-09-30"]["cut_q"])

    def test_ttm_needs_four(self):
        """四季齐才算 TTM。四季单季扣非 = Q3 198.6 / Q2 163.6 / Q1 281.0 / 去年Q4 230.0。"""
        per = backup.parse(SIX, periods=6)["sh600519"]
        ttm = per["2026-09-30"]["cut_ttm"]
        self.assertIsNotNone(ttm)
        self.assertAlmostEqual(ttm / 1e8, 198.6 + 163.6 + 281.0 + 230.0, places=6)

    def test_ttm_none_when_gap(self):
        """中间缺一期就不给 TTM（宁可 None，也不给个少一季的和）。"""
        rows = [r for r in SIX if r["REPORT_DATE"][:10] != "2026-03-31"]
        per = backup.parse(rows, periods=6)["sh600519"]
        self.assertIsNone(per["2026-09-30"]["cut_ttm"])

    def test_until_cut(self):
        """`until` 之后的期不进结果（判这一季时别拿未来的预告当上期）。"""
        got = backup.parse(SIX, until="2026-06-30")["sh600519"]
        self.assertNotIn("2026-09-30", got)
        self.assertIn("2026-06-30", got)

    def test_bad_rows_dropped(self):
        """没有 SECUCODE / 非季末日期 / 非数字 → 丢掉，不猜。"""
        junk = [{"SECUCODE": "", "REPORT_DATE": "2026-09-30 00:00:00"},
                {"SECUCODE": "600519.SH", "REPORT_DATE": "2026-08-15 00:00:00"},
                {"SECUCODE": "600519.SH", "REPORT_DATE": "2026-09-30 00:00:00",
                 "DJD_TOI_YOY": "yikes", "DJD_DEDUCTDPNP_YOY": None}]
        got = backup.parse(junk)
        self.assertEqual(got["sh600519"]["2026-09-30"]["rev_yoy_q"], None)


class TestSecuCode(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(backup.secucode("sh600519"), "600519.SH")
        self.assertEqual(backup.secucode("sz000001"), "000001.SZ")
        self.assertEqual(backup.secucode("bj430047"), "430047.BJ")

    def test_rejects(self):
        for bad in ("600519", "sh60051", "hk00700", "", None):
            self.assertIsNone(backup.secucode(bad), bad)


class TestCover(unittest.TestCase):
    def test_db_wins(self):
        """库里已有的一只都不被备份覆盖（备份没有 cut_q / cut_ttm）。"""
        fins = {"sh600519": {"rev_yoy_q": 1.0, "cut_yoy_q": 2.0, "cut_ttm": 9.9}}
        rows = {"sh600519": {"rev_yoy_q": 111.0, "cut_yoy_q": 222.0},
                "sz300750": {"rev_yoy_q": 58.6, "cut_yoy_q": 14.9}}
        merged, filled = backup.cover(fins, rows)
        self.assertEqual(merged["sh600519"]["rev_yoy_q"], 1.0)
        self.assertEqual(merged["sh600519"]["cut_ttm"], 9.9)
        self.assertEqual(merged["sz300750"]["rev_yoy_q"], 58.6)
        self.assertEqual(filled, ["sz300750"])

    def test_flat_takes_one_period(self):
        data = backup.parse(SIX)
        rows = backup.flat(data, "2026-06-30")
        self.assertEqual(list(rows), ["sh600519"])
        self.assertAlmostEqual(rows["sh600519"]["rev_yoy_q"], -5.23)
        self.assertEqual(backup.flat(data, "2020-12-31"), {})


class TestJudgeCompat(unittest.TestCase):
    def test_row_feeds_judge(self):
        """备份行丢进 `screen.judge` 能直接判（字段名与 `financials_at` 同形）。"""
        from stock_super_growth import screen
        row = backup.parse([_raw("300750.SZ", "2026-09-30", 58.58, 40.0,
                                 442.1e8, 578.8e8)])["sz300750"]["2026-09-30"]
        out = screen.judge(row)
        self.assertEqual(out["state"], screen.STATE_HIT)


class TestFetch(unittest.TestCase):
    """批量自适应：**忙就缩、不忙不缩、单只忙也不死循环**。

    东财的"服务器繁忙"是软限频（同一分钟里 4 只回 32 行、8 只就繁忙），所以
    `fetch()` 从 `batch` 起步、忙就减半重试同一批。这里把 `_get` 打桩，
    不真打上游。
    """

    def setUp(self):
        self.calls: list[int] = []
        self.real_get = backup._get

    def tearDown(self):
        backup._get = self.real_get

    def _stub(self, limit: int | None):
        """`limit` = 这批最多几只才回数据（None 表示来者不拒）。"""
        def _get(codes, page, timeout):
            self.calls.append(len(codes))
            if limit is not None and len(codes) > limit:
                return None, "服务器繁忙"
            rows = [_raw(c, "2026-09-30", 50.0, 60.0, 1e8, 2e7) for c in codes]
            return {"success": True, "result": {"data": rows}}, ""
        backup._get = _get

    def _syms(self, n):
        return [f"sh{600000 + i}" for i in range(n)]

    def test_plain(self):
        self._stub(None)
        data, stat = backup.fetch(self._syms(16), sleep=lambda s: None)
        self.assertEqual(len(data), 16)
        self.assertEqual(self.calls, [8, 8])
        self.assertEqual(stat["ok"], 16)
        self.assertEqual(stat["shrink"], 0)

    def test_shrinks_on_busy(self):
        """8 只被拒 → 缩到 4 只重试同一批，数据不丢。"""
        self._stub(limit=4)
        data, stat = backup.fetch(self._syms(16), sleep=lambda s: None)
        self.assertEqual(len(data), 16)
        self.assertEqual(self.calls[:2], [8, 4])       # 先试 8、再试 4
        self.assertGreaterEqual(stat["shrink"], 1)

    def test_no_infinite_loop_at_one(self):
        """连 1 只都忙：记 failed、往前走，不能卡死。"""
        self._stub(limit=0)
        data, stat = backup.fetch(self._syms(6), sleep=lambda s: None)
        self.assertEqual(len(data), 0)
        self.assertEqual(stat["failed"], 6)
        self.assertLess(len(self.calls), 40)          # 6 只 × 降到 1 只，几十次以内
        # 缩到 1 只之后就不能再缩了（否则原地转圈）
        self.assertEqual(stat["size"], 1)

    def test_bad_filter_does_not_shrink(self):
        """非"忙"的错误（接口变了/参数错）直接记失败，不缩批、不重发。"""
        def _get(codes, page, timeout):
            self.calls.append(len(codes))
            return None, "报表配置不存在"
        backup._get = _get
        data, stat = backup.fetch(self._syms(8), sleep=lambda s: None)
        self.assertEqual(len(data), 0)
        self.assertEqual(self.calls, [8])
        self.assertEqual(stat["shrink"], 0)

    def test_bad_symbols_skipped(self):
        """认不出的代码不联网，直接记 failed。"""
        self._stub(None)
        data, stat = backup.fetch(["600519", "", None], sleep=lambda s: None)
        self.assertEqual(data, {})
        self.assertEqual(stat["failed"], 3)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
