"""财报（`finance` 域）的**唯一业务入口**：`pull()` / `warm()`。

## 为什么要有这一层

`api.ensure()` + `finance_full()` 这两步是"取数"，每个工具都还要再包一层
"取不到怎么办"——于是 cycle / quality / judge 各自抄了一份：

    重试 4 次（只对 EmptyResult） → ensure → finance_full → 给每行补 EndDate
                                → 只留最近 N 期 → 空表就报错

三份实现里的每一个参数（重试次数、等待、期数、是否补 `EndDate`）都是
"照着上一份抄的"，而抄错的表现**不报错**：`EndDate` 漏补 → 下游按日期
解析全部跳过、报告出一张空表；期数少要 → 分位窗口短一截、标签还写「10 年」。
2026-12-04 收敛到一处，添字段、调期数、改重试只改这个文件。

## 两件事在这里被钉死

**1. 上游深度永远要满（`PERIODS = 43`）。**

`finance` 是**全局共享缓存**（`shared.db` 的 `finance` 表），而 `coverage` 的
`fp` 不含期数——谁先跑，库里的深度就由谁决定。quality 只要 20 期，它先跑完，
库里就只有 20 期，之后 cycle 的 `hit()` 看到 `n=20 >= min_points=1` 直接放行，
判断③（要 40 个周转率样本）就静默降级成"只有 5 年"。

所以 `periods` 在这里的语义是「**调用方要看的期数**」，不是「向上游要几期」：
向上游一律按 `max(periods, PERIODS)` 要（`PERIODS` 是上游实测上限，多要无害、
少要就补不回来），返回时再截到调用方要的期数。**深度由数据层保证，
视野由调用方决定**。

**唯一例外：市场级季度扫描（`warm_market`，2026-12-11 加）。**

全市场 5000 只按 43 期拉一遍是 +1 GB、十几分钟，而"营收/扣非同比 ≥ 40%"
这个判定**只需要最新一期那一行**（同比是上游直接给的字段，不是我们算的）。
所以给"一次扫全市场、只为筛出一份名单"的场景开了一个浅口子：

* 只向上游要 `LIGHT_PERIODS`（6 期）；
* 覆盖账本按**实际拿到的深度**记（`n=6`）。

**为什么这样不会掉进本文开头那个坑**：`coverage.hit()` 判的是
`cov.n >= need.min_points`——拿**库里的深度**跟**消费者自己声明的门槛**比。

但光靠 `min_points` 不够：各工具为了"期数不够也照常出报告"，一律传
`min_points=1`，于是 `n=6` 的浅库存对所有消费者都算命中，深取永远不发生。
2026-12-11 的事故就是这么来的：同仁堂/保利发展被市场级浅扫记成 `n=6`，
质量与估值只看到 1 个年报，双双以「上市不足 3 年」硬门槛跳过。

所以 `pull()` / `warm()` 自己再判一道：**浅扫留下的覆盖不算命中**。
`n <= LIGHT_PERIODS` 且不残缺的 finance 覆盖，遇到要更深的调用就删掉覆盖
记录、强制重取一次。

**2026-12-12 去掉了"老股才重取"这道闸。** 原来的判据还要读 `stock.list_date`
（上市 ≥ `SHALLOW_LISTED_YEARS` 才算老股），而 `list_date` 只有 `profile` 域会写；
市场级浅扫（`run.py getfinancial`）只取 `finance`，于是全库 5031 只里 4431 只的
`list_date` 是 NULL，"查不到上市日 → 不深取"把这道闸对九成股票关掉了。

605080（浙江自然）就是这么被跳过的：那次运行先取 finance（`list_date` 还是
NULL，6 期直接命中），后取 profile 才把上市日补上——补上时报告已经按
「本地财报不足 3 期」跳过了。

现在的口径：**`getfinancial` 按 6 期存它的浅库存，其它命令要多少期就取多少期**。
次新股会因此多打一次上游，但重取后覆盖按上游实际深度记（`n=4` / `n=9`…），
`n>6` 就不再算浅库存；只有"上市不足一年半、上游真的只有 ≤6 期"的票会在每次
深取时重打一次，而这类票本来也过不了质量/估值的 3 年报门槛。

**2. 空表必须有明确结局。**

`api._pull()` 把空表当终态（无法区分"次新股/停牌"和"上游这次抽风"），
但财报对一只正常交易的股票来说**必然存在**——那是上层才知道的信息，
所以重试放在这里：只重试 `EmptyResult`，其余异常（`InsufficientDepth` /
`MarketOpenError` / `PartialData`）立刻上抛，重试没有意义。

重试用尽仍空 → 抛 `EmptyResult`，**不返回空列表**：返回空列表会让下游
安安静静出一份"0 季度"的报告。
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import time
from dataclasses import replace

from . import api, db
from . import need as N
from .errors import EmptyResult

log = logging.getLogger("stock_data_fetch.finance")

PERIODS = 43
"""共享库的财报深度：**上游实测上限**（weStock `data_finance` 无论要 44 还是 60，
都只回 43 期，2026-11-14 实测）。也等于 `api.RAW_JSON_KEEP`。

43 这个数不是拍的：cycle 的判断③ 要 40 个周转率样本，而周转率是"最近 4 季之和"，
前 3 期凑不满 → 40 + 3 = 43，一期都不能少。
"""

TRIES = 4
"""对「上游返回空表」的默认重试次数（含第一次）。实测 1~3 次抽风很常见。"""

WAIT = 1.5
"""两次重试之间的等待秒数。"""

_STATEMENTS = ("income", "balance", "cashflow")


def need(target: str, periods: int | None = None, *, min_points: int = 1) -> N.Need:
    """构造这次取数的 `Need`。向上游要 `max(periods, PERIODS)` 期（见模块头第 1 条）。

    `min_points` 默认 **1**：期数不够由各工具自己标「历史不足」并照常出报告
    （次新股必然缺 10 年数据，在这里判 `InsufficientDepth` 等于放弃一整个股票池）。
    """
    want = int(periods or PERIODS)
    return N.want.finance(target, periods=max(want, PERIODS), min_points=min_points)


LIGHT_PERIODS = 6
"""市场级季度扫描的深度（`warm_market`）。**不是"够不够用"的妥协，是"要不要"的取舍。**

6 期 = 最新一期 + 四季单季 + 去年同期。判"营收/扣非同比 ≥ 40%"只用最新一期
（同比字段是上游直接给的），多要四季是为了还能顺手算单季扣非、将来加判据时
不必重拉。要 43 期是为了周期弹性的 40 个周转率样本——那是周期页的事，
不该让"扫一遍全市场找高增长"替它付这份存储与配额。

按 5031 只估算：6 期约 **150 MB / 15~20 分钟**（`data_finance` 每次只吃 10 只，
见 `westock.FIN_BATCH`）；43 期约 **1 GB / 15~30 分钟**。
"""


def market_need(target: str, periods: int = LIGHT_PERIODS, *,
                end: str | None = None) -> N.Need:
    """市场级扫描的 `Need`：**不套 `max(periods, PERIODS)`**。

    `min_points` 取 `periods` 本身（不是 1）：这份浅库存只该服务"要 6 期"的消费者。
    抬高门槛的后果只是让别的工具重取（正确），压低门槛的后果是把 6 期当 43 期用
    （模块头那个坑）。

    `end`（2026-12-15 加）：本次要覆盖到的报告期。默认仍由
    `latest_report_period(target)` 按法定披露截止日推；超级成长显式传 `--period`
    时要收到这里，否则披露期内会拿上一季当覆盖目标，已覆盖的票永远跳过新财报。
    """
    p = max(1, int(periods))
    nd = N.want.finance(target, periods=p, min_points=p)
    return replace(nd, end=str(end)) if end else nd


def shallow_coverage(conn, symbol: str, fp: str) -> bool:
    """这条 finance 覆盖是不是"市场级浅扫"留下的（点数少且不是残缺记录）。

    `partial` 不参与：那是"缺表/被限频截断"，由 `coverage.hit` 的另一条路径管，
    这里只识别"上游其实给得出 43 期，但我们只要过 6 期"的那一类。
    """
    if conn is None:                      # 假 hub（测试）/ 尚未建库：没有账本可查
        return False
    try:
        row = conn.execute(
            "SELECT n, partial FROM coverage "
            "WHERE domain='finance' AND symbol=? AND fp=?",
            (symbol, fp)).fetchone()
    except sqlite3.Error:
        # 老库 / 测试里的简化 schema 没有 coverage 那几列：当作"不是浅库存"，
        # 维持原来的命中判定，别把一次结构差异升级成取数失败。
        return False
    if not row:
        return False
    n, partial = row[0], row[1]
    return not partial and int(n or 0) <= LIGHT_PERIODS


def _needs_deep_refetch(hub, symbol: str, nd: N.Need) -> bool:
    """这次要的比浅扫深、库里却只有浅扫那几期 → 该重取。

    **不看上市日**（2026-12-12 改）：`stock.list_date` 只有 `profile` 域会写，
    市场级浅扫只取 `finance`，全库 4431/5031 只的 `list_date` 是 NULL。原先
    "查不到上市日就不深取"等于把这道闸对九成股票关掉（见模块头）。
    """
    return (nd.points > LIGHT_PERIODS
            and shallow_coverage(hub.conn, symbol, nd.fp))


def pull(hub, symbol: str, *, periods: int | None = None, min_points: int = 1,
         tries: int = TRIES, wait: float | None = WAIT, force: bool = False,
         quiet: bool = False, target: str | None = None) -> dict[str, list[dict]]:
    """取一只票的财报三表，返回 `{"income": [...], "balance": [...], "cashflow": [...]}`。

    - 每行是**上游原始字段名**（`OperatingRevenue_Q` / `TotalFixedAsset`…），
      并补了 `period`（`finance_full` 加的）与 `EndDate`（这里加的）；
    - `periods` 给了就只返回最近这么多期（库里可能更深，见模块头第 1 条）；
    - `target` 是这次运行的基准日，缺省用 `hub.target`。补跑历史时传调用方自己
      定下的那一天——judge 的 `--date` 与 `hub.target` 可能不同，用错了会把
      "应有报告期"算到未来，白打一次上游；
    - `force=True` 是**真的重取**：先删掉这只票 `finance` 的覆盖记录，让它必然 miss。
      不能只把 `force` 透传给 `ensure()`——那个 force 的语义是"清掉重试标记后
      **再判一次命中**"，命中就直接返回库里的旧数据，对"我要重新拉一遍"等于什么
      都没做（`ensure_scan` 早就踩过同一个坑，见那里的注释）。`judge --refresh`
      靠它把历史遗留的浅库存（早期 `RAW_JSON_KEEP` 只有 20 期）补齐到 43 期；
    - **浅扫覆盖自动按 `force` 处理**（2026-12-11 加）：库里只有 `n<=6` 的
      finance 覆盖（市场级浅扫留下的）、而要的比 6 期深时，直接重取。
      不加这一道，各工具传的 `min_points=1` 会让 6 期永远"够用"，
      老股拿着一两个年报被质量/估值跳过（见模块头）。**不挑上市日**
      （2026-12-12 改）：`list_date` 只有 profile 会写，拿它当闸会漏掉九成股票。
    - `quiet=True` 不打"↻ 重试"那行（`--quiet` / `run.py all` 的进度噪音）；
    - 利润表为空 → 抛 `EmptyResult`（重试已用尽），不返回空列表。

    **不打上游以外的任何特权**：走 `api.ensure()`，所以锁、覆盖、节流、盘中闸
    全部照旧；一只票取过之后，其它三个工具都直接命中库。
    """
    tgt = target or hub.target
    nd = need(tgt, periods, min_points=min_points)
    total = max(1, int(tries))

    if not force and _needs_deep_refetch(hub, symbol, nd):
        log.info("%s 的 finance 只有 %d 期（市场级浅扫留下的），要 %d 期 → 重取",
                 symbol, LIGHT_PERIODS, nd.points)
        if not quiet:
            sys.stderr.write(f"      ↻ {symbol} 的 finance 只有 {LIGHT_PERIODS} 期"
                             f"（市场级浅扫留下的），按 {nd.points} 期重取\n")
        force = True

    if force:
        with db.tx(hub.conn):
            hub.conn.execute(
                "DELETE FROM coverage WHERE domain='finance' AND symbol=? AND fp=?",
                (symbol, nd.fp))

    last: Exception | None = None
    for i in range(total):
        try:
            # 覆盖记录已删 → 必然 miss；这里不再传 force（那个 force 会顺手清洞记录，
            # 而洞记录已经跟着覆盖行一起删掉了）。
            hub.ensure("finance", symbol, nd)
            last = None
            break
        except EmptyResult as exc:
            last = exc
            if i + 1 < total:
                log.info("%s 的 finance 上游返回空，重试 (%d/%d)",
                         symbol, i + 1, total - 1)
                if not quiet:
                    sys.stderr.write(f"      ↻ {symbol} 的 finance 上游返回空，重试 "
                                     f"({i + 1}/{total - 1})\n")
                if wait:
                    time.sleep(wait)
    if last is not None:
        raise last

    full = hub.finance_full(symbol, nd)
    out: dict[str, list[dict]] = {}
    for table in _STATEMENTS:
        rows: list[dict] = []
        for row in full.get(table) or []:
            r = dict(row)
            # `EndDate` 是 weStock 自己的键，下游三个工具都认它；
            # `finance_full` 只保证有 `period`（上游把日期放在外层 REPORT_DATE）。
            # 不补的后果：按日期解析的行全被跳过，报告照出但内容是空的。
            if r.get("period"):
                r.setdefault("EndDate", r["period"])
            rows.append(r)
        if periods and len(rows) > int(periods):
            rows = rows[-int(periods):]          # 只要最近 N 期
        out[table] = rows

    if not out["income"]:
        raise EmptyResult(
            f"{symbol} 的利润表为空（库里无 raw_json，且上游 {total} 次"
            "均返回空；通常为限频/服务端降级，稍后重试）",
            domain="finance", symbol=symbol)
    return out


READ_COLS = ("OperatingRevenue_Q", "OperatingCost_Q", "ContractLiability")
"""`load()` 默认读的结构列。都是 `finance` 表里真实存在、且 `raw_json` 之外
也可能有值的列——拼"门槛要的那几个数"时两处都不能少。"""


def load(conn, symbols, *, periods: int = 5,
         cols: tuple[str, ...] = READ_COLS) -> dict[str, list[dict]]:
    """**只读库，不联网**：`{symbol: [行, …]}`，每只票最多 `periods` 期，新→旧。

    与 `pull()` 的分工：`pull()` 是"确保库里有 → 取出来"（会联网），
    `load()` 是"库里有什么就给什么"（绝不联网）。给两个场景用：

    - **页面 / 评估这类"只看不取"的消费者**：web 的请求线程里绝不能触发一次
      `ensure()`——那会带锁、带节流、还可能在盘中闸上等到超时，一个页面刷新
      卡住整站。库里缺就是缺，页面显示「未核实」比偷偷去抓一次正确；
    - **离线重算**（`--recompute` 之类）：上游挂了也能出结论。

    `periods` 按**全库最新 N 个报告期**取（不是每只票各自最近 N 期）：
    同一批票横着比，必须对齐到同一组报告期，否则「最新一期」在这只是 2026Q3、
    在别处是 2026Q2，同比就不可比了。
    """
    syms = [str(s).lower() for s in (symbols or []) if s]
    if not syms:
        return {}
    marks = ",".join("?" * len(syms))
    fields = ", ".join(("symbol", "period", "raw_json", *cols))
    rows = conn.execute(
        f"SELECT {fields} FROM finance "
        f"WHERE period IN (SELECT DISTINCT period FROM finance "
        f"                 ORDER BY period DESC LIMIT ?) "
        f"  AND symbol IN ({marks}) "
        f"ORDER BY symbol, period DESC",
        (int(periods), *syms)).fetchall()

    out: dict[str, list[dict]] = {}
    for r in rows:
        d = dict(r)
        out.setdefault(str(d["symbol"]).lower(), []).append(d)
    return out


def warm(hub, symbols, *, periods: int | None = None,
         min_points: int = 1, target: str | None = None) -> api.Batch:
    """批量预热：把整份名单一次交给支持多码的源（weStock 40 只/请求）。

    给 `run.py all` 的「② 之前垫财报」用：② 周期弹性是逐只取的，79 只就是
    79 次请求砸在同一个限频窗口里（2026-11-27 实测 21 只被判失败）。这里先
    批量把 `coverage` 垫上，之后 ② 逐只取时全部命中，一条网络请求都不发。

    **失败不抛**：返回 `Batch`，`failed` 里的票由调用方决定（② 自己还有一层逐只重试）。

    **浅扫覆盖先清掉**（2026-12-11 加）：名单里若有人只有市场级浅扫的 6 期，
    `ensure_bulk()` 会按覆盖命中直接跳过它，于是 ② 之后又变成逐只深取。
    这里先删掉这些人的 finance 覆盖，让这一批就按 43 期取回来。
    （2026-12-12 起不再挑"老股"：上市日只在 `profile` 域里，浅扫根本没取过，
    见模块头。）
    """
    tgt = target or hub.target
    nd = need(tgt, periods, min_points=min_points)
    syms = list(symbols)
    shallow = [s for s in syms if shallow_coverage(hub.conn, s, nd.fp)]
    if shallow:
        log.info("批量预热：%d 只的 finance 只有 %d 期（市场级浅扫留下的），一并重取",
                 len(shallow), LIGHT_PERIODS)
        marks = ",".join("?" * len(shallow))
        with db.tx(hub.conn):
            hub.conn.execute(
                f"DELETE FROM coverage WHERE domain='finance' AND fp=? "
                f"AND symbol IN ({marks})", (nd.fp, *shallow))
    return api.ensure_bulk(hub, "finance", syms, nd)


def warm_market(hub, symbols, *, periods: int = LIGHT_PERIODS,
                target: str | None = None, end: str | None = None,
                force: bool = False,
                fail_fast: int = 0, rate_fast: int = 0, pace: float = 0.0,
                on_batch=None, tries: int = 2) -> api.Batch:
    """全市场浅拉：只要最近 `periods` 期，给"季度扫一遍找高增长"用。

    与 `warm()` 的两处差别，**都是有意**的：

    * 走 `market_need()`，**不套 `max(periods, PERIODS)`**——这是唯一不按 43 期
      取数的入口（为什么允许，见模块头"唯一例外"那一段）；
    * `min_points = periods`：覆盖账本按实际深度记，别的工具要更深的会自己补。

    仍然走 `api.ensure_bulk()`，所以锁、覆盖、节流、盘中闸、组级批量、逐只
    独立事务一条都没绕开；`force=True` 清掉覆盖重取（换口径或补漏时用）。

    **`end`（2026-12-15 加）**：传给 `market_need()` 的覆盖目标报告期。默认
    `None`（由 `target` 按法定披露截止日推）；调用方显式指定财报季时必须传，
    否则披露期内覆盖目标仍停在上一季，新披露的股票下一轮不会补。

    **不返回异常**：`Batch` 的 `failed` 里是这次上游没给的票（停牌/次新/限频），
    调用方按"缺数据 → 名单里标未核实"处理，不该让一只票拦停整轮扫描。

    `fail_fast` / `on_batch` 透传给 `ensure_bulk`（2026-12-11 加）：全市场扫描
    要能"连续几批一只都没回就停"，而不是按 123 批 × 30 秒冷却硬磨几小时；
    `on_batch(done,total,ok,failed)` 让调用方每批打一行进度，屏幕上不再只有转圈。
    `tries=2`（默认）是"一次瞬断立刻重发、再不回就让这批失败"：全市场扫描不该为
    一批 40 只等 30 秒冷却——真限频时那 30 秒也救不回来，交回熔断/下一轮更划算。

    **`rate_fast` / `pace`（2026-12-12 加）——这两个是给"被限频"用的，不是给"断了"用的。**

    `data_finance` 的实测配额很小：1 秒/次连发时第 8 次请求就回
    `查询财报异常：error_type=2 msg=服务限频`，而配额没耗完时它不报错、只**少回几只**。
    于是"跑得快"直接把整轮跑死（连续 3 批空 → 熔断）。两者分工：

    * `pace`：两次批量请求之间至少隔多少秒。按"上游每分钟能吃几批"给，
      与 `throttle` 的按行计费互补（18 行/只 的财报看不出令牌桶的消耗）；
    * `rate_fast`：连续多少批**被限频**才熔断。比 `fail_fast` 宽松得多，
      因为限频是"等会儿就好"，而 `fail_fast` 挡的是"连不上"。

    **`rounds=1`（不重试）也是有意**：`router` 的重试会先 `penalize` 冷却（30 秒起、
    连续触发翻倍到 240/300 秒），而这里一批 40 只，缺表/停牌的票在每一批里都可能
    出现一两只——整轮 120 多批，只要每批都罚一次冷却，扫描就会从"几分钟"变成
    "一小时还没跑完"（2026-12-11 实测：40 只的小样本就吃了一次 240 秒冷却）。
    对"扫一遍找高增长"来说，**个别票这次没取到就标未核实**，比让整轮卡着等冷却
    合理得多；缺的票重跑一次 `--skip-fetch` 之外的自然会补（覆盖命中即跳过）。
    """
    nd = market_need(target or hub.target, periods, end=end)
    return api.ensure_bulk(hub, "finance", list(symbols), nd, force=force, rounds=1,
                           tries=tries, fail_fast=fail_fast, rate_fast=rate_fast,
                           pace=pace, on_batch=on_batch)
