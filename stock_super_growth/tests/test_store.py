# -*- coding: utf-8 -*-
"""结果库三张表：建表幂等、整期替换、笔记 UPSERT、联表读法。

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
        self.assertTrue({"growth_result", "growth_report", "growth_note"} <= tables)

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

    def test_note_survives_replace(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.save_note(self.conn, "2026-09-30", "a", "写了一半")
        store.replace_season(self.conn, "2026-09-30", [_row("b")])
        self.assertEqual(store.note(self.conn, "2026-09-30", "a")["body"], "写了一半")


class TestReport(StoreCase):
    def test_join_shape(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.save_reports(self.conn, [
            {"period": "2026-09-30", "symbol": "a", "role": "base", "kind": "三季报",
             "title": "t1", "ann_id": "1", "url": "u1", "path": "/tmp/a.pdf", "bytes": 10},
            {"period": "2026-09-30", "symbol": "a", "role": "prior", "kind": "三季报",
             "title": "t2", "ann_id": "2", "url": "u2", "path": "/tmp/b.pdf", "bytes": 20},
        ])
        row = store.rows(self.conn, "2026-09-30")[0]
        self.assertEqual(row["base"]["kind"], "三季报")
        self.assertEqual(row["prior"]["bytes"], 20)
        self.assertEqual(row["note"]["chars"], 0)

    def test_upsert_same_role(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        for n in (10, 20):
            store.save_reports(self.conn, [
                {"period": "2026-09-30", "symbol": "a", "role": "base", "kind": "三季报",
                 "title": "t", "ann_id": "1", "url": "u", "path": "/tmp/a.pdf", "bytes": n}])
        rows = store.rows(self.conn, "2026-09-30")
        self.assertEqual(rows[0]["base"]["bytes"], 20)     # 覆盖，不是追加
        self.assertEqual(self.conn.execute(
            "select count(*) from growth_report").fetchone()[0], 1)

    def test_report_by_id(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.save_reports(self.conn, [
            {"period": "2026-09-30", "symbol": "a", "role": "base", "kind": "三季报",
             "title": "t", "ann_id": "1", "url": "u", "path": "/tmp/a.pdf", "bytes": 10}])
        rid = store.rows(self.conn, "2026-09-30")[0]["base"]["id"]
        self.assertEqual(store.report(self.conn, rid)["path"], "/tmp/a.pdf")
        self.assertIsNone(store.report(self.conn, 9999))

    def test_season_counts(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a"), _row("b")])
        store.save_reports(self.conn, [
            {"period": "2026-09-30", "symbol": "a", "role": "base", "kind": "三季报",
             "title": "t", "ann_id": "1", "url": "u", "path": "/tmp/a.pdf", "bytes": 10}])
        store.save_note(self.conn, "2026-09-30", "b", "读完了")
        stat = store.season_stat(self.conn, "2026-09-30")
        self.assertEqual((stat["n"], stat["n_pdf"], stat["n_note"]), (2, 1, 1))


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


if __name__ == "__main__":
    unittest.main()
