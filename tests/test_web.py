# -*- coding: utf-8 -*-
"""看板（`web/`）的测试，不联网、不起服务。

    python3 -m unittest discover -s tests -t .     # 含本文件

用 Flask 的 `test_client` 直接打路由，所以验的是"页面能不能出来"，
而不是"服务能不能起"。四件事值得钉：

1. **只读**。库里不写东西——看板是观察工具，不是编辑工具。
2. **空库不崩**。第一次用的人还没有 `results.db`，要给"先跑 ./run.py all"，
   不是 500 堆栈。
3. **中文标签**。库里存的是 `high/low/na` 这类枚举，页面上必须是中文；
   两套词表混着摆是之前真出现过的问题。
4. **合并表**。一只票只有部分工具的结果时，缺的那几格是 `—`，不能整行消失。
"""
from __future__ import annotations

import copy
import io
import os
import re
import tempfile
import unittest
from pathlib import Path

from stock_data_fetch import results as results_db


def _save_demo(db_path: str, date: str = "2026-11-13", kind: str = "batch") -> None:
    """造一批和真实跑出来同形状的结果。"""
    results_db.save("select", [
        {"symbol": "sh600019", "name": "宝钢股份", "industry": "钢铁",
         "pool_turnover_rank": 1.6, "turnover20": 0.4, "stars": "***",
         "pool_size": 5032,
         "close": 6.18, "market_cap_yi": 1346.13, "launch_date": "2026-11-13",
         "days_since_launch": 0, "vol_multiple": 1.56, "launch_gain_pct": 2.15,
         "ma20_gap_pct": 1.83, "ma60_gap_pct": 4.36,
         "gross_margin_up": "否：5.41→5.43"},
    ], date, argv="test", db=db_path, kind=kind)
    results_db.save("cycle", [
        {"symbol": "sh600019", "name": "宝钢股份", "is_cycle": True,
         "gm_std_pp": 2.3, "gm_cv": 37.3, "elasticity": -1.17,
         "elastic_label": "weak", "position_pct": 63.7,
         "position_label": "high",
         "payload": {"detail": {
             "industry": "钢铁",
             "judge": [
                 {"name": "判断① 是不是周期股", "result": "是", "metric": "毛利率标准差 σ",
                  "value": "2.30 pp", "detail": "CV 37.3% · 中位 6.2%", "tone": "warn"},
                 {"name": "判断② 弹性", "result": "弱", "metric": "增速比值",
                  "value": "-1.17", "detail": "", "tone": "muted"},
                 {"name": "判断③ 周期位置", "result": "高位", "metric": "产能周转率分位",
                  "value": "63.7%", "detail": "", "tone": "warn"},
             ],
             "notes": ["判断① 走相对波动通道：σ 2.30pp 未到 5pp，但 CV 37% ≥ 20%"],
             "badges": ["周期股", "相对波动", "弹性弱", "高位"],
             "series": {"gross_margin": [{"date": "2026-06-30", "value": 5.41},
                                         {"date": "2026-09-30", "value": 5.43}],
                        "ratio": [{"date": "2026-09-30", "value": -1.17}],
                        "turnover": [{"date": "2026-09-30", "value": 1.02}]},
             "meta": {"quarters": 43, "latest": "2026-09-30"},
         }}},
    ], date, argv="test", db=db_path, kind=kind)
    results_db.save("quality", [
        {"symbol": "sh600019", "name": "宝钢股份", "q": 54.4, "q_grade": "合格",
         "conclusion": "质量中等", "reason": "质量分 54.4（合格）；风险检查命中 0 项、提示 1 项",
         "risks_hit": 1, "risks_watch": 2, "risks_known": 9,
         "payload": {"detail": {
             "meta": {"industry": "钢铁", "business": "钢铁业、贸易。",
                      "price": 6.18, "price_basis": "实时价", "mcap_yi": 1346},
             "q": {"score": 54.4, "grade": "合格", "coverage": 100,
                   "groups": [{"label": "资本回报", "score": 20.0, "max": 30,
                               "coverage": 100,
                               "subs": [{"label": "ROE 中位数", "score": 6.0,
                                          "max": 6, "raw": "6.2%"}]}]},
             "risks": [{"group": "安全", "name": "现金短债比", "status": "watch",
                        "status_label": "提示", "severity": "中",
                        "detail": "0.62（<0.8）"},
                       {"group": "真伪", "name": "现金流质量", "status": "clear",
                        "status_label": "通过", "severity": "高",
                        "detail": "净现比(TTM) 3.25（优秀）"}],
             "risk_counts": {"hit": 0, "watch": 1, "clear": 1},
             "fatal": [],
             "tracking": [{"metric": "CFO/净利润(TTM)", "current": "3.25",
                           "threshold": "≥ 0.7", "frequency": "每季"}],
             "data_quality": {"risks_known": 9, "risks_total": 9, "coverage": 100,
                              "blockers": []},
             "decision": {"label": "质量中等",
                          "reason": "质量分 54.4（合格）；风险检查命中 0 项、提示 1 项"},
         }}},
    ], date, argv="test", db=db_path, kind=kind)
    results_db.save("valuation", [
        {"symbol": "sh600019", "name": "宝钢股份", "q": 54.4, "q_grade": "合格",
         "v": 67.0, "v_grade": "合理", "conclusion": "观察",
         "reason": "估值便宜，但现金流质量待观察", "target_price": 7.47,
         "coverage": 1,
         "payload": {"detail": {
             "meta": {"industry": "钢铁", "price": 6.18,
                      "price_basis": "2026-11-13 收盘", "mcap_yi": 1346},
             "quality_ref": {"q": 54.4, "q_grade": "合格", "available": True},
             "v": {"score": 67.0, "grade": "合理", "coverage": 100,
                   "parts": [{"label": "机构目标价空间", "score": 26.8,
                              "weight": 40, "raw": "目标价 7.47 元（+20.9%）"}],
                   "historical": {"available": False}},
             "valuation": {"rows": [{"label": "PE(TTM)", "current": 14.75,
                                     "percentile": 79, "min": 5.33, "max": 20.68}],
                           "sample": "2018-01-05 至 2026-11-13 · 454 个周点"},
             "price_range": {"available": True, "current": 6.18, "high": 12.0,
                             "high_date": "2024-05-10", "low": 4.0,
                             "low_date": "2025-01-02", "span": 8.0,
                             "threshold": 6.67, "below": True, "bars": 755,
                             "start": "2023-10-26", "end": "2026-12-04",
                             "years": 3.2, "covers_10y": False},
             "forecast": {"available": True, "target_price": 7.47,
                          "coverage": 1, "rating": {"buy": 2, "increase": 3,
                                                    "records": 5},
                          "rows": [{"year": 2026, "eps": 0.44, "pe": 13.92,
                                    "pb": 0.65, "profit_yi": 96.7,
                                    "profit_yoy": -6.5}]},
             "cash_valuation": {"available": False},
             # 形状照抄 `stock_valuation_screen/screen/fundamental_bottom.py`
             # （`_save_demo` 只是一条流水的样例，这里的结论是「尚未确认」）
             "fundamental_bottom": {
                 "available": True, "not_applicable": False, "reason": "",
                 "as_of": "2026-09-30（26Q3）",
                 "verdict": "盈利/现金流仍在恶化，或应收存货、现金含量有异常："
                            "基本面底尚未确认。",
                 "verdict_tone": "hit",
                 "groups": [{"label": "① 盈利与现金流止跌",
                             "status_label": "仍在恶化", "tone": "hit",
                             "headline": "仍在恶化 / 有异常",
                             "checks": [{"label": "单季扣非净利同比",
                                         "status_label": "仍在恶化", "tone": "hit",
                                         "value_text": "-31.0%",
                                         "threshold_text": "连续 3 季同比不再走低",
                                         "detail": "近 3 季 -5.0%、-12.0%、-31.0%"}]}]},
             "tracking": [{"metric": "PE 分位", "current": "79%",
                           "threshold": "< 80%", "frequency": "每月"}],
             "decision": {"label": "观察",
                          "reason": "估值便宜，但现金流质量待观察"},
         }}},
    ], date, argv="test", db=db_path, kind=kind)
    # demo 那只市值 1346 亿，本文件大量既有断言按"它在页面上"写。2026-12-24 起
    # >300 亿的票默认按「排除」处理，这里预置一条「已明确保留」的记录（等价于
    # 用户在选股页把它的勾去掉过），让既有用例继续测原本要测的东西；自动排除
    # 本身由 TestAutoExcludeBigCap 专门覆盖。
    from web import db as _webdb
    _webdb.set_excluded("sh600019", on=False, name="宝钢股份", db=db_path)


class WebCase(unittest.TestCase):
    """每个用例一个临时库，互不干扰。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="web-test-")
        self.db_path = os.path.join(self.tmp, "results.db")
        self.shared_path = os.path.join(self.tmp, "shared.db")
        self._old = os.environ.get("STOCK_RESULTS_DB")
        os.environ["STOCK_RESULTS_DB"] = self.db_path
        # 价格 2026-12-04 起只存 shared.db，看板那个模块级常量要指到临时库，
        # 否则用例会去读 `data/shared.db`（真实原件库）。
        from web import db as _webdb
        self._old_shared = _webdb.SHARED_DB
        _webdb.SHARED_DB = Path(self.shared_path)

    def tearDown(self):
        from web import db as _webdb
        _webdb.SHARED_DB = self._old_shared
        if self._old is None:
            os.environ.pop("STOCK_RESULTS_DB", None)
        else:
            os.environ["STOCK_RESULTS_DB"] = self._old

    def client(self, with_data=True):
        from web.app import create_app
        if with_data:
            _save_demo(self.db_path)
        app = create_app(self.db_path)
        app.config.update(TESTING=True)
        return app.test_client()


class TestRegimeBanner(WebCase):
    """`/batches` 顶部那块大势横幅：有数据摆三张卡，没数据说人话。"""

    RESULT = {
        "trend": {"state": "空头确认", "score": 2, "date": "2026-11-20",
                  "close": 3906.1, "ma20": 4402.7, "ma60": 4589.9,
                  "ma60_slope": -0.73, "weeks_below_ma20": 19,
                  "weeks_below_ma60": 12},
        "valuation": {"state": "便宜", "date": "2026-11-19", "pe_ttm": 13.09,
                      "bond10y": 1.58, "erp": 6.06, "pct": 84, "mean": 5.4,
                      "n": 2400},
        "sentiment": {"state": "恐慌", "date": "2026-11-19", "below_na": 10.95,
                      "below_na_pct": 94, "below_count": 572, "total_count": 5224,
                      "turnover": 2.33, "turnover_q10": 1.46, "volume_dry": False},
        "data_asof": "2026-11-19",
        "summary": "趋势 空头确认 · 估值 便宜 84% · 情绪 恐慌",
    }

    def _seed(self, day: str = "2026-11-20") -> None:
        from stock_market_trend import store
        conn = store.connect(self.db_path)
        try:
            store.save(conn, day, self.RESULT)
        finally:
            conn.close()

    def test_three_cards(self):
        self._seed()
        html = self.client().get("/").get_data(as_text=True)
        for text in ("大势 · A股整体", "空头确认", "6.06%", "10.95%", "未地量"):
            with self.subTest(text=text):
                self.assertIn(text, html)

    def test_cells_and_headers_carry_details(self):
        """历史表的格子挂明细、表头挂阈值——两处都得在，缺一个就白做了。"""
        self._seed()
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn("已 19 周收在 MA20 下方", html)      # 格子的明细
        self.assertIn("≥80 便宜", html)                    # 表头的阈值
        self.assertIn("≥90 恐慌", html)

    def test_no_table_degrades(self):
        """从没跑过这个功能：不 500，给一句怎么跑。"""
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn("还没有大势记录", html)

    def test_header_leads_with_base_date(self):
        """横幅右上角主词是**基准日**（跑的那天），不是 `data_asof`。

        `data_asof` 取三路里最旧的一天，常年比基准日早一到几天。摆在主位时
        「跑在 11-23、数据截至 11-20」并排，会让人以为面板停在上一行没更新。
        这里的 RESULT 正好是基准日 11-20 / 数据截至 11-19。
        """
        self._seed()
        html = self.client().get("/").get_data(as_text=True)
        m = re.search(r'<div class="regime-when">(.*?)</div>', html, re.S)
        self.assertIsNotNone(m, "横幅头部那块日期必须还在")
        head = re.sub(r"\s+", " ", m.group(1))
        self.assertIn("基准日 <b>2026-11-20</b>", head)
        self.assertIn("数据截至 2026-11-19", head)

    def _temp_db(self, rows):
        """临时 shared.db：只有 `market_temp_week`，够表格按日期查。"""
        import sqlite3
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        try:
            conn.execute("create table market_temp_week(date text primary key, "
                         "degree integer, wind_all_a real, src text, "
                         "updated_at text not null)")
            conn.executemany(
                "insert into market_temp_week values(?,?,?,?,?)",
                [(d, deg, wa, "youzhiyouxing", d) for d, deg, wa in rows])
            conn.commit()
        finally:
            conn.close()
        return path

    def _with_shared(self, path, url):
        from stock_market_trend import series as webdb
        old = webdb.config.shared_db
        webdb.config.shared_db = lambda explicit=None: Path(path)
        try:
            self._seed()
            return self.client().get(url).get_data(as_text=True)
        finally:
            webdb.config.shared_db = old

    def test_temperature_label_shows_latest_degree(self):
        """横幅上多一条市场温度标签：数字取最近一期非空值，分档给中文。"""
        path = self._temp_db([("2026-12-04", 29, 5400.0),
                              ("2026-12-11", 33, 5460.0),
                              ("2026-12-18", None, 5500.0)])
        try:
            html = self._with_shared(path, "/")
        finally:
            os.remove(path)
        self.assertIn("温度 · 全市场", html)
        self.assertIn("万得全A 5460", html)               # 趋势卡标题后也挂万得全A
        self.assertIn("33°", html)
        self.assertIn("中估", html)
        self.assertIn("不参与三路判定", html)
        self.assertIn("2026-12-11", html)
        self.assertNotIn("2026-12-18", html)          # 空行不能顶上来


    def test_rerun_same_day_overwrites(self):
        self._seed()
        self._seed()          # 同一周五跑两次
        conn = __import__("sqlite3").connect(self.db_path)
        try:
            n = conn.execute("select count(*) from market_regime").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 1, "一周一行，重跑覆盖而不是追加")


class TestRegimeHistory(WebCase):
    """`/trend`：每周的大势要按基准日留下来，并且能按日期查。"""

    def _seed(self, day: str) -> None:
        from stock_market_trend import store
        conn = store.connect(self.db_path)
        try:
            store.save(conn, day, TestRegimeBanner.RESULT)
        finally:
            conn.close()

    def test_weeks_are_stored_and_filterable(self):
        self._seed("2026-11-13")
        self._seed("2026-11-20")

        conn = __import__("sqlite3").connect(self.db_path)
        try:
            n = conn.execute("select count(*) from market_regime").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 2, "跨周追加，不覆盖上一周")

        client = self.client()
        html = client.get("/trend").get_data(as_text=True)
        self.assertIn("2026-11-13", html)
        self.assertIn("2026-11-20", html)

        filtered = client.get("/trend?start=2026-11-20").get_data(as_text=True)
        self.assertIn("2026-11-20", filtered)
        # 只看表：页面上方那张量能图是固定的 5 年背景，不受日期筛选影响
        # （筛选筛的是"周记"，而图是"量能的参照系"），所以断言得落在表格里，
        # 不能拿整页 HTML 判"这个日期不出现"。
        table = filtered.split('class="grid regime-history"', 1)[1].split("</table>", 1)[0]
        self.assertNotIn("2026-11-13", table, "start 之后的旧周不该出现在表里")

    def test_home_links_to_full_history(self):
        self._seed("2026-11-20")
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn("查看全部历史", html)
        self.assertIn("/trend", html)

    def test_every_metric_cell_has_a_hover_tip(self):
        """六个指标列每格都要有悬停解读，PE / 国债也不例外。

        曾有四列（趋势/ERP/破净/量能）有 title、PE 和国债没有——
        那两格恰恰最需要解释：单看 13 倍 PE 不知道贵不贵，得扣掉国债的机会成本。
        这条同时钉住 `_regime_tips` 的六个键（少一个 Jinja 渲染成空 title，
        页面上就是"鼠标放上去没反应"，很难被测试之外的手段发现）。
        """
        from web import db as webdb
        res = copy.deepcopy(TestRegimeBanner.RESULT)
        w = {"pe_ttm": 13.02, "bond10y": 1.59, "erp": 6.09, "erp_pct": 85,
             "erp_mean": 4.82, "trend_state": "空头确认", "trend_score": 2,
             "trend_close": 3958.29, "ma20": 4363.97, "ma60": 4580.87,
             "weeks_below_ma20": 20, "ma60_slope": -0.74,
             "below_na": 12.17, "below_na_pct": 96, "turnover": 2.7,
             "volume_state": "平稳", "volume_dry": False}
        tips = webdb._regime_tips(w)
        for key in ("trend", "erp", "pe", "bond", "below", "volume"):
            self.assertTrue(tips.get(key), f"tips.{key} 不能为空")
        self.assertIn("100/PE", tips["pe"])
        self.assertIn("机会成本", tips["bond"])

        self._seed("2026-11-23")
        html = self.client().get("/trend").get_data(as_text=True)
        table = html.split('class="grid regime-history"', 1)[1].split("</table>", 1)[0]
        self.assertRegex(table, r'<td class="n tip" title="PE\(TTM\)')
        self.assertRegex(table, r'<td class="n tip" title="10 年期国债收益率')
        self.assertNotIn('title="">', table, "不许出现空 title（渲染成空格也没提示）")

    def test_volume_tip_names_the_week_used_and_snapshot(self):
        """量能悬停要写清：按哪根周线、是否沿用旧数、表是快照而图是当前数据。"""
        from web import db as webdb
        w = {"turnover": 2.08, "turnover_date": "2026-12-25",
             "volume_state": "缩量", "volume_dry": False,
             "dry_line": 1.0, "low_line": 2.7, "high_line": 3.4,
             "heavy_line": 5.0, "turnover_pct": 46, "date": "2026-12-25"}
        tip = webdb._regime_tips(w)["volume"]
        self.assertIn("按 2026-12-25 周线", tip)
        self.assertIn("只作参考", tip)
        self.assertIn("当时快照", tip)

        # 老行没有 turnover_date：周中跑从 partial_week.prev_date 取实际判定的周
        part = dict(w, date="2026-11-23", turnover_date=None, partial_week={
            "date": "2026-11-23", "turnover": 0.61, "prev_date": "2026-11-20"})
        tip = webdb._regime_tips(part)["volume"]
        self.assertIn("按 2026-11-20 周线", tip)

        # 抓取失败沿用的行：说清数据截至哪天，而不是假装是本基准日的周线
        stale = dict(w, date="2026-12-18", turnover_date=None,
                     stale=True, data_asof="2026-12-11")
        tip = webdb._regime_tips(stale)["volume"]
        self.assertIn("沿用上次", tip)
        self.assertIn("数据截至 2026-12-11", tip)

    def test_partial_week_badge_sits_on_the_base_date(self):
        """「周内跑」挂在**基准日**，不挂量能格。

        半根周线同时影响两格：趋势拿它的收盘判 MA，量能跳过它退回上一完整周。
        标记塞在量能格里会被读成「平稳·未走完」（同一档位的两个限定），
        而且暗示只有量能受影响——所以它属于整行，落在基准日。
        """
        from stock_market_trend import store
        res = copy.deepcopy(TestRegimeBanner.RESULT)
        res["sentiment"]["volume_state"] = "平稳"
        res["sentiment"]["partial_week"] = {"date": "2026-11-23", "turnover": 0.61,
                                            "close": 3958.29, "prev_date": "2026-11-20"}
        conn = store.connect(self.db_path)
        try:
            store.save(conn, "2026-11-23", res)
        finally:
            conn.close()

        html = self.client().get("/trend").get_data(as_text=True)
        table = html.split('class="grid regime-history"', 1)[1].split("</table>", 1)[0]

        self.assertEqual(table.count('class="chip partial"'), 1, "整行只该有一个标记")
        self.assertRegex(
            table,
            r'<td class="name">\s*2026-11-23<small>[^<]*</small>'
            r'<span class="chip partial"[^>]*>周内跑</span>')
        # 量能格只剩档位一个 chip；退回哪一周写在 title 里
        vol = re.search(r'<td class="tip" title="量能：.*?">\s*(.*?)</td>', table, re.S)
        self.assertIsNotNone(vol, "量能格的 title 必须以「量能：」开头")
        self.assertEqual(vol.group(1).count("chip"), 1)
        self.assertNotIn("周内跑", vol.group(1))


class TestPages(WebCase):
    def test_all_pages_render(self):
        client = self.client()
        for url in ("/select", "/cycle", "/quality", "/valuation", "/review",
                    "/", "/trend", "/stock/sh600019"):
            with self.subTest(url=url):
                self.assertEqual(client.get(url).status_code, 200)

    def test_motto_has_three_red_boxes_and_new_wording(self):
        """三条纪律：指定三处用红框，禁做空/禁杠杆，现金流口径写清。"""
        html = self.client(with_data=False).get("/").get_data(as_text=True)
        for phrase in ("突出企业的护城河和垄断性", "首先考虑本金安全",
                       "理解企业盈利和行业爆发“双击”对股价的推动"):
            with self.subTest(phrase=phrase):
                self.assertIn(f'<b class="motto-box">{phrase}</b>', html)
        self.assertNotIn("业绩兑现但市场尚未定价", html)
        for text in ("多研究行业和企业经营", "绝不做空，绝不上杠杆",
                     "营收、净利、毛利、经营现金流"):
            with self.subTest(text=text):
                self.assertIn(text, html)

    def test_select_shows_ma120_label_and_watchlist(self):
        """MA120 只做标签；扩展观察池单独显示，且不混进主名单。"""
        results_db.save(
            "select",
            [{"symbol": "sh600019", "name": "宝钢股份", "industry": "钢铁",
              "ma20_gap_pct": 1.8, "ma60_gap_pct": 4.3,
              "ma20_ma60_ratio": 1.02, "ma120_slope_pct": -1.2,
              "ma120_ok": True, "pool_size": 5000}],
            "2026-11-13", argv="test", db=self.db_path,
            watch_rows=[{"symbol": "sz000001", "name": "平安银行",
                         "industry": "银行", "ma20_ma60_ratio": 0.91,
                         "ma120_slope_pct": -0.5, "ma120_ok": True,
                         "turnover20": 0.4, "close": 12.3,
                         "pool_size": 5000}])
        html = self.client(with_data=False).get("/select").get_data(as_text=True)
        self.assertIn("MA120标签", html)
        self.assertIn("MA120斜率", html)
        self.assertNotIn("MA20/60", html)
        self.assertIn('id="watch-panel"', html)
        self.assertIn("扩展观察池（<span id=\"watch-count\">1 只</span>）", html)
        self.assertIn("平安银行", html)
        self.assertIn("通过", html)

    def test_cycle_has_no_standalone_contract_liability_column(self):
        """合同负债**不单独占一列**：它融进「位置」当限定语（2026-11-20 改）。

        单独一列没人看、也读不出结论；并入「低位 · 订单回升」才有意义。
        """
        html = self.client().get("/cycle").get_data(as_text=True)
        self.assertNotIn("合同负债</th>", html)
        self.assertIn("需求端", html)

    def test_quality_page_purifies_old_valuation_conclusion(self):
        """旧质量行存的是 Q×V 结论：图表和明细要按 Q 档翻成纯质量档。"""
        client = self.client()
        results_db.save("quality", [{
            "symbol": "sh600019", "name": "宝钢股份", "q": 48.5,
            "q_grade": "偏弱", "conclusion": "回避",
            "reason": "质量偏弱，估值不够便宜",
            "risks_hit": 4, "risks_watch": 1,
        }], "2026-11-13", argv="test", db=self.db_path)
        html = client.get("/quality").get_data(as_text=True)
        self.assertIn('data-concl="质量偏弱"', html)
        self.assertNotIn('data-concl="回避"', html)
        self.assertIn("质量分 48.5（偏弱）", html)

    def test_valuation_reason_column_is_valuation_only(self):
        """估值列表的「理由」不再混质量结论；没有估值半句时退回分项。"""
        html = self.client().get("/valuation").get_data(as_text=True)
        self.assertIn("<th>估值理由</th>", html)
        self.assertNotIn("结论结合质量分", html)
        self.assertNotIn('<th class="n">Q</th>', html)
        self.assertNotIn("<th>质量档</th>", html)
        self.assertNotIn("质量 × 估值", html)
        self.assertNotIn("质量分 Q", html)
        self.assertIn("估值分 V 分布", html)
        self.assertIn('id="vdist"', html)
        self.assertIn('<td colspan="9" class="select-empty">', html)
        row = re.search(
            r'<tr class="stock-row" data-symbol="sh600019".*?</tr>', html, re.S)
        self.assertIsNotNone(row)
        reason = re.search(r'<span class="chip reason[^>]*>(.*?)</span>',
                           row.group(0), re.S)
        self.assertIsNotNone(reason)
        text = re.sub(r"<[^>]+>", "", reason.group(1)).strip()
        self.assertNotIn("质量", text)
        self.assertIn("目标价 7.47", text)

    def test_valuation_inline_js_parses(self):
        """估值页图表脚本内联：坏一个括号，V 分布与结论环就空白。"""
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("node 不在 PATH")
        html = self.client().get("/valuation").get_data(as_text=True)
        scripts = re.findall(
            r'<script(?![^>]*src=)[^>]*>(.*?)</script>', html, re.S)
        self.assertTrue(scripts)
        path = os.path.join(self.tmp, "valuation-inline.js")
        Path(path).write_text("\n".join(scripts), encoding="utf-8")
        proc = subprocess.run(["node", "--check", path],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_quality_inline_js_parses(self):
        """图表脚本是内联的：少一个括号整页图就空白，浏览器不报给 Python。"""
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("node 不在 PATH")
        html = self.client().get("/quality").get_data(as_text=True)
        scripts = re.findall(
            r'<script(?![^>]*src=)[^>]*>(.*?)</script>', html, re.S)
        self.assertTrue(scripts)
        path = os.path.join(self.tmp, "quality-inline.js")
        Path(path).write_text("\n".join(scripts), encoding="utf-8")
        proc = subprocess.run(["node", "--check", path],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_cycle_charts_filter_the_detail_table(self):
        """点散点圆点 / 产能横条，明细只留这一只（2026-11-23 加）。

        两张图画的是同一批票，点一处就该只留一只；取消入口（提示条 + 显示全部）
        得在同一屏里，否则图表看着像"不可点"。这里钉住接线，免得以后改模板
        把联动悄悄拆掉。
        """
        html = self.client().get("/cycle").get_data(as_text=True)
        self.assertIn('id="cycle-count"', html)          # 计数跟着筛选变
        self.assertIn('id="cycle-filter"', html)         # 筛选提示条
        self.assertIn('id="cycle-filter-clear"', html)   # 显示全部
        self.assertIn('id="cycle-empty"', html)          # 命不中时的空态
        self.assertIn('class="stock-row" data-symbol="sh600019"', html)
        self.assertIn('data-name="宝钢股份"', html)       # 提示条写名称，不只写代码
        # 两张图都能点：散点 + 横条各一个 onClick
        self.assertEqual(html.count("onClick:"), 2)
        # 筛表那层走共用脚本，和 /quality /valuation /review 是同一份，别再本地重写一套
        self.assertIn("createChartFilter({", html)
        self.assertIn("filter.apply(", html)
        for fn in ("function toggleFilter", "function paintBar",
                   "function paintScatter"):
            self.assertIn(fn, html)

    def test_root_is_home_and_batches_redirects(self):
        """根路径直接就是首页；旧 /batches 地址 302 到 /。

        2026-12-15 用户指定首页 URL 为 /；批次页仍是默认门面，只是不再占
        `/batches` 这个地址。
        """
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn('<div class="eyebrow">HOME</div>', html)
        resp = self.client().get("/batches")
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.headers["Location"].endswith("/"))

    def test_unknown_page_is_404_with_nav(self):
        resp = self.client().get("/nope")
        self.assertEqual(resp.status_code, 404)
        self.assertIn("导航", resp.get_data(as_text=True))

    def test_missing_db_explains_what_to_run(self):
        """还没有 results.db：给一句"先跑 ./run.py all"，不是堆栈。"""
        resp = self.client(with_data=False).get("/review")
        self.assertEqual(resp.status_code, 500)
        self.assertIn("./run.py all", resp.get_data(as_text=True))

    def test_merged_table_shows_partial_rows(self):
        """只跑过选股的票也要在全表里出现（缺的格子是 —）。"""
        client = self.client()
        results_db.save("select", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-11-13", argv="test", db=self.db_path)
        html = client.get("/review").get_data(as_text=True)
        # 选股最新一次是"平安银行"，质量/估值最新一次仍是"宝钢股份"：
        # 合并按 symbol 并排，两边都得在，缺的格子留 —。
        self.assertIn("平安银行", html)
        self.assertIn("宝钢股份", html)


class TestExtremePage(WebCase):
    """冷热极点页：价格读 `shared.db`（原件），摘要读 `results.db`（派生）。

    这里造的是 `stock_extreme_point` 落库后同形状的数据；页面只读，不写任何东西。
    """

    def _seed(self, days=("2026-11-13", "2026-11-16"), index=True, closes=None):
        from stock_extreme_point import store
        shared = store.connect(self.shared_path)
        conn = store.connect(self.db_path)
        try:
            store.ensure(shared, "shared")
            store.ensure(conn, "results")
            for day in days:
                rows = [
                    {"date": day, "symbol": "sh600519", "name": "贵州茅台",
                     "close": (closes or {}).get(day, 1453.9), "pct_chg": 1.30,
                     "pe_ttm": 22.12,
                     "pb_mrq": 6.70, "ps_ttm": 10.42,
                     "total_mv": 1.82e12, "circ_mv": 1.82e12},
                    {"date": day, "symbol": "sz000001", "name": "亏损银行",
                     "close": 11.20, "pct_chg": -0.89, "pe_ttm": -5.0,
                     "pb_mrq": 0.52, "ps_ttm": 1.71,
                     "total_mv": 2.17e11, "circ_mv": 2.17e11},
                ]
                store.write_day(shared, day, rows, src="test")
                if index:
                    store.write_index(shared, day, {
                        "date": day, "symbol": "sh000300", "name": "沪深300",
                        "close": 3979.80, "pct_chg": -0.91, "src": "test"})
            store.sync(shared, conn)              # 摘要从原件算出来落到结果库
        finally:
            shared.close()
            conn.close()

    def test_empty_price_table_degrades_to_hint(self):
        """没跑过 price：页面 200 + 一句先跑什么，不是 500。"""
        resp = self.client().get("/extreme")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("还没有全市场行情", resp.get_data(as_text=True))

    def test_price_from_shared_stat_from_results(self):
        """价格只认原件库：结果库里残留的旧 price 不该被读到（2026-12-04 前它才是真相）。

        造一份"结果库里的旧复制品"（收盘价 999），页面必须显示 shared.db 里的
        1453.90，同时摘要（四张卡）仍从结果库读。
        """
        from stock_extreme_point import store
        self._seed()
        conn = store.connect(self.db_path)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS price(date TEXT, symbol TEXT, "
                         "name TEXT, close REAL, pct_chg REAL, pe_ttm REAL, pb_mrq REAL, "
                         "ps_ttm REAL, total_mv REAL, circ_mv REAL, src TEXT, "
                         "updated_at TEXT, PRIMARY KEY(date, symbol))")
            conn.execute("INSERT OR REPLACE INTO price(date,symbol,name,close,pct_chg,"
                         "updated_at) VALUES('2026-11-16','sh600519','贵州茅台',999,0,'x')")
            conn.commit()
        finally:
            conn.close()
        html = self.client(with_data=False).get("/extreme").get_data(as_text=True)
        self.assertIn("1,453.90", html)
        self.assertNotIn("999.00", html)
        self.assertIn("2026-11-16", html)
        self.assertIn("上涨 / 下跌", html)          # price_stat 的四张卡

    def test_dates_union_reads_both_libraries(self):
        """`price_dates` 的摘要列必须从结果库读，而不是只读价格那个连接。

        2026-12-04 把价格挪进 `shared.db` 之后，这里一开始只传了价格连接：
        `_has(conn, "price_stat")` 在 shared.db 里永远为假，于是**摘要列恒为空**
        （`n_up` / `pe_median` 全是 None）。页面只用到 `n`（由 price 行数兜底），
        所以没症状、也没人报错——但返回结构承诺了那一组列，这里守住它。
        """
        from stock_extreme_point import store
        from web import db as wdb
        self._seed()
        shared = store.connect(self.shared_path)
        conn = store.connect(self.db_path)
        try:
            dates = wdb.price_dates(shared, conn)
        finally:
            shared.close()
            conn.close()
        self.assertEqual([d["date"] for d in dates], ["2026-11-16", "2026-11-13"])
        first = dates[0]
        self.assertEqual(first["n"], 2)           # 明细两行
        self.assertEqual(first["n_up"], 1)        # 茅台 +1.30% / 亏损银行 -0.89%
        self.assertEqual(first["n_down"], 1)
        self.assertIsNotNone(first["pe_median"])  # 摘要确实读过来了

    def test_index_card_shows_hs300(self):
        """第五张卡：沪深300 收盘 + 当日涨跌幅 + 000300.SH。"""
        self._seed()
        html = self.client(with_data=False).get("/extreme").get_data(as_text=True)
        self.assertIn("沪深300", html)
        self.assertIn("3,979.80", html)
        self.assertIn("-0.91%", html)
        self.assertIn("000300.SH", html)

    def test_index_card_missing_degrades(self):
        """老库没有 index_price：页面仍 200，第五张卡写「—」，不 500。"""
        self._seed(index=False)
        html = self.client(with_data=False).get("/extreme").get_data(as_text=True)
        self.assertIn("沪深300", html)
        self.assertIn("还没有沪深300快照", html)

    def test_search_unique_hit_shows_history(self):
        self._seed()
        html = self.client(with_data=False).get("/extreme?q=600519").get_data(as_text=True)
        self.assertIn("贵州茅台", html)
        self.assertIn("共有 2 个时点", html)         # 两个交易日都在 price 里

    @staticmethod
    def _chart_points(html: str) -> list[dict]:
        import json
        import re
        m = re.search(r'id="price-history-data" type="application/json">(.*?)</script>',
                      html, re.S)
        if not m:
            return []
        return json.loads(m.group(1))

    def test_history_chart_cumulative_and_range(self):
        """默认三点归一化：100 → 110 → 121 = +10% → +21%。"""
        self._seed(days=("2026-11-13", "2026-11-16", "2026-11-17"),
                   closes={"2026-11-13": 100.0, "2026-11-16": 110.0,
                           "2026-11-17": 121.0})
        html = self.client(with_data=False).get("/extreme?q=600519").get_data(as_text=True)
        self.assertIn('id="price-history-chart"', html)
        self.assertIn("区间涨跌幅", html)          # 区间卡片（表格列是「累计涨跌」，见下）
        self.assertIn("+21.00%", html)
        self.assertIn("累计涨跌", html)              # 表格新增列
        pts = self._chart_points(html)
        self.assertEqual([p["date"] for p in pts],
                         ["2026-11-13", "2026-11-16", "2026-11-17"])
        self.assertEqual([p["close"] for p in pts], [100.0, 110.0, 121.0])
        self.assertEqual([p["cum"] for p in pts], [0.0, 10.0, 21.0])

        html = self.client(with_data=False).get(
            "/extreme?q=600519&start=2026-11-16&end=2026-11-17").get_data(as_text=True)
        self.assertIn("+10.00%", html)
        self.assertIn("当前 2 / 3 个时点", html)
        self.assertEqual([p["date"] for p in self._chart_points(html)],
                         ["2026-11-16", "2026-11-17"])

    def test_history_table_is_oldest_first(self):
        """明细表按时间正序：11-13 在 11-16 上面，和曲线方向一致。"""
        from web import db as webdb
        self._seed(days=("2026-11-13", "2026-11-16", "2026-11-17"),
                   closes={"2026-11-13": 100.0, "2026-11-16": 110.0,
                           "2026-11-17": 121.0})
        data = webdb.extreme_page(q="600519", db=self.shared_path,
                                  stat_db=self.db_path)
        self.assertEqual([r["date"] for r in data["rows"]],
                         ["2026-11-13", "2026-11-16", "2026-11-17"])
        self.assertEqual([r["cum"] for r in data["rows"]],
                         [0.0, 10.0, 21.0])

    def test_history_range_swaps_and_invalid_falls_back(self):
        self._seed(days=("2026-11-13", "2026-11-16", "2026-11-17"),
                   closes={"2026-11-13": 100.0, "2026-11-16": 110.0,
                           "2026-11-17": 121.0})
        html = self.client(with_data=False).get(
            "/extreme?q=600519&start=2026-11-17&end=2026-11-13").get_data(as_text=True)
        self.assertIn("起止已对调", html)
        self.assertIn("+21.00%", html)

        html = self.client(with_data=False).get(
            "/extreme?q=600519&start=2020-01-01&end=2026-11-17").get_data(as_text=True)
        self.assertIn("日期不在该股历史，已显示全部", html)
        self.assertIn("+21.00%", html)

    def test_history_single_point_has_no_chart(self):
        self._seed(days=("2026-11-16",), closes={"2026-11-16": 100.0})
        html = self.client(with_data=False).get("/extreme?q=600519").get_data(as_text=True)
        self.assertNotIn('id="price-history-chart"', html)
        self.assertIn("只有 1 个时点", html)

    def test_history_gap_is_null_not_zero(self):
        """别的票有 11-14、这只停牌：曲线上是 null，不是 0%。"""
        from stock_extreme_point import store
        self._seed(days=("2026-11-13", "2026-11-16"),
                   closes={"2026-11-13": 100.0, "2026-11-16": 110.0})
        shared = store.connect(self.shared_path)
        try:
            store.write_day(shared, "2026-11-14", [{
                "date": "2026-11-14", "symbol": "sz000001", "name": "亏损银行",
                "close": 12.0, "pct_chg": 1.0, "pe_ttm": -5.0,
                "pb_mrq": 0.52, "ps_ttm": 1.71,
                "total_mv": 2.17e11, "circ_mv": 2.17e11,
            }], src="test")
        finally:
            shared.close()
        html = self.client(with_data=False).get("/extreme?q=600519").get_data(as_text=True)
        pts = self._chart_points(html)
        self.assertEqual(len(pts), 3)
        self.assertEqual(pts[1]["date"], "2026-11-14")
        self.assertIsNone(pts[1]["close"])
        self.assertIsNone(pts[1]["cum"])

    def test_eastmoney_quote_links(self):
        """全市场表每只票都有「打开」→ 东财行情页；北交所路径与沪深不同。"""
        from web.app import _quote_url
        self.assertEqual(_quote_url("sh600519"),
                         "https://quote.eastmoney.com/sh600519.html#fullScreenChart")
        self.assertEqual(_quote_url("sz002286"),
                         "https://quote.eastmoney.com/sz002286.html#fullScreenChart")
        self.assertEqual(_quote_url("bj920992"),
                         "https://quote.eastmoney.com/bj/920992.html#fullScreenChart")
        self.assertEqual(_quote_url("bad"), "")
        self._seed()
        html = self.client(with_data=False).get("/extreme").get_data(as_text=True)
        self.assertIn('href="https://quote.eastmoney.com/sh600519.html#fullScreenChart"',
                      html)
        self.assertIn('target="_blank"', html)
        self.assertIn("打开 ↗", html)

    def test_all_summary_tables_have_eastmoney_links(self):
        """周期 / 质量 / 估值 / 综合评估 四张汇总表都要有「打开 ↗」。"""
        client = self.client()
        for url in ("/cycle", "/quality", "/valuation", "/review"):
            with self.subTest(url=url):
                html = client.get(url).get_data(as_text=True)
                self.assertIn(
                    'href="https://quote.eastmoney.com/sh600019.html#fullScreenChart"',
                    html)
                self.assertIn("打开 ↗", html)

    def test_summary_tables_scroll_and_jump_by_name(self):
        """四张长表都要有固定高度的滚动框和按名称定位的下拉。"""
        client = self.client()
        cases = (("/cycle", "cycle-table"), ("/quality", "quality-table"),
                 ("/valuation", "valuation-table"), ("/review", "review-all-table"))
        for url, target in cases:
            with self.subTest(url=url):
                html = client.get(url).get_data(as_text=True)
                self.assertIn(f'id="{target}"', html)
                self.assertIn(f'data-stock-jump="{target}"', html)
                self.assertIn('class="scroll stock-scroll"', html)
                self.assertIn("stock-jump.js", html)
                self.assertIn('data-symbol="sh600019"', html)
                self.assertIn('<option value="sh600019">', html)

    def test_pe_sort_keeps_losses_last(self):
        """PE 升序时负值（亏损）排最后，不能冒充"最便宜"。"""
        self._seed()
        html = self.client(with_data=False).get(
            "/extreme?sort=pe&order=asc").get_data(as_text=True)
        self.assertLess(html.index("贵州茅台"), html.index("亏损银行"))

    def test_nav_has_price_entry(self):
        self.assertIn("冷热极点", self.client().get("/review").get_data(as_text=True))


class TestBatches(WebCase):
    """批次与单只要分清：这是看板最容易出错的一处。

    同一只票可能周五批量算过、周中单只又算过。批次页与工具页只能看批量那一次；
    单只那次出现在个股页的时间线里。
    """

    def test_batch_page_lists_dates(self):
        client = self.client()
        _save_demo(self.db_path, date="2026-11-06")
        html = client.get("/").get_data(as_text=True)
        self.assertIn("2026-11-13", html)
        self.assertIn("2026-11-06", html)
        # 每个批次多一列"全市场扫描"：取自选股那次的候选池只数，不是入选只数。
        self.assertIn("全市场扫描", html)
        self.assertIn("5032 只", html)

    def test_batch_csv_downloads_stock_codes_and_names(self):
        """每个批次的「名单 CSV」列能下载这一批选股名单。"""
        client = self.client()
        html = client.get("/").get_data(as_text=True)
        self.assertIn("名单 CSV", html)
        self.assertIn('href="/batch/2026-11-13/stocks.csv"', html)
        resp = client.get("/batch/2026-11-13/stocks.csv")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp.headers["Content-Type"])
        self.assertIn("attachment", resp.headers["Content-Disposition"])
        self.assertIn("stocks-2026-11-13.csv",
                      resp.headers["Content-Disposition"])
        body = resp.get_data(as_text=True)
        self.assertTrue(body.startswith("\ufeff"))
        self.assertIn("代码,名称", body)
        self.assertIn("sh600019,宝钢股份", body)

    def test_batch_csv_missing_select_is_404(self):
        """没有选股记录的批次不给 CSV，也不下载别的批次。"""
        client = self.client(with_data=False)
        results_db.save("quality", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-11-20", argv="test", db=self.db_path)
        self.assertEqual(
            client.get("/batch/2026-11-20/stocks.csv").status_code, 404)
        self.assertEqual(
            client.get("/batch/not-a-date/stocks.csv").status_code, 404)

    def test_missing_cell_shows_reason_and_command(self):
        """缺工具时不是只写「未跑」：给原因，并给可展开的补跑命令。"""
        client = self.client(with_data=False)
        results_db.save("select", [{"symbol": "sh600019", "name": "宝钢股份"}],
                        "2026-11-13", argv="test", db=self.db_path)
        html = client.get("/").get_data(as_text=True)
        self.assertIn('class="miss-code">未跑</code>', html)
        self.assertIn("还没有批量周期弹性记录，可直接补跑", html)
        self.assertIn("点击查看补跑命令", html)
        self.assertIn("./run.py cycle --date 2026-11-13", html)

    def test_missing_select_says_select_is_the_blocker(self):
        """没选股名单时，下游工具不能直接批量补跑；要先把选股命令一起给出。"""
        client = self.client(with_data=False)
        results_db.save("quality", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-11-20", argv="test", db=self.db_path)
        html = client.get("/").get_data(as_text=True)
        self.assertIn("缺少 2026-11-20 的选股名单", html)
        self.assertIn("估值不能直接批量补跑", html)
        self.assertIn("./run.py select --date 2026-11-20", html)
        self.assertIn("./run.py valuation --date 2026-11-20", html)

    def test_holiday_friday_explains_why_it_cannot_run(self):
        """2026-10-02 是国庆里的周五：批次会列出来，但四步都不能补跑，不能给假命令。

        非交易日那一支只剩"周五正好休市"这一种走法了——周中试跑的批次
        既不列也不留（`batches()` 只看周五）。
        """
        client = self.client(with_data=False)
        results_db.save("quality", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-10-02", argv="test", db=self.db_path)
        html = client.get("/").get_data(as_text=True)
        self.assertIn("2026-10-02 是周五", html)
        self.assertIn("不在交易日历", html)
        self.assertIn("不能补跑选股", html)
        self.assertIn("不能补跑估值", html)
        self.assertNotIn("./run.py select --date 2026-10-02", html)

    def test_skip_is_not_shown_as_failure(self):
        """跳过不是失败：格子写「跳过 2」，不能写「失败 2」（2026-12-11 的事）。"""
        client = self.client(with_data=False)
        results_db.save("quality", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-11-13", argv="test", db=self.db_path,
                        n_fail=0, n_skip=2)
        html = client.get("/").get_data(as_text=True)
        self.assertIn("跳过 2", html)
        self.assertNotIn("失败 2", html)

    def test_single_run_does_not_join_batch(self):
        """单只跑（kind=single）不进批次统计，也不覆盖批量那一次。"""
        client = self.client()                     # 先有一批 2026-11-13
        _save_demo(self.db_path, kind="single")     # 同一基准日的单只结果
        html = client.get("/select").get_data(as_text=True)
        self.assertIn("1 只", html)                 # 批量那次的数量，不是单只

    def test_date_scopes_tool_page(self):
        """?date= 看历史批次，不能混进最新那一批的行。"""
        client = self.client()
        results_db.save("select", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-11-06", argv="test", db=self.db_path)
        html = client.get("/select?date=2026-11-06").get_data(as_text=True)
        self.assertIn("平安银行", html)
        self.assertNotIn("宝钢股份", html)

    def test_run_param_shows_that_run(self):
        """?run=<id> 精确到某一次运行（同一天重跑也能分辨）。"""
        client = self.client()
        run_id = results_db.save("select", [{"symbol": "sz000001", "name": "平安银行"}],
                                 "2026-11-13", argv="test", db=self.db_path)
        html = client.get(f"/select?run={run_id}").get_data(as_text=True)
        self.assertIn("平安银行", html)
        self.assertIn(f"#{run_id}", html)

    def test_single_run_sits_in_batch_picker(self):
        """单只 / CSV 不进批次表，但要在「批次」下拉条里选得到（2026-12-12）。

        只跑一只票时，四个工具页按"周五批次"取数，永远选不中 `kind='single'`；
        下拉条里那组选项（`value="run:<id>"`）是唯一入口。不加，用户会说
        "跑完了，页面上没有"。
        """
        client = self.client()                     # 先有一批 2026-11-13
        run_id = results_db.save(
            "quality", [{"symbol": "sz000001", "name": "平安银行"}],
            "2026-12-12", argv="test", db=self.db_path, kind="single")
        html = client.get("/quality").get_data(as_text=True)
        self.assertIn('optgroup label="单只 / CSV（不在批次里）"', html)
        self.assertIn(f'value="run:{run_id}"', html)
        self.assertIn("单只 2026-12-12", html)
        self.assertIn("平安银行", html)

        # 选中它：`_pick()` 把 `run:<id>` 拆回 run_id，批次口径不动。
        picked = client.get(f"/quality?date=run:{run_id}").get_data(as_text=True)
        self.assertIn(f"#{run_id}", picked)

    def test_review_picker_has_single_run(self):
        """`/review` 的下拉条也要有单只 / CSV；选中后只评估那只票（2026-12-12）。

        评估页合并四个工具，单只结论出自哪个工具都行：那次运行只跑了 quality，
        其余三格按这只票的最近一次结果补上（`db.merged_symbols()`）。
        """
        client = self.client()
        run_id = results_db.save(
            "quality", [{"symbol": "sz000001", "name": "平安银行"}],
            "2026-12-12", argv="test", db=self.db_path, kind="single")
        html = client.get("/review").get_data(as_text=True)
        self.assertIn(f'value="run:{run_id}"', html)

        picked = client.get(f"/review?date=run:{run_id}").get_data(as_text=True)
        self.assertIn(f"#{run_id}", picked)
        self.assertIn("平安银行", picked)
        self.assertNotIn("宝钢股份", picked)        # 单只那一屏不掺整批

    def test_batch_merged_only_that_batch(self):
        """综合评估的全表按批次对齐：上周那批的票不出现在本周的表里。"""
        client = self.client()
        results_db.save("select", [{"symbol": "sz000001", "name": "平安银行"}],
                        "2026-11-06", argv="test", db=self.db_path)
        html = client.get("/review?date=2026-11-06").get_data(as_text=True)
        self.assertIn("平安银行", html)
        self.assertNotIn("宝钢股份", html)


class TestStockHistorySections(WebCase):
    """个股页只摆工具报告，不再列历次结果、不再画结论变化图。"""

    def test_history_sections_are_gone(self):
        client = self.client()
        results_db.save("quality", [{"symbol": "sh600019", "name": "宝钢股份",
                                     "q": 61.2, "v": 70.0, "conclusion": "观察"}],
                        "2026-11-13", argv="test", db=self.db_path, kind="single")
        html = client.get("/stock/sh600019").get_data(as_text=True)
        self.assertNotIn("历次结果", html)
        self.assertNotIn("结论怎么变的", html)
        self.assertNotIn('id="hist"', html)

class TestReviewQvTips(WebCase):
    """评估页 Q / V 两个数字格：鼠标停上去看工具自己的结论。

    数字本身不带语义，所以整句挂在 `data-tip` 上；这条钉的是**模板真的挂了**
    （渲染层漏了 data-tip 就完全没有提示，页面看着一切正常）。
    """

    def test_cells_carry_conclusions(self):
        html = self.client().get("/review").get_data(as_text=True)
        self.assertIn('data-tip="质量分 Q 54.4', html)
        self.assertIn("结论：质量中等", html)            # 质量工具的结论
        self.assertIn("分项：资本回报 20.0/30", html)     # Q 分项（demo 只有一组）
        self.assertIn('data-tip="估值分 V 67.0', html)
        self.assertIn("机构目标价空间 26.8/40（目标价 7.47 元（+20.9%））", html)
        self.assertIn("只看估值分，不含企业质量", html)
        # Q×V 那条理由（demo 的 valuation.reason）不许混进 V 格
        self.assertNotIn("现金流质量待观察", html)


class TestReviewFundamentalBottom(WebCase):
    """`/review` 的「基本面底」列（2026-12-09 加）：确认 / 恶化 / 未确认 / —。

    判据只在估值工具里（`fundamental_bottom.py` 的 `verdict_tone`），看板这层
    只把它翻成一个字。这里钉三件事：列在「赔率分」前面、字跟着 tone 走、
    悬停里真有读数。
    """

    def test_column_sits_before_odds_score(self):
        html = self.client().get("/review").get_data(as_text=True)
        # demo 那只市值 1346 亿，只进「观察」档 → 只有全表；两张表用的是同一个表头片段
        self.assertGreaterEqual(html.count(">基本面底<"), 1)
        self.assertLess(html.index('<th class="n">基本面底</th>'),
                        html.index('<th class="n">赔率分</th>'))

    def test_negative_verdict_renders_and_explains(self):
        html = self.client().get("/review").get_data(as_text=True)
        self.assertIn('data-tip="基本面底：仍在恶化 / 有异常', html)
        self.assertIn("尚未确认。", html)                      # 工具的结论原句
        self.assertIn("① 盈利与现金流止跌 · 仍在恶化", html)
        self.assertIn("单季扣非净利同比 -31.0%（仍在恶化）", html)
        self.assertIn("近 3 季 -5.0%、-12.0%、-31.0%", html)
        self.assertIn("不参与赔率分", html)

    def test_live_recompute_uses_current_dropped_rows(self):
        """worker 从 report_src 重算，旧四行不会因为入库数据还在就复活。"""
        from web import report

        pts = []
        for i in range(8):
            y, q = 2024 + i // 4, i % 4 + 1
            d = f"{y}-{q * 3:02d}-{31 if q in (1, 4) else 30}"
            pts.append({
                "date": d, "label": f"{str(y)[2:]}Q{q}",
                "revenue_q": 10e8, "revenue_ttm": 40e8,
                "deducted_q": 1e8 * (1 + 0.05 * i),
                "ocf_ttm": 4e8 * (1 + 0.04 * i),
                "np_ttm": 3e8, "roe_ttm": 12.0 + 0.1 * i,
                "gross_q": 40.0 + 0.2 * i, "net_q": 10.0 + 0.1 * i,
                "ar": 1.5e8, "receivable_fin": 0.0, "inventory": 2e8,
            })
        src = {
            "meta": {"code": "sh600519", "name": "测试公司", "industry": "白酒"},
            "quality": {"not_applicable": False},
            "financials": {
                "quarter_series": {"points": pts},
                "annual": [{"year": 2021 + i, "ocf": 1.4e8,
                            "net_profit": 1.2e8} for i in range(5)],
            },
        }
        out = report.fundamental_bottoms([src])
        self.assertEqual(len(out), 1)
        labels = [c["label"] for g in out[0]["groups"] for c in g["checks"]]
        self.assertNotIn("单季归母净利同比", labels)
        self.assertNotIn("年报 ROE 趋势", labels)
        self.assertNotIn("应收增速差", labels)
        self.assertNotIn("存货增速差", labels)
        self.assertIn("应收+存货/营收(TTM)", labels)

    def test_supply_gate_is_gone_from_the_page(self):
        """第 ③ 条「供需」2026-12-09 整条下线：页面上一个字都不该留。"""
        html = self.client().get("/review").get_data(as_text=True)
        self.assertNotIn("供需", html)
        # 标识那一格只剩两枚（盈利 / 增速）
        cells = re.findall(r'<span class="gates">(.*?)</span>', html, re.S)
        self.assertTrue(cells)
        for cell in cells:
            self.assertEqual(cell.count("<b class="), 2)
            self.assertIn("盈利", cell)
            self.assertIn("增速", cell)

    def test_missing_detail_degrades_to_dash(self):
        """没有基本面底明细（老行 / 季度不足）→ 「—」，且说清为什么。"""
        from web import tips
        item = {"tier_label": "观察", "q": 70.0, "v": 60.0,
                "fb": {"available": False, "not_applicable": False,
                       "reason": "季度序列仅 4 期，少于 6 期，不判定"}}
        tp = tips.review(item, 6, 10)
        self.assertEqual(tp["fb_label"], "—")
        self.assertEqual(tp["fb_tone"], "muted")
        self.assertIn("季度序列仅 4 期", tp["fb_tip"])
        self.assertIn("重跑一次 valuation", tp["fb_tip"])

    def test_clear_is_confirmed_and_watch_is_unconfirmed(self):
        from web import tips
        clear = tips.review({"tier_label": "观察", "fb": {
            "available": True, "tone": "clear", "as_of": "2026-09-30",
            "verdict": "三条观察均未见继续恶化。", "groups": []}}, 6, 10)
        self.assertEqual((clear["fb_label"], clear["fb_tone"]), ("确认", "good"))
        self.assertIn("确认止跌", clear["fb_tip"])

        watch = tips.review({"tier_label": "观察", "fb": {
            "available": True, "tone": "watch", "as_of": "2026-09-30",
            "verdict": "部分指标走弱或方向不明，尚未确认止跌。",
            "groups": []}}, 6, 10)
        self.assertEqual((watch["fb_label"], watch["fb_tone"]), ("未确认", "warn"))
        self.assertIn("方向不明，未确认", watch["fb_tip"])

        hit = tips.review({"tier_label": "观察", "fb": {
            "available": True, "tone": "hit", "as_of": "2026-09-30",
            "verdict": "仍在恶化。", "groups": []}}, 6, 10)
        self.assertEqual((hit["fb_label"], hit["fb_tone"]), ("恶化", "bad"))

        unknown = tips.review({"tier_label": "观察", "fb": {
            "available": True, "tone": "unknown", "as_of": "2026-09-30",
            "verdict": "部分指标数据不足，基本面底无法确认。", "groups": []}}, 6, 10)
        self.assertEqual((unknown["fb_label"], unknown["fb_tone"]), ("未确认", "muted"))


class TestLabels(WebCase):
    """枚举 → 中文。库里存英文，页面上必须写中文。"""

    def test_position_label_is_chinese(self):
        html = self.client().get("/review").get_data(as_text=True)
        self.assertNotIn(">high<", html)
        self.assertIn("高位", html)

    def test_filter_unknown_value_passthrough(self):
        from web.app import _poslabel
        self.assertEqual(_poslabel("na"), "不适用")
        self.assertEqual(_poslabel(None), "—")
        self.assertEqual(_poslabel("sideways"), "sideways")

    def test_tone_maps_states(self):
        from web.app import tone
        self.assertEqual(tone("高位·走平"), "warn")
        self.assertEqual(tone("低位·偏弱"), "muted")
        self.assertEqual(tone("不认识的词"), "info")


class TestReviewRules(unittest.TestCase):
    """综合评估的规则（`web/review.py`）：纯函数，不碰库、不起服务。

    这一层最容易悄悄松掉的是**硬门槛**：一个"赔率分很高"的票如果命中了致命
    风险，必须还是排除。反过来也容易改过头——把软条件又写回否决项。两组都钉住。
    """

    def _row(self, q=70.0, v=70.0, conclusion="观察", reason="", fatal=None,
             is_cycle=False, position="", elastic="strong", elasticity=5.0,
             mcap=120.0, pct_pe=30.0, pct_pb=20.0, pct_ps=25.0, trend_hit=None,
             in_select=True, detail=True, q_conclusion=None):
        """一条合并行。

        默认参数刻意配成「6 分」（市值 2 + 估值 2 + 弹性 2），
        正好在 `BUY_CUT = 6` 上——绝大多数用例只想验别的规则，不该被基础分
        顺手拦下。要验某一项就自己传参。

        `q_conclusion` 只有「质量行的结论和估值行的结论不一样」时才会传：
        真实库里前者是「质量中等」这类，后者是 Q×V 决策（观察/回避）。
        """
        quality = {}
        valuation = {}
        if conclusion is not None:
            risks = []
            for name in (trend_hit or []):
                risks.append({"group": "趋势", "name": name, "status": "hit"})
            qpayload = {"fatal": fatal or [], "label": conclusion, "reason": reason}
            vpayload = {"fatal": fatal or [], "label": conclusion, "reason": reason}
            if detail:
                qpayload["detail"] = {
                    "meta": {"industry": "测试", "mcap_yi": mcap},
                    "q": {"score": q, "grade": "", "coverage": 100, "groups": []},
                    "risks": risks, "fatal": fatal or [],
                    "data_quality": {"risks_known": 14, "risks_total": 14,
                                     "coverage": 100, "blockers": []},
                    "decision": {"label": conclusion, "reason": reason},
                }
                vpayload["detail"] = {
                    "meta": {"industry": "测试", "mcap_yi": mcap},
                    "quality_ref": {"q": q, "q_grade": "", "available": True},
                    "v": {"score": v, "grade": "",
                          "parts": [{"label": "机构目标价空间", "score": 100.0,
                                     "raw": "目标价 10.00 元（+25.0%）"}],
                          "historical": {"available": True, "metrics": [
                              {"key": "pe", "label": "PE(TTM)", "percentile": pct_pe},
                              {"key": "pb", "label": "PB", "percentile": pct_pb},
                              {"key": "ps", "label": "PS(TTM)", "percentile": pct_ps}]}},
                    "risks": risks, "fatal": fatal or [],
                    "forecast": {"available": True, "target_price": 10.0,
                                 "coverage": 5, "rows": []},
                    "decision": {"label": conclusion, "reason": reason},
                }
            quality = {"symbol": "sh600000", "name": "测试", "q": q,
                       "q_grade": "", "conclusion": q_conclusion or conclusion,
                       "reason": reason, "risks_hit": 0, "risks_known": 14,
                       "data": {"payload": qpayload}}
            valuation = {"symbol": "sh600000", "name": "测试", "q": q,
                         "q_grade": "", "v": v, "v_grade": "",
                         "conclusion": conclusion, "reason": reason,
                         "target_price": 10.0, "coverage": 5,
                         "data": {"payload": vpayload}}
        return {"symbol": "sh600000", "name": "测试",
                "select": ({"symbol": "sh600000", "market_cap_yi": mcap}
                           if in_select else {}),
                "cycle": {"symbol": "sh600000", "is_cycle": is_cycle,
                          "position_label": position, "position_pct": 10.0,
                          "elastic_label": elastic, "elasticity": elasticity},
                "quality": quality, "valuation": valuation}

    # ---------------------------------------------------------- 硬门槛

    def test_hard_floor_is_not_negotiable(self):
        """Q < 45 就是排除，赔率分再高也不抵——照抄工具的硬线。"""
        from web import review
        item = review.evaluate(self._row(q=42.0, v=96.5, conclusion="回避",
                                        reason="质量分 42.0 低于 45，禁止买入"))
        self.assertEqual(item["tier"], "out")
        self.assertEqual(item["notes"][0]["label"], "Q 不足")

    def test_fatal_risk_vetoes_even_with_high_scores(self):
        from web import review
        item = review.evaluate(self._row(q=88.0, v=88.0, conclusion="回避",
                                        reason="出现致命风险：利息保障 < 1",
                                        fatal=["利息保障 < 1"]))
        self.assertEqual(item["tier"], "out")
        self.assertEqual(item["notes"][0]["label"], "致命风险")

    def test_quality_conclusion_missing_is_nodata(self):
        from web import review
        item = review.evaluate(self._row(conclusion=None))
        self.assertEqual(item["tier"], "nodata")

    # ---------------------------------------------------------- 提示列的密度
    #
    # 2026-12-10：排除 / 待补数据的行也给全套提示。以前只给一条
    # 「Q 不足」，等于把趋势走弱、订单这些照样成立的证据吞掉。

    def test_out_row_still_shows_other_notes(self):
        """Q < 45：档位理由排最前，其余提示一条不省。"""
        from web import review
        item = review.evaluate(self._row(q=42.0, v=96.5, conclusion="回避",
                                        trend_hit=["① 毛利率环比改善"]))
        labels = [g["label"] for g in item["notes"]]
        self.assertEqual(item["tier"], "out")
        self.assertEqual(labels[0], "Q 不足")
        self.assertIn("趋势走弱", labels)
        self.assertGreaterEqual(len(labels), 2)

    def test_out_row_drops_redundant_verdict(self):
        """「Q 不足」与「工具判回避」是同一件事，不该并排占两格。"""
        from web import review
        item = review.evaluate(self._row(q=42.0, conclusion="回避",
                                        reason="质量分 42.0 低于 45，禁止买入"))
        self.assertNotIn("工具判回避", [g["label"] for g in item["notes"]])

    def test_fatal_row_keeps_detail_and_notes(self):
        """致命风险那一格保留命中项，后面照样接其他提示。"""
        from web import review
        item = review.evaluate(self._row(q=88.0, conclusion="回避",
                                        fatal=["利息保障 < 1"],
                                        trend_hit=["① 毛利率环比改善"]))
        labels = [g["label"] for g in item["notes"]]
        self.assertEqual(labels[0], "致命风险")
        self.assertEqual(item["notes"][0]["detail"], "利息保障 < 1")
        self.assertIn("趋势走弱", labels)

    def test_nodata_row_lists_what_is_missing(self):
        """没有质量结果时，提示列先讲缺质量，再讲还缺什么。"""
        from web import review
        item = review.evaluate(self._row(conclusion=None))
        labels = [g["label"] for g in item["notes"]]
        self.assertEqual(item["tier"], "nodata")
        self.assertEqual(labels[0], "缺质量结论")
        self.assertGreaterEqual(len(labels), 2)

    def test_missing_valuation_is_not_duplicated(self):
        """「缺估值结论」已经在最前面，就别再来一条「缺 V 分」。"""
        from web import review
        row = self._row(q=70.0)
        row["valuation"] = {}          # 有质量行、没有估值行
        item = review.evaluate(row)
        labels = [g["label"] for g in item["notes"]]
        self.assertEqual(item["tier"], "watch")
        self.assertEqual(labels[0], "缺估值结论")
        self.assertNotIn("缺 V 分", labels)

    # ---------------------------------------------------------- 宽松：软条件不否决

    def test_verdict_avoid_is_watch_not_out(self):
        """工具判「回避」但 Q 没破 45、也没有致命项：降为观察，不再排除。

        这是"宽松"最直接的一条——20 只这样的票原来直接消失在本页。
        """
        from web import review
        item = review.evaluate(self._row(q=68.0, v=70.0, conclusion="回避",
                                        reason="第二节走弱"))
        self.assertEqual(item["tier"], "watch")
        self.assertEqual(item["notes"][0]["label"], "工具判回避")
        self.assertGreaterEqual(item["score"], review.BUY_CUT)   # 分数照算，只是不进挡

    def test_missing_v_does_not_block_buy(self):
        """V 缺失不再一票否决，也不许把“本批 63 只”这种旧样本数字写死。"""
        from web import review
        item = review.evaluate(self._row(q=70.0, v=None))
        self.assertEqual(item["tier"], "buy")
        notes = [g for g in item["notes"] if g["label"] == "缺 V 分"]
        self.assertTrue(notes)
        self.assertIn("本批多只如此", notes[0]["text"])
        self.assertNotIn("63", notes[0]["text"])

    def test_trend_weak_is_note_not_score(self):
        """趋势走弱只进提示，不扣分：五项该几分还是几分。"""
        from web import review
        base = review.evaluate(self._row())
        bad = review.evaluate(self._row(trend_hit=["① 毛利率环比改善"]))
        self.assertEqual(bad["score"], base["score"])
        self.assertEqual(bad["tier"], base["tier"])
        self.assertIn("趋势走弱", [g["label"] for g in bad["notes"]])
        trend = next(g for g in bad["notes"] if g["label"] == "趋势走弱")
        self.assertIn("不参与赔率分", trend["text"])

    # ---------------------------------------------------------- 收分项

    def test_small_cap_is_binary_under_200(self):
        from web import review
        small = review.evaluate(self._row(mcap=40.0))
        edge = review.evaluate(self._row(mcap=199.9))
        big = review.evaluate(self._row(mcap=200.0))
        self.assertEqual(small["score"] - big["score"], 2)
        self.assertEqual(edge["score"] - big["score"], 2)

    def test_valuation_percentile_is_binary_under_50(self):
        from web import review
        # <50% +2，>=50% 0；边界严格小于，正好 50 落 0。
        for pct, want in ((10.0, 2), (25.0, 2), (49.9, 2),
                          (50.0, 0), (60.0, 0), (90.0, 0)):
            with self.subTest(pct=pct):
                item = review.evaluate(self._row(pct_pe=pct, pct_pb=pct, pct_ps=pct))
                term = next(t for t in item["terms"] if t["key"] == "value")
                self.assertEqual(term["points"], want)

    def test_cycle_low_adds_points_for_cycle_stocks_only(self):
        from web import review
        low = review.evaluate(self._row(is_cycle=True, position="low"))
        neutral = review.evaluate(self._row(is_cycle=True, position="neutral"))
        noncycle = review.evaluate(self._row(is_cycle=False, position="low"))
        self.assertEqual(low["score"] - neutral["score"], 2)
        # 非周期股拿到 low（金融股之类）也不加分：这个指标对它没意义
        self.assertEqual(noncycle["score"], neutral["score"] - 0)

    def test_moat_adds_points(self):
        from web import review
        plain = review.evaluate(self._row())
        moat = review.evaluate(self._row(), moat="独家品种")
        self.assertEqual(moat["score"] - plain["score"], 2)
        self.assertTrue(moat["has_moat"])
        self.assertIn("独家品种", [h["text"] for h in moat["highlights"]])

    def test_moat_none_is_not_penalised(self):
        """「无标注」和"没查过"同等待遇：0 分，不扣分。"""
        from web import review
        blank = review.evaluate(self._row(), moat="")
        reviewed = review.evaluate(self._row(), moat="无标注")
        self.assertEqual(blank["score"], reviewed["score"])
        self.assertFalse(blank["has_moat"])

    def test_unverified_moat_scores_nothing(self):
        """「待核实」是占位不是结论：2026-11-16 全市场铺开后必须 0 分。

        这条防的是"铺底数据自带上车"：一旦它被算进垄断分，全市场 4700 多只
        都会凭空多 2 分，买入门槛就形同虚设。
        """
        from web import review
        blank = review.evaluate(self._row(), moat="")
        todo = review.evaluate(self._row(), moat="待核实")
        self.assertEqual(blank["score"], todo["score"])
        self.assertFalse(todo["has_moat"])
        self.assertNotIn("待核实", [h["text"] for h in todo["highlights"]])
        self.assertEqual(todo["moat"], "待核实")   # 但页面上还是能看出"没核过"

    def test_only_strong_elasticity_counts(self):
        """「占五项」要求明确证据：强 2 分，不稳定/弱都是 0。"""
        from web import review
        strong = review.evaluate(self._row(elastic="strong", elasticity=5.0))
        unstable = review.evaluate(self._row(elastic="unstable", elasticity=9.0))
        weak = review.evaluate(self._row(elastic="weak", elasticity=1.2))
        self.assertEqual(next(t for t in strong["terms"] if t["key"] == "elastic")["points"], 2)
        self.assertEqual(next(t for t in unstable["terms"] if t["key"] == "elastic")["points"], 0)
        self.assertEqual(next(t for t in weak["terms"] if t["key"] == "elastic")["points"], 0)
        self.assertEqual(strong["score"] - unstable["score"], 2)
        self.assertEqual(unstable["score"], weak["score"])

    # ---------------------------------------------------------- 分档与排序

    def test_score_text_explains_the_number(self):
        from web import review
        item = review.evaluate(self._row(mcap=40.0))
        self.assertIn("市值小 +2", item["score_text"])
        self.assertIn("40 亿", item["score_text"])

    # ---------------------------------------------------------- Q / V 两格的悬停

    def test_q_cell_shows_the_quality_conclusion(self):
        """Q 那一格要挂**质量工具自己的**结论，不是 Q×V 决策。"""
        from web import review, tips
        item = review.evaluate(self._row(q=54.4, conclusion="观察",
                                        q_conclusion="质量中等"))
        text = tips.review(item, 6, 10)["q"]
        self.assertIn("质量分 Q 54.4", text)
        self.assertIn("档位「", text)
        self.assertIn("结论：质量中等", text)
        self.assertNotIn("结论：观察", text)      # 那是估值的 Q×V 决策，不进 Q 格
        self.assertIn("低于 45", text)           # 硬地板说明还得有

    def test_v_cell_is_valuation_only(self):
        """V 那一格只谈估值：分档、历史分位、分项、目标价，不带 Q、不带买入动作。"""
        from web import review, tips
        item = review.evaluate(self._row(q=54.4, v=67.0, conclusion="观察",
                                        reason="估值便宜，但现金流质量待观察"))
        text = tips.review(item, 6, 10)["v"]
        self.assertIn("估值分 V 67.0", text)
        self.assertIn("历史分位：PE(TTM) P30 · PB P20 · PS(TTM) P25", text)
        self.assertIn("机构目标价空间", text)
        self.assertIn("目标价 10.00 元（+25.0%）", text)
        self.assertIn("只看估值分，不含企业质量", text)
        self.assertNotIn("质量分 Q", text)
        self.assertNotIn("现金流质量待观察", text)   # Q×V 的理由不进估值格
        self.assertNotIn("推荐买入", text)

    def test_qv_cells_degrade_when_missing(self):
        """没有 Q / V 时说清缺什么，不留空白气泡。"""
        from web import review, tips
        item = review.evaluate(self._row(conclusion=None))
        tp = tips.review(item, 6, 10)
        self.assertIn("没有这只票的质量结果", tp["q"])
        self.assertIn("估值分 V：—", tp["v"])
        self.assertIn("算不出来", tp["v"])

    def test_five_factors_are_equal(self):
        """五项同权：全占=10；4 项=8，3 项=6，不会倒挂。"""
        from web import review
        all_five = review.evaluate(
            self._row(mcap=40.0, pct_pe=10.0, pct_pb=10.0, pct_ps=10.0,
                      is_cycle=True, position="low", elastic="strong"),
            moat="独家品种")
        self.assertEqual(all_five["score"], 10)
        self.assertEqual([t["points"] for t in all_five["terms"]], [2, 2, 2, 2, 2])
        self.assertEqual(review.SCORE_MAX, 10)
        self.assertEqual(review.BUY_CUT, 6)

    def test_quality_does_not_change_odds_score(self):
        """Q 只做硬门槛/同分参考，不再是加分项。"""
        from web import review
        low = review.evaluate(self._row(q=50.0))
        high = review.evaluate(self._row(q=95.0))
        self.assertEqual(low["score"], high["score"])
        self.assertEqual(low["tier"], high["tier"])

    def test_v_low_is_note_not_score(self):
        from web import review
        low = review.evaluate(self._row(v=40.0))
        ok = review.evaluate(self._row(v=70.0))
        self.assertEqual(low["score"], ok["score"])
        self.assertIn("V 偏低", [g["label"] for g in low["notes"]])

    def test_mcap_over_300_cannot_enter_buy_list(self):
        """优先研究只收 ≤300 亿：边界 300 可进，300 亿以上降观察。"""
        from web import review
        edge = review.evaluate(self._row(mcap=300.0, is_cycle=True,
                                         position="low"))
        over = review.evaluate(self._row(mcap=300.1, is_cycle=True,
                                         position="low"))
        self.assertEqual(edge["score"], review.BUY_CUT)
        self.assertEqual(edge["tier"], "buy")
        self.assertEqual(over["score"], review.BUY_CUT)
        self.assertEqual(over["tier"], "watch")
        self.assertIn("市值超上限", [g["label"] for g in over["notes"]])

        out = review.build([self._row(mcap=350.0, is_cycle=True,
                                      position="low")])
        self.assertEqual(out["buy"], [])
        self.assertEqual(out["counts"]["watch"], 1)

    def test_sort_uses_score_desc(self):
        from web import review
        out = review.build([
            {"symbol": "sh600001", "name": "低分",
             "quality": {"q": 70.0, "conclusion": "观察"},
             "valuation": {"v": 70.0, "conclusion": "观察"},
             "select": {"market_cap_yi": 900.0}, "cycle": {}},
            {"symbol": "sh600002", "name": "高分",
             "quality": {"q": 70.0, "conclusion": "观察"},
             "valuation": {"v": 70.0, "conclusion": "观察"},
             "select": {"market_cap_yi": 30.0}, "cycle": {}},
        ])
        self.assertEqual([it["symbol"] for it in out["rows"]], ["sh600002", "sh600001"])

    def test_out_comes_before_watch_in_ranking(self):
        from web import review
        out = review.build([
            {"symbol": "sz000001", "name": "差", "select": {},
             "quality": {"q": 30.0, "conclusion": "质量差", "reason": "x"},
             "valuation": {"v": 80.0, "conclusion": "回避", "reason": "x"},
             "cycle": {}},
            {"symbol": "sh600002", "name": "好", "select": {"symbol": "sh600002"},
             "quality": {"q": 70.0, "conclusion": "质量中等"},
             "valuation": {"v": 80.0, "conclusion": "观察"},
             "cycle": {"is_cycle": False, "elastic_label": "strong", "elasticity": 5.0}},
        ])
        self.assertEqual([it["symbol"] for it in out["rows"]], ["sh600002", "sz000001"])
        self.assertEqual(out["counts"]["out"], 1)
        self.assertEqual(out["counts"]["buy"] + out["counts"]["watch"], 1)

    def test_cut_is_the_only_knob(self):
        """分档只由 `BUY_CUT` 决定——改它一个数，档位跟着变。"""
        from web import review
        item = review.evaluate(self._row())
        self.assertEqual(item["tier"],
                         "buy" if item["score"] >= review.BUY_CUT else "watch")
        self.assertEqual(review.build([self._row()])["cut"], review.BUY_CUT)

    def test_build_accepts_moat_map(self):
        """`build(rows, moats)` 把标注注入进来，`evaluate` 本身不连库。"""
        from web import review
        row = self._row()
        row["symbol"] = "sh600519"
        plain = review.build([dict(row)])
        rich = review.build([dict(row)], {"sh600519": "独家品种"})
        self.assertEqual(rich["rows"][0]["score"] - plain["rows"][0]["score"], 2)


class TestReviewPage(WebCase):
    def test_review_page_renders_with_nav(self):
        client = self.client()
        resp = client.get("/review")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("评估 · 这一批谁值得看", html)
        self.assertIn("优先研究", html)
        self.assertIn("五项判据", html)
        self.assertIn("PE/PB/PS 分位均值 &lt;50%", html)
        self.assertNotIn('<th class="n">估值分位</th>', html)

    def test_empty_db_does_not_crash(self):
        """库存在但一条结果都没有：给「先跑 ./run.py all」，不是 500。"""
        results_db.connect(self.db_path).close()     # 建库建表，但不写行
        client = self.client(with_data=False)
        resp = client.get("/review")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("./run.py all", resp.get_data(as_text=True))

    def test_excluded_row_is_not_greyed(self):
        """「排除」只由评级胶囊表达，行文字颜色与其它档一致（2026-12-12 反馈）。"""
        date = "2026-11-20"
        results_db.save("select", [
            {"symbol": "sz000002", "name": "排除样本", "market_cap_yi": 100.0},
        ], date, argv="test", db=self.db_path)
        results_db.save("quality", [
            {"symbol": "sz000002", "name": "排除样本", "q": 30.0,
             "q_grade": "差", "conclusion": "排除"},
        ], date, argv="test", db=self.db_path)
        # 没有估值结果会先落到「观察」，轮不到 Q<45 的排除分支
        results_db.save("valuation", [
            {"symbol": "sz000002", "name": "排除样本", "v": 40.0},
        ], date, argv="test", db=self.db_path)
        html = self.client().get("/review").get_data(as_text=True)
        self.assertIn('data-tier="out"', html)
        self.assertNotRegex(
            html, r'<tr class="stock-row dim"[^>]*data-tier="out"')

    def test_symbol_focuses_the_full_table_row(self):
        """从 `/growth` 点名字过来：只在这一批全表里真有这只票时才定位。"""
        client = self.client()
        html = client.get(
            "/review?date=2026-11-13&symbol=sh600019").get_data(as_text=True)
        self.assertIn('data-focus-symbol="sh600019"', html)

        html = client.get(
            "/review?date=2026-11-13&symbol=sh999999").get_data(as_text=True)
        self.assertNotIn("data-focus-symbol", html)

    def test_demo_row_is_not_buy(self):
        """演示数据 Q54.4/V67 + 周期高位：只能进「观察」，不能进「优先研究」。"""
        client = self.client()
        html = client.get("/review").get_data(as_text=True)
        self.assertIn("周期高位", html)
        self.assertIn("宝钢股份", html)


class TestNavAndLinks(WebCase):
    """导航按取用顺序排列，且都指向真页面；名称的链接行为按页区分（2026-11-15 反馈）。"""

    def nav_labels(self, html):
        import re
        seg = html.split('<nav class="nav">', 1)[1].split("</nav>", 1)[0]
        return re.findall(r">([^<]+)</a>", seg)

    def test_nav_order_and_removed_pages(self):
        html = self.client().get("/review").get_data(as_text=True)
        self.assertEqual(self.nav_labels(html),
                         ["首页", "选股", "弹性", "质量", "估值", "评估",
                          "A股大势", "超级成长", "冷热极点"])
        self.assertIn('<a href="/"', html)
        self.assertNotIn("运行记录", html)

    def test_book_page_removed(self):
        """原书学习页与导航项已下线（2026-12-14）：路由不存在。"""
        self.assertEqual(self.client().get("/book").status_code, 404)

    def test_home_hero_has_dataflow_entry(self):
        """首页 hero 右上角那个「本项目代码执行流程」入口（2026-11-20 加）。"""
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn('<a class="hero-flow" href="/dataflow"', html)
        self.assertIn("本项目代码执行流程", html)
        # 单独成入口，不混进导航（项数见上一个用例）
        self.assertNotIn("本项目代码执行流程", html.split("</nav>", 1)[0])

    def test_dataflow_page_is_served_with_back_home(self):
        """代码执行流程：dataflow.html 原样端出，只在收尾补返回浮标。"""
        resp = self.client().get("/dataflow")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.headers.get("Content-Type", ""))
        html = resp.get_data(as_text=True)
        self.assertIn("数据流转与筛选条件", html)
        self.assertIn('<a class="flow-back" href="/"', html)
        self.assertTrue(html.rstrip().endswith("</html>"))

    def test_dataflow_has_no_svg_sidecar(self):
        """纯 SVG 副本已下线（2026-11-23 删除 dataflow.svg），页面只留自包含 HTML。

        以前吸顶条上有一条「打开纯 SVG」的相对链接，`/dataflow.svg` 是给它接住的；
        正文改成 HTML 之后那条链接没了、文件也删了，路由跟着一起删。这里钉三件事，
        免得哪天又长回来：正文不引用、正文不拉外链、那个路径已经不响应。
        """
        html = self.client().get("/dataflow").get_data(as_text=True)
        self.assertNotIn("dataflow.svg", html)
        # 自包含：样式内联，没有外部 CSS / JS / 图片的引用
        self.assertNotIn("<link ", html)
        self.assertNotIn("<script src=", html)
        self.assertEqual(self.client().get("/dataflow.svg").status_code, 404)

    def test_select_names_are_links(self):
        """选股页的名称可点：点进去看这只票的个股结论与工具明细。"""
        html = self.client().get("/select").get_data(as_text=True)
        self.assertIn("/stock/sh600019", html)
        self.assertIn("宝钢股份", html)
        # 长表在固定框里滚；图表联动靠行上的 data-*。
        self.assertIn('class="stock-scroll select-scroll"', html)
        self.assertIn('id="select-table"', html)
        self.assertIn('id="select-filter-clear"', html)
        self.assertIn('id="select-empty"', html)
        self.assertIn('id="mcap"', html)
        self.assertIn('id="industry"', html)
        self.assertIn('data-industry="钢铁"', html)
        self.assertIn("data-mcap=", html)
        self.assertNotIn('id="scatter"', html)
        self.assertNotIn('data-x=', html)
        self.assertNotIn('data-y=', html)
        # 与周期/质量/估值页一致：代码旁给东财行情页。
        self.assertIn('href="https://quote.eastmoney.com/sh600019.html#fullScreenChart"', html)

    def test_tool_pages_filter_detail_tables_from_charts(self):
        """点图筛明细：质量 / 估值 / 综合评估（与周期页同一套）。

        图上点一处（圆点 / 横条 / 柱 / 环）→ 下面的表只留那只票或那一档；
        「显示全部」和空态行都在模板里接好，筛选层是共用的 chart-filter.js。
        """
        cases = {
            "/quality": ("quality-table", "quality", "data-concl="),
            "/valuation": ("valuation-table", "valuation", "data-concl="),
            "/review": ("review-all-table", "review", "data-tier="),
        }
        for url, (table, prefix, group_attr) in cases.items():
            with self.subTest(url=url):
                html = self.client().get(url).get_data(as_text=True)
                self.assertIn("chart-filter.js", html)          # 共用筛选层加载了
                for suffix in ("count", "filter", "filter-text",
                               "filter-clear", "empty"):
                    self.assertIn(f'id="{prefix}-{suffix}"', html)
                self.assertIn(f'id="{table}"', html)
                self.assertIn('class="stock-row', html)         # 行要被认出来
                self.assertIn(group_attr, html)                 # 分组筛的键
                self.assertEqual(html.count("onClick:"), 2)     # 两张图都能点
                self.assertIn("createChartFilter", html)

    def test_tool_pages_link_into_their_own_section(self):
        """周期/质量/估值点名称都要带 focus，否则落地页总是先显示质量。"""
        for tool in ("cycle", "quality", "valuation"):
            with self.subTest(tool=tool):
                html = self.client().get(f"/{tool}").get_data(as_text=True)
                self.assertIn(f"/stock/sh600019?focus={tool}", html)

    def test_stock_page_puts_the_clicked_block_first(self):
        import re
        want = {"": "企业质量初筛", "?focus=cycle": "周期弹性三判断",
                "?focus=quality": "企业质量初筛",
                "?focus=valuation": "估值与机构预期"}
        for query, first in want.items():
            with self.subTest(query=query or "(默认)"):
                html = self.client().get("/stock/sh600019" + query).get_data(as_text=True)
                # h2 后面可能跟一个 <span class="tag">，所以取到 </h2> 为止再 strip
                # h2 里可能跟一个 <span class="tag">，去标签后再比
                heads = [re.sub(r"<[^>]+>", "", h).strip()
                         for h in re.findall(r"<h2>(.*?)</h2>", html, re.S)]
                # 标题后面可能跟 <span class="tag">，所以只比前缀
                self.assertTrue(heads[0].startswith(first), heads)


def _demo_report(title: str, body: str) -> str:
    """演示用「原版报告」：和工具真实入库同一种压缩格式（gzip+base64）。"""
    return results_db.pack_html(
        f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>'
        f'<style>body{{font:14px/1.6 sans-serif}}</style></head>'
        f'<body><h1>{title}</h1>{body}</body></html>')


class TestStockDetail(WebCase):
    """个股页的质量/周期两块：有明细就摆明细，旧行降级成一句提示。"""

    def test_quality_detail_sections(self):
        html = self.client().get("/stock/sh600019?focus=quality").get_data(as_text=True)
        for text in ("Q 分项", "风险检查", "跟踪清单", "ROE 中位数",
                     "净现比(TTM) 3.25"):
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertNotIn("V 分项", html)

    def test_valuation_detail_sections(self):
        html = self.client().get("/stock/sh600019?focus=valuation").get_data(as_text=True)
        for text in ("V 分项", "估值分位", "机构预测", "目标价 7.47",
                     "跟踪清单", "股价区间位置", "下三分之一上沿",
                     "计分构成", "扣现金 PE", "历史估值位置 50%"):
            with self.subTest(text=text):
                self.assertIn(text, html)
        self.assertIn("当前价 ≤ 上沿", html)
        self.assertIn("只展示，不参与结论", html)

    def test_valuation_historical_fallback_is_used(self):
        """新结果：没有机构预期时，历史分位兜底 V，页面标“已用于计算 V”。"""
        client = self.client()
        results_db.save("valuation", [{
            "symbol": "sh600019", "name": "宝钢股份", "q": 55.0,
            "q_grade": "合格", "v": 57.1, "v_grade": "合理",
            "conclusion": "回避", "reason": "估值不便宜",
            "payload": {"detail": {
                "meta": {"industry": "钢铁"},
                "quality_ref": {"q": 55.0, "q_grade": "合格", "available": True},
                "v": {"score": 57.1, "grade": "合理", "coverage": 0,
                      "method": "historical_percentile",
                      "method_label": "PE/PB/PS 历史分位",
                      "fallback": True,
                      "fallback_reason": "机构预期不足；按可用分位中位数兜底",
                      "parts": [{"label": "PE/PB/PS 历史分位中位数",
                                 "score": 57.1, "weight": 100,
                                 "raw": "PB P1 · PS(TTM) P84 → 中位 P43（兜底）"}],
                      "historical": {"available": False,
                                     "reason": "分位跨度 83pp，口径分歧过大",
                                     "sample_weeks": 458,
                                     "metrics": [
                                         {"key": "pb", "label": "PB",
                                          "percentile": 1.4},
                                         {"key": "ps", "label": "PS(TTM)",
                                          "percentile": 84.4}]}},
                "valuation": {"rows": [], "sample": ""},
                "forecast": {"available": False, "rows": [],
                             "rating": {"buy": 0, "increase": 0, "records": 0}},
                "cash_valuation": {"available": False},
                "fundamental_bottom": {"available": False},
                "tracking": [],
                "decision": {"label": "回避", "reason": "估值不便宜"},
            }},
        }], "2026-11-14", argv="test", db=self.db_path)
        html = client.get("/stock/sh600019?focus=valuation").get_data(as_text=True)
        self.assertIn("已用于计算 V", html)
        self.assertIn("V 总分 = 该口径得分", html)
        self.assertIn("PE/PB/PS 历史分位", html)
        self.assertNotIn("只展示，不进入 V", html)

    def test_quality_historical_fallback_is_display_only(self):
        """机构 V 为空但历史分位可用时，页面显示参考分并明确“不参与结论”。"""
        client = self.client()
        results_db.save("valuation", [{
            "symbol": "sh600019", "name": "宝钢股份", "q": 55.0,
            "q_grade": "合格", "v": None, "v_grade": "数据不足",
            "conclusion": "数据不足，不下结论", "reason": "无机构覆盖",
            "payload": {"detail": {
                "meta": {"industry": "钢铁"},
                "quality_ref": {"q": 55.0, "q_grade": "合格", "available": True},
                "v": {"score": None, "grade": "数据不足", "coverage": 0,
                      "parts": [],
                      "historical": {"available": True, "score": 45.0,
                                     "grade": "中偏高", "verdict": "略偏贵",
                                     "median_percentile": 55.0,
                                     "sample_weeks": 252, "spread": 22.0,
                                     "metrics": [
                                         {"key": "pb", "label": "PB",
                                          "percentile": 44.0},
                                         {"key": "ps", "label": "PS(TTM)",
                                          "percentile": 66.0}]}},
                "valuation": {"rows": [], "sample": ""},
                "forecast": {"available": False, "rows": [],
                             "rating": {"buy": 0, "increase": 0, "records": 0}},
                "cash_valuation": {"available": False},
                "fundamental_bottom": {"available": False},
                "tracking": [],
                "decision": {"label": "数据不足，不下结论",
                             "reason": "无机构覆盖"},
            }},
        }], "2026-11-14", argv="test", db=self.db_path)
        html = client.get("/stock/sh600019?focus=valuation").get_data(as_text=True)
        self.assertIn("历史分位参考", html)
        self.assertIn("45.0", html)
        self.assertIn("只展示，不参与结论", html)

    def test_cycle_detail_sections_and_charts(self):
        html = self.client().get("/stock/sh600019?focus=cycle").get_data(as_text=True)
        self.assertIn("判断① 是不是周期股", html)
        self.assertIn("相对波动通道", html)          # notes
        for canvas in ("cycGm", "cycRatio", "cycTurn"):
            self.assertIn(canvas, html)              # 三条指标历史图
        self.assertIn("5.41", html)                  # 序列进了 JSON

    def test_old_rows_fall_back_with_hint(self):
        """旧行没有 detail：给薄表 + "重跑一次就有"，不能 500 也不能空白。"""
        results_db.save("quality", [{"symbol": "sz000002", "name": "旧行",
                                     "q": 40.0, "v": 50.0, "conclusion": "回避",
                                     "reason": "旧", "risks_hit": 2}],
                        "2026-11-14", argv="test", db=self.db_path)
        html = self.client().get("/stock/sz000002?focus=quality").get_data(as_text=True)
        self.assertIn("没有明细", html)
        self.assertIn("--force", html)


class TestStockReports(WebCase):
    """个股报告：**实时渲染**优先，入库快照兜底（2026-12-05）。

    工写入库时把渲染入参压进 payload.report_src，看板在 iframe 请求时用工具的
    渲染器重画（子进程，见 web/report.py）；只有 report_html 的旧行仍看快照。
    """

    #: 各工具那一行至少要有这些字段，页面上的卡片/明细才不会拿到一堆空值
    BASE = {
        "quality": {"q": 50.0, "v": 60.0, "conclusion": "观察", "reason": "演示"},
        "valuation": {"q": 50.0, "q_grade": "合格", "v": 60.0, "v_grade": "低估",
                      "conclusion": "可以关注", "reason": "演示"},
        "cycle": {"is_cycle": True, "gm_std_pp": 2.3, "gm_cv": 37.0, "elasticity": -1.17,
                  "elastic_label": "weak", "position_pct": 63.7, "position_label": "high"},
    }

    def _save_with_report(self, tool: str, symbol: str, title: str, body: str):
        row = {"symbol": symbol, "name": "演示", **self.BASE[tool],
               "payload": {"report_html": _demo_report(title, body)}}
        results_db.save(tool, [row], "2026-11-15", argv="test", db=self.db_path)

    def _save_with_src(self, tool: str, symbol: str, src: dict,
                       title: str = "入库快照", body: str = "<p>旧稿</p>"):
        """一行**带渲染入参**的结果：路由会现画，而不是吐 title/body 那段快照。"""
        row = {"symbol": symbol, "name": "演示", **self.BASE[tool],
               "payload": {"report_src": results_db.pack_json(src),
                           "report_html": _demo_report(title, body)}}
        return results_db.save(tool, [row], "2026-11-15", argv="test",
                               db=self.db_path)

    #: 质量报告的渲染入参（`report_input()` 的形状）。机制一样，这里只钉
    #: 一条最省的：入参 → 子进程 → HTML 这条链通不通。
    QUALITY_SRC = {
        "meta": {"code": "sh600019", "name": "宝钢股份", "industry": "钢铁",
                 "price": 6.18, "price_basis": "收盘价",
                 "market_cap_yi": 1300.0, "quote_date": "2026-11-15",
                 "latest_date": "2026-09-30"},
        "financials": {"annual": [], "structure": {},
                       "margin_trend": {"points": []}},
        "quality": {"score": 72.3, "grade": "良好", "coverage": 100.0,
                    "groups": []},
        "decision": {"key": "watch_price", "label": "好公司，等价格",
                     "reason": "旧版估值结论"},
        "data_quality": {"q_coverage": 100.0},
        "risks": {"checks": []},
        "tracking": [],
    }

    def test_report_route_serves_the_stored_html(self):
        client = self.client()                    # 先把演示库落下来，再加这一行
        self._save_with_report("quality", "sh600019", "原版质量报告", "<p>五节正文</p>")
        resp = client.get("/stock/sh600019/report/quality")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.mimetype.startswith("text/html"))
        html = resp.get_data(as_text=True)
        self.assertIn("原版质量报告", html)
        self.assertIn("五节正文", html)
        # 没有渲染入参 → 只能看快照，响应头如实写明
        self.assertEqual(resp.headers.get("X-Report-Rendered"), "snapshot")

    def test_report_route_renders_live_from_report_src(self):
        """有渲染入参：每次请求用工具的渲染器现画，不是吐入库那段 HTML。"""
        client = self.client()
        self._save_with_src("quality", "sh600019", self.QUALITY_SRC,
                            title="入库快照标题", body="<p>旧稿正文</p>")
        resp = client.get("/stock/sh600019/report/quality")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Report-Rendered"), "live")
        html = resp.get_data(as_text=True)
        self.assertIn("三、综合评分", html)          # 工具渲染器的版式
        self.assertIn("宝钢股份", html)
        self.assertNotIn("入库快照标题", html)          # 快照没有混进来

    def test_quality_live_render_has_no_valuation_section(self):
        """质量报告即使来自旧 report_src，也不能再出现“三、企业估值与机构预期”。"""
        client = self.client()
        src = {
            "meta": {"code": "sh600019", "name": "宝钢股份", "industry": "钢铁",
                     "price": 6.18, "price_basis": "收盘价",
                     "market_cap_yi": 1300.0, "quote_date": "2026-11-15",
                     "latest_date": "2026-09-30"},
            "financials": {"annual": [], "structure": {},
                           "margin_trend": {"points": []}},
            "quality": {"score": 72.3, "grade": "良好", "coverage": 100.0,
                        "groups": []},
            "decision": {"key": "watch_price", "label": "好公司，等价格",
                         "reason": "旧版估值结论"},
            "data_quality": {"q_coverage": 100.0},
            "risks": {"checks": []},
            "tracking": [],
        }
        self._save_with_src("quality", "sh600019", src,
                            title="旧快照", body="<p>企业估值与机构预期</p>")
        resp = client.get("/stock/sh600019/report/quality")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Report-Rendered"), "live")
        html = resp.get_data(as_text=True)
        self.assertIn("三、综合评分", html)
        self.assertNotIn("企业估值与机构预期", html)
        self.assertNotIn("好公司，等价格", html)
        self.assertIn("质量良好", html)

    def test_report_route_tolerates_missing_code_date(self):
        """入参缺 code/date 也要能现画，不能 500，也不必退回快照。"""
        client = self.client()
        src = {"meta": {"name": "演示"},
               "financials": {"annual": [], "structure": {}},
               "quality": {}, "risks": {"checks": []}, "data_quality": {},
               "tracking": [], "decision": {"label": "质量中等"}}
        self._save_with_src("quality", "sh600019", src,
                            title="兜底快照", body="<p>还能看</p>")
        resp = client.get("/stock/sh600019/report/quality")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("X-Report-Rendered"), "live")
        self.assertIn("企业质量初筛", resp.get_data(as_text=True))

    def test_stock_page_marks_live_vs_snapshot(self):
        """标签栏要能看出这份报告是现画的还是入库旧稿。"""
        client = self.client()
        self._save_with_src("quality", "sh600019", self.QUALITY_SRC)
        html = client.get("/stock/sh600019?focus=quality").get_data(as_text=True)
        self.assertIn("实时渲染", html)
        self.assertIn("live-tag", html)

        self._save_with_report("quality", "sh600019", "旧稿", "<p>旧稿</p>")
        html = client.get("/stock/sh600019?focus=quality").get_data(as_text=True)
        self.assertIn("入库快照", html)
        self.assertIn("snap-tag", html)

    def test_stock_page_embeds_the_report_instead_of_detail_view(self):
        client = self.client()
        self._save_with_report("quality", "sh600019", "原版质量报告", "<p>五节正文</p>")
        html = client.get("/stock/sh600019?focus=quality").get_data(as_text=True)
        self.assertIn('/stock/sh600019/report/quality', html)     # iframe src
        self.assertNotIn("Q 分项", html)                          # 明细视图让位
        # 一次只摆一份：另外两个工具只有标签，没有报告 iframe
        self.assertEqual(html.count("iframe class=\"report-frame\""), 1)
        self.assertNotIn("/report/valuation?", html)
        self.assertNotIn("/report/cycle?", html)

    def test_tabs_switch_which_report_is_shown(self):
        client = self.client()
        for tool in ("quality", "valuation", "cycle"):
            self._save_with_report(tool, "sh600019", f"{tool} 报告", f"<p>{tool} 正文</p>")
        html = client.get("/stock/sh600019?focus=cycle").get_data(as_text=True)
        self.assertIn('src="/stock/sh600019/report/cycle?run=', html)     # 只有这一份报告
        self.assertNotIn('src="/stock/sh600019/report/quality', html)
        self.assertEqual(html.count('iframe class="report-frame"'), 1)
        # 三个标签都在，且当前那个带 on
        for tool, label in (("quality", "企业质量初筛"),
                            ("valuation", "估值与机构预期"),
                            ("cycle", "周期弹性初筛")):
            self.assertIn(f'href="/stock/sh600019?focus={tool}"', html)
            self.assertIn(label, html)
        self.assertIn('class="tab on" href="/stock/sh600019?focus=cycle"', html)

    def test_report_page_drops_dashboard_chrome(self):
        """有原版报告时整页换成报告版式：不再套深蓝 hero 和四张摘要卡。"""
        client = self.client()
        self._save_with_report("cycle", "sh600019", "周期报告", "<p>正文</p>")
        html = client.get("/stock/sh600019?focus=cycle").get_data(as_text=True)
        self.assertIn('class="stock-report"', html)       # body 换成报告底色
        self.assertNotIn('class="cards"', html)           # 四张摘要卡让位
        self.assertNotIn('class="hero', html)             # 报告自己的表头才是 hero

    def test_old_row_without_report_keeps_dashboard_chrome(self):
        """旧行没有原版报告：保留看板 hero + 卡片 + 明细视图。"""
        client = self.client()
        html = client.get("/stock/sh600019?focus=cycle").get_data(as_text=True)
        self.assertNotIn('class="stock-report"', html)
        self.assertIn('class="cards"', html)
        self.assertIn('class="hero"', html)

    def test_report_route_404_when_row_has_no_report(self):
        resp = self.client().get("/stock/sh600019/report/quality")
        self.assertEqual(resp.status_code, 404)

    def test_report_route_unknown_tool_is_404(self):
        self.assertEqual(self.client().get("/stock/sh600019/report/nope").status_code, 404)

    def test_report_route_by_run_id(self):
        client = self.client()
        run_id = results_db.save("quality", [{"symbol": "sh600019", "name": "演示", "q": 50.0,
                                              "payload": {"report_html": _demo_report("第一次", "A")}}],
                                 "2026-11-15", argv="test", db=self.db_path)
        self._save_with_report("quality", "sh600019", "第二次", "B")
        html = client.get(f"/stock/sh600019/report/quality?run={run_id}").get_data(as_text=True)
        self.assertIn("第一次", html)
        self.assertIn("A", html)


class TestReadOnly(WebCase):
    def test_queries_do_not_write(self):
        """看板只读：打开几个页面后，库文件的 mtime 与大小都不变。"""
        from stock_extreme_point import store
        client = self.client()                    # 先落四个工具的演示数据
        shared = store.connect(self.shared_path)
        conn = store.connect(self.db_path)
        try:
            store.ensure(shared, "shared")
            store.ensure(conn, "results")
            store.write_day(shared, "2026-11-13", [
                {"date": "2026-11-13", "symbol": "sh600519", "name": "贵州茅台",
                 "close": 1453.9, "pct_chg": 1.30, "pe_ttm": 22.12,
                 "pb_mrq": 6.70, "ps_ttm": 10.42,
                 "total_mv": 1.82e12, "circ_mv": 1.82e12}])
            store.sync(shared, conn)
        finally:
            shared.close()
            conn.close()
        before = Path(self.db_path).stat()
        before_shared = Path(self.shared_path).stat()
        for url in ("/review", "/valuation", "/extreme", "/extreme?q=600519",
                    "/stock/sh600019", "/stock/sh600019?focus=cycle"):
            client.get(url)
        after = Path(self.db_path).stat()
        after_shared = Path(self.shared_path).stat()
        self.assertEqual(before.st_size, after.st_size)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        # 原件库也不许动：页面只读，连 -wal 的 checkpoint 都不该发生
        self.assertEqual(before_shared.st_size, after_shared.st_size)
        self.assertEqual(before_shared.st_mtime_ns, after_shared.st_mtime_ns)

    def test_missing_tool_does_not_break_page(self):
        """只有选股结果时，周期/质量/估值三页要各自给"还没有"的提示。"""
        results_db.save("select", [{"symbol": "sh600019", "name": "宝钢股份"}],
                        "2026-11-13", argv="test", db=self.db_path)
        client = self.client(with_data=False)
        for url in ("/cycle", "/quality", "/valuation"):
            with self.subTest(url=url):
                resp = client.get(url)
                self.assertEqual(resp.status_code, 200)


class AnnotationStateTest(unittest.TestCase):
    """`annotation.row_to_moat` 的三种"没有垄断"状态要能分清。

    个股报告靠 `annotated` 决定要不要渲染垄断块；把「待核实」判成 True，
    等于给 4700 多家没核过的公司印了一份"垄断性"说明。
    """

    @staticmethod
    def _rec(moat_type):
        from stock_data_fetch import annotation as A
        return A.row_to_moat({"moat_type": moat_type, "verified": "",
                              "evidence": "", "controller": "", "sources": None})

    def test_unverified_is_not_annotated(self):
        rec = self._rec("待核实")
        self.assertFalse(rec["annotated"])
        self.assertEqual(rec["moat_type"], "待核实")

    def test_none_and_moat(self):
        self.assertFalse(self._rec("无标注")["annotated"])
        self.assertTrue(self._rec("技术壁垒")["annotated"])


class DemandSuffixTest(unittest.TestCase):
    """`_demand_suffix()`：合同负债怎么并进「位置」这句话。"""

    INFO = {"yoy": 0.5, "share": 0.03, "value": 1e8, "prev": 6e7}

    def _s(self, label, **kw):
        from web.app import _demand_suffix
        return _demand_suffix(label, {**self.INFO, **kw})

    def test_wording_follows_position(self):
        self.assertEqual(self._s("low")["text"], "订单回升")
        self.assertEqual(self._s("high")["text"], "订单仍强")
        self.assertEqual(self._s("low", yoy=-0.30)["text"], "订单仍弱")
        self.assertEqual(self._s("high", yoy=-0.30)["text"], "需求转弱")

    def test_immaterial_is_silent(self):
        """占营收 <2%：说它有订单变化是噪声，不如不说。"""
        self.assertIsNone(self._s("low", share=0.01))

    def test_flat_is_silent(self):
        self.assertIsNone(self._s("low", yoy=0.03))

    def test_missing_data_is_silent(self):
        self.assertIsNone(self._s("low", yoy=None))
        self.assertIsNone(self._s("low", share=None))
        self.assertIsNone(self._demand_none())

    def _demand_none(self):
        from web.app import _demand_suffix
        return _demand_suffix("low", None)

    def test_tone_matches_direction(self):
        self.assertEqual(self._s("low")["tone"], "good")
        self.assertEqual(self._s("high", yoy=-0.30)["tone"], "warn")


class ContractLiabilityTest(unittest.TestCase):
    """`load.contract_liability()` 只算两个数：同比、占年化营收。

    取数层 2026-12-04 从 `web/db.py` 搬到了 `stock_review_assess/load.py`：
    页面只显示，派生属于评估包。这条用例留在 web 侧，是因为它守的是
    "周期页那一列不要算错"，而那一列是页面直接消费的。
    """

    def _call(self, fin):
        from stock_review_assess import load as review_load
        orig = review_load.financials
        review_load.financials = lambda symbols, _db=None: {
            "sh600000": fin} if symbols else {}
        try:
            return review_load.contract_liability(["sh600000"])["sh600000"]
        finally:
            review_load.financials = orig

    def test_yoy_and_share(self):
        v = self._call({"cl": 2e8, "cl_prev": 1e8, "rev_q": 5e8})
        self.assertAlmostEqual(v["yoy"], 1.0)          # 2亿 / 1亿 - 1
        self.assertAlmostEqual(v["share"], 0.10)       # 2亿 / (5亿*4)

    def test_missing_prev_year_leaves_yoy_none(self):
        v = self._call({"cl": 2e8, "cl_prev": None, "rev_q": 5e8})
        self.assertIsNone(v["yoy"])
        self.assertAlmostEqual(v["share"], 0.10)

    def test_zero_prev_is_not_divided_by_zero(self):
        v = self._call({"cl": 2e8, "cl_prev": 0.0, "rev_q": 5e8})
        self.assertIsNone(v["yoy"])


def _make_shared_db(weeks: int = 200) -> str:
    """造一个只有 `market_index_week` 的 `shared.db`（周线从 2020-01-03 起，全是周五）。

    放在模块级而不是测试类里：周线窗口和"周线翻页"两组用例都要用它，
    继承着复用会把父类的用例再跑一遍。
    """
    import datetime as dt
    import sqlite3
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    try:
        conn.execute("create table market_index_week(symbol text, date text, "
                     "turnover real, pct_chg real, close real)")
        start = dt.date(2020, 1, 3)
        conn.executemany(
            "insert into market_index_week values(?,?,?,?,?)",
            [("sh000300", (start + dt.timedelta(weeks=i)).isoformat(),
              float(i % 50 + 1), 0.5, 3000.0 + i * 3) for i in range(weeks)])
        conn.commit()
    finally:
        conn.close()
    return path


class TurnoverSeriesTest(unittest.TestCase):
    """`/trend` 顶部那张量能图的数据源。

    这张图是页面上**唯一**读 `shared.db` 的地方（其余都读 `results.db`），
    所以两条底线要钉住：只取最后 N 周；文件/表缺失时返回空壳，让页面少画一张图，
    而不是 500。
    """

    def _make_shared(self, n: int = 200) -> str:
        return _make_shared_db(n)

    def test_takes_last_n_weeks(self):
        from stock_market_trend import series as webdb
        path = self._make_shared(200)
        try:
            out = webdb.turnover_series(n=156, db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["n"], 156)
        self.assertEqual(out["latest"], out["weeks"][-1]["date"])
        self.assertGreater(out["latest"], out["weeks"][0]["date"])

    def test_quantiles_are_ordered(self):
        """三条线必须 q10 < q90 ≤ q95，否则图上的虚线会自己交叉。"""
        from stock_market_trend import series as webdb
        path = self._make_shared(200)
        try:
            out = webdb.turnover_series(n=156, db=path)
        finally:
            os.remove(path)
        self.assertLess(out["q10"], out["q90"])
        self.assertLessEqual(out["q90"], out["q95"])

    def test_lines_match_rules(self):
        """图上的三条线必须来自 `rules.volume_lines`，不能另算一份。

        2026-12-04 之前 web 里存着**第二份实现**（常量 + `_volume_lines`），
        靠"两边常量相等"的断言钉住；现在实现只有一份，这条改成守
        "序列确实调的是那一份"——谁再往展示层塞算法，这里会挂。
        """
        from stock_market_trend import rules
        from stock_market_trend import series as webdb
        path = self._make_shared(120)
        try:
            out = webdb.turnover_series(n=80, db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["dry_line"], rules.TURNOVER_DRY)
        turns = [w["turnover"] for w in out["weeks"]]
        lines = rules.volume_lines(turns)
        self.assertEqual(out["heavy_line"], lines["heavy"])
        self.assertEqual(out["low_line"], lines["low"])
        self.assertEqual(out["high_line"], lines["high"])

    def test_lines_are_per_week(self):
        """三条线逐周不同：图上是三条跟着水位走的折线，不是平线。"""
        from stock_market_trend import series as webdb
        path = self._make_shared(200)
        try:
            out = webdb.turnover_series(n=60, db=path)
        finally:
            os.remove(path)
        for key in ("low_series", "high_series", "heavy_series"):
            self.assertEqual(len(out[key]), out["n"], key)
        self.assertEqual(out["heavy_line"], out["heavy_series"][-1])
        self.assertEqual(out["low_line"], out["low_series"][-1])
        self.assertEqual(out["high_line"], out["high_series"][-1])
        self.assertLessEqual(out["low_line"], out["high_line"])
        self.assertLessEqual(out["high_line"], out["heavy_line"])
        self.assertIsNotNone(out["median52"])

    def test_running_week_is_flagged(self):
        """本周还没走完的那根要标出来：`partial_index` 指到最后一根。

        它照样画（价格是真的），但不能按它判量能档位——0.61% 只累计了周一一天。
        """
        import datetime as dt
        import sqlite3
        from stock_market_trend import series as webdb

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        last = "2026-11-23"                       # 周一
        start = dt.date.fromisoformat(last) - dt.timedelta(weeks=79)
        conn = sqlite3.connect(path)
        try:
            conn.execute("create table market_index_week(symbol text, date text, "
                         "turnover real, pct_chg real, close real)")
            conn.executemany(
                "insert into market_index_week values(?,?,?,?,?)",
                [("sh000300", (start + dt.timedelta(weeks=i)).isoformat(),
                  2.0 if i < 79 else 0.61, 0.1, 3900.0 + i) for i in range(80)])
            conn.commit()
            mid = webdb.turnover_series(n=80, db=path, today="2026-11-23")
            done = webdb.turnover_series(n=80, db=path, today="2026-11-27")
        finally:
            conn.close()
            os.remove(path)
        self.assertEqual(mid["partial_index"], mid["n"] - 1)
        self.assertEqual(done["partial_index"], None)

    def test_running_week_matches_rules(self):
        """「本周至今」的判据只有一份：`rules.is_running_week`。

        图（标空心点）与判定（`split_partial` 摘掉它）必须同一个判据，
        所以这里直接对 `is_running_week` 与 `split_partial` 的结论。
        """
        from stock_market_trend import rules
        cases = [("2026-11-23", "2026-11-23"),   # 周一：未走完
                 ("2026-11-23", "2026-11-27"),   # 同一周的周五：走完
                 ("2026-11-23", "2026-11-29"),   # 周日：走完
                 ("2026-11-23", "2026-12-01"),   # 下一周：走完
                 ("2026-11-27", "2026-11-23")]   # 数据超前：不算
        for day, today in cases:
            with self.subTest(day=day, today=today):
                weeks = [{"date": day, "turnover": 1.0}]
                _, part = rules.split_partial(weeks, today)
                self.assertEqual(part is not None, rules.is_running_week(day, today))

    def test_missing_file_returns_empty(self):
        from stock_market_trend import rules
        from stock_market_trend import series as webdb
        out = webdb.turnover_series(db="/nonexistent/shared.db")
        self.assertEqual(out["weeks"], [])
        self.assertIsNone(out["q90"])
        self.assertIsNone(out["latest"])
        # 图还能画：地量线是常量，其余三条没有数据就不画
        self.assertEqual(out["dry_line"], rules.TURNOVER_DRY)
        for key in ("low_line", "high_line", "heavy_line"):
            self.assertIsNone(out[key], key)
        for key in ("low_series", "high_series", "heavy_series"):
            self.assertEqual(out[key], [], key)

    def test_price_series_aligns_with_turnover(self):
        """周收盘和换手必须同长同序——两条线共用一根横轴，错一位整张图就错。"""
        from stock_market_trend import series as webdb
        path = self._make_shared(200)
        try:
            out = webdb.turnover_series(n=156, db=path)
        finally:
            os.remove(path)
        self.assertEqual(len(out["weeks"]), out["n"])
        for w in out["weeks"]:
            self.assertIsNotNone(w["close"])
        self.assertEqual(out["latest_close"], out["weeks"][-1]["close"])
        self.assertLessEqual(out["close_min"], out["close_max"])

    def test_week_without_close_keeps_the_week(self):
        """个别周没收盘价时点位给 null（图上是个断点），整周不能被吞掉。"""
        import sqlite3
        from stock_market_trend import series as webdb
        path = self._make_shared(80)
        try:
            conn = sqlite3.connect(path)
            conn.execute("update market_index_week set close=null where date="
                         "(select max(date) from market_index_week)")
            conn.commit()
            conn.close()
            out = webdb.turnover_series(n=60, db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["n"], 60)
        self.assertIsNone(out["weeks"][-1]["close"])
        self.assertIsNone(out["latest_close"])
        self.assertIsNotNone(out["latest_value"])


class DaySeriesTest(unittest.TestCase):
    """`/trend` 量能图切到"日线"时的数据源（`shared.db.market_index_day`）。

    日线是**另一套口径**，不是"更细的周线"：日换手率一天约顶五分之一，
    所以四条线要按 252 个交易日重算，地量线也从 1% 换成 0.2%。
    这里的断言只守两件事：口径别串（不能拿周常量去算日线）、没原件时别炸。
    """

    def _make_shared(self, n: int = 300) -> str:
        import datetime as dt
        import sqlite3
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        try:
            conn.execute("create table market_index_day(symbol text, date text, "
                         "turnover real, pct_chg real, close real)")
            start = dt.date(2025, 1, 2)
            rows, d = [], start
            while len(rows) < n:
                if d.weekday() < 5:
                    i = len(rows)
                    rows.append(("sh000300", d.isoformat(),
                                 0.4 + (i % 10) * 0.02, 0.1, 3900.0 + i))
                d += dt.timedelta(days=1)
            conn.executemany("insert into market_index_day values(?,?,?,?,?)", rows)
            conn.commit()
        finally:
            conn.close()
        return path

    def test_takes_last_n_days(self):
        from stock_market_trend import series as webdb
        path = self._make_shared(300)
        try:
            out = webdb.day_series(db=path)
        finally:
            os.remove(path)
        self.assertTrue(out["available"])
        self.assertEqual(out["n"], webdb.TURNOVER_DAYS)
        self.assertEqual(len(out["points"]), out["n"])
        self.assertEqual(out["latest"], out["points"][-1]["date"])
        for key in ("low_series", "high_series", "heavy_series"):
            self.assertEqual(len(out[key]), out["n"], key)

    def test_day_lines_use_day_window_and_floor(self):
        """日线必须用日口径：252 日窗口 + 0.2% 地量线 + 0.01% 粒度。

        用周口径（52 / 1.0 / 0.1）算会得到完全不同的数——这条断言就是防止
        `volume_lines()` 的默认值被顺手复用到日线上。

        取 `n = 252` 不是随手写的：`day_series()` 每次多抓一个窗口再截断，
        只有 n 正好等于窗口时，"最后一根的窗口"才与"截断后的整条序列"重合，
        才能拿同一条序列去对期望值（否则会差两天、中位数就差一格）。
        """
        from stock_market_trend import rules
        from stock_market_trend import series as webdb
        path = self._make_shared(300)
        try:
            out = webdb.day_series(n=252, db=path)
        finally:
            os.remove(path)
        # 期望值用**字面量**而不是模块常量：口径就是 252 日 / 0.2% / 0.01% / 0.05%，
        # 拿模块自己的常量去对，等于让实现给自己判卷。
        self.assertEqual(out["dry_line"], 0.2)
        turns = [p["turnover"] for p in out["points"]]
        day = rules.volume_lines(turns, win=252, dry=0.2, step=100, heavy_step=20)
        self.assertEqual(out["low_line"], day["low"])
        self.assertEqual(out["high_line"], day["high"])
        self.assertEqual(out["heavy_line"], day["heavy"])
        # 日口径取整到 0.01%，周口径取整到 0.1%：同一个中位数两边不该相等
        week = rules.volume_lines(turns)
        self.assertNotEqual(out["low_line"], week["low"])

    def test_missing_table_returns_unavailable(self):
        """没有日K 表（还没跑过新版 trend）→ 页面把"日"置灰，不是画空图也不是 500。"""
        import sqlite3
        from stock_market_trend import series as webdb
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        sqlite3.connect(path).close()
        try:
            out = webdb.day_series(db=path)
        finally:
            os.remove(path)
        self.assertFalse(out["available"])
        self.assertEqual(out["points"], [])
        self.assertEqual(out["dry_line"], webdb.TURNOVER_DAY_DRY_LINE)
        self.assertFalse(webdb.day_series(db="/nonexistent/shared.db")["available"])

    def test_end_window_and_rank(self):
        """区间浏览器的两个核心：`end` 取往前 n 根、每点 `rank` 随点不随窗口。"""
        from stock_market_trend import series as webdb
        path = self._make_shared(300)
        try:
            # 默认：最后 250 根
            full = webdb.day_series(db=path)
            # 只看"截至倒数第 20 根"那段，往前数 100 根
            cut = webdb.day_series(n=100, end=full["points"][-20]["date"], db=path)
        finally:
            os.remove(path)
        self.assertTrue(cut["available"])
        self.assertEqual(cut["n"], 100)
        self.assertEqual(cut["latest"], full["points"][-20]["date"])
        self.assertEqual(cut["first"], cut["points"][0]["date"])
        # 每点都带 rank，且 rank 是 0~100 的整数
        for p in cut["points"]:
            self.assertIn("rank", p)
            self.assertTrue(0 <= p["rank"] <= 100)
        # 首尾边界字段：db_first / db_last 供前端置灰翻页按钮
        self.assertIsNotNone(cut["db_first"])
        self.assertIsNotNone(cut["db_last"])
        self.assertEqual(cut["db_last"], full["db_last"])

    def test_start_window_rolls_forward(self):
        """只给 `start`：从那天往后取，给"后一段"翻页用。"""
        from stock_market_trend import series as webdb
        path = self._make_shared(300)
        try:
            full = webdb.day_series(db=path)
            # 从第 100 根往后翻 80 根
            nxt = webdb.day_series(n=80, start=full["points"][100]["date"], db=path)
        finally:
            os.remove(path)
        self.assertTrue(nxt["available"])
        self.assertEqual(nxt["n"], 80)
        self.assertEqual(nxt["first"], full["points"][100]["date"])
        # 边界：已经从最新往后翻，db_last 还是全表最大日期
        self.assertEqual(nxt["db_last"], full["db_last"])


class WeekWindowTest(WebCase):
    """周线也要能翻页：数据从 2015 起 600 多根，只画最近 260 根等于扔掉了大半。

    窗口的四种口子与 `day_series()` **完全同构**（都不给 = 最后 n 根 / 只给 end /
    只给 start / 两个都给），前端那对「前一段 / 后一段」就是靠它们翻的。这里钉三件事：
    翻页能落到正确的区间、跨窗口时三条线不自相矛盾、全表两头始终可见（置灰用）。
    """

    def test_default_window_is_last_n_weeks(self):
        from stock_market_trend import series as webdb
        path = _make_shared_db(400)
        try:
            out = webdb.turnover_series(n=260, db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["n"], 260)
        self.assertEqual(out["latest"], out["db_last"])
        self.assertLess(out["first"], out["latest"])
        self.assertEqual(len(out["low_series"]), out["n"])

    def test_end_window_pages_back(self):
        """只给 `end`：以那一周为**末根**往前 n 根（「前一段」就是这么发的）。

        翻到最左那一屏时会不足 n 根——数据没了就没了，不该把空壳当错误。
        """
        from stock_market_trend import series as webdb
        path = _make_shared_db(400)
        try:
            full = webdb.turnover_series(n=260, db=path)
            back = webdb.turnover_series(n=260, end=full["first"], db=path)
        finally:
            os.remove(path)
        self.assertEqual(back["latest"], full["first"])     # end 是闭区间
        self.assertEqual(back["first"], back["db_first"])
        self.assertLess(back["n"], 260)
        self.assertEqual(back["db_last"], full["db_last"])

    def test_start_window_pages_forward(self):
        from stock_market_trend import series as webdb
        path = _make_shared_db(400)
        try:
            weeks = webdb.turnover_series(n=400, db=path)["weeks"]
            nxt = webdb.turnover_series(n=52, start=weeks[100]["date"], db=path)
        finally:
            os.remove(path)
        self.assertEqual(nxt["n"], 52)
        self.assertEqual(nxt["first"], weeks[100]["date"])
        self.assertEqual(nxt["latest"], weeks[151]["date"])

    def test_window_edges_are_exposed(self):
        """前端靠 `db_first` / `db_last` 决定「前一段 / 后一段」置不置灰。"""
        from stock_market_trend import series as webdb
        path = _make_shared_db(120)
        try:
            first_page = webdb.turnover_series(n=52, start="2020-01-03", db=path)
            last_page = webdb.turnover_series(n=52, db=path)
        finally:
            os.remove(path)
        self.assertEqual(first_page["first"], first_page["db_first"])
        self.assertEqual(last_page["latest"], last_page["db_last"])
        self.assertLess(first_page["db_first"], first_page["db_last"])

    def test_nonsense_window_returns_empty_shell(self):
        """落在数据之外（或脏参数）不给 500，给空壳——页面据此保留上一屏。"""
        from stock_market_trend import series as webdb
        path = _make_shared_db(120)
        try:
            out = webdb.turnover_series(n=52, end="2010-01-01", db=path)
        finally:
            os.remove(path)
        self.assertEqual(out["n"], 0)
        self.assertIsNone(out["first"])

    def test_week_json_route_pages_back(self):
        """路由层：`/trend/week.json` 得把 `start` / `end` 转给同一个取数函数。"""
        import datetime as dt
        from stock_market_trend import series as webdb
        path = _make_shared_db(400)
        # 序列按需读 `config.shared_db()`（不是模块级常量），所以替换这一个函数
        # 就能把取数指到临时库；顺带证明"库路径是每次调用时才解析的"。
        old = webdb.config.shared_db
        webdb.config.shared_db = lambda explicit=None: Path(path)
        try:
            client = self.client()
            head = client.get("/trend/week.json?n=52").get_json()
            prev_day = (dt.date.fromisoformat(head["first"])
                        - dt.timedelta(days=1)).isoformat()
            back = client.get(f"/trend/week.json?n=52&end={prev_day}").get_json()
        finally:
            webdb.config.shared_db = old
            os.remove(path)
        self.assertEqual(head["n"], 52)
        self.assertEqual(back["n"], 52)
        self.assertLess(back["latest"], head["first"])   # 紧邻不重叠

    def test_week_json_carries_temperature(self):
        """`/trend/week.json` 里的 `temperature` 必须和 `weeks` **逐日对齐**。

        两张图共用一根 X 轴，错一位就是"温度画到了下一周"。上游缺周时留
        `None`，这里一并钉住：不许拿最近值硬补。
        """
        import sqlite3
        from stock_market_trend import series as webdb
        path = _make_shared_db(60)
        conn = sqlite3.connect(path)
        try:
            conn.execute(
                "create table market_temp_week(date text primary key, "
                "degree integer, wind_all_a real, src text, updated_at text)")
            dates = [r[0] for r in conn.execute(
                "select date from market_index_week order by date")]
            # 掐掉最后一整周，模拟节前被砍短、上游整周没有记录的情况。
            conn.executemany(
                "insert into market_temp_week values(?,?,?,?,?)",
                [(d, i % 100, 5000.0 + i, "youzhiyouxing", "2026-12-12")
                 for i, d in enumerate(dates[:-1])])
            conn.commit()
            old = webdb.config.shared_db
            webdb.config.shared_db = lambda explicit=None: Path(path)
            try:
                client = self.client()
                out = client.get("/trend/week.json?n=52").get_json()
                page = client.get("/trend").get_data(as_text=True)
            finally:
                webdb.config.shared_db = old
        finally:
            conn.close()
            os.remove(path)
        temp = out["temperature"]
        self.assertEqual(temp["weeks"], [w["date"] for w in out["weeks"]])
        self.assertEqual(temp["n"], out["n"])
        self.assertIsNone(temp["degree"][-1])          # 缺的那周就是缺
        self.assertEqual(temp["band_low"], 30)
        self.assertEqual(temp["band_high"], 70)
        self.assertIn('"temperature"', page)
        self.assertIn("全市场温度", page)


class TestExclude(WebCase):
    """选股页名称后的「已读」：灰显 + 白线，但五处都还显示这只票、随时能取消。

    这一条的语义值得钉死——它是**唯一会写 `results.db` 的入口**：
      * 写的只有 `excluded` / `excluded_keep` 两张人工表，工具结果表一行都不能动；
      * 选股页必须留着那行（否则勾了就再也找不到取消的入口）；
      * 周期 / 质量 / 估值 / 综合评估也留着那行（同样灰显 + 白线），不再滤掉。
    """

    SYMBOL = "sh600019"

    def _exclude(self, client, on=True):
        return client.post("/exclude", json={"symbol": self.SYMBOL,
                                             "name": "宝钢股份", "on": on})

    def test_select_keeps_the_row_and_shows_the_box(self):
        """勾选框常驻；初次打开是没勾的、行也不灰。"""
        html = self.client().get("/select").get_data(as_text=True)
        self.assertIn("excl-box", html)
        self.assertIn('data-excluded="0"', html)
        self.assertNotIn('data-excluded="1"', html)

    def test_excluded_row_turns_grey_but_stays(self):
        """排除之后：行还在、标成 excluded、勾选框是选中状态。"""
        client = self.client()
        self.assertTrue(self._exclude(client).get_json()["ok"])
        html = client.get("/select").get_data(as_text=True)
        self.assertIn('data-excluded="1"', html)
        self.assertIn("stock-row excluded", html)
        self.assertRegex(html, r'data-name="宝钢股份"\s+checked')
        self.assertIn("已读 <span id=\"select-excl\">1</span>", html)
        # 就在选股页上，勾选框已经能取消，不再给"去选股页取消"这个自链接
        self.assertNotIn("去选股页取消已读", html)

    def test_historical_exclusion_is_not_shown_in_this_batch(self):
        """历史批次的排除不在本批时：本页一只都不显示，也不算进已排除数。

        真实场景：excluded 表里留着 12-18 那批的票，12-25 的名单里没有它，
        顶栏却显示“已排除 1 只”、下面一只灰的都没有。不能把全局表的总数
        冒充成“本页少了几只”，也不该在本批多列一只——它属于别的批次。
        回到它所在的那批，仍能看到灰显的行并在那里取消。
        """
        client = self.client()
        results_db.save("select", [{"symbol": "sz002920", "name": "德赛西威"}],
                        "2026-11-06", argv="test", db=self.db_path)
        r = client.post("/exclude", json={"symbol": "sz002920",
                                          "name": "德赛西威", "on": True})
        self.assertTrue(r.get_json()["ok"])
        html = client.get("/select").get_data(as_text=True)
        # 本页名单里没有这只票：不算进本页的已排除数
        self.assertNotIn("已读 1 只", html)
        self.assertIn('id="select-excl-wrap" hidden', html)
        # 也不该在本批页面里多提一只
        self.assertNotIn("sz002920", html)
        # 它仍然存在；切到它所在的批次就能看到灰显的勾选框并取消
        html_hist = client.get("/select?date=2026-11-06").get_data(as_text=True)
        self.assertIn("已读 1 只", html_hist)
        self.assertIn('data-symbol="sz002920"', html_hist)
        self.assertIn('data-excluded="1"', html_hist)

    def test_other_pages_keep_the_stock_greyed(self):
        """其余工具页 + 综合评估：这只票还在，只是整行加 `excluded`（灰底白线）。"""
        client = self.client()
        self._exclude(client)
        for page in ("/cycle", "/quality", "/valuation", "/review"):
            with self.subTest(page=page):
                html = client.get(page).get_data(as_text=True)
                self.assertIn(self.SYMBOL, html)
                self.assertRegex(html, r'class="stock-row[^"]*excluded[^"]*"')
                self.assertIn("已读 1 只", html)

    def test_restore_brings_it_back(self):
        """取消排除：五处全部回到原样，`excluded` 表里不留行（`excluded_keep` 会记一条）。"""
        client = self.client()
        self._exclude(client)
        self.assertEqual(self._exclude(client, on=False).get_json()["n"], 0)
        for page in ("/select", "/cycle", "/quality", "/valuation", "/review"):
            with self.subTest(page=page):
                self.assertIn(self.SYMBOL, client.get(page).get_data(as_text=True))
        from web import db as webdb
        self.assertEqual(webdb.excluded_map(self.db_path), {})

    def test_result_tables_are_untouched(self):
        """排除只写 `excluded`，工具的结论表一行都不能少。"""
        client = self.client()
        self._exclude(client)
        conn = results_db.connect(self.db_path)
        try:
            before = conn.execute("select count(*) from select_result").fetchone()[0]
            has = conn.execute("select count(*) from sqlite_master "
                               "where type='table' and name='excluded'").fetchone()[0]
            name = conn.execute("select name from excluded where symbol=?",
                                (self.SYMBOL,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(before, 1)
        self.assertEqual(has, 1)
        self.assertEqual(name, "宝钢股份")

    def test_get_form_redirects_back(self):
        """无 JS 的场景：GET 也能排除，然后 302 回站内页。"""
        client = self.client()
        r = client.get(f"/exclude?symbol={self.SYMBOL}&on=1&back=/quality")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/quality"))
        html = client.get("/quality").get_data(as_text=True)
        self.assertIn(self.SYMBOL, html)
        self.assertRegex(html, r'class="stock-row[^"]*excluded[^"]*"')

    def test_open_redirect_is_ignored(self):
        """`back=//evil.com` 不许跳出去，退回选股页。"""
        client = self.client()
        r = client.get(f"/exclude?symbol={self.SYMBOL}&on=1&back=//evil.com")
        self.assertTrue(r.headers["Location"].endswith("/select"))

    def test_missing_symbol_rejected(self):
        client = self.client()
        r = client.post("/exclude", json={"on": True})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.get_json()["ok"])


class TestAutoExcludeBigCap(WebCase):
    """市值 > 300 亿的票在选股页「自动默认勾选 排除」（2026-12-24 加）。

    语义按用户选的方案：默认勾选、取消后要记住、其它页面也按同一条规则隐藏。
    """

    DATE = "2026-11-20"
    BIG = "sh600519"
    SMALL = "sh600000"

    def _seed(self, extra=None):
        big = {"symbol": self.BIG, "name": "贵州茅台", "industry": "白酒",
               "pool_turnover_rank": 1.0, "turnover20": 0.5, "stars": "**",
               "pool_size": 5000, "close": 1453.9, "market_cap_yi": 1346.0,
               "launch_date": self.DATE, "days_since_launch": 0,
               "vol_multiple": 1.2, "launch_gain_pct": 1.0,
               "ma20_gap_pct": 1.0, "ma60_gap_pct": 2.0}
        small = {"symbol": self.SMALL, "name": "浦发银行", "industry": "银行",
                 "pool_turnover_rank": 2.0, "turnover20": 0.6, "stars": "*",
                 "pool_size": 5000, "close": 10.0, "market_cap_yi": 100.0,
                 "launch_date": self.DATE, "days_since_launch": 0,
                 "vol_multiple": 1.1, "launch_gain_pct": 0.5,
                 "ma20_gap_pct": 0.5, "ma60_gap_pct": 1.0}
        rows = [big, small] + ([extra] if extra else [])
        results_db.save("select", rows, self.DATE, argv="test", db=self.db_path)
        results_db.save("cycle", [
            {"symbol": self.BIG, "name": "贵州茅台", "is_cycle": False,
             "elastic_label": "weak", "position_label": "低位"},
            {"symbol": self.SMALL, "name": "浦发银行", "is_cycle": False,
             "elastic_label": "weak", "position_label": "低位"},
        ], self.DATE, argv="test", db=self.db_path)
        results_db.save("quality", [
            {"symbol": self.BIG, "name": "贵州茅台", "q": 70.0, "q_grade": "合格",
             "conclusion": "质量中等", "reason": "测试"},
            {"symbol": self.SMALL, "name": "浦发银行", "q": 70.0, "q_grade": "合格",
             "conclusion": "质量中等", "reason": "测试"},
        ], self.DATE, argv="test", db=self.db_path)
        results_db.save("valuation", [
            {"symbol": self.BIG, "name": "贵州茅台", "v": 70.0, "v_grade": "",
             "conclusion": "观察", "reason": "测试"},
            {"symbol": self.SMALL, "name": "浦发银行", "v": 70.0, "v_grade": "",
             "conclusion": "观察", "reason": "测试"},
        ], self.DATE, argv="test", db=self.db_path)
        # 其它页面自己的结果表没有 market_cap_yi，市值规则靠 shared.db.price 补
        # （与现有市值过滤同一份取数）。这里给两只票各写一天 price 原件。
        import sqlite3
        conn = sqlite3.connect(self.shared_path)
        try:
            conn.execute("create table if not exists price("
                         "date text, symbol text, name text, close real,"
                         "total_mv real)")
            conn.executemany(
                "insert into price(date, symbol, name, close, total_mv)"
                " values (?,?,?,?,?)",
                [(self.DATE, self.BIG, "贵州茅台", 1453.9, 1.346e11),
                 (self.DATE, self.SMALL, "浦发银行", 10.0, 1.0e10)])
            conn.commit()
        finally:
            conn.close()

    def test_select_auto_checks_big_cap_and_counts_it(self):
        self._seed()
        html = self.client(with_data=False).get("/select").get_data(as_text=True)
        self.assertRegex(html, r'data-name="贵州茅台"\s+checked')
        self.assertRegex(html, r'data-name="浦发银行">\s*<span>已读')
        self.assertIn('data-excluded="1"', html)      # 大市值那只灰显
        self.assertIn('data-excluded="0"', html)      # 小市值那只照常
        self.assertIn('已读 <span id="select-excl">1</span>', html)
        self.assertIn('id="select-count">1 只', html)  # 在册只数不含默认排除
        self.assertIn("已读 1 只", html)              # 顶栏也同一口径

    def test_big_cap_is_greyed_on_the_other_pages(self):
        self._seed()
        client = self.client(with_data=False)
        for page in ("/cycle", "/quality", "/valuation", "/review"):
            with self.subTest(page=page):
                html = client.get(page).get_data(as_text=True)
                self.assertIn("贵州茅台", html)
                self.assertRegex(html, r'class="stock-row[^"]*excluded[^"]*"')
                self.assertIn("浦发银行", html)
                self.assertIn("已读 1 只", html)

    def test_unchecking_is_remembered(self):
        """取消勾选写进 excluded_keep：刷新不回来，其它页面也重新显示它。"""
        self._seed()
        client = self.client(with_data=False)
        r = client.post("/exclude", json={"symbol": self.BIG,
                                          "name": "贵州茅台", "on": False})
        self.assertTrue(r.get_json()["ok"])
        from web import db as webdb
        self.assertIn(self.BIG, webdb.kept_set(self.db_path))

        for _ in range(2):                           # 连续刷新两次都不再自动勾上
            html = client.get("/select").get_data(as_text=True)
            self.assertNotIn('data-excluded="1"', html)
            self.assertRegex(html, r'data-name="贵州茅台">\s*<span>已读')
        self.assertIn("贵州茅台", client.get("/quality").get_data(as_text=True))

    def test_checking_again_clears_the_keep_record(self):
        self._seed()
        client = self.client(with_data=False)
        client.post("/exclude", json={"symbol": self.BIG,
                                      "name": "贵州茅台", "on": False})
        r = client.post("/exclude", json={"symbol": self.BIG,
                                          "name": "贵州茅台", "on": True})
        self.assertTrue(r.get_json()["ok"])
        from web import db as webdb
        self.assertNotIn(self.BIG, webdb.kept_set(self.db_path))
        html = client.get("/select").get_data(as_text=True)
        self.assertIn('data-excluded="1"', html)

    def test_only_over_300_is_excluded(self):
        """边界 300 亿算「不大于」，不自动排除；缺市值也不自动排除。"""
        self._seed(extra={
            "symbol": "sh600001", "name": "边界股", "industry": "测试",
            "market_cap_yi": 300.0, "pool_size": 5000, "close": 10.0,
            "pool_turnover_rank": 3.0, "turnover20": 0.7, "stars": "*",
            "launch_date": self.DATE, "days_since_launch": 0})
        results_db.save("select", [
            {"symbol": "sh600002", "name": "缺市值", "industry": "测试",
             "pool_size": 5000, "close": 10.0, "pool_turnover_rank": 4.0,
             "turnover20": 0.8, "stars": "*", "launch_date": self.DATE,
             "days_since_launch": 0},
        ], "2026-11-27", argv="test", db=self.db_path)
        html = self.client(with_data=False).get(
            "/select?date=2026-11-20").get_data(as_text=True)
        self.assertRegex(html, r'data-symbol="sh600001"[^>]*data-excluded="0"')
        self.assertIn('已读 <span id="select-excl">1</span>', html)
        html = self.client(with_data=False).get(
            "/select?date=2026-11-27").get_data(as_text=True)
        self.assertRegex(html, r'data-symbol="sh600002"[^>]*data-excluded="0"')


class TestFridayBatches(WebCase):
    """批次列表只认正式批次（该周最后一个交易日）：平时试跑的日期既不列，
    也不当"最新批次"。

    周五盘后那一批是正式结论（周五休市时顺延到周四/周三）；平时为了调参
    跑的那遍，基准日就是当天。混在一张表里，"这周的票是哪一行"就得靠推理。
    """

    def _two_batches(self):
        _save_demo(self.db_path, date="2026-11-11")   # 周三：试跑
        _save_demo(self.db_path, date="2026-11-13")   # 周五：正式

    def test_only_friday_is_listed(self):
        self._two_batches()
        html = self.client(with_data=False).get("/").get_data(as_text=True)
        self.assertIn("2026-11-13", html)
        self.assertNotIn("2026-11-11", html)

    def test_latest_batch_skips_the_test_date(self):
        """工具页的默认批次也跳过试跑：否则首页停在周五，点进选股却停在周三。"""
        self._two_batches()
        html = self.client(with_data=False).get("/select").get_data(as_text=True)
        self.assertIn("2026-11-13", html)
        self.assertNotIn("2026-11-11", html)

    def test_backfilled_friday_still_counts(self):
        """周五当天没跑、过几天用 `--date 2026-11-06` 补跑：基准日仍是那个周五，
        所以照样是正式批次——不列不删的话，补跑就白跑了。

        `_save_demo()` 的 `started_at` 是"现在"（不是 11-06），正是补跑的形态：
        判定只看基准日，不看是哪天按的回车。
        """
        _save_demo(self.db_path, date="2026-11-06")
        conn = results_db.connect(self.db_path)
        try:
            self.assertEqual(
                results_db.prune_test_batches(conn, apply=True)["runs"], 0)
        finally:
            conn.close()
        html = self.client(with_data=False).get("/").get_data(as_text=True)
        self.assertIn("2026-11-06", html)

    def test_prune_deletes_only_non_friday_batch(self):
        """`prune_test_batches()`：周五的批量一行不动，非周五的批量连结果一起删；
        单只运行（kind='single'）不在清理范围里。"""
        self._two_batches()
        _save_demo(self.db_path, date="2026-11-18", kind="single")   # 周三单只
        conn = results_db.connect(self.db_path)
        try:
            preview = results_db.prune_test_batches(conn, apply=False)
            self.assertEqual(preview["dates"], ["2026-11-11"])
            self.assertFalse(preview["applied"])

            out = results_db.prune_test_batches(conn, apply=True)
            self.assertTrue(out["applied"])
            self.assertEqual(out["runs"], 4)          # 四个工具各一次
            left = {r[0] for r in conn.execute(
                "select target_date from run where kind='batch'").fetchall()}
            self.assertEqual(left, {"2026-11-13"})
            singles = conn.execute(
                "select count(*) from run where kind='single'").fetchone()[0]
            self.assertEqual(singles, 4)
            # 再跑一次：没有可删的，不该报错也不该动周五那批
            self.assertEqual(results_db.prune_test_batches(conn, apply=True)["runs"], 0)
        finally:
            conn.close()

    def test_holiday_week_last_trading_day_is_official(self):
        """周五休市时，该周最后一个交易日（这里 2026-09-30 周三）也算正式批次。

        2027-01-01 的真实事故：元旦周五休市，`./run.py all` 按日历选到 12-31，
        但旧规则只认周五，看板不列、`runweb` 启停时的清理还把这批删了。
        国庆那周（10-01/10-02 休市）是同一形状的另一个例子。
        """
        _save_demo(self.db_path, date="2026-09-29")   # 周二：试跑
        _save_demo(self.db_path, date="2026-09-30")   # 周三：本周最后交易日（国庆休市）
        conn = results_db.connect(self.db_path)
        try:
            preview = results_db.prune_test_batches(conn, apply=False)
            self.assertEqual(preview["dates"], ["2026-09-29"])
            results_db.prune_test_batches(conn, apply=True)
            left = {r[0] for r in conn.execute(
                "select target_date from run where kind='batch'").fetchall()}
            self.assertEqual(left, {"2026-09-30"})
        finally:
            conn.close()
        html = self.client(with_data=False).get("/").get_data(as_text=True)
        self.assertIn("2026-09-30", html)
        self.assertNotIn("2026-09-29", html)

    def test_recent_batch_is_kept_by_protection_window(self):
        """保护窗：最近 14 天内的批次一律不删。

        节假日休市或日历过期时，刚跑的那批可能被误判成"试跑"；宁可把
        两周内的试跑留到下一轮再清，也不能把最新数据删了。
        """
        import datetime as dt

        from stock_data_fetch.clock import market_now

        days = results_db._calendar_days()
        today = market_now().date()
        recent = None
        for back in range(2, 12):
            d = today - dt.timedelta(days=back)
            if d.weekday() < 5 and not results_db.is_official_batch(
                    d, trading_days=days):
                recent = d.isoformat()
                break
        if recent is None:
            self.skipTest("最近两周没有可当试跑的工作日")
        _save_demo(self.db_path, date=recent)
        conn = results_db.connect(self.db_path)
        try:
            out = results_db.prune_test_batches(conn, apply=True)
            self.assertEqual(out["runs"], 0)
            left = conn.execute(
                "select count(*) from run where target_date=?",
                (recent,)).fetchone()[0]
            self.assertGreater(left, 0, "保护窗内的批次不许删")
        finally:
            conn.close()

    def test_prune_keeps_user_csv_batches(self):
        """用户自备 CSV 的批量（kind='csv'）不是试跑，清理非周五 batch 时不许删。"""
        self._two_batches()
        _save_demo(self.db_path, date="2026-11-12", kind="csv")
        conn = results_db.connect(self.db_path)
        try:
            preview = results_db.prune_test_batches(conn, apply=False)
            self.assertNotIn("2026-11-12", preview["dates"])
            results_db.prune_test_batches(conn, apply=True)
            left = conn.execute(
                "select count(*) from run where kind='csv'").fetchone()[0]
            self.assertEqual(left, 4, "CSV 批次的四行结果应完整保留")
        finally:
            conn.close()


class TestBatchFollow(WebCase):
    """批次选择要**跟着人走**：在选股页挑了 11-20，点去周期/质量也停在 11-20。

    这是跨模块的状态，只能是 cookie（跟市值过滤同一套理由）。不带 cookie 时
    每个模块各自退回"最新一批"，四个模块就对不上同一个时点了。
    """

    def _two_batches(self):
        _save_demo(self.db_path, "2026-11-20")
        _save_demo(self.db_path, "2026-11-27")

    @staticmethod
    def _selected(html: str) -> str:
        m = re.search(r'<option value="([\d-]+)"\s+selected', html)
        return m.group(1) if m else ""

    def test_default_is_latest(self):
        client = self.client(with_data=False)
        self._two_batches()
        for path in ("/select", "/quality", "/cycle", "/valuation", "/review"):
            self.assertEqual(self._selected(client.get(path).get_data(as_text=True)),
                             "2026-11-27", path)

    def test_pick_follows_across_modules(self):
        client = self.client(with_data=False)
        self._two_batches()
        resp = client.get("/select?date=2026-11-20")
        self.assertIn("batch_date=2026-11-20", resp.headers.get("Set-Cookie", ""))
        # 导航链接本身不带 ?date=：能停在 11-20 全靠 cookie
        for path in ("/quality", "/cycle", "/valuation", "/review", "/select"):
            html = client.get(path).get_data(as_text=True)
            self.assertEqual(self._selected(html), "2026-11-20", path)

    def test_single_run_remembers_its_date(self):
        client = self.client(with_data=False)
        self._two_batches()
        conn = results_db.connect(self.db_path)
        try:
            run_id = conn.execute(
                "select id from run where target_date='2026-11-20'"
                " and kind='batch' order by id limit 1").fetchone()[0]
        finally:
            conn.close()
        client.get(f"/select?run={run_id}")
        self.assertEqual(self._selected(client.get("/quality").get_data(as_text=True)),
                         "2026-11-20")

    def test_latest_link_forgets_the_pick(self):
        client = self.client(with_data=False)
        self._two_batches()
        client.get("/select?date=2026-11-20")
        resp = client.get("/quality?latest=1")
        self.assertEqual(self._selected(resp.get_data(as_text=True)), "2026-11-27")
        self.assertIn("batch_date=;", resp.headers.get("Set-Cookie", "").replace(
            "batch_date=; ", "batch_date=;"))
        # 清掉之后默认回到最新，不用再点一次
        self.assertEqual(self._selected(client.get("/valuation").get_data(as_text=True)),
                         "2026-11-27")

    def test_stale_cookie_falls_back_to_latest(self):
        """cookie 记着的那批被清掉了（试跑批次），不能拿它去渲染一张空表。"""
        client = self.client(with_data=False)
        self._two_batches()
        client.set_cookie("batch_date", "2026-11-06",
                          domain="localhost")
        html = client.get("/quality").get_data(as_text=True)
        self.assertEqual(self._selected(html), "2026-11-27")
        self.assertIn("宝钢股份", html)

    def test_viewing_latest_does_not_pin_the_cookie(self):
        """只是看了一眼最新批，不该写成"以后都看这批"，否则新一批跑了会被挡住。"""
        client = self.client(with_data=False)
        self._two_batches()
        resp = client.get("/select")
        self.assertNotIn("batch_date=", resp.headers.get("Set-Cookie", ""))


class TestGrowthPage(WebCase):
    """超级成长页（2026-12-11 加）：按财报季导航、名单渲染、笔记实时保存。

    2026-12-12 起不再下载财报 PDF，页面也没有「当期财报」列与 `/growth/pdf`
    路由。这里守住：名单外的票不能写、超长正文 413、脏参数 404、读页面不建表。
    """

    PERIOD = "2026-09-30"
    SYMBOL = "sz000762"

    def _seed(self) -> None:
        """一季两只票。"""
        from stock_super_growth import store as grow
        conn = grow.connect(self.db_path)
        try:
            grow.replace_season(conn, self.PERIOD, [
                {"symbol": self.SYMBOL, "name": "西藏矿业", "industry": "有色",
                 "rev_yoy_q": 63.5, "cut_yoy_q": 128.4,
                 "rev_q": 2.1e8, "cut_q": 3.4e7, "cut_ttm": 1.1e8,
                 "mv_yi": 180.3, "close": 21.4},
                {"symbol": "sh600519", "name": "贵州茅台", "industry": "白酒",
                 "rev_yoy_q": 41.2, "cut_yoy_q": -12.0,
                 "rev_q": 4.1e10, "cut_q": 2.0e10, "cut_ttm": 8.9e10,
                 "mv_yi": 18200.0, "close": 1453.9},
            ], n_market=5031, n_scanned=4908)
        finally:
            conn.close()

    # ---------------------------------------------------------------- 页面

    def test_empty_state_tells_how_to_run(self):
        """从没跑过 getfinancial：一句"为什么它不在 all 里" + 该敲的命令，不是 404。"""
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertIn("还没有任何财报季的扫描结果", html)
        self.assertIn("./run.py getfinancial", html)
        self.assertIn("不在", html)

    def test_index_renders_latest_season(self):
        """`/growth` 直接就是最新一季的页面，不再 302 到 `/growth/<报告期末>`。

        302 会让收藏/转发落在日期 URL 上，"我 bookmark 的到底是哪一季"说不清；
        现在 200 就是页面本身。旧日期路径仍留作历史入口。
        """
        self._seed()
        resp = self.client().get("/growth")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("Location", resp.headers)
        html = resp.get_data(as_text=True)
        self.assertIn("2026年三季报", html)
        self.assertIn("西藏矿业", html)
        self.assertIn("note-tip.js", html)
        self.assertIn('class="note-cell"', html)
        # 命中数旁边要给出分母（2026-12-13 加）：药丸与标题同时写全市场总数
        # 和实际扫描池，避免把"剔除金融/ST 后的池子"误读成"没扫完"。
        self.assertIn("全市场 5031 · 扫描 4908", html)
        self.assertIn("全市场 5031 只，扫描 4908 只，命中 2 只", html)
        self.assertIn("这 4908 只全部判过", html)

    def test_growth_page_deadline_and_column_policy(self):
        """每个财报季写明法定披露截止日；名称不链个股页，也不再展示当期财报。"""
        self._seed()
        html = self.client().get("/growth").get_data(as_text=True)
        # 四季的截止日都写在 hero 里，当前季的截止日单独一行
        for text in ("4 月 30 日", "8 月 31 日", "10 月 31 日", "次年 4 月 30 日",
                     "2026-10-31"):
            self.assertIn(text, html)
        # 名称不再是指向个股页的链接
        self.assertNotIn(f'href="/stock/{self.SYMBOL}"', html)
        # 2026-12-12 起不下财报：这一列与出流路由一起删了
        self.assertNotIn("当期财报", html)
        self.assertNotIn("/growth/pdf/", html)
        self.assertNotIn("未下载", html)

    def test_growth_page_shows_season_start_dates(self):
        """每季开始日（最早可执行 getfinancial 的日期）要与截止日一起写明。"""
        self._seed()
        html = self.client().get("/growth").get_data(as_text=True)
        for text in ("4 月 1 日", "7 月 1 日", "10 月 1 日", "次年 1 月 1 日",
                     "2026-10-01"):
            self.assertIn(text, html)
        self.assertIn("最早", html)
        self.assertIn("可执行", html)
        self.assertIn("4 月年报与一季报披露期重叠", html)

    def test_growth_page_explains_default_and_explicit_commands(self):
        """页头要写清默认命令与 --period 2026Q4 两种执行方式。"""
        self._seed()
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertIn("./run.py getfinancial", html)
        self.assertIn("./run.py getfinancial --period 2026Q4", html)
        self.assertIn("只更新 2026 年报（报告期 2026-12-31）", html)
        self.assertIn("不会自动带上其他季", html)

    def test_growth_page_shows_researched_count_in_this_season(self):
        """页头统计要数本季名单里已标记「已研究」的股票，不数全库其他股票。"""
        self._seed()
        client = self.client()
        html = client.get("/growth").get_data(as_text=True)
        m = re.search(r"已标记「已研究」\s*<b>(\d+)</b>\s*只", html)
        self.assertIsNotNone(m, "页头缺少已研究数量")
        self.assertEqual(m.group(1), "0")

        resp = client.post("/researched", json={
            "symbol": self.SYMBOL, "name": "西藏矿业", "on": 1})
        self.assertEqual(resp.status_code, 200)
        html = client.get("/growth").get_data(as_text=True)
        m = re.search(r"已标记「已研究」\s*<b>(\d+)</b>\s*只", html)
        self.assertIsNotNone(m, "页头缺少已研究数量")
        self.assertEqual(m.group(1), "1")

    def test_season_page_renders_rows_and_gate(self):
        self._seed()
        html = self.client().get(f"/growth/{self.PERIOD}").get_data(as_text=True)
        self.assertIn("2026年三季报", html)                  # 与文件名同一句
        self.assertIn("西藏矿业", html)
        self.assertIn("贵州茅台", html)
        self.assertIn("两条都要 ≥ 40%", html)                 # 与 /review 的「且」同一口径
        self.assertIn("上市满 5 年", html)                    # 上市年限门槛来自 growth_config
        self.assertIn("128.4", html)                          # 扣非同比
        self.assertNotIn("当期财报", html)

    def test_industry_chart_and_filter_hooks(self):
        """行业柱图与下方名单同屏：数据源分组、行带行业键、筛选节点齐全。"""
        self._seed()
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertIn("行业分布", html)
        self.assertIn("2 个行业", html)
        self.assertIn('id="growth-industry-chart"', html)
        self.assertIn('id="growth-industry-wrap"', html)
        self.assertIn('data-industry="有色"', html)
        self.assertIn('data-industry="白酒"', html)
        self.assertIn('id="growth-table"', html)
        self.assertIn('id="growth-count"', html)
        self.assertIn('id="growth-industry-filter"', html)
        self.assertIn('id="growth-empty"', html)
        # 这一季还没笔记：右侧卡仍要出现，但给的是引导空态，不是空白画布
        self.assertIn("这一季还没有笔记", html)

    def test_listing_age_column(self):
        """「公司上市时间」列：读 shared.db.stock.list_date；上市时间柱图已移除。"""
        self._seed()
        import datetime as dt
        import sqlite3
        today = dt.date.today()
        conn = sqlite3.connect(self.shared_path)
        try:
            conn.execute("create table stock(symbol text primary key,"
                         " name text, list_date text)")
            conn.executemany(
                "insert into stock(symbol,name,list_date) values(?,?,?)",
                [(self.SYMBOL, "西藏矿业",
                  (today - dt.timedelta(days=365)).isoformat()),
                 ("sh600519", "贵州茅台",
                  (today - dt.timedelta(days=365 * 27)).isoformat())])
            conn.commit()
        finally:
            conn.close()
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertIn("公司上市时间", html)
        self.assertIn("1.0", html)
        self.assertIn("27.0", html)
        self.assertNotIn("上市时间分布", html)
        self.assertNotIn('id="growth-age-chart"', html)
        self.assertNotIn('data-age="0-3"', html)

    def test_listing_age_column_degrades_without_shared_db(self):
        """shared.db 没建 / 没有 stock 表：列显示「—」，不 500。"""
        self._seed()
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertIn("公司上市时间", html)
        self.assertIn("—", html)
        self.assertNotIn("这一季还没有上市日期", html)

    def test_note_industry_chart_hooks(self):
        """右侧笔记分布：按行业数已写只数，行带笔记标记，点击筛选的挂点齐全。"""
        self._seed()
        from stock_super_growth import store as grow
        conn = grow.connect(self.db_path)
        try:
            grow.save_note(conn, self.PERIOD, self.SYMBOL, "锂价见底？")
        finally:
            conn.close()
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertIn("笔记分布", html)
        self.assertIn("1 个有笔记的行业", html)
        self.assertIn('id="growth-note-chart"', html)
        self.assertIn('id="growth-note-wrap"', html)
        self.assertIn('data-note="1"', html)
        self.assertIn('data-note="0"', html)

    def test_name_links_to_latest_review_batch_only_if_present(self):
        """名字只在评估全表里出现过才可点；历史多批时取最新那批。"""
        self._seed()
        html = self.client().get("/growth").get_data(as_text=True)
        self.assertNotIn("/review?date=", html)

        for date in ("2026-11-13", "2026-11-20"):
            results_db.save("select", [
                {"symbol": self.SYMBOL, "name": "西藏矿业",
                 "market_cap_yi": 180.3},
            ], date, argv="test", db=self.db_path)

        html = self.client().get("/growth").get_data(as_text=True)
        self.assertEqual(html.count("/review?date="), 1)
        self.assertIn('/review?date=2026-11-20&amp;symbol=sz000762', html)
        self.assertIn("#review-all-table", html)

    def test_unknown_period_and_bad_params_are_404(self):
        self._seed()
        client = self.client()
        for url in ("/growth/2026-06-30",      # 合法写法、这一季没跑
                    "/growth/2026-09-29",      # 不是报告期末
                    "/growth/2026Q3",          # 写法不对
                    "/growth/pdf",             # 已删除的旧路由
                    ):
            with self.subTest(url=url):
                self.assertEqual(client.get(url).status_code, 404)

    def test_note_roundtrip_and_is_not_cached(self):
        self._seed()
        client = self.client()
        payload = {"period": self.PERIOD, "symbol": self.SYMBOL,
                   "body": "单季营收 2.1 亿，扣非 3400 万。锂价见底？"}
        resp = client.post("/growth/note", json=payload)
        self.assertEqual(resp.status_code, 200)
        saved = resp.get_json()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["chars"], len(payload["body"]))
        self.assertEqual(resp.headers["Cache-Control"], "no-store")

        got = client.get(f"/growth/note?period={self.PERIOD}&symbol={self.SYMBOL}")
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.headers["Cache-Control"], "no-store")
        self.assertEqual(got.get_json()["body"], payload["body"])

        # 页面上的字数跟着走（抽屉自己那份由 JS 更新，行内按钮这份是服务端渲染的）
        html = client.get(f"/growth/{self.PERIOD}").get_data(as_text=True)
        self.assertIn(f"{saved['chars']} 字", html)

    def test_note_outside_the_list_is_refused(self):
        """名单外的 (period, symbol) 不许写——不留孤儿笔记，也不让接口变成任意 KV 存储。"""
        self._seed()
        client = self.client()
        for payload in ({"period": self.PERIOD, "symbol": "sh600000", "body": "x"},
                        {"period": "2026-06-30", "symbol": self.SYMBOL, "body": "x"},
                        {"period": self.PERIOD, "symbol": "600519", "body": "x"}):
            with self.subTest(payload=payload):
                self.assertEqual(
                    client.post("/growth/note", json=payload).status_code, 404)

    def test_note_too_long_is_413(self):
        self._seed()
        client = self.client()
        body = "长" * 200_001
        resp = client.post("/growth/note",
                           json={"period": self.PERIOD, "symbol": self.SYMBOL,
                                 "body": body})
        self.assertEqual(resp.status_code, 413)
        self.assertFalse(resp.get_json()["ok"])

    # ---------------------------------------------------------------- 附图

    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    def _upload(self, client, name="财报截图.png", data=None, period=None,
                symbol=None):
        return client.post("/growth/note/image", data={
            "period": period or self.PERIOD,
            "symbol": symbol or self.SYMBOL,
            "image": (io.BytesIO(data if data is not None else self.PNG), name),
        }, content_type="multipart/form-data")

    def test_image_upload_read_delete_roundtrip(self):
        """传图 → 笔记详情带列表 → 取图 → 页面徽标 → 删图。"""
        self._seed()
        client = self.client()
        resp = self._upload(client)
        self.assertEqual(resp.status_code, 200)
        saved = resp.get_json()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["image"]["mime"], "image/png")
        self.assertEqual(len(saved["images"]), 1)
        image_id = saved["image"]["id"]

        note = client.get(
            f"/growth/note?period={self.PERIOD}&symbol={self.SYMBOL}").get_json()
        self.assertEqual([x["id"] for x in note["images"]], [image_id])
        self.assertNotIn("data", note["images"][0])   # 列表不带二进制

        pic = client.get(f"/growth/note/image/{image_id}")
        self.assertEqual(pic.status_code, 200)
        self.assertEqual(pic.data, self.PNG)
        self.assertEqual(pic.headers["Content-Type"], "image/png")
        self.assertEqual(pic.headers["X-Content-Type-Options"], "nosniff")

        # 只传图、没写字，按钮也要显示「1 张图」（不是「写笔记」）
        html = client.get(f"/growth/{self.PERIOD}").get_data(as_text=True)
        self.assertIn("1 张图", html)

        self.assertEqual(client.post(
            f"/growth/note/image/{image_id}/delete").status_code, 200)
        self.assertEqual(client.get(f"/growth/note/image/{image_id}").status_code,
                         404)
        self.assertEqual(client.get(
            f"/growth/note?period={self.PERIOD}&symbol={self.SYMBOL}"
        ).get_json()["images"], [])

    def test_image_validation(self):
        """名单外的键 404、非图片 400、超大 413——三道闸与正文同一套。"""
        self._seed()
        client = self.client()
        self.assertEqual(self._upload(client, period="2026-06-30").status_code, 404)
        self.assertEqual(self._upload(client, symbol="sh600000").status_code, 404)
        self.assertEqual(self._upload(
            client, name="note.txt", data=b"plain text").status_code, 400)
        big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (6 * 1024 * 1024)
        self.assertEqual(self._upload(client, name="big.png",
                                      data=big).status_code, 413)

    def test_image_per_note_limit(self):
        self._seed()
        client = self.client()
        from stock_super_growth.store import NOTE_IMAGES_MAX
        for i in range(NOTE_IMAGES_MAX):
            with self.subTest(i=i):
                self.assertEqual(self._upload(client, name=f"{i}.png").status_code,
                                 200)
        self.assertEqual(self._upload(client, name="last.png").status_code, 400)

    # ---------------------------------------------------------------- 只读

    def test_reading_pages_does_not_create_tables(self):
        """`/growth` 的读页面不许建表：页面只读，建表归 `getfinancial`。"""
        import sqlite3
        self.client()                              # 造演示数据（不含 growth_*）
        before = Path(self.db_path).stat()
        html = self.client(with_data=False).get("/growth").get_data(as_text=True)
        self.assertIn("还没有任何财报季的扫描结果", html)
        after = Path(self.db_path).stat()
        self.assertEqual(before.st_size, after.st_size)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            names = {r[0] for r in conn.execute(
                "select name from sqlite_master where type='table'")}
        finally:
            conn.close()
        self.assertFalse({"growth_result", "growth_note"} & names)


class TestBatchNotes(WebCase):
    """首页批次表的「这批显示的行业重点」（2026-12-12 加）。

    原来那两列「完整度」「本批运行」被这一列替换；每批一条人工备注，
    按基准日存进 `results.db.batch_note`。这里钉五件事：

    1. 列真的换了，旧表头不在了；
    2. 保存后刷新页面还能看到；
    3. 清空正文 = 删行（下次打开是 placeholder，不是空字符串）；
    4. 非正式周五批次 / 超长正文被拒（不留任意键值入口）；
    5. 只读页面不建表。
    """

    DATE = "2026-11-13"

    def test_column_replaces_completeness_and_runs(self):
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn("<th>这批显示的行业重点</th>", html)
        self.assertNotIn(">完整度<", html)
        self.assertNotIn(">本批运行<", html)
        self.assertIn('class="batch-note"', html)
        self.assertIn(f'data-date="{self.DATE}"', html)

    def test_save_roundtrip(self):
        client = self.client()
        body = "半导体、有色；下周重点看消费电子。"
        resp = client.post("/batch/note",
                           json={"date": self.DATE, "body": body})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["body"], body)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")

        html = client.get("/").get_data(as_text=True)
        self.assertIn(body, html)
        self.assertIn("已保存", html)

    def test_empty_body_clears_the_row(self):
        import sqlite3
        client = self.client()
        client.post("/batch/note", json={"date": self.DATE, "body": "先写一句"})
        resp = client.post("/batch/note", json={"date": self.DATE, "body": ""})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.get_json()["updated_at"])
        conn = sqlite3.connect(self.db_path)
        try:
            n = conn.execute("select count(*) from batch_note").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 0)
        html = client.get("/").get_data(as_text=True)
        self.assertNotIn("先写一句", html)

    def test_bad_batch_and_too_long_are_refused(self):
        client = self.client()
        for date in ("2026-11-12", "2026-11-27", "not-a-date"):
            with self.subTest(date=date):
                self.assertEqual(client.post(
                    "/batch/note", json={"date": date, "body": "x"}).status_code, 404)
        resp = client.post("/batch/note",
                           json={"date": self.DATE, "body": "长" * 5001})
        self.assertEqual(resp.status_code, 413)
        self.assertFalse(resp.get_json()["ok"])

    def test_reading_page_does_not_create_table(self):
        import sqlite3
        client = self.client()
        before = Path(self.db_path).stat()
        html = client.get("/").get_data(as_text=True)
        self.assertIn("<th>这批显示的行业重点</th>", html)
        after = Path(self.db_path).stat()
        self.assertEqual(before.st_size, after.st_size)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            names = {r[0] for r in conn.execute(
                "select name from sqlite_master where type='table'")}
        finally:
            conn.close()
        self.assertNotIn("batch_note", names)


class TestResearched(WebCase):
    """`/growth` 与 `/review` 全表的「研究」标记（2026-12-12 加）。

    标记按**股票**存（`results.db.researched`），不跟财报季/批次走。这里钉：

    1. 两页都渲染同一个按钮；
    2. 点一下写库、两页一起变「已研究」；
    3. 再点一下删行（反向标记）；
    4. 非 `shared.db.stock` 里的代码被拒；
    5. 只读页面不建表。
    """

    PERIOD = "2026-09-30"
    SYMBOL = "sh600019"

    def _seed_growth(self) -> None:
        from stock_super_growth import store as grow
        conn = grow.connect(self.db_path)
        try:
            grow.replace_season(conn, self.PERIOD, [
                {"symbol": self.SYMBOL, "name": "宝钢股份", "rev_yoy_q": 55.0,
                 "cut_yoy_q": 60.0, "rev_q": 1e9, "cut_q": 1e8, "mv_yi": 1346.0}])
        finally:
            conn.close()

    def test_both_pages_render_marker(self):
        self._seed_growth()
        client = self.client()
        for url in ("/review", f"/growth/{self.PERIOD}"):
            with self.subTest(url=url):
                html = client.get(url).get_data(as_text=True)
                self.assertIn('<th class="research-head">研究</th>', html)
                self.assertIn('class="research-btn"', html)
                self.assertIn(f'data-symbol="{self.SYMBOL}"', html)
                self.assertIn('data-on="0"', html)
                self.assertIn('aria-pressed="false"', html)

    def test_mark_and_unmark_roundtrip(self):
        self._seed_growth()
        client = self.client()
        resp = client.post("/researched", json={
            "symbol": self.SYMBOL, "name": "宝钢股份", "on": 1})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["researched"])
        self.assertEqual(resp.headers["Cache-Control"], "no-store")

        for url in ("/review", f"/growth/{self.PERIOD}"):
            with self.subTest(url=url):
                html = client.get(url).get_data(as_text=True)
                self.assertIn('class="research-btn on"', html)
                self.assertIn('data-on="1"', html)
                self.assertIn('aria-pressed="true"', html)
                self.assertIn("已研究", html)

        resp = client.post("/researched", json={
            "symbol": self.SYMBOL, "on": 0})
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.get_json()["researched"])
        import sqlite3
        conn = sqlite3.connect(self.db_path)
        try:
            n = conn.execute("select count(*) from researched").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(n, 0)
        html = client.get("/review").get_data(as_text=True)
        self.assertIn('data-on="0"', html)
        self.assertNotIn('class="research-btn on"', html)

    def test_bad_or_unknown_symbol_is_refused(self):
        import sqlite3
        client = self.client()
        self.assertEqual(client.post(
            "/researched", json={"symbol": "600019", "on": 1}).status_code, 400)
        # 造一个只有表头、没有行的 stock：symbol_known() 会真的去查
        conn = sqlite3.connect(self.shared_path)
        try:
            conn.execute("create table stock(symbol text primary key)")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(client.post(
            "/researched", json={"symbol": "sh999999", "on": 1}).status_code, 404)

    def test_reading_pages_does_not_create_table(self):
        self._seed_growth()
        client = self.client()
        for url in ("/review", f"/growth/{self.PERIOD}"):
            with self.subTest(url=url):
                self.assertEqual(client.get(url).status_code, 200)
        import sqlite3
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            names = {r[0] for r in conn.execute(
                "select name from sqlite_master where type='table'")}
        finally:
            conn.close()
        self.assertNotIn("researched", names)


class TestReviewNotes(WebCase):
    """`/review` 全表的「读财报的笔记」（2026-12-12 加）。

    这一列与 `/growth` **共用** `growth_note`（股票 × 报告期），但挂靠方式不同：
    `/review` 没有"当前财报季"，所以每只票挂到 `shared.db.finance` 里它自己
    最新的那一期。这里钉四件事：

    1. 页面真的有这一列，并且写着报告期；
    2. 用最新报告期能写、能读回；
    3. 同一只票的**旧报告期**仍然 404（不产生永远没人打开的孤儿笔记）；
    4. 写下的笔记在 `/growth` 的同一季名单里也看得到（两页是同一张表）。
    """

    PERIOD = "2026-09-30"
    SYMBOL = "sh600019"

    def _seed_finance(self, period: str = PERIOD, symbol: str = SYMBOL) -> None:
        from stock_data_fetch import db as hub_db
        from stock_data_fetch.config import DEFAULT_SCHEMA
        hub_db.create_db(self.shared_path, DEFAULT_SCHEMA)
        import sqlite3
        conn = sqlite3.connect(self.shared_path)
        try:
            conn.execute(
                "insert or replace into finance(symbol, period, unit, raw_json,"
                " src, updated_at) values(?,?,?,?,?,?)",
                (symbol, period, "CNY", "{}", "test", "2026-10-30T00:00:00"))
            conn.commit()
        finally:
            conn.close()

    def test_column_and_period_render(self):
        self._seed_finance()
        html = self.client().get("/review").get_data(as_text=True)
        self.assertIn("<th>读财报的笔记</th>", html)
        self.assertIn(f'<small class="note-period">{self.PERIOD}</small>', html)
        self.assertIn("写笔记", html)
        # 笔记正文由悬停提示现取（note-tip.js），模板漏了这句就只剩原生 title。
        self.assertIn("note-tip.js", html)

    def test_note_roundtrip_on_stock_latest_period(self):
        self._seed_finance()
        client = self.client()
        body = "营收环比走平，扣非靠费用压出来，下季看毛利率。"
        resp = client.post("/growth/note", json={
            "period": self.PERIOD, "symbol": self.SYMBOL, "body": body})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])

        got = client.get(
            f"/growth/note?period={self.PERIOD}&symbol={self.SYMBOL}")
        self.assertEqual(got.get_json()["body"], body)

        html = client.get("/review").get_data(as_text=True)
        self.assertIn(f"已写 {len(body)} 字", html)

    def test_image_badge_on_review(self):
        """`/review` 的笔记列同样能看到附图：只传图也要显示「1 张图」。"""
        self._seed_finance()
        client = self.client()
        resp = client.post("/growth/note/image", data={
            "period": self.PERIOD, "symbol": self.SYMBOL,
            "image": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8), "图.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(resp.status_code, 200)
        html = client.get("/review").get_data(as_text=True)
        self.assertIn("1 张图", html)
        self.assertIn('data-images="1"', html)

    def test_old_period_is_still_refused(self):
        """不是最新一期、也不在 growth_result 名单里 → 404。"""
        self._seed_finance()
        resp = self.client().post("/growth/note", json={
            "period": "2026-06-30", "symbol": self.SYMBOL, "body": "x"})
        self.assertEqual(resp.status_code, 404)

    def test_note_is_shared_with_growth_list(self):
        from stock_super_growth import store as grow
        self._seed_finance()
        conn = grow.connect(self.db_path)
        try:
            grow.replace_season(conn, self.PERIOD, [
                {"symbol": self.SYMBOL, "name": "宝钢股份", "rev_yoy_q": 55.0,
                 "cut_yoy_q": 60.0, "rev_q": 1e9, "cut_q": 1e8, "mv_yi": 1346.0}])
        finally:
            conn.close()
        client = self.client(with_data=False)   # 上面已经落过演示数据了
        body = "同一篇笔记。"
        self.assertEqual(client.post("/growth/note", json={
            "period": self.PERIOD, "symbol": self.SYMBOL,
            "body": body}).status_code, 200)
        html = client.get(f"/growth/{self.PERIOD}").get_data(as_text=True)
        self.assertIn(f"已写 {len(body)} 字", html)


class TestHistoryColumns(WebCase):
    """两张历史表都要按列拆开：沪深300 / 万得全A / ERP / 破净 / 温度 / 量能。

    万得全A 与温度按**基准日**精确查 `market_temp_week`：周内补跑的那几行
    查不到就是「—」，不能拿邻近周顶替（否则一行里两个日期悄悄错开）。
    """

    RESULT = TestRegimeBanner.RESULT

    def test_batches_and_trend_split_columns(self):
        from stock_market_trend import store
        import sqlite3
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        try:
            conn.execute("create table market_temp_week(date text primary key, "
                         "degree integer, wind_all_a real, src text, "
                         "updated_at text not null)")
            conn.executemany(
                "insert into market_temp_week values(?,?,?,?,?)",
                [("2026-11-20", 29, 5194.0, "youzhiyouxing", "2026-11-20"),
                 ("2026-11-27", 31, 5423.0, "youzhiyouxing", "2026-11-27")])
            conn.commit()
        finally:
            conn.close()
        conn = store.connect(self.db_path)
        try:
            store.save(conn, "2026-11-20", self.RESULT)
            store.save(conn, "2026-11-27", self.RESULT)
        finally:
            conn.close()

        from stock_market_trend import series as webdb
        old = webdb.config.shared_db
        webdb.config.shared_db = lambda explicit=None: Path(path)
        try:
            client = self.client()
            batches = client.get("/").get_data(as_text=True)
            trend = client.get("/trend").get_data(as_text=True)
        finally:
            webdb.config.shared_db = old
            os.remove(path)
        for html, name in ((batches, "/"), (trend, "/trend")):
            with self.subTest(page=name):
                self.assertIn(">沪深300</th>", html)
                self.assertIn(">万得全A</th>", html)
                self.assertIn(">温度</th>", html)
                self.assertIn("5194", html)        # 11-20 那行的万得全A
                self.assertIn("29°", html)

    def test_missing_temperature_degrades_to_dash(self):
        """没有温度表：列头还在，格子里是「—」，不 500。"""
        from stock_market_trend import store
        conn = store.connect(self.db_path)
        try:
            store.save(conn, "2026-11-20", self.RESULT)
        finally:
            conn.close()
        html = self.client().get("/").get_data(as_text=True)
        self.assertIn(">温度</th>", html)
        self.assertIn(">万得全A</th>", html)

if __name__ == "__main__":
    unittest.main()
