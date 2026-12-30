"""CLI：`python -m stock_super_growth`（`run.py getfinancial` 调的就是它）。

一轮的动作是固定的四步，顺序不能换：

    ① 圈池子（shared.db.stock + 最新一日 price 的行情名）
    ② 拉财报（数据层 warm_market，只取最近 6 期）
    ③ 判定（screen，复用 review 的解析口径）
    ④ 落库（results.db 的 growth_result）

**② 失败不拦 ③**：库里已经有的财报照样能判出这一季的名单，只是缺的票落到
「未核实」。把"上游抽风"升级成"整轮不出名单"是净损失——这跟 `run.py all`
里各步 `--keep-going` 的取舍一致。

2026-12-12 起不再下载财报 PDF：这一步只出名单，页面只读名单、写笔记。
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import time
from pathlib import Path

from stock_data_fetch import cninfo
from stock_data_fetch import db as hub_db
from stock_data_fetch import finance as fin
from stock_data_fetch.clock import market_today_iso
from stock_review_assess import load as review_load

from . import backup, config, pool, screen, store

__all__ = ["main", "parse_period"]

RETRY_PAUSE = 20.0
"""第二轮补取前等多久（秒）。上游降级是成批出现的，隔二十秒往往就恢复。"""

_QUARTER_END = {"1": "03-31", "2": "06-30", "3": "09-30", "4": "12-31"}
_QUARTER_ENDS = ("03-31", "06-30", "09-30", "12-31")
_KIND_LABEL = {"03-31": "一季报", "06-30": "半年报",
               "09-30": "三季报", "12-31": "年报"}

SOURCE_LABEL = {
    "auto": "自动（腾讯自选股优先，缺的用东财 F10 补）",
    "westock": "只用数据层（腾讯自选股）",
    "eastmoney": "只用备用源（东财 F10 主要指标）",
    "none": "不联网（只读库里已有的）",
}
"""`--source` 的四档，打印给人看。写成"腾讯/东财"而不是 `westock/eastmoney`：
用户眼里的源是**数据商**，不是我们内部给适配器起的文件名。"""


def _label_of(period: str) -> str:
    """`2026-09-30` → `2026年三季报`。与页面 `_season_label()` 同一句，别两处各拼一套。"""
    return f"{str(period)[:4]}年{_KIND_LABEL[str(period)[5:10]]}"


#: 每个报告期的法定披露窗口：((开始月, 日开始日), (截止月, 截止日))。
#: 年报跨年（报告期 2026-12-31 的窗口是 2027-01-01..2027-04-30），其余同一年。
#: 年报和一季报的截止日同为 4-30，所以这两个窗口在 4 月**重叠**——这正是
#: `_periods_for_run()` 要在 4 月同时跑两季的原因。
_PERIOD_WINDOW = {
    "03-31": ((4, 1), (4, 30)),
    "06-30": ((7, 1), (8, 31)),
    "09-30": ((10, 1), (10, 31)),
    "12-31": ((1, 1), (4, 30)),
}


def _window_of(period: str) -> tuple[dt.date, dt.date]:
    """`2026-12-31` → `(2027-01-01, 2027-04-30)`；`2026-09-30` → 同年的 10-01..10-31。"""
    year = int(period[:4])
    (sm, sd), (em, ed) = _PERIOD_WINDOW[period[5:]]
    shift = 1 if period[5:] == "12-31" else 0
    return (dt.date(year + shift, sm, sd), dt.date(year + shift, em, ed))


def _active_periods(today: str) -> list[str]:
    """今天落在披露窗口里的报告期，新→旧。

    4 月会同时返回一季报和上年年报（两个窗口都到 4-30）；其余月份最多一个。
    窗口外（5-6 月、9 月、11-12 月）返回空，由调用方退回“最近已结束的报告期”。
    """
    d = dt.date.fromisoformat(str(today))
    out = []
    for year in (d.year - 1, d.year):
        for tail in _QUARTER_ENDS:
            p = f"{year}-{tail}"
            start, deadline = _window_of(p)
            if start <= d <= deadline:
                out.append(p)
    return sorted(out, reverse=True)


def _periods_for_run(text: str | None, *, today: str) -> list[str]:
    """本次 `getfinancial` 要更新的报告期（新→旧）。

    显式 `--period` 只更新那一季；不传时：
    - 落在披露窗口里 → 窗口里所有季（4 月就是“一季报 + 上年年报”）；
    - 窗口外 → 最近一个已经结束的报告期（保持原来的默认行为）。
    """
    if text:
        return [parse_period(text, today=today)]
    return _active_periods(today) or [parse_period(None, today=today)]


def _current_period(today: str) -> str:
    """最近一个**已经走完**的报告期（报告期末严格早于今天）。

    与数据层的 `latest_report_period()` 刻意不同：后者等法定披露截止日
    （例如三季报要等 10-31 之后才认），这里从 10-01 起就认 `2026-09-30`。
    超级成长要在披露期内一轮轮增量补新披露的票，不能等所有公司都交完。
    """
    d = dt.date.fromisoformat(str(today))
    ends = [f"{year}-{tail}" for year in (d.year - 1, d.year)
            for tail in _QUARTER_ENDS]
    return max(p for p in ends if dt.date.fromisoformat(p) < d)


def parse_period(text: str | None, *, today: str | None = None) -> str:
    """`--period` 的三种写法 → `YYYY-MM-DD`。

    `2026-09-30` / `2026Q3` / `2026q3`。给简写是因为"第三季度"这个词在脑子里
    是 Q3，不是 `09-30`；不给简写就会有人手敲一个 `2026-9-30`（不是合法 ISO 日期，
    而 `fromisoformat` 在 3.11+ 才勉强认），然后在库里搜不到那一期。

    不传 `--period` 时取**当前财报季**（最近已结束的报告期），不等法定披露
    截止日——披露期内每轮增量取新财报，正是本命令的用法。

    注意：主流程不直接只用这一个报告期。4 月年报与一季报窗口重叠，
    `_periods_for_run()` 会返回两季并一次更新；这里只负责单期解析/兜底。
    """
    if not text:
        return _current_period(str(today or market_today_iso()))
    s = str(text).strip()
    if len(s) == 6 and s[:4].isdigit() and s[4] in "Qq" and s[5] in _QUARTER_END:
        return f"{s[:4]}-{_QUARTER_END[s[5]]}"
    try:
        d = dt.date.fromisoformat(s)
    except ValueError:
        raise ValueError(f"看不懂的报告期：{text!r}（要 2026-09-30 或 2026Q3）") from None
    if f"{d.month:02d}-{d.day:02d}" not in ("03-31", "06-30", "09-30", "12-31"):
        raise ValueError(f"{s} 不是季末：报告期只能是 03-31 / 06-30 / 09-30 / 12-31")
    return d.isoformat()


def _say(msg: str = "") -> None:
    print(msg, flush=True)


def _read_shared(path):
    """只读开 `shared.db`；打不开 → `None`（CLI 会报一句然后退出，不抛栈）。"""
    try:
        return hub_db.connect(path, readonly=True)
    except Exception:                       # noqa: BLE001 - 打不开就当没库
        return None


def _pool_rows(conn, official_names: dict[str, str] | None = None) -> tuple[list[dict], str | None]:
    """`(池子行, price 快照日)`。行情名与市值来自最新一天的 `price`；
    `list_date` 来自 `stock`，交给 `screen.listing_gate()` 判上市年限。

    `official_names` 是巨潮清单的 `{6位代码: 简称}`，**它带 ST 前缀**，而库里
    所有名称来源都把前缀剥掉了（`stock.name` / `price.name` / `scan.name`，
    2026-12-11 核实 5031 只里带 `ST` 的 0 只）。所以 `quote_name` 优先用巨潮的，
    拿不到才退回行情名——退回去的那一刻，ST 过滤就只剩库里那个不带标记的名字。
    """
    day_row = conn.execute(
        "select date from price group by date having count(*) > 1000"
        " order by date desc limit 1").fetchone()
    if day_row is None:                     # 老库 / 某天只写了一只（盘中补单只留下的）
        day_row = conn.execute("select max(date) from price").fetchone()
    day = day_row[0] if day_row and day_row[0] else None
    sql = ("select s.symbol, s.name, s.industry, s.is_financial, s.list_date,"
           "       {p_name} as price_name, {p_mv} as total_mv, {p_close} as close"
           "  from stock s")
    if day:
        sql += " left join price p on p.symbol = s.symbol and p.date = ?"
        sql = sql.format(p_name="p.name", p_mv="p.total_mv", p_close="p.close")
        rows = conn.execute(sql, (day,)).fetchall()
    else:
        sql = sql.format(p_name="null", p_mv="null", p_close="null")
        rows = conn.execute(sql).fetchall()
    out = [dict(r) for r in rows]
    names = official_names or {}
    for r in out:
        code = str(r["symbol"])[2:] if str(r["symbol"])[:2] in ("sh", "sz", "bj") else str(r["symbol"])
        r["quote_name"] = names.get(code) or r.get("price_name") or r.get("name")
        mv = r.get("total_mv")
        r["mv_yi"] = round(float(mv) / 1e8, 2) if mv else None
    return out, day


def _fetch_finance(symbols: list[str], *, target: str, force: bool,
                   end: str | None = None,
                   retry: bool = True, pace: float | None = None) -> dict | None:
    """走数据层批量浅拉。返回 `{ok, failed, cached, passed, retried, ...}`；不可用 → None。

    `end` 是本次要覆盖到的报告期（`--period`；2026-12-15 加）。必须传：否则
    `market_need()` 按法定披露截止日把覆盖目标留在上一季，披露期内跑第二轮时
    已覆盖的票全被跳过，新出来的财报永远补不进来。

    **第二轮只补第一轮失败的票**（2026-12-11 加）：上游降级是成批出现的
    （实测一次 40 只里 35 只回"缺表"），隔二十秒再问同一批往往就齐了。
    补一轮能明显提高覆盖率，又不至于像 `router` 那样每批都冷却翻倍把整轮拖死。

    只补一轮、且失败过半才补：失败只有几只时，那多半是停牌/次新，
    它们上游永远给不出，再问一次纯浪费配额。

    **`pace`（2026-12-12 加）**：批与批之间强制隔几秒。`data_finance` 的配额按
    分钟算，令牌桶看不出来，所以只能在这里按批配速——实测 1 秒/次第 8 次就限频，
    6 秒/次跑 20 只零限频（见 `config.FETCH_PACE_S`）。
    """
    try:
        from stock_data_fetch import preflight
    except Exception as exc:                    # noqa: BLE001
        _say(f"  ⚠️ 数据层不可用（{exc}），跳过取数，只用库里现有的财报判定")
        return None

    # `[i/n]` 是 run.py 认的进度格式（`_PROGRESS_ANY`）：只有这个前缀能让屏幕上的
    # 进度条从"光转圈"变成 i/n + 剩余时间。别改成 `· 财报 …`——那行只会进日志，
    # 用户对着转圈等半小时（2026-12-11 的真实投诉）。
    def _progress(done: int, total: int, ok: int, failed: int) -> None:
        _say(f"[{done}/{total}] 财报批：入库 {ok}，未给 {failed}")

    def _once(hub, syms):
        return fin.warm_market(hub, syms, periods=config.PERIODS,
                               target=target, end=end, force=force,
                               fail_fast=config.FETCH_FAIL_FAST,
                               rate_fast=config.FETCH_RATE_FAIL_FAST,
                               pace=(config.FETCH_PACE_S if pace is None else pace),
                               on_batch=_progress)

    try:
        with preflight() as hub:
            batch = _once(hub, symbols)
            ok, failed = dict(batch.ok), list(batch.failed)
            retried = 0
            # 熔断说明"现在整段取不到"：再等 20 秒补一轮也只会再失败一次，跳过。
            if (retry and not batch.aborted and failed
                    and len(failed) * 2 >= len(symbols)):
                _say(f"  · 第一轮 {len(failed)} 只没取到，20 秒后只补这一批…")
                time.sleep(RETRY_PAUSE)
                again = _once(hub, failed)
                retried = len(failed)
                ok.update(again.ok)
                failed = [s for s in failed if s not in again.ok]
                passed = list(again.passed)
                limited = batch.limited + again.limited
            else:
                passed = list(batch.passed)
                limited = batch.limited
    except Exception as exc:                    # noqa: BLE001 - 取数失败不影响判定
        _say(f"  ⚠️ 财报取数失败（{exc}）；只用库里现有的判定")
        return None

    touched = len(ok) + len(failed) + len(passed)
    return {"ok": len(ok), "failed": len(failed), "passed": len(passed),
            "cached": max(0, len(symbols) - touched), "retried": retried,
            "aborted": bool(batch.aborted), "aborted_by": batch.aborted_by,
            "limited": limited}


def _fill_list_dates(symbols: list[str]) -> dict[str, str]:
    """给候选补上市日：只对缺 `list_date` 的票走一次数据层 `profile`。

    每只 `profile` 是独立的 `data_profile` 请求（没有批量参数），所以必须
    **只对"增速、市值都过、只差上市日"的候选**调用，不能对全市场 4900 只调。
    数据层会把结果写进 `shared.db.stock`，这里只把本次拿到的 `list_date`
    回填给当前这轮的内存池子；失败走 `batch.failed`，不抛栈、不影响财报判定。
    """
    if not symbols:
        return {}
    try:
        from stock_data_fetch import preflight
        from stock_data_fetch.need import want
    except Exception as exc:                    # noqa: BLE001
        _say(f"  ⚠️ 数据层不可用（{exc}），上市日补不了")
        return {}
    try:
        with preflight() as hub:
            batch = hub.ensure_many("profile", list(symbols), want.profile())
    except Exception as exc:                    # noqa: BLE001 - 补不到不影响主流程
        _say(f"  ⚠️ 补上市日失败（{exc}），缺的仍按「未核实」处理")
        return {}
    out: dict[str, str] = {}
    for sym, rng in batch.ok.items():
        rows = getattr(rng, "rows", None) or []
        listed = rows[0].get("list_date") if rows else None
        if listed:
            out[sym] = listed
    if batch.failed:
        _say(f"  ⚠️ 上市日有 {len(batch.failed)} 只没补到"
             f"（{', '.join(sorted(batch.failed)[:8])}），按「未核实」处理")
    return out


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m stock_super_growth",
        description="按财报季扫全市场：单季营收与扣非同比**都** ≥ 40%、"
                    "总市值 ≤ 300 亿、上市满 5 年的票。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python -m stock_super_growth                    # 当前财报季（4 月同时更新年报与一季报），全市场
  python -m stock_super_growth --period 2026Q2    # 指定财报季
  python -m stock_super_growth --skip-fetch       # 不联网取财报，只用库里现成的
  python -m stock_super_growth --limit 20         # 只跑前 20 只（调参用）
  python -m stock_super_growth --force            # 重取财报（默认有缓存就跳过）
""")
    ap.add_argument("--period", default=None,
                    help="报告期：2026-09-30 或 2026Q3；默认当前财报季"
                         "（4 月同时更新上年年报与一季报；其余披露期内逐轮增量补齐）")
    ap.add_argument("--limit", type=int, default=0, help="只跑池子里前 N 只（默认全市场）")
    ap.add_argument("--skip-fetch", action="store_true",
                    help="不联网取数（库里没有的票按未核实），等价于 --source none")
    ap.add_argument("--source", default=None, choices=("auto", "westock", "eastmoney", "none"),
                    help="取财报用哪个源：auto=先腾讯、缺的用东财补（默认）；"
                         "westock=只走数据层；eastmoney=只走东财备用源；none=不联网")
    ap.add_argument("--pace", type=float, default=None,
                    help=f"数据层批间间隔秒数（默认 {config.FETCH_PACE_S:g}，"
                         "太小会被上游限频）")
    ap.add_argument("--force", action="store_true",
                    help="财报重取（默认有缓存就跳过）")
    ap.add_argument("--no-retry", action="store_true",
                    help="第一轮大面积失败时不要隔 20 秒再补一轮")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印统计，不写 results.db（仍会联网取数）")
    ap.add_argument("--results-db", default=None, help="results.db 路径（调试用）")
    ap.add_argument("--shared-db", default=None, help="shared.db 路径（调试用）")
    return ap


def _official_names() -> tuple[dict[str, str], str | None]:
    """`({6位代码: 巨潮简称}, 提示语或 None)`。

    一次 650 KB 的静态清单，只办一件事：拿到**带 ST 前缀**的简称（库里所有名称来源
    都把前缀剥了）。取不到不拦：退回用库里的名字，并把"ST 过滤这一层等于没有"
    说出来。
    """
    try:
        rows = cninfo.market_list()
    except Exception as exc:                    # noqa: BLE001 - 清单挂了不拦整轮
        return {}, (f"巨潮全市场清单没取到（{exc}）；ST/退市过滤退回库里的名字，"
                    "而库里所有名称来源都不带 ST 前缀")
    return {r["code"]: r["name"] for r in rows}, None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    today = market_today_iso()
    try:
        periods = _periods_for_run(args.period, today=today)
    except ValueError as exc:
        _say(f"❌ {exc}")
        return 2
    period = periods[0]                     # 最新的那一季：取数覆盖到它即可

    # `--skip-fetch` 是 `--source none` 的旧写法（run.py 的 `--skip-fetch` 就这么传），
    # 两个都留着：老脚本不该因为多了个"源"的概念就失效。
    source = (args.source or ("none" if args.skip_fetch else config.FIN_SOURCE)).lower()
    if source not in ("auto", "westock", "eastmoney", "none"):
        _say(f"❌ 不认识的 --source={source}（auto / westock / eastmoney / none）")
        return 2

    shared_path = config.shared_db(args.shared_db)
    official, official_note = _official_names()
    conn_shared = _read_shared(shared_path)
    if conn_shared is None:
        _say(f"❌ 打不开 {shared_path}：先跑一次 ./run.py all（数据层会建库）")
        return 2
    try:
        raw_pool, price_day = _pool_rows(conn_shared, official)
    finally:
        conn_shared.close()
    if not raw_pool:
        _say("❌ stock 表是空的：先跑一次 ./run.py all")
        return 2

    kept, dropped = pool.filter_rows(raw_pool)
    if args.limit > 0:
        kept = kept[:args.limit]
    syms = [r["symbol"] for r in kept]
    pool_map = {r["symbol"]: r for r in kept}

    if len(periods) > 1:
        _say("▸ 财报季 "
             + " / ".join(f"{p}（{_label_of(p)}）" for p in reversed(periods))
             + "：披露期在 4 月重叠，本轮同时更新")
    else:
        _say(f"▸ 财报季 {period}（{_label_of(period)}）")
    _say(f"▸ 池子：stock {len(raw_pool)} 只"
         + "".join(f" − {store_label(k)} {v} 只" for k, v in sorted(dropped.items()))
         + f" → {len(syms)} 只")
    _say(f"▸ 财报源：{SOURCE_LABEL.get(source, source)}")
    if official_note:
        _say(f"  ⚠️ {official_note}")
    if not price_day:
        # 市值来自 price。**现在它参与判定**（≤ config.MV_YI_MAX），所以没有快照
        # 不只是"两列空着"，而是所有票都落进 mv_unknown、名单会整季为空——必须
        # 说清楚是缺数据，不是"这一季没有成长股"。ST 不依赖它（靠巨潮清单）。
        _say("  ⚠️ 库里没有 price 快照：市值判不了，这一季名单会是空的"
             "（跑 ./run.py getextreme 补上再重跑）")

    stats = None
    if source in ("auto", "westock"):
        _say(f"▸ 取财报：{len(syms)} 只 × {config.PERIODS} 期"
             f"（数据层批量通道，批间 {args.pace if args.pace is not None else config.FETCH_PACE_S:g} 秒）…")
        stats = _fetch_finance(syms, target=today, end=period, force=args.force,
                               retry=not args.no_retry, pace=args.pace)
        if stats:
            _say(f"  · 新取 {stats['ok']}｜命中缓存 {stats['cached']}"
                 f"｜上游没给 {stats['failed']}"
                 + (f"｜直接放行 {stats['passed']}" if stats["passed"] else "")
                 + (f"（补取 {stats['retried']} 只）" if stats.get("retried") else ""))
            if stats.get("aborted"):
                # 两种熔断的原因**要分开说**：一个是"上游限频，等会儿再来"，
                # 另一个是"连不上，去看令牌/网络"。说反了会让人白折腾半天。
                if stats.get("aborted_by") == "rate_limit":
                    _say(f"  ⚠️ 上游连续 {config.FETCH_RATE_FAIL_FAST} 批限频，已停止取数；"
                         "这一段配额确实用完了。先用库里已有的判定，"
                         "或加 --source eastmoney 换备用源，稍后重跑会接着补。")
                else:
                    _say(f"  ⚠️ 上游连续 {config.FETCH_FAIL_FAST} 批一只都没给，已停止取数"
                         "（不干等几小时）；先用库里已有的财报判定，稍后重跑会把缺的补上。")

    # `--dry-run` 不建库（2026-12-12 修）：老代码在 dry-run 判断之前就 `connect`，
    # 会把 results.db 凭空建出来、还跑一遍 DDL，与"不写库"的承诺相反。
    # 库已存在就只读打开（`create=False`），好让 dry-run 也能读到备用源缓存。
    results_path = args.results_db or config.results_db()
    conn = None
    if args.dry_run:
        if Path(results_path).exists():
            conn = store.connect(results_path, create=False)
    else:
        conn = store.connect(results_path)
    outcomes: list[tuple[str, list[dict]]] = []
    try:
        for p in periods:
            fins = review_load.financials_at(syms, p, db=shared_path)
            _say(f"▸ 库里 {p} 这一期：{len(fins)} 只有财报")

            fins, filled = _fill_backup(conn, syms, p, fins, source=source,
                                        dry_run=args.dry_run, force=args.force)
            misses = [s for s in syms if s not in fins]
            _say(f"▸ 合计可判：{len(fins)} 只"
                 + (f"（备用源补 {len(filled)} 只）" if filled else "")
                 + f"，{len(misses)} 只没有")

            # 上市日缺失的候选才补 profile：先挑出"增速、市值都过、只差上市日"
            # 的票（`eastmoney` / `none` 不碰腾讯，保持未核实）。
            missing_listing = screen.listing_candidates(syms, fins, pool_map, p)
            if missing_listing:
                if source in ("auto", "westock"):
                    got = _fill_list_dates(missing_listing)
                    for sym, listed in got.items():
                        pool_map[sym]["list_date"] = listed
                    if got:
                        _say(f"  · 上市日：候选缺 {len(missing_listing)} 只，"
                             f"补到 {len(got)} 只")
                    else:
                        _say(f"  · 上市日：候选缺 {len(missing_listing)} 只，"
                             "这次一只也没补到")
                else:
                    _say(f"  · 上市日：候选缺 {len(missing_listing)} 只"
                         f"（当前源 {source} 不补 profile）")

            hits, judged = screen.screen(syms, fins, pool_map, p)
            _say(f"▸ 判定（两条同比都要 ≥ {config.REV_YOY_MIN:.0f}%，"
                 f"总市值 ≤ {config.MV_YI_MAX:.0f} 亿，"
                 f"上市满 {config.MIN_LISTED_YEARS:g} 年）："
                 f"命中 {judged['hit']}｜超市值 {judged['mv_over']}｜"
                 f"上市不满 {config.MIN_LISTED_YEARS:g} 年 {judged['listing_young']}｜"
                 f"不过 {judged['miss']}｜未核实 {judged['unknown']}")
            if filled:
                _say(f"  · 其中 {len(filled)} 只的同比来自东财 F10（口径是「营业总收入」"
                     "单季同比，与腾讯「营业收入」略有差异，名单可能差几只）")
            if judged.get("mv_unknown"):
                _say(f"  ⚠️ 有 {judged['mv_unknown']} 只两条同比都过、但库里没有它的市值，"
                     "按「未核实」处理、不进名单；跑 ./run.py getextreme 补上 price 后重跑即可")
            if judged.get("listing_unknown"):
                _say(f"  ⚠️ 有 {judged['listing_unknown']} 只增速和市值都过、但库里没有"
                     "上市日，按「未核实」处理、不进名单；用腾讯源重跑本命令会先补 profile")

            if not args.dry_run:
                n = store.replace_season(conn, p, hits,
                                         n_market=len(raw_pool), n_scanned=len(syms))
                _say(f"▸ 写入 growth_result：{n} 行"
                     f"（全市场 {len(raw_pool)} 只，扫描 {len(syms)} 只）")
            outcomes.append((p, hits))
    finally:
        if conn is not None:
            conn.close()

    if args.dry_run:
        _say("▸ --dry-run：不写库")
        for p, hits in outcomes:
            if len(periods) > 1:
                _say(f"▸ {p}（{_label_of(p)}）")
            _show_hits(hits, limit=15)
        return 0

    for p, hits in outcomes:
        if len(periods) > 1:
            _say(f"▸ {p}（{_label_of(p)}）")
        _show_hits(hits, limit=10)
    _say("▸ 看名单：./run.py runweb → 导航「超级成长」")
    return 0


def _fill_backup(conn, syms: list[str], period: str, fins: dict[str, dict], *,
                 source: str, dry_run: bool, force: bool = False
                 ) -> tuple[dict[str, dict], list[str]]:
    """用东财备用源补齐 `fins` 里没有的票。返回 `(合并后的 fins, 靠备份补上的票)`。

    三步，顺序不能换：**先读缓存**（库里已有的一只都不再问上游）→ 只对全新票联网
    → 合流（`fins` 优先，见 `backup.cover`）。

    读缓存这一步是整条路径能跑完的关键：`data_finance` 限频时一轮只能补几十只，
    而 `growth_backup` 只增不删——攒几轮就能覆盖全市场，不必每轮从零开始。

    **`force`（2026-12-12 修）**：`--force` 连缓存一起重取。原来 `--force` 只作用于
    数据层，备用源缓存永远不刷新——一只两条同比都是 `None` 的缓存行会把"未核实"
    永久化。没有 `force` 时也把这种"两腿都缺"的行当没有，下一轮重问。

    **只合并本轮的票（2026-12-12 修）**：`growth_backup` 是全市场缓存，而 `syms`
    可能被 `--limit` 或池子规则缩小。不按 `syms` 过滤的话，`filled` 会把池外票也算
    进来（`--limit 20` 会打印"补了 1800 只"），合并后的 `fins` 也不再是"本轮池子"。
    """
    if source not in ("auto", "eastmoney"):
        return fins, []

    # dry-run 可能没有库（`conn is None`），此时当作缓存为空。
    cached = store.backup_at(conn, period) if conn is not None else {}
    if cached:
        _say(f"  · 东财备份缓存：{len(cached)} 只有 {period} 这一期")

    usable = {s: r for s, r in cached.items()
              if (r.get("rev_yoy_q") is not None or r.get("cut_yoy_q") is not None)}
    todo = [s for s in syms if s not in fins and (force or s not in usable)]
    fresh: dict[str, dict] = {}
    if todo:
        _say(f"▸ 备用源：东财 F10 补 {len(todo)} 只（最多 {config.BACKUP_BATCH} 只/批，"
             f"忙时自动减半；批间 {config.BACKUP_PACE_S:g} 秒，约 "
             f"{(len(todo) + config.BACKUP_BATCH - 1) // config.BACKUP_BATCH} 次请求）…")

        def _progress(done: int, total: int, ok: int, failed: int) -> None:
            _say(f"[{done}/{total}] 备份：补 {ok}，缺 {failed}")

        try:
            data, stat2 = backup.fetch(todo, periods=config.PERIODS, until=period,
                                       on_batch=_progress)
        except Exception as exc:                # noqa: BLE001 - 备源挂了不影响主流程
            _say(f"  ⚠️ 备用源不可用（{exc}）；只用库里现有的判定")
            data, stat2 = {}, {"ok": 0, "failed": len(todo), "busy": 0}
        fresh = backup.flat(data, period)
        _say(f"  · 东财给了 {len(fresh)} 只"
             + (f"，{stat2['failed']} 只没取到" if stat2.get("failed") else "")
             + (f"（碰到 {stat2['busy']} 次限频"
                + (f"，批量缩到 {stat2['size']} 只" if stat2.get("shrink") else "")
                + "）" if stat2.get("busy") else ""))
        if fresh and not dry_run and conn is not None:
            # 只存本轮报告期：缓存只按"季"读（`backup_at(period)`），存 6 期会让
            # "写入 N 行"变成 6×只数，还会留下永远用不上的旧派生列。
            n = store.save_backup(conn, {s: {period: row} for s, row in fresh.items()})
            _say(f"  · 缓存写入 growth_backup：{n} 行")

    allowed = set(syms)
    rows = {s: r for s, r in {**usable, **fresh}.items() if s in allowed}
    merged, filled = backup.cover(fins, rows)
    return merged, filled


def store_label(why: str) -> str:
    return {"st": "ST/退", "financial": "金融", "industry": "行业"}.get(why, why)


def _show_hits(hits, *, limit: int = 10) -> None:
    if not hits:
        _say(f"  （这一季没有两条同比都 ≥ {config.REV_YOY_MIN:.0f}%、"
             f"且市值 ≤ {config.MV_YI_MAX:.0f} 亿的票）")
        return
    _say(f"  前 {min(limit, len(hits))} 只（按营收+扣非同比之和降序）：")
    for r in hits[:limit]:
        mv = f"{r['mv_yi']:.0f}亿" if r.get("mv_yi") else "—"
        _say(f"    {r['symbol']} {r.get('name') or '':8s} "
             f"营收 {r['rev_yoy_q']:+.1f}%｜扣非 {r['cut_yoy_q']:+.1f}%｜{mv}")
