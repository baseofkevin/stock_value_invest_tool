# -*- coding: utf-8 -*-
"""PDF 落地：命名、季度映射、上年同期、幂等、目录安全。

**不联网**：只测"文件已经存在"那条分支（`cached`），以及两种不需要请求的分支
（`absent` 用假 `cninfo` 打桩）。真正的下载在 `stock_data_fetch.cninfo`，
它自己的失败路径在那边测。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from stock_super_growth import config, reports


class TestNames(unittest.TestCase):
    def test_label(self):
        self.assertEqual(reports.label_of("2026-09-30"), "2026年三季报")
        self.assertEqual(reports.label_of("2025-12-31"), "2025年年报")

    def test_bad_period(self):
        with self.assertRaises(ValueError):
            reports.label_of("2026-09-29")

    def test_filename_keeps_chinese(self):
        name = reports.filename_of("sh600519", "贵州茅台", "2026-09-30")
        self.assertEqual(name, "sh600519_贵州茅台_2026年三季报.pdf")

    def test_filename_strips_path_chars(self):
        """名称里带 `/` 会变成目录，带空格会让命令行复制路径多一层引号。"""
        name = reports.filename_of("sz000001", "A/B 股份", "2026-06-30")
        self.assertNotIn("/", name)
        self.assertNotIn(" ", name)
        self.assertTrue(name.endswith(".pdf"))

    def test_empty_name(self):
        self.assertEqual(reports.filename_of("sh600000", "", "2026-03-31"),
                         "sh600000_-_2026年一季报.pdf")

    def test_prior_period_is_same_quarter(self):
        self.assertEqual(reports.prior_period("2026-09-30"), "2025-09-30")
        self.assertEqual(reports.prior_period("2026-03-31"), "2025-03-31")

    def test_path_layout(self):
        p = reports.path_of("/tmp/root", "sh600519", "贵州茅台", "2026-09-30")
        self.assertEqual(p, Path("/tmp/root/2026-09-30/sh600519_贵州茅台_2026年三季报.pdf"))


class TestPlan(unittest.TestCase):
    def test_default_quarter_skips_prior(self):
        """上年同期默认不下（2026-12-12）：同比数字已在当期行里，多下一份只翻倍。"""
        self.assertEqual(reports.plan("2026-09-30"), [("base", "2026-09-30")])

    def test_annual_skips_prior_by_default(self):
        """年报基期一份几 MB，默认不下——几百只就是几个 GB。"""
        self.assertEqual(reports.plan("2025-12-31"), [("base", "2025-12-31")])

    def test_explicit_flags(self):
        self.assertEqual(reports.plan("2025-12-31", prior=True),
                         [("base", "2025-12-31"), ("prior", "2024-12-31")])
        self.assertEqual(reports.plan("2026-09-30", prior=False), [("base", "2026-09-30")])


class EnsureCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class TestEnsure(EnsureCase):
    def test_cached_skips_network(self):
        p = reports.path_of(self.root, "sh600519", "贵州茅台", "2026-09-30")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.7\nfake\n")
        got = reports.ensure("sh600519", "贵州茅台", "2026-09-30", "base", root=self.root)
        self.assertEqual(got["status"], "cached")
        self.assertIsNone(got["row"])          # 不改库里已有的行

    def test_zero_byte_file_is_not_cached(self):
        """0 字节是"上次写到一半"的痕迹，必须重下（`ensure` 里判的是 st_size > 0）。"""
        p = reports.path_of(self.root, "sh600519", "贵州茅台", "2026-09-30")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
        calls = {"n": 0}

        def fake_reports(symbol, period):
            calls["n"] += 1
            return []

        from stock_data_fetch import cninfo
        old = cninfo.reports
        cninfo.reports = fake_reports
        try:
            got = reports.ensure("sh600519", "贵州茅台", "2026-09-30", "base",
                                 root=self.root)
        finally:
            cninfo.reports = old
        self.assertEqual(calls["n"], 1)
        self.assertEqual(got["status"], "absent")     # 上游没这期 → 不是错误

    def test_absent_when_no_announcement(self):
        from stock_data_fetch import cninfo
        old = cninfo.reports
        cninfo.reports = lambda symbol, period: []
        try:
            got = reports.ensure("sh600519", "贵州茅台", "2026-09-30", "base",
                                 root=self.root)
        finally:
            cninfo.reports = old
        self.assertEqual(got["status"], "absent")
        self.assertIn("三季报", got["error"])


class TestEnsureSeason(EnsureCase):
    def test_counts_and_no_rows_for_cached(self):
        """默认只下当期：两只票 → 2 份，不再顺带问上年同期。"""
        hits = [{"symbol": "sh600519", "name": "贵州茅台"},
                {"symbol": "sz000858", "name": "五粮液"}]
        for sym, name in (("sh600519", "贵州茅台"), ("sz000858", "五粮液")):
            p = reports.path_of(self.root, sym, name, "2026-09-30")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"%PDF-1.7\nx\n")
        out = reports.ensure_season(hits, "2026-09-30", root=self.root, pause=0)
        self.assertEqual(out["stat"], {"cached": 2, "downloaded": 0,
                                       "absent": 0, "failed": 0})
        self.assertEqual(out["rows"], [])

    def test_explicit_prior_still_works(self):
        """`--prior` 显式要时，仍按上年同期那一份去算（只是不再默认下）。"""
        hits = [{"symbol": "sh600519", "name": "贵州茅台"}]
        for period in ("2026-09-30", "2025-09-30"):
            p = reports.path_of(self.root, "sh600519", "贵州茅台", period)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"%PDF-1.7\nx\n")
        out = reports.ensure_season(hits, "2026-09-30", root=self.root, pause=0,
                                    prior=True)
        self.assertEqual(out["stat"]["cached"], 2)

    def test_default_report_dir_is_under_repo(self):
        """默认落在仓库下的 `data/reports`，且**已在 .gitignore 里**（别把 PDF 提交）。"""
        self.assertEqual(config.report_root(),
                         config.ROOT / "data" / "reports")


if __name__ == "__main__":
    unittest.main()
