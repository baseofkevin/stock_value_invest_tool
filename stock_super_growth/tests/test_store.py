# -*- coding: utf-8 -*-
"""结果库三张表：建表幂等、整期替换、笔记 UPSERT、备用源缓存、联表读法。

最值得钉的两条：

* **整期替换**（`replace_season`）——名单会缩，upsert 会把"上一轮命中、这一轮掉出去"
  的票永久留在表里；
* **笔记不跟着名单删**——票掉出去又回来时，人写的东西还得在。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stock_super_growth import store


def _row(sym="sh600519", rev=80.0, cut=90.0):
    return {"symbol": sym, "name": "贵州茅台", "industry": "食品饮料",
            "rev_yoy_q": rev, "cut_yoy_q": cut, "rev_q": 1e9, "cut_q": 8e7,
            "cut_cum": 2e8, "cut_ttm": 3e8, "mv_yi": 20000.0, "close": 1500.0}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "results.db"
        self.conn = store.connect(self.path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class TestSchema(StoreCase):
    def test_idempotent(self):
        """重复打开（每次请求都会打开）不能因为表已存在而报错。"""
        c2 = store.connect(self.path)
        try:
            tables = {r[0] for r in c2.execute(
                "select name from sqlite_master where type='table'")}
        finally:
            c2.close()
        self.assertTrue({"growth_result", "growth_note"} <= tables)

    def test_empty_before_anything(self):
        self.assertEqual(store.seasons(self.conn), [])
        self.assertIsNone(store.latest_period(self.conn))


class TestSeason(StoreCase):
    def test_replace_shrinks(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a"), _row("b")])
        self.assertEqual(len(store.rows(self.conn, "2026-09-30")), 2)
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        self.assertEqual([r["symbol"] for r in store.rows(self.conn, "2026-09-30")], ["a"])

    def test_periods_isolated(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.replace_season(self.conn, "2026-06-30", [_row("b")])
        self.assertEqual([r["period"] for r in store.seasons(self.conn)],
                         ["2026-09-30", "2026-06-30"])
        self.assertEqual(store.latest_period(self.conn), "2026-09-30")

    def test_season_counts_hits_and_notes(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a"), _row("b")])
        store.save_note(self.conn, "2026-09-30", "b", "读完了")
        stat = store.season_stat(self.conn, "2026-09-30")
        self.assertEqual((stat["n"], stat["n_note"]), (2, 1))
        self.assertIsNone(store.season_stat(self.conn, "2026-06-30"))

    def test_note_survives_replace(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.save_note(self.conn, "2026-09-30", "a", "写了一半")
        store.replace_season(self.conn, "2026-09-30", [_row("b")])
        self.assertEqual(store.note(self.conn, "2026-09-30", "a")["body"], "写了一半")


class TestNote(StoreCase):
    def test_upsert_and_chars(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        first = store.save_note(self.conn, "2026-09-30", "a", "第一版")
        self.assertEqual(first["chars"], 3)
        second = store.save_note(self.conn, "2026-09-30", "a", "第二版更长")
        self.assertEqual(second["chars"], 5)
        self.assertEqual(store.note(self.conn, "2026-09-30", "a")["body"], "第二版更长")

    def test_empty_body_is_stored(self):
        """清空是"写完了：空白"，不是"从没写过"。删行会让页面又弹引导语。"""
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.save_note(self.conn, "2026-09-30", "a", "有内容")
        store.save_note(self.conn, "2026-09-30", "a", "")
        got = store.note(self.conn, "2026-09-30", "a")
        self.assertEqual(got["body"], "")
        self.assertEqual(got["chars"], 0)
        self.assertIsNotNone(got["updated_at"])

    def test_missing_note_shape(self):
        got = store.note(self.conn, "2026-09-30", "nope")
        self.assertEqual((got["body"], got["chars"], got["updated_at"]), ("", 0, None))

    def test_has_row(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        self.assertTrue(store.has_row(self.conn, "2026-09-30", "a"))
        self.assertFalse(store.has_row(self.conn, "2026-09-30", "b"))
        self.assertFalse(store.has_row(self.conn, "2026-06-30", "a"))


class TestBackupCache(StoreCase):
    """`growth_backup`：**只增不删**的筛选级缓存（2026-12-12 加）。

    这里钉三件事：写入/读回的形状与 `financials_at()` 同形、同一 (period, symbol)
    是覆盖不是重复插入、老库没这张表时读函数不抛。
    """

    def _data(self, sym="sh600519", period="2026-09-30", rev=55.0, cut=66.0):
        return {sym: {period: {
            "period": period, "rev_yoy_q": rev, "cut_yoy_q": cut,
            "rev_cum": 1e9, "cut_cum": 2e8, "rev_q": 5e8, "cut_q": 1e8,
            "cut_ttm": None, "src": "eastmoney_derived"}}}

    def test_roundtrip_shape(self):
        n = store.save_backup(self.conn, self._data())
        self.assertEqual(n, 1)
        got = store.backup_at(self.conn, "2026-09-30")
        self.assertAlmostEqual(got["sh600519"]["rev_yoy_q"], 55.0)
        self.assertAlmostEqual(got["sh600519"]["cut_yoy_q"], 66.0)
        self.assertEqual(got["sh600519"]["period"], "2026-09-30")
        self.assertEqual(store.backup_stat(self.conn, "2026-09-30")["n"], 1)

    def test_same_key_updates(self):
        store.save_backup(self.conn, self._data())
        store.save_backup(self.conn, self._data(rev=1.0, cut=2.0))
        got = store.backup_at(self.conn, "2026-09-30")
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got["sh600519"]["rev_yoy_q"], 1.0)

    def test_periods_isolated(self):
        store.save_backup(self.conn, self._data(period="2026-09-30"))
        store.save_backup(self.conn, self._data(period="2026-06-30"))
        self.assertEqual(list(store.backup_at(self.conn, "2026-09-30")), ["sh600519"])
        self.assertEqual(store.backup_stat(self.conn, "2026-09-30")["n"], 1)

    def test_old_db_without_table(self):
        """老库（`create=False` 打开、还没这张表）读缓存不能把整轮打挂。"""
        self.conn.execute("drop table growth_backup")
        self.conn.commit()
        self.assertEqual(store.backup_at(self.conn, "2026-09-30"), {})
        self.assertEqual(store.backup_stat(self.conn, "2026-09-30"), {"n": 0, "at": None})

    def test_empty_input(self):
        self.assertEqual(store.save_backup(self.conn, {}), 0)


if __name__ == "__main__":
    unittest.main()
