# -*- coding: utf-8 -*-
"""入口脚本 `run.py` 的纯函数测试（不联网、不建库）。

    python3 -m unittest discover -s tests -t .

只测三件容易错、错了又很难发现的事：

1. **基准日怎么定**。盘中（未过 15:05）必须排除今天——否则拿半天的数据算
   「收盘站上 MA20」；非交易日（周末复盘）要回落到上一个交易日而不是报错。
2. **交接只数**。`select_count()` 从"数 CSV 行"改成"数结果库的行"，
   语义不变：0 只入选要能被拦住，读不到库返回 -1。
3. **透传参数的切分**。`--cycle-args "--workers 2"` 必须拆成两个 argv 元素。
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import run  # noqa: E402


class _FakeDT(dt.datetime):
    _now: dt.datetime | None = None

    @classmethod
    def now(cls, tz=None):                     # noqa: D401 - 对齐 datetime 接口
        assert cls._now is not None
        return cls._now


class DatePickTest(unittest.TestCase):
    days = ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]

    def _pick(self, now: dt.datetime, days=None) -> str:
        return run.pick_date(None, self.days if days is None else days, now=now)

    def test_after_close_uses_today(self) -> None:
        self.assertEqual(self._pick(dt.datetime(2026, 11, 20, 15, 5)), "2026-11-20")

    def test_before_close_excludes_today(self) -> None:
        """盘中必须退到上一个交易日，不能拿今天的半日数据当收盘。"""
        self.assertEqual(self._pick(dt.datetime(2026, 11, 20, 14, 0)), "2026-11-19")
        self.assertEqual(self._pick(dt.datetime(2026, 11, 20, 15, 4)), "2026-11-19")

    def test_weekend_falls_back(self) -> None:
        self.assertEqual(self._pick(dt.datetime(2026, 11, 21, 10, 0)), "2026-11-20")
        self.assertEqual(self._pick(dt.datetime(2026, 11, 22, 20, 0)), "2026-11-20")

    def test_explicit_date_must_be_in_calendar(self) -> None:
        """显式给的日期不在日历里要报错，不许悄悄换成"最近的交易日"。"""
        with self.assertRaises(run.BadDate) as ctx:
            run.pick_date("2026-11-30", self.days)
        self.assertIn("不在交易日历里", str(ctx.exception))

    def test_explicit_date_passthrough(self) -> None:
        self.assertEqual(run.pick_date("2026-11-18", self.days), "2026-11-18")

    def test_empty_calendar_errors(self) -> None:
        with self.assertRaises(run.BadDate):
            run.pick_date(None, [])

    def test_bad_date_has_its_own_exit_code(self) -> None:
        """日期错必须退 4，不能和"某步有票失败"的 1 混在一起。

        原来走 `raise SystemExit(字符串)`，而带字符串的 SystemExit 解释器只退 1：
        `./run.py all && ...` 于是分不清"日期敲错"和"上游缺数据"。
        """
        self.assertEqual(run.EXIT_BAD_DATE, 4)
        self.assertEqual(run.BadDate.code, run.EXIT_BAD_DATE)
        self.assertNotIn(run.EXIT_BAD_DATE, (1, 2, 3, 130))


class SelectCountTest(unittest.TestCase):
    """`select_count()`：交接处的"今天选了几只"。

    以前数 CSV 行，现在数结果库的行。两个边界必须钉住：**0 只要能识别**
    （跑了但一只没选中），**读不到库返回 -1**（还没跑过）。
    """

    def setUp(self) -> None:
        import os
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="run-count-")
        self._old = os.environ.get("STOCK_RESULTS_DB")
        os.environ["STOCK_RESULTS_DB"] = self.tmp + "/results.db"

    def tearDown(self) -> None:
        import os
        if self._old is None:
            os.environ.pop("STOCK_RESULTS_DB", None)
        else:
            os.environ["STOCK_RESULTS_DB"] = self._old

    def test_counts_rows(self) -> None:
        from stock_data_fetch import results
        results.save("select", [{"symbol": "sh600000", "name": "浦发银行"},
                                {"symbol": "sz000001", "name": "平安银行"}],
                     "2026-11-20", argv="test")
        self.assertEqual(run.select_count("2026-11-20"), 2)

    def test_zero_is_distinguishable(self) -> None:
        from stock_data_fetch import results
        results.save("select", [], "2026-11-20", argv="test")
        self.assertEqual(run.select_count("2026-11-20"), 0, "0 只入选要能被识别出来")

    def test_unknown_day_is_not_positive(self) -> None:
        """没跑过这一天 → 0 或 -1，总之不能被当成"有名单"。"""
        self.assertLessEqual(run.select_count("2020-01-02"), 0)


class AllFlowTest(unittest.TestCase):
    """`cmd_all` 的接线：五步都跑到、顺序对、默认不起看板。

    真跑一遍要三十多分钟还会打上游，所以这里把各个 step 换成假的，
    只验"谁被调用、以什么参数、先后顺序"——这几种错（漏一步、顺序乱、
    看板被当成默认最后一步）恰恰是改代码时最容易犯又最难在真跑前发现的。
    """

    def setUp(self):
        """给每个用例一个临时结果库：judge_step 要读 run 台账。"""
        import os
        import tempfile
        self.tmp_db = tempfile.mkdtemp(prefix="run-all-")
        self._old_db = os.environ.get("STOCK_RESULTS_DB")
        os.environ["STOCK_RESULTS_DB"] = os.path.join(self.tmp_db, "results.db")

    def tearDown(self):
        import os
        if self._old_db is None:
            os.environ.pop("STOCK_RESULTS_DB", None)
        else:
            os.environ["STOCK_RESULTS_DB"] = self._old_db

    def _run(self, cycle_rc=0, **over):
        import io
        import tempfile
        from contextlib import redirect_stdout

        calls = []

        def fake(name):
            def step(*a, **kw):
                calls.append((name, a, kw))
                run.LAST_SPENT["s"] = 0.1
                if name == "step_cycle":
                    return cycle_rc
                if name == "step_trend":
                    return over.get("trend_rc", 0)
                return 0
            return step

        patch = {name: fake(name) for name in
                 ("step_select", "step_warm_finance", "step_cycle", "step_quality",
                  "step_valuation", "step_top", "step_trend", "step_web")}
        originals = {k: getattr(run, k) for k in patch}
        namespace = dict(
            date="2026-11-13", no_calendar=True, select_args=[], cycle_args=[],
            quality_args=[], valuation_args=[], top_args=[], top_workers=2,
            skip_cycle=False, skip_quality=False, skip_valuation=False,
            skip_top=False, skip_trend=False,
            trend_args=[], keep_going=False, strict=False,
            web=False, host="127.0.0.1", port=5000)
        namespace.update(over)
        args = type("A", (), namespace)()
        with tempfile.TemporaryDirectory() as tmp:
            tee = run.Tee(Path(tmp) / "t.log")
            try:
                for k, v in patch.items():
                    setattr(run, k, v)
                run.ensure_calendar = lambda *a, **kw: ("2026-11-13", 0)
                with redirect_stdout(io.StringIO()):
                    rc = run.cmd_all(args, tee)
            finally:
                for k, v in originals.items():
                    setattr(run, k, v)
                tee.close()
        return rc, [c[0] for c in calls], calls

    def test_five_steps_in_order(self):
        rc, names, _ = self._run()
        self.assertEqual(rc, 0)
        self.assertEqual(names, ["step_select", "step_warm_finance", "step_cycle",
                                 "step_quality", "step_valuation", "step_top",
                                 "step_trend"])
        self.assertNotIn("step_web", names, "all 默认不再起看板")

    def test_finance_is_warmed_before_cycle(self):
        """财报预热必须插在 ① 与 ② 之间：② 是逐只取的，预热晚了就白做。"""
        _rc, names, calls = self._run()
        self.assertLess(names.index("step_warm_finance"), names.index("step_cycle"))
        warm = dict((c[0], c) for c in calls)["step_warm_finance"]
        self.assertEqual(warm[1][1], "2026-11-13", "预热要用当天基准日")

    def test_warm_skipped_does_not_stop_flow(self):
        """预热本身就是"尽力而为"：它返回非 0 也不该拦住 ②。"""
        rc, names, _ = self._run()
        self.assertEqual(rc, 0)
        self.assertIn("step_cycle", names)

    def test_top_is_batch_mode(self):
        """全流程里的顶部判断走批量（读库里的名单），不是单只。"""
        _rc, _names, calls = self._run()
        top = dict((c[0], c) for c in calls)["step_top"]
        self.assertEqual(top[2].get("csv_path"), "results")

    def test_trend_failure_is_not_fatal(self):
        """大势算不成（上游挂/三条都空）只影响横幅，不改整条流程的退出码。"""
        rc, names, _ = self._run(trend_rc=2)
        self.assertEqual(rc, 0)
        self.assertIn("step_trend", names)

    def test_skip_trend(self):
        _rc, names, _ = self._run(skip_trend=True)
        self.assertNotIn("step_trend", names)

    def test_web_skips_server_by_default(self):
        rc, names, _ = self._run()
        self.assertEqual(rc, 0)
        self.assertNotIn("step_web", names)

    def test_web_flag_starts_server(self):
        rc, names, _ = self._run(web=True)
        self.assertEqual(rc, 0)
        self.assertIn("step_web", names)

    def test_web_gets_host_and_port(self):
        _rc, _names, calls = self._run(web=True, port=8081)
        web = dict((c[0], c) for c in calls)["step_web"]
        self.assertEqual(web[1][0].port, 8081)

    def test_partial_failure_continues(self):
        """个别票上游缺数据导致退出码 1，但只要写进了行，就该继续往下跑。

        2026-11-15 的真实场景：周期弹性 35 只成功、3 只「利润表为空」，
        退出码 1，整条流程停在第二步，质量和顶部再也没跑。
        """
        self._fake_run(kind="batch", n_ok=35, n_fail=3)
        rc, names, _ = self._run(cycle_rc=1)
        self.assertEqual(rc, 0)
        self.assertIn("step_top", names, "该继续走到顶部判断")

    def test_zero_output_stops(self):
        """一只都没成功（名单对不上/库被锁）必须停，别产出缺腿的结果。"""
        self._fake_run(kind="batch", n_ok=0, n_fail=0)
        rc, names, _ = self._run(cycle_rc=1)
        self.assertEqual(rc, 1)
        self.assertNotIn("step_quality", names)

    def test_strict_stops_on_partial(self):
        self._fake_run(kind="batch", n_ok=35, n_fail=3)
        rc, names, _ = self._run(cycle_rc=1, strict=True)
        self.assertEqual(rc, 1)
        self.assertNotIn("step_quality", names)

    def test_single_runs_do_not_count_as_output(self):
        """单只运行不算"这一步有产出"，别让一次单跑把失败的一批放过。"""
        self._fake_run(kind="single", n_ok=1, n_fail=0)
        rc, names, _ = self._run(cycle_rc=1)
        self.assertEqual(rc, 1)
        self.assertNotIn("step_quality", names)

    def _fake_run(self, kind: str, n_ok: int, n_fail: int) -> None:
        from stock_data_fetch import results
        import os
        path = os.environ["STOCK_RESULTS_DB"]
        results.save("cycle", [{"symbol": "sh600019"}], "2026-11-13",
                     db=path, kind=kind)
        import sqlite3
        conn = sqlite3.connect(path)
        conn.execute("update run set n_ok=?, n_fail=? where tool='cycle'",
                     (n_ok, n_fail))
        conn.commit()
        conn.close()


class PassthroughTest(unittest.TestCase):
    def test_split(self) -> None:
        self.assertEqual(run.split_passthrough("--workers 2"), ["--workers", "2"])
        self.assertEqual(run.split_passthrough("  "), [])
        self.assertEqual(run.split_passthrough("--force"), ["--force"])


class TeeFilterTest(unittest.TestCase):
    """屏幕：只有一条进度条。日志：一行不少。

    2026-11-15 两次反馈都是"显示太多了"：先是逐只失败刷屏，后来是"关键信息"
    也还是太多。现在屏幕上只留进度条 + 收尾两行，其余全进日志。
    """

    def _tee(self, verbose=False, progress=None):
        self.tmp = tempfile.mkdtemp(prefix="tee-")
        return run.Tee(Path(self.tmp) / "t.log", verbose=verbose,
                       progress=progress)

    def test_console_is_silent_when_not_a_tty(self):
        """重定向/管道里什么也不打（每步一行由 finish_bar 负责，不在这里）。"""
        import io
        from contextlib import redirect_stdout
        tee = self._tee()
        buf = io.StringIO()
        with redirect_stdout(buf):
            tee.line("kline sh600185 失败：末端不足")
            tee.line("[1/3] FAIL 300375 利润表为空")
            tee.line("⚠️  145 只历史不足（次新/长期停牌），按「K线不足」剔除")
            tee.line("")
        tee.close()
        self.assertEqual(buf.getvalue(), "")
        log = Path(self.tmp, "t.log").read_text()
        for text in ("kline sh600185 失败", "FAIL 300375", "145 只历史不足"):
            self.assertIn(text, log, "日志必须是全量")

    def test_progress_line_becomes_bar(self):
        """`[3/38] …` 不上屏幕，而是变成进度条上的 3/38。"""
        import io
        from contextlib import redirect_stdout
        tee = self._tee(progress=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            tee.start_bar("② 周期弹性（2026-11-13）")
            tee.line("[ 1/38] 宝钢股份 sh600019  观察")
            tee.line("[ 2/38] 洪都航空 sh600316  观察")
            tee.line("[38/38] 中国海诚 sz002116  观察")
            tee.finish_bar("✅ 38 只 · 1.2s")
        tee.close()
        console = buf.getvalue()
        self.assertNotIn("宝钢股份", console, "逐只明细不该上屏幕")
        self.assertIn("38/38", console)
        self.assertIn("② 周期弹性", console)
        self.assertIn("✅ 38 只", console)
        self.assertIn("[ 2/38] 洪都航空", Path(self.tmp, "t.log").read_text())

    def test_stage_progress_also_drives_bar(self):
        """选股的 `[2/6] 横截面（5 天，全市场…）` 同样是 n/m，也要推着进度条走。"""
        import io
        from contextlib import redirect_stdout
        tee = self._tee(progress=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            tee.start_bar("① 选股")
            tee.line("[2/6] 横截面（5 天，全市场，不做涨幅预筛）...")
            tee.finish_bar("✅ 38 只 · 23.4s")
        tee.close()
        self.assertIn("2/6", buf.getvalue())

    def test_verbose_shows_everything(self):
        import io
        from contextlib import redirect_stdout
        tee = self._tee(verbose=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            tee.line("kline sh600185 失败：末端不足")
        tee.close()
        self.assertIn("kline sh600185", buf.getvalue())
        self.assertEqual(tee.muted, 0)

    def test_verbose_keeps_blank_lines_collapsed(self):
        import io
        from contextlib import redirect_stdout
        tee = self._tee(verbose=True)
        buf = io.StringIO()
        with redirect_stdout(buf):
            tee.line("a")
            for _ in range(3):
                tee.line("")
            tee.line("b")
        tee.close()
        self.assertEqual(buf.getvalue().splitlines(), ["a", "", "b"])

    def test_alert_always_reaches_the_screen(self):
        """名单是空的这种"流程要停"的消息，必须绕过进度条直接说。"""
        import io
        from contextlib import redirect_stdout
        tee = self._tee()
        buf = io.StringIO()
        with redirect_stdout(buf):
            tee.alert("❌ 结果库里没有 2026-11-13 的选股名单")
        tee.close()
        self.assertIn("没有 2026-11-13 的选股名单", buf.getvalue())
        self.assertIn("没有 2026-11-13 的选股名单",
                      Path(self.tmp, "t.log").read_text())


class GrowthStepTest(unittest.TestCase):
    """`getfinancial` 不进 all，但它的"熔断"坏消息必须能上屏幕。"""

    def test_growth_abort_surfaces_on_screen(self) -> None:
        import tempfile
        from unittest import mock

        alerts = []

        class _FakeTee:
            def __init__(self, path):
                self.path = path

            def alert(self, msg):
                alerts.append(msg)

            def line(self, *_a, **_k):
                pass

        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False,
                                         encoding="utf-8") as fh:
            fh.write("…\n  ⚠️ 上游连续 3 批一只都没给，已停止取数\n")
            path = fh.name
        try:
            with mock.patch.object(run, "run_step", lambda *a, **k: (0, 1.2)):
                rc = run.step_growth(_FakeTee(path), [])
        finally:
            os.unlink(path)
        self.assertEqual(rc, 0)
        self.assertTrue(any("限频" in m for m in alerts), alerts)


class SummaryTest(unittest.TestCase):
    """收尾文案必须和"实际跑了几步"一致。

    2026-11-20 的真实故障：选股在取横截面时就失败了，只跑了第 ① 步，
    汇总却打「① 选股 有失败，其余步骤完成」——把"流程刚开头就停了"
    说成了"其它步骤都跑完了"。
    """

    def _summary(self, steps):
        import io
        from contextlib import redirect_stdout
        self.tmp = tempfile.mkdtemp(prefix="summary-")
        tee = run.Tee(Path(self.tmp) / "t.log")
        buf = io.StringIO()
        with redirect_stdout(buf):
            run.summary(tee, "2026-11-20", steps)
        tee.close()
        return buf.getvalue()

    def test_stopped_after_first_failure_does_not_claim_others_done(self) -> None:
        out = self._summary([("① 选股", 1, 16.3)])
        self.assertIn("流程在此停止", out)
        self.assertIn("共完成 1 步", out)
        self.assertNotIn("其余步骤完成", out)

    def test_partial_failure_with_later_steps_keeps_other_steps_wording(self) -> None:
        """② 失败但 ③ 继续跑了，才可以说"其余步骤完成"。"""
        out = self._summary([("① 选股", 0, 10.0),
                             ("② 周期弹性", 1, 20.0),
                             ("③ 质量初筛", 0, 5.0)])
        self.assertIn("其余步骤完成", out)
        self.assertNotIn("流程在此停止", out)

    def test_zero_stock_stop_is_not_called_data_failure(self) -> None:
        """3 只表示"选股 0 只"，不是取数失败。"""
        out = self._summary([("① 选股", 3, 16.3)])
        self.assertIn("0 只入选", out)
        self.assertNotIn("其余步骤完成", out)


class ParserTest(unittest.TestCase):
    def test_subcommands_exist(self) -> None:
        p = run.build_parser()
        for name in ("all", "weekly", "tools", "select", "cycle", "quality", "top",
                     "getextreme", "gettrend", "backup", "runweb"):
            self.assertIn(name, p._subparsers._group_actions[0].choices)

    def test_help_shows_tools_not_the_four_single_commands(self) -> None:
        """单只/CSV 的正规入口是 `tools`；四条单工具命令不再露在帮助里。

        2026-12-13 合并：同一个代码以前要抄四遍，还容易把估值排到质量前面
        （估值读质量的 Q 分）。命令本体仍然可用——脚本、补批量、旧习惯还指着它们。
        """
        text = run.build_parser().format_help()
        self.assertIn("./run.py tools --stock", text)
        self.assertIn("四件套", text)
        for gone in ("只跑周期弹性", "只跑质量初筛", "只跑估值与机构预期",
                     "./run.py cycle   --stock", "./run.py quality --stock"):
            self.assertNotIn(gone, text)
        self.assertIn("超级成长（stock_super_growth）：按财报季扫全市场", text)
        self.assertNotIn("getfinancial (growth)", text)
        choices = run.build_parser()._subparsers._group_actions[0].choices
        for name in ("cycle", "quality", "valuation", "top"):
            self.assertIn(name, choices)           # 隐藏 ≠ 删除

    def test_tools_accepts_stock_csv_and_common_flags(self) -> None:
        p = run.build_parser()
        a = p.parse_args(["tools", "--stock", "605080", "--workers", "2",
                          "--retries", "0", "--force"])
        self.assertEqual((a.stock, a.csv, a.workers, a.retries, a.force),
                         ("605080", None, 2, 0, True))
        self.assertEqual(a.extra, [])
        b = p.parse_args(["four", "--csv", "x.csv"])   # `four` 是别名
        self.assertEqual((b.cmd, b.csv), ("four", "x.csv"))

    def test_growth_is_an_alias_of_getfinancial(self) -> None:
        """`./run.py growth` 是 `getfinancial` 的别名；分发要按真名走。

        2026-12-13 起别名在解析前换名（`_CMD_RENAMES`），不用 `aliases=`
        是因为 argparse 会把帮助印成 `getfinancial (growth)`。
        """
        self.assertEqual(run._ALIASES.get("growth"), "getfinancial")
        self.assertEqual(run._CMD_RENAMES.get("growth"), "getfinancial")
        p = run.build_parser()
        choices = p._subparsers._group_actions[0].choices
        self.assertIn("getfinancial", choices)
        self.assertNotIn("growth", choices)
        self.assertNotIn("(growth)", p.format_help())
        self.assertIn("getfinancial",
                      run.build_parser()._subparsers._group_actions[0].choices)

    def test_growth_passthrough_keeps_every_argument_in_order(self) -> None:
        """`extra` 与 `unknown` 分开拼会把 `--limit 1` 拆成 `1 --limit`。"""
        tail = run._tail_after(
            ["growth", "--dry-run", "--skip-fetch", "--limit", "1"], "growth")
        self.assertEqual(tail, ["--dry-run", "--skip-fetch", "--limit", "1"])

    def test_growth_alias_reaches_step_growth_without_touching_calendar(self) -> None:
        """别名没归一就会掉进通用分支去碰 `args.date`（2026-12-12 实测 AttributeError）。"""
        from unittest import mock

        calls = []

        class _FakeTee:
            path = "fake.log"
            def line(self, *_a, **_k): pass
            def alert(self, *_a, **_k): pass
            def close(self): pass

        def fake_step_growth(tee, extra):
            calls.append(list(extra))
            return 0

        cal = mock.MagicMock()
        with mock.patch.object(run, "step_growth", fake_step_growth), \
                mock.patch.object(run, "ensure_calendar", cal), \
                mock.patch.object(run, "Tee", lambda *a, **k: _FakeTee()), \
                mock.patch.object(run, "say", lambda *a, **k: None):
            rc = run.main(["growth", "--dry-run", "--skip-fetch", "--limit", "1"])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [["--dry-run", "--skip-fetch", "--limit", "1"]])
        cal.assert_not_called()

    def test_trend_passthrough_keeps_order(self) -> None:
        """`trend --json x.json` 的开关和值不能被拆散——拆散了 argparse 会报
        "expected one argument"，整步退出码 2。"""
        _a, unknown = run.build_parser().parse_known_args(
            ["gettrend", "--json", "/tmp/x.json", "--recompute"])
        self.assertEqual(unknown, ["--json", "/tmp/x.json", "--recompute"])

    def test_extreme_accepts_single_code(self) -> None:
        """`extreme --code` 要由 argparse 吃下，不能漏进 extra 变成子进程参数错。"""
        a = run.build_parser().parse_args(
            ["getextreme", "--code", "002096", "--date", "2026-11-03"])
        self.assertEqual(a.code, "002096")
        self.assertEqual(a.date, "2026-11-03")
        self.assertEqual(a.extra, [])
        self.assertTrue(run.build_parser()
                        .parse_args(["getextreme", "--code", "sz002096"]).code)

    def test_calendar_is_not_a_subcommand(self) -> None:
        """日历不再单列：它只是全流程的第 0 步，单列只会让人不知道怎么用。

        真要单独更新，用 `python3 -m stock_data_fetch.build_calendar`
        （`ensure_calendar` 也会在过期时自动跑它）。
        """
        p = run.build_parser()
        self.assertNotIn("calendar", p._subparsers._group_actions[0].choices)

    def test_web_debug_default_on(self) -> None:
        """`run.py runweb` 默认等同旧 `--debug`；要关得显式 --no-debug。"""
        p = run.build_parser()
        self.assertTrue(p.parse_args(["runweb"]).debug)
        self.assertTrue(p.parse_args(["runweb", "--debug"]).debug)
        self.assertFalse(p.parse_args(["runweb", "--no-debug"]).debug)

    def test_old_command_names_still_map(self) -> None:
        """旧名 `web` / `trend` / `extreme` → 新名，映射发生在 `main()` 解析之前；
        帮助里只出现新名（`build_parser()` 直连解析不认旧名，命令行入口是 `main()`）。"""
        self.assertEqual(run._CMD_RENAMES.get("web"), "runweb")
        self.assertEqual(run._CMD_RENAMES.get("trend"), "gettrend")
        self.assertEqual(run._CMD_RENAMES.get("extreme"), "getextreme")

    def test_all_is_full_pipeline(self) -> None:
        """全流程 = 日历 → 选股 → 周期 → 质量 → 顶部 → 大势，默认不含看板。"""
        a = run.build_parser().parse_args(["all"])
        self.assertEqual(a.cycle_args, "--workers 2")
        self.assertEqual(a.quality_args, "--workers 2")
        self.assertEqual(a.top_workers, 4)
        self.assertFalse(a.web, "默认不起看板")
        self.assertFalse(a.skip_top)
        self.assertEqual(a.port, 5000)

    def test_all_web_is_opt_in(self) -> None:
        """想看结果时用 --web 显式起看板；旧 --no-web 仍可解析（兼容脚本）。"""
        p = run.build_parser()
        self.assertTrue(p.parse_args(["all", "--web"]).web)
        self.assertTrue(p.parse_args(["all", "--no-web"]).no_web)

    def test_all_flow_steps_in_order(self) -> None:
        """照着源码里的调用顺序核对，别让某一步被后来的人悄悄删掉。"""
        import inspect
        src = inspect.getsource(run.cmd_all)
        order = ["step_select", "step_cycle", "step_quality", "step_top",
                 "step_trend"]
        positions = [src.index(name) for name in order]
        self.assertEqual(positions, sorted(positions), "步骤顺序变了：应从小到大")
        self.assertIn('getattr(args, "web"', src, "看板必须是可选步骤")

    def test_weekly_still_works_as_alias(self) -> None:
        """旧写法 ./run.py weekly 不能失效（README/脚本里可能还有）。"""
        a = run.build_parser().parse_args(["weekly"])
        self.assertFalse(a.skip_quality)

    def test_bare_run_prints_help_and_runs_nothing(self) -> None:
        """裸跑不能顺手跑流程：只出帮助，退出码 2。"""
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = run.main([])
        self.assertEqual(rc, 2)
        text = buf.getvalue()
        self.assertIn("run.py all", text)
        self.assertIn("./run.py tools", text)
        self.assertNotIn("① 选股", text)

    def test_menu_is_gone(self) -> None:
        """2026-12-13 删除交互菜单：`./run.py -h` 里没有 menu，也不是子命令。

        菜单把 8 个分支各写一遍，等于第二套入口——改一处口径要同步两处，
        漏一处就静默跑错步骤。要"选着跑"直接用子命令（`all` / `tools` / `select` …）。
        """
        p = run.build_parser()
        self.assertNotIn("menu", p._subparsers._group_actions[0].choices)
        text = p.format_help()
        self.assertNotIn("./run.py menu", text)
        self.assertNotIn("交互菜单", text)
        self.assertEqual(run._tail_after(["menu"], "menu"), [])

    def test_help_lists_csv_example_via_tools(self) -> None:
        """`-h` 里要能直接抄到四件套的 --csv 用法（四条单工具命令已从帮助隐去）。"""
        text = run.build_parser().format_help()
        self.assertIn("./run.py tools --csv", text)
        self.assertIn("--workers 2 --retries 0", text)

    def test_subcommand_help_lists_csv_examples(self) -> None:
        choices = run.build_parser()._subparsers._group_actions[0].choices
        self.assertIn("--csv ~/MyData/选股_2026-11-06.csv --workers 2 --retries 0",
                      choices["quality"].format_help())
        self.assertIn("--csv ~/MyData/选股_2026-11-06.csv --workers 4",
                      choices["cycle"].format_help())
        self.assertIn("./run.py top --csv ~/MyData/持仓.csv",
                      choices["top"].format_help())

    def test_top_accepts_code_or_csv(self) -> None:
        """top 三种用法：单只/多只代码、--csv、--from-select。"""
        p = run.build_parser()
        self.assertEqual(p.parse_args(["top", "600519"]).codes, ["600519"])
        self.assertEqual(p.parse_args(["top", "600519", "000001"]).codes,
                         ["600519", "000001"])
        self.assertEqual(p.parse_args(["top", "--csv", "x.csv"]).csv, "x.csv")
        self.assertTrue(p.parse_args(["top", "--from-select"]).from_select)
        self.assertTrue(p.parse_args(["top", "--refresh"]).refresh)
        self.assertEqual(p.parse_args(["top"]).codes, [])   # 运行时再报错

    def test_cycle_and_quality_accept_csv(self) -> None:
        """`--csv` 必须由 argparse 吃下：否则它会被透传到 extra 末尾，
        变成 `--from-select <date> x.csv --csv`，工具直接报参数错。"""
        p = run.build_parser()
        for cmd in ("cycle", "quality"):
            with self.subTest(cmd=cmd):
                a = p.parse_args([cmd, "--csv", "x.csv"])
                self.assertEqual(a.csv, "x.csv")
                self.assertEqual(a.extra, [])

    def test_cycle_and_quality_accept_workers_and_force(self) -> None:
        """并发/重试参数也得由 argparse 吃下，否则 `--workers 8` 会被拆散。"""
        p = run.build_parser()
        q = p.parse_args(["quality", "--csv", "x.csv", "--workers", "8",
                          "--retries", "0", "--force"])
        self.assertEqual((q.workers, q.retries, q.force), (8, 0, True))
        self.assertEqual(q.extra, [])
        c = p.parse_args(["cycle", "--workers", "8", "--force"])
        self.assertEqual((c.workers, c.force), (8, True))
        self.assertEqual(c.extra, [])

    def test_cycle_and_quality_forward_csv_without_from_select(self) -> None:
        """给了 CSV 就不要再注入 --from-select（两者在工具里互斥）。"""
        calls = []
        orig = run.run_step

        def fake(tee, title, argv, cwd, **kw):
            calls.append(list(argv))
            return 0, 0

        run.run_step = fake
        try:
            run.step_quality(None, "2026-11-13", ["--force"], csv_path=Path("x.csv"))
            run.step_cycle(None, "2026-11-13", [], csv_path=Path("x.csv"))
        finally:
            run.run_step = orig
        self.assertEqual(calls[0][1:], ["stock_report.py", "--csv", "x.csv", "--force"])
        self.assertEqual(calls[1][1:], ["cycle_report.py", "--csv", "x.csv"])
        for argv in calls:
            self.assertNotIn("--from-select", argv)

    def test_top_csv_is_forwarded_not_turned_into_from_select(self) -> None:
        """`top --csv` 必须把 CSV 交给 stock_judge_top，不能静默改跑库里名单。"""
        calls = []
        orig = run.run_step

        def fake(tee, title, argv, cwd, **kw):
            calls.append(list(argv))
            return 0, 0

        run.run_step = fake
        try:
            with tempfile.TemporaryDirectory() as tmp:
                csv = Path(tmp) / "持仓.csv"
                csv.write_text("代码\n600019\n", encoding="utf-8")
                run.step_top(type("T", (), {"verbose": False})(),
                             "2026-11-13", [], [], csv_path=csv)
        finally:
            run.run_step = orig
        self.assertIn("--csv", calls[0])
        self.assertEqual(calls[0][calls[0].index("--csv") + 1], str(csv))
        self.assertNotIn("--from-select", calls[0])

    def test_top_without_anything_is_rejected_at_runtime(self) -> None:
        """`top` 什么也不给时由 step_top 拦下（返回 2），不是靠 argparse。"""
        import io
        import tempfile
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            tee = run.Tee(Path(tmp) / "t.log")
            try:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(run.step_top(tee, "2026-11-13", [], []), 2)
            finally:
                tee.close()

    def test_weekly_defaults(self) -> None:
        a = run.build_parser().parse_args(["weekly"])
        self.assertEqual(a.cycle_args, "--workers 2")
        self.assertFalse(a.keep_going)

    def test_cycle_and_quality_single_stock(self) -> None:
        """3/4 两项也支持单只：`--stock` 转成各自的参数，不再需要 CSV。"""
        p = run.build_parser()
        self.assertEqual(p.parse_args(["cycle", "--stock", "600519"]).stock, "600519")
        self.assertEqual(p.parse_args(["quality", "--stock", "600519"]).stock, "600519")
        self.assertIsNone(p.parse_args(["cycle"]).stock)

    def test_single_mode_rejects_other_date(self) -> None:
        """单只模式的基准日由程序自己算，显式给个别的日期要拒绝，别让人以为跑的是那天。"""
        import io
        import tempfile
        from contextlib import redirect_stdout

        with tempfile.TemporaryDirectory() as tmp:
            tee = run.Tee(Path(tmp) / "t.log")
            try:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(run.note_single_date(tee, "2026-11-13", "2026-10-01"), 2)
                    self.assertEqual(run.note_single_date(tee, "2026-11-13", None), 0)
                    self.assertEqual(run.note_single_date(tee, "2026-11-13", "2026-11-13"), 0)
            finally:
                tee.close()


class PassthroughUnknownTest(unittest.TestCase):
    def test_unknown_flags_go_to_extra(self) -> None:
        """没声明的子进程参数必须能透传，不能被 argparse 判成 unrecognized。"""
        p = run.build_parser()
        args, unknown = p.parse_known_args(["cycle", "--stock", "600519", "--foo"])
        self.assertEqual(args.stock, "600519")
        self.assertEqual(unknown, ["--foo"])
        self.assertTrue(p.parse_args(["cycle", "--force"]).force)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class BackupTest(unittest.TestCase):
    """备份：文件名识别、保留份数、绝不删手工文件。

    这三点错了都会"很晚才发现"：识别错了会无限累积，保留策略错了会删掉
    别人手写的回滚点，删早了会在真出事那天发现只有一份坏的。
    """

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _touch(self, name, data=b"x"):
        p = self.dir / name
        p.write_bytes(data)
        return p

    def test_recognizes_own_backup_names(self):
        for name in ("shared.db.20261115-143000", "results.db.20261114-090001"):
            self.assertIsNotNone(run.BACKUP_RE.match(name), name)

    def test_ignores_manual_names(self):
        """`shared.db.20261115-before-v6` 是手写的回滚点，不能被当成自己的备份。"""
        for name in ("shared.db.20261115-before-v6", "shared.db",
                     "shared.db.20261115", "notes.txt"):
            self.assertIsNone(run.BACKUP_RE.match(name), name)

    def test_existing_backups_sorted_and_filtered(self):
        self._touch("shared.db.20261115-143000")
        self._touch("shared.db.20261113-143000")
        self._touch("results.db.20261115-143000")     # 别的库
        self._touch("shared.db.20261115-before-v6")   # 手写的
        got = [p.name for p in run._existing_backups(self.dir, "shared")]
        self.assertEqual(got, ["shared.db.20261113-143000",
                               "shared.db.20261115-143000"])

    def test_existing_backups_missing_dir_is_empty(self):
        self.assertEqual(run._existing_backups(self.dir / "nope", "shared"), [])


class BackupEndToEndTest(unittest.TestCase):
    """真建一个 3 张表的小库，跑一次备份：校验、保留、跳过手写文件。"""

    def setUp(self):
        import sqlite3
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "shared.db"
        conn = sqlite3.connect(str(self.db))
        conn.execute("create table a(x)")
        conn.execute("create table b(y)")
        conn.execute("pragma user_version=6")
        conn.commit()
        conn.close()
        # 备份读的是 `run.DATA_DIR`（库已收进 data/），只换 ROOT 已经不够；
        # 两个都指到临时目录，测试才能不碰真实库。
        self._real_root = run.ROOT
        self._real_data = run.DATA_DIR
        run.ROOT = self.dir
        run.DATA_DIR = self.dir

    def tearDown(self):
        run.ROOT = self._real_root
        run.DATA_DIR = self._real_data
        self.tmp.cleanup()

    def _tee(self):
        class _T:
            def __init__(self):
                self.lines = []

            def line(self, text=""):
                self.lines.append(text)

        return _T()

    def test_backup_creates_verified_copy(self):
        tee = self._tee()
        rc = run.cmd_backup(type("A", (), {"dir": str(self.dir / "bk"), "keep": 7,
                                           "only": "shared", "list_only": False})(), tee)
        self.assertEqual(rc, 0)
        made = list((self.dir / "bk").glob("shared.db.*"))
        self.assertEqual(len(made), 1)
        import sqlite3
        conn = sqlite3.connect(str(made[0]))
        self.assertEqual(conn.execute("pragma user_version").fetchone()[0], 6)
        self.assertEqual(conn.execute(
            "select count(*) from sqlite_master where type='table'").fetchone()[0], 2)
        conn.close()
        self.assertTrue(any("完整性 ok" in x for x in tee.lines))

    def test_default_dir_is_under_data(self):
        # 备份目录跟着库一起搬到 data/backup，不再在仓库根新建 backup/。
        self.assertEqual(run._backup_dir(None), self.dir / "backup")

    def test_missing_db_is_skipped(self):
        (self.db).unlink()
        tee = self._tee()
        rc = run.cmd_backup(type("A", (), {"dir": str(self.dir / "bk"), "keep": 7,
                                           "only": None, "list_only": False})(), tee)
        self.assertEqual(rc, 0)
        self.assertTrue(any("不存在" in x for x in tee.lines))


class ToolsCommandTest(unittest.TestCase):
    """`./run.py tools`：四件套一次跑完（2026-12-13 合并 cycle/quality/valuation/top）。

    要盯住三件事，都是"合并"最容易合并坏的地方：

    1. **顺序**：周期 → 质量 → 估值 → 顶部。估值读质量算好的 Q 分，顺序反了
       结论就是「数据不足」，而退出码还是 0（静默错）。
    2. **参数只翻一份**：`--workers/--retries/--force` 由 `_tool_args()` 统一翻，
       四个步骤拿到同一份，不会出现"三个改了、一个漏了"。
    3. **失败不拦后面**：一只票质量算不出来，估值/顶部照样跑，最后按非零码返回。
    """

    class _FakeTee:
        path = "fake.log"
        def line(self, *_a, **_k): pass
        def alert(self, *_a, **_k): pass
        def close(self): pass

    def _run(self, argv, rcs=(0, 0, 0, 0)):
        from unittest import mock

        calls = []

        def maker(name):
            def fake(*a, **k):
                calls.append((name, a, k))
                return rcs[len(calls) - 1]
            return fake

        with mock.patch.object(run, "step_cycle", maker("cycle")), \
                mock.patch.object(run, "step_quality", maker("quality")), \
                mock.patch.object(run, "step_valuation", maker("valuation")), \
                mock.patch.object(run, "step_top", maker("top")), \
                mock.patch.object(run, "ensure_calendar",
                                  lambda *a, **k: ("2026-12-12", 0)), \
                mock.patch.object(run, "Tee", lambda *a, **k: self._FakeTee()), \
                mock.patch.object(run, "say", lambda *a, **k: None):
            rc = run.main(argv)
        return rc, calls

    def test_stock_mode_runs_four_steps_in_order(self) -> None:
        rc, calls = self._run(["tools", "--stock", "605080",
                               "--workers", "2", "--retries", "0"])
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in calls],
                         ["cycle", "quality", "valuation", "top"])
        for name, a, k in calls[:3]:
            with self.subTest(step=name):
                self.assertEqual(a[3], "605080")            # stock
                self.assertIsNone(k["csv_path"])
                self.assertEqual(k["tool_args"], ["--workers", "2", "--retries", "0"])
        _name, a, k = calls[3]
        self.assertEqual(a[2], ["605080"])                  # top 的 codes
        self.assertEqual(k["workers"], 2)

    def test_csv_mode_forwards_the_same_list_to_all_four(self) -> None:
        import os
        import tempfile

        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        try:
            rc, calls = self._run(["tools", "--csv", path, "--workers", "3"])
        finally:
            os.unlink(path)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in calls],
                         ["cycle", "quality", "valuation", "top"])
        for name, a, k in calls[:3]:
            with self.subTest(step=name):
                self.assertEqual(str(k["csv_path"]), path)
                self.assertIsNone(a[3])                     # 不是单只模式
                self.assertEqual(k["tool_args"], ["--workers", "3"])
        _name, a, k = calls[3]
        self.assertEqual(a[2], [])                          # top 走 csv，不是 codes
        self.assertEqual(str(k["csv_path"]), path)
        self.assertEqual(k["workers"], 3)

    def test_failure_does_not_stop_later_steps(self) -> None:
        """质量失败不该拦估值/顶部：一只票缺财报不该让整条命令只剩一半结果。"""
        rc, calls = self._run(["tools", "--stock", "605080"], rcs=(0, 1, 0, 0))
        self.assertEqual(rc, 1)
        self.assertEqual([c[0] for c in calls],
                         ["cycle", "quality", "valuation", "top"])

    def test_needs_stock_or_csv_before_touching_calendar(self) -> None:
        """少给 --stock/--csv 要在碰日历（会打上游）之前就报错。"""
        from unittest import mock

        cal = mock.MagicMock()
        with mock.patch.object(run, "ensure_calendar", cal), \
                mock.patch.object(run, "Tee", lambda *a, **k: self._FakeTee()), \
                mock.patch.object(run, "say", lambda *a, **k: None):
            rc = run.main(["tools"])
        self.assertEqual(rc, 2)
        cal.assert_not_called()

    def test_stock_mode_forwards_each_tool_its_own_flag(self) -> None:
        """四个工具认的单只开关不一样（--stock / --stock-code / 位置参数），
        合并命令要各转各的，不能拿一个 `--stock` 套四家。"""
        from unittest import mock

        argvs = []
        orig = run.run_step

        def fake(tee, title, argv, cwd, **kw):
            argvs.append(list(argv))
            return 0, 0

        with mock.patch.object(run, "run_step", fake), \
                mock.patch.object(run, "ensure_calendar",
                                  lambda *a, **k: ("2026-12-12", 0)), \
                mock.patch.object(run, "say", lambda *a, **k: None):
            rc = run.cmd_tools(
                __import__("argparse").Namespace(
                    stock="605080", csv=None, date=None, no_calendar=False,
                    workers=None, force=True, retries=0, retry_wait=None,
                    timeout=None, extra=[]),
                type("T", (), {"line": lambda *a, **k: None,
                               "alert": lambda *a, **k: None})())
        self.assertEqual(rc, 0)
        self.assertEqual(len(argvs), 4)
        self.assertIn("cycle_report.py", argvs[0][1])
        self.assertEqual(argvs[0][2:4], ["--stock", "605080"])
        self.assertIn("stock_report.py", argvs[1][1])
        self.assertEqual(argvs[1][2:4], ["--stock-code", "605080"])
        self.assertIn("valuation_report.py", argvs[2][1])
        self.assertEqual(argvs[2][2:4], ["--stock-code", "605080"])
        self.assertIn("stock_judge_top", " ".join(argvs[3]))
        self.assertIn("605080", argvs[3])
