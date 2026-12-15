# -*- coding: utf-8 -*-
"""结果库五张表：建表幂等、整期替换、笔记 UPSERT、备用源缓存、联表读法。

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

    def test_seasons_work_without_image_table(self):
        """老库没有 `growth_note_image`：季统计照常，只按正文数笔记。"""
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.save_note(self.conn, "2026-09-30", "a", "写完了")
        self.conn.execute("drop table growth_note_image")
        self.conn.commit()
        self.assertEqual(store.season_stat(self.conn, "2026-09-30")["n_note"], 1)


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

    def test_industry_counts_group_and_period(self):
        """行业柱图的数据：按只数降序，未披露行业留空串，绝不跨季。"""
        def row(sym, industry):
            d = _row(sym)
            d["industry"] = industry
            return d

        store.replace_season(self.conn, "2026-09-30", [
            row("a", "电子"), row("b", "电子"), row("c", "医药"), row("d", "")])
        store.replace_season(self.conn, "2026-06-30", [row("e", "医药")])
        self.assertEqual(store.industry_counts(self.conn, "2026-09-30"), [
            {"industry": "电子", "n": 2},
            {"industry": "", "n": 1},
            {"industry": "医药", "n": 1},
        ])
        self.assertEqual(store.industry_counts(self.conn, "2026-06-30"), [
            {"industry": "医药", "n": 1},
        ])
        self.assertEqual(store.industry_counts(self.conn, "2025-12-31"), [])

    def test_industry_note_counts_match_season_note_count(self):
        """笔记柱图和页头「笔记 N 只」同口径：正文行、只传图、清空后留的行都算。"""
        def row(sym, industry):
            d = _row(sym)
            d["industry"] = industry
            return d

        store.replace_season(self.conn, "2026-09-30", [
            row("a", "电子"), row("b", "电子"), row("c", "医药"),
            row("d", "基础化工")])
        store.save_note(self.conn, "2026-09-30", "a", "写满了")
        store.add_image(self.conn, "2026-09-30", "b", "图.png",
                        b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        store.save_note(self.conn, "2026-09-30", "c", "")
        self.assertEqual(store.industry_note_counts(self.conn, "2026-09-30"), [
            {"industry": "电子", "n": 2},
            {"industry": "医药", "n": 1},
        ])
        # 只列有笔记的行业，且各柱之和必须对得上季统计
        stat = store.season_stat(self.conn, "2026-09-30")
        self.assertEqual(sum(x["n"] for x in store.industry_note_counts(
            self.conn, "2026-09-30")), stat["n_note"])
        self.assertEqual(store.industry_note_counts(self.conn, "2026-06-30"), [])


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


class TestNoteImages(StoreCase):
    """笔记附图（2026-12-13 加）：文件头认类型、单张/条数上限、按条取、删除。"""

    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32

    def test_add_read_delete_roundtrip(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        saved = store.add_image(self.conn, "2026-09-30", "a", "截图.png", self.PNG)
        self.assertEqual(saved["mime"], "image/png")
        self.assertEqual(saved["bytes"], len(self.PNG))
        self.assertEqual(saved["name"], "截图.png")

        listed = store.images(self.conn, "2026-09-30", "a")
        self.assertEqual([x["id"] for x in listed], [saved["id"]])
        self.assertNotIn("data", listed[0])       # 列表不带 BLOB

        got = store.image_data(self.conn, saved["id"])
        self.assertEqual(got["data"], self.PNG)
        self.assertEqual(got["mime"], "image/png")

        self.assertTrue(store.delete_image(self.conn, saved["id"]))
        self.assertIsNone(store.image_data(self.conn, saved["id"]))
        self.assertFalse(store.delete_image(self.conn, saved["id"]))

    def test_counts_show_up_in_list_and_meta(self):
        store.replace_season(self.conn, "2026-09-30", [_row("a")])
        store.add_image(self.conn, "2026-09-30", "a", "1.png", self.PNG)
        store.add_image(self.conn, "2026-09-30", "a", "2.jpg", self.JPEG)
        rows = store.rows(self.conn, "2026-09-30")
        self.assertEqual(rows[0]["note"]["images"], 2)
        meta = store.note_meta(self.conn, [("2026-09-30", "a")])
        # 只传图、没写正文也要算"写过"：按钮不能还显示「写笔记」，
        # 这一季的「笔记 N 只」也不能漏掉它
        self.assertEqual(meta[("2026-09-30", "a")]["images"], 2)
        self.assertEqual(meta[("2026-09-30", "a")]["chars"], 0)
        self.assertEqual(store.season_stat(self.conn, "2026-09-30")["n_note"], 1)

    def test_sniff_rejects_non_image(self):
        for blob in (b"", b"<svg></svg>", b"hello world", b"GIF89"):
            with self.subTest(blob=blob):
                self.assertIsNone(store.sniff_image(blob))
        self.assertEqual(store.sniff_image(self.PNG), ("image/png", "png"))
        self.assertEqual(store.sniff_image(self.JPEG), ("image/jpeg", "jpg"))
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
        self.assertEqual(store.sniff_image(webp), ("image/webp", "webp"))

    def test_add_rejects_non_image_and_oversize(self):
        with self.assertRaises(ValueError):
            store.add_image(self.conn, "2026-09-30", "a", "x.txt", b"plain text")
        big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (store.NOTE_IMAGE_BYTES_MAX + 1)
        with self.assertRaises(ValueError):
            store.add_image(self.conn, "2026-09-30", "a", "big.png", big)

    def test_per_note_limit(self):
        for i in range(store.NOTE_IMAGES_MAX):
            store.add_image(self.conn, "2026-09-30", "a", f"{i}.png", self.PNG)
        with self.assertRaises(ValueError):
            store.add_image(self.conn, "2026-09-30", "a", "last.png", self.PNG)
        # 另一条笔记 / 另一只票不受影响
        store.add_image(self.conn, "2026-09-30", "b", "ok.png", self.PNG)
        store.add_image(self.conn, "2026-06-30", "a", "ok.png", self.PNG)

    def test_name_is_display_only(self):
        saved = store.add_image(self.conn, "2026-09-30", "a",
                                "C:\\Users\\x\\..\\shot.png", self.PNG)
        self.assertEqual(saved["name"], "shot.png")

    def test_old_db_without_table_degrades(self):
        """老库没有 `growth_note_image`：列表/徽标读成 0，不抛 OperationalError。"""
        import sqlite3
        plain = sqlite3.connect(Path(self.tmp.name) / "plain.db")
        plain.row_factory = sqlite3.Row
        try:
            self.assertEqual(store.image_counts(plain, [("2026-09-30", "a")]), {})
        finally:
            plain.close()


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
