"""选股主流程：准备 → 横截面 → 排除集 → K 线 → 裁决 → 标注 → 写盘。

流程骨架与原版 `kline_screen/pipeline.py` 一致，但每一步的取数都换成了共享库：

| 步骤 | 原版（westock CLI + JSON 缓存） | 本版（共享库） |
|---|---|---|
| 日历 | `trade-calendar`，4 年 | `hub.cal`（12 年，深交所权威腿） |
| 横截面 | 逐日 `screen condition`（服务端按规则筛） | `hub.scan_many`（**全市场**，不再做涨幅预筛，见 `_load_cross`） |
| ST | 服务端 `risk_st` 标签 | `scan` 行里的 `name` 含 "ST" |
| 次新 | 服务端四桶标签并集 | `stock.list_date`（profile 域，**惰性**：只查裁决后的幸存者） |
| 日 K | 自管缓存 + 批量重试 + 二分 | `hub.ensure_many("kline", ...)`（配额/退避/覆盖全归 hub） |
| 行情/市值 | `quote --date` + `screen NegotiableMV` | `hub.ensure_many("quote", ...)`（当期一份） |
| 财务 | `data_finance` 三表 | **不取**（2026-12-04 起）：原先只喂「毛利率改善」一列，而那一列不参与取舍 |
| 行业 | `data_sector` 申万表 | `stock.industry`（profile 域，上游一级口径） |
| 净流入/市值比 | `MainNetFlow@d*` / 流通市值@d* | **砍掉**（见模块尾「口径差异」） |

盘中闸沿用 hub 的语义（闸 1：读库不拦、联网才拦），收盘闸由 `S <= hub.target`
表达：`hub.target` 在收盘宽限之后才推到今天，所以基准日是未来日时这里会拒绝。
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import time
from pathlib import Path

from stock_data_fetch import universe as U
from stock_data_fetch.errors import HoleUnreachable, InsufficientDepth
from stock_data_fetch.need import want

from . import stage_gap
from .params import (C3_RATIO, DD_GAP, DEEPEN_WINDOW, EXCLUDE_INDUSTRIES, KLINE_BARS,
                     KLINE_MIN_BARS, NEW_STOCK_YEARS,
                     TURN_WINDOW)
from .deepen import deepen
from .rules import find_start, judge, old_rule_failed, reason_cat
from .turnover import apply_turnover
from .output import print_summary, turn_star


STAGE_GAP_S = stage_gap.DEFAULT
"""`[4/6]` K 线之后、`[6/6]` 行情之前的配额恢复等待（秒）的**初值**。

实际用的值由 `stage_gap` 模块按每次运行的结果自动校准（失败多就加长、干净就缩回），
存在 `state/stage_gap.json`。原因见那个模块的文档：这里等多久取决于上游滑动窗口
还剩多少，不该由人写死。`STOCKHUB_STAGE_GAP_S` 设了就当人工指定，自动校准停用。
"""


def _gap_path(hub) -> Path:
    return Path(hub.cfg.state_dir) / "stage_gap.json"


def _stage_gap(hub) -> tuple[float, str]:
    """返回（要等的秒数, 依据）。人工指定 > 学习值 > 初值。"""
    raw = os.environ.get("STOCKHUB_STAGE_GAP_S")
    if raw not in (None, ""):
        try:
            return max(0.0, float(raw)), "STOCKHUB_STAGE_GAP_S 指定"
        except ValueError:
            pass                     # 写错了就退回学习值，不因为一个环境变量中断整跑

    stt = stage_gap.State.load(_gap_path(hub))
    lap = stt.last
    if lap.tried:
        return stt.gap, (f"学自上次（{lap.date or '上次'} 行情首轮失败 "
                         f"{lap.failed}/{lap.tried}）")
    return stt.gap, "初值，跑满一次后自动校准"


class CliError(Exception):
    """可直接展示给用户的参数/环境错误。"""


# ---------------------------------------------------------------- 入口

def run(a, hub, *, into: dict | None = None) -> int:
    """执行一次选股；返回进程退出码。`hub` 由 cli.py 的 preflight 给出。

    `into`：把这一次运行的内部状态（候选池、剔除账本、名单……）回填给调用方。
    原来是靠 `result_<S>.json` 把这些东西落盘再读回来验的，JSON 删掉之后
    测试与复盘都改成从这里拿——**不落盘也能看**，而且拿到的是同一份内存对象，
    不存在"盘上的和跑出来的不一致"。
    """
    st = {"a": a, "hub": hub}
    _prepare(st)
    _load_cross(st)
    _exclude_ineligible(st)
    _load_kline(st)
    _select(st)
    _check_new(st)
    _enrich_market(st)
    _annotate_industry(st)
    _write(st)
    if not getattr(st["a"], "quiet", False):
        print_summary(st)
    else:
        # 全流程（run.py all）末尾会起看板：名单在「选股」页看得更清楚，
        # 终端只留一句结论。单跑 select 时不加 --quiet，报表照旧。
        print(f"\n候选池 {st['pool_n']} 只 → 入选 {len(st['final'])} 只")
    hub.prune_scan()                       # 收尾顺手清过期的横截面，失败不抛
    hub.prune_kline()                      # 同上：K 线只留最近 N 根，失败不抛
    if into is not None:
        into.update(st)
    return 0


# ---------------------------------------------------------------- 1 准备

def _prepare(st) -> None:
    a, hub = st["a"], st["hub"]
    if a.n < 0:
        raise CliError(
            f"错误：--n 必须 ≥ 0（当前 {a.n}）；每周用 4、每 3 日用 2、每日用 0")
    if not (0 <= a.turn_pct < 1):
        raise CliError(
            "错误：--turn-pct 必须在 [0,1)（0=关闭；0.2/0.4/0.6=保留池内最低比例）")
    if a.turn_min < 0 or a.turn_max < a.turn_min:
        raise CliError(
            f"错误：--turn-min/--turn-max 不合法（{a.turn_min}/{a.turn_max}）")
    if not (0 <= a.dd_max < 1):
        raise CliError(f"错误：--dd-max 必须在 [0,1)（0=关闭 ⑧；0.7=至少跌 30%）")
    if a.dd_lr and a.dd_lr < 1:
        raise CliError(f"错误：--dd-lr 必须 ≥1（1.0 = 只能紧贴窗口最低点）或 0=关闭")
    if a.dd_window < 60:
        raise CliError(f"错误：--dd-window 至少 60 个交易日（当前 {a.dd_window}）")
    if a.dd_window > KLINE_BARS:
        # 窗口比向 hub 要的根数还深，等于「每只都 K 线不足」，会把名单清空。
        # 这是配置错误，不该伪装成"没有股票符合条件"。
        raise CliError(
            f"错误：--dd-window({a.dd_window}) 大于本次取的 K 线深度 "
            f"KLINE_BARS({KLINE_BARS})；先扩数据深度再放窗口")

    days = hub.cal.days
    S = a.date or hub.target
    if S not in days:
        prev = max((d for d in days if d <= S), default=None)
        raise CliError(f"错误：基准日 {S} 不是交易日；最近交易日为 {prev or '无'}")
    # 收盘闸：hub.target 只在收盘宽限（15:05）之后才推到当天，
    # 所以「S 晚于 target」只剩一种可能——用户把 --date 填到了未来。
    if S > hub.target:
        raise CliError(
            f"错误：基准日 {S} 晚于当前可取到的交易日 {hub.target}。"
            f"当日数据要到收盘后（{hub.cfg.market_close[0]:02d}:"
            f"{hub.cfg.market_close[1]:02d}）才是定稿，此时选出的名单不可信")

    hist = [d for d in days if d <= S]
    if len(hist) < a.n + 1:
        raise CliError(f"错误：基准日 {S} 之前交易日不足（需要 {a.n+1} 天）")
    need = hist[-(a.n + 1):]
    span = f"{need[0]}_{need[-1]}"
    print(f"      基准日 {S}，扫描周期 K={a.n+1}，覆盖 {need[0]} ~ {need[-1]}"
          f"（{len(need)} 个交易日）")
    st.update({"S": S, "hist": hist, "need": need, "span": span})


# ---------------------------------------------------------------- 2 横截面

def _load_cross(st) -> None:
    """横截面：全市场，**不做涨幅预筛**。

    2026-12-03 删掉了原来那道「5 日内任一天涨幅 ∈ [0.5%, 20.5%]」的池前筛选。
    它看上去是第一道闸，实际是 ③ 的**超集、恒真**：

    - `find_start` 的 d* 是按「从 S 往回数连续站上 MA20 的那一段的起点」定位的，
      而 ⑦ 要求 `age = i − ci ≤ N`，所以 d* 必然落在 S 往前 N+1 个交易日之内，
      也就是必然落在 `need` 里；
    - ③d 当时又要求 `chg(d*) ∈ [chg_lo, chg_hi]`。

    合起来：任何能过 ③ 的股票，在 `need` 里至少有一天（就是 d*）涨幅达标，因此
    必然被那道闸保留。删前在 2026-11-27 的真实数据上对照过（池 4989 只 vs
    全市场 5030 只）：最终名单 238 只 vs 238 只，**逐只零差异**；被它挡住的 41 只
    （浦发银行、上海机场、美的集团……）全部在 `find_start` 就因「未站上 MA20」被剔。

    （③ 本身也在同一天被删掉了，见 §3.6。那是两件独立的事：删这道预筛是因为它
    恒真，删 ③ 是因为它误杀微涨启动。删完之后这里更不该有任何涨幅过滤。）

    留着它的代价不是性能，是**口径伪装**：流程图上像个「涨幅达标的股票池」，
    实际不筛掉任何最终会入选的票；同时它让换手分位的分母（§9.1）随市场宽度漂移
    ——连续下跌的窗口缩到 2267 只、普涨的窗口涨到 4989 只，同一个换手值在两期里
    能差两三个档位。删掉后分母恒为「全市场有价的股票数」，`--turn-pct` 的剔除线稳定。

    代价只有一处：下跌周要取 K 线/行情的股票从 2267 只变成 5030 只，请求数约 2.2 倍
    （普涨周几乎无差）。11-27 那次本来就是 4989 只，说明全市场跑得动，只是慢一些。
    """
    hub, need = st["hub"], st["need"]
    print(f"[2/6] 横截面（{len(need)} 天，全市场，不做涨幅预筛）...", flush=True)
    # 全市场横截面一次一天。共享库不做任何规则过滤，这里也不做：
    # 涨幅已不参与任何判定（③ 于 2026-12-03 删除，见 README §3.6），
    # 池子就是「窗口内有价的股票并集」。
    scans = hub.scan_many(need)
    cross_by_day, pool_set, no_chg = {}, set(), set()
    for d in need:
        rows = {}
        for r in scans[d]:
            if r.get("pct_chg") is None:
                # 没有涨幅字段的行仍不进池：③ 的数据兜底（启动日必须查得到横截面）
                # 会把它剔掉，提前排除省一次遍历，结果一致。
                no_chg.add(r["symbol"])
                continue
            rows[r["symbol"]] = r
        cross_by_day[d] = rows
        pool_set.update(rows)

    daily = [len(cross_by_day[d]) for d in need]
    print(f"      {need[0]} ~ {need[-1]}：每日有价 {min(daily)}~{max(daily)} 只，"
          f"候选池（{len(need)} 日并集，剔除前）{len(pool_set)} 只")
    # 只报「窗口内**每一天**都没有涨幅字段」的那批——某一天缺（停牌/复牌首日）
    # 但别的日子有的股票照样在池里，由 ③ 的数据兜底单独剔除，不该混进这条提示。
    gone = sorted(no_chg - pool_set)
    if gone:
        sys.stderr.write(
            f"      ⚠️ {len(gone)} 只在窗口内每个交易日都没有涨幅字段，未进候选池："
            f"{', '.join(gone[:5])}{'…' if len(gone) > 5 else ''}\n")

    # 北交所告警已随 ③ 一起删除（2026-12-03）：那段告警存在的唯一目的，是提示
    # 「bj 的 30% 涨停会被 chg_hi=20.5 误杀」；③ 没了，也就没有谁再管涨幅。
    st.update({"cross_by_day": cross_by_day,
               "pool": sorted(pool_set), "pool_n": len(pool_set)})


# ---------------------------------------------------------------- 3 排除集（金融 / ST / 行业）

def _exclude_ineligible(st) -> None:
    """池前剔除金融股 / ST / 退市整理 / 排除行业（2026-12-13 加金融与 ST，
    2026-12-30 加行业排除）。

    为什么放在**横截面之后、K 线之前**，而不是继续留在裁决里：

    * ST/退市要巨潮简称清单（一次静态 JSON，取不到会告警并退回横截面名称）；
      金融要 profile 的 `industry` / `is_financial`，行业排除也读同一份
      `stock.industry`，不联网；
    * 一旦剔除，K 线、行情都不再为它们发请求——少了这几百只的取数量；
    * 候选池、换手分位的分母也不再含它们，页面上的"全市场扫描"才是真的
      "能参与比较的股票数"。

    口径与 `stock_super_growth/pool.py` 共用 `stock_data_fetch.universe`，不再各写一份。

    ST 用 `need` 窗口内**任一天**的标签并集：周内某天还是 ST、周内摘帽的票，
    这一周也不进池。`st_by_day` 仍按日保留，裁决里的 ⑤ 还要按 d* 和 S 各查一次。
    """
    hub, need, S, pool = st["hub"], st["need"], st["S"], st["pool"]
    cross_by_day = st["cross_by_day"]
    print("[3/6] 排除集（金融 / ST / 行业，池前剔除）...", flush=True)
    # 行业排除词表：命令行显式给了就覆盖 params 默认；传空串 = 关闭行业排除。
    # 用 getattr 兜底，老调用方（测试/回放）构造的 Namespace 可以不认这个参数。
    raw_ind = getattr(st["a"], "exclude_industry", None)
    exclude_industries = (tuple(EXCLUDE_INDUSTRIES) if raw_ind is None
                          else tuple(x.strip() for x in raw_ind if x and x.strip()))

    # ST/退市前缀只在巨潮清单里（stock / price / scan 三个名称来源都被剥掉了）。
    # 但巨潮只有**当前**快照，没有历史版本：补跑过去某天时拿它判 ST 会带前视偏差
    # （当前 ST 的票在过去可能还不是 ST）。所以历史补跑宁可不启用，也不假装判过。
    official: dict[str, str] = {}
    if S < getattr(hub, "target", S):
        print(f"      ⚠️ 历史补跑没有 {S} 的历史 ST 简称快照：本次**不启用**巨潮 ST 剔除，"
              f"只按横截面名称判（库里名称不带 ST 前缀，可能漏判）；"
              f"当期跑不受影响", flush=True)
    else:
        try:
            official = hub.official_names()
        except Exception as exc:                 # noqa: BLE001 - 清单挂了不该假死
            print(f"      ⚠️ 巨潮简称清单取不到（{exc}）；"
                  f"ST/退市退回横截面名称，库里名称不带 ST 前缀，可能漏判", flush=True)

    def short(sym: str) -> str:
        return sym[2:] if sym[:2] in ("sh", "sz", "bj") else sym

    # scan 的结果不挂在 st 上（一天 5000 行，挂五天就是 25000 行的引用链），
    # 这里按日只读重查——命中覆盖后零请求。
    st_by_day = {}
    for d in need:
        rows = hub.scan_cached(d)
        st_by_day[d] = {r["symbol"] for r in rows if U.is_st(r.get("name"))}
    # 巨潮是当前名单，d* 与 S 最多差几个交易日，用它补齐各日标签；
    # 这样裁决里的 ⑤ 也不会因为 scan 名称干净而漏掉 ST。
    official_st = {c for c in pool if U.is_st(official.get(short(c)))}
    if official_st:
        for d in st_by_day:
            st_by_day[d] |= official_st
    st["st_by_day"] = st_by_day
    st_any = set().union(*st_by_day.values()) if st_by_day else set()

    names = {sym: row.get("name") for sym, row in cross_by_day[S].items()}
    need_p = want.profile()          # 只读 stock 表：行业 / is_financial / 上市日
    kept: list[str] = []
    dropped: dict[str, int] = {}
    for c in pool:
        if c in st_any:
            dropped["st"] = dropped.get("st", 0) + 1
            continue
        rows = hub.read("profile", c, need_p).rows
        prof = rows[0] if rows else {}
        row = dict(prof)
        row["quote_name"] = official.get(short(c)) or names.get(c) or prof.get("name")
        row["name"] = prof.get("name") or row["quote_name"]
        why = U.reason_of(row, exclude_industries=exclude_industries)
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append(c)

    st["pool_before"] = len(pool)
    st["pool"] = kept
    st["pool_n"] = len(kept)
    st["prefilter"] = dropped
    detail = []
    if dropped.get("financial"):
        detail.append(f"金融 {dropped['financial']} 只")
    if dropped.get("st"):
        detail.append(f"ST/退市 {dropped['st']} 只")
    if dropped.get("industry"):
        label = "、".join(exclude_industries)
        detail.append(f"行业({label}) {dropped['industry']} 只")
    print(f"      {'、'.join(detail) if detail else '无'}；"
          f"候选池 {len(pool)} → {len(kept)} 只", flush=True)


# ---------------------------------------------------------------- 4 K 线

def _load_kline(st) -> None:
    hub, pool, S = st["hub"], st["pool"], st["S"]
    cross_by_day = st["cross_by_day"]
    print(f"[4/6] 日K线：候选池 {len(pool)} 只（已剔金融/ST/退市/行业，逐只都要）...", flush=True)
    need_k = want.kline(hub.cal, S, bars=KLINE_BARS, min_bars=KLINE_MIN_BARS)

    # ⓪ 深历史回补（2026-12-03）：上游单只单次最多回 250 根，750 根必须逐窗拼。
    # **默认不跑**，只在 `--deepen` 时跑：全量首补是 40 分钟量级的维护动作，
    # 放在每日选股的主路径上会让「选一天股」变成「建一次库」；而且上游限频时
    # 每批要等冷却，整跑会被拖成几小时（2026-12-03 实测）。
    # 日常用 `scripts/deepen_kline.py` 收盘后跑一次，跑完就幂等跳过了。
    if getattr(st["a"], "deepen", False):
        deepen(hub, pool, need_k, window=DEEPEN_WINDOW,
               log=None if getattr(st["a"], "quiet", False)
               else (lambda m: print(m, flush=True)))

    # ① 批量预取（2026-11-15）：一次把整批交给 westock MCP 的多码通道——
    # 与原版 kline-screen-tool 同一条通道（它的 CLI 就是 `kline,".join(码表)"`）。
    # 逐只 `ensure_many` 会被压在 ~1 只/秒（单码请求 + 东财断连/腾讯 WAF 冷却），
    # 4304 只的池子根本跑不完。预取只写库不判定；成功的股票 coverage 已命中。
    pre = hub.ensure_bulk("kline", pool, need_k)
    km = {sym: r.rows for sym, r in pre.ok.items()}
    if pre.ok:
        print(f"      批量预取（westock 多码）：{len(pre.ok)} 只落库")

    # ② 兜底：预取没拿到的（停牌/次新/限频）逐只 ensure，拿正式的异常分类
    # （InsufficientDepth/HoleUnreachable → depth_bad；其余 → hard）。
    rest = [c for c in pool if c not in km]
    batch = hub.ensure_many("kline", rest, need_k) if rest else None
    if batch:
        km.update({sym: r.rows for sym, r in batch.ok.items()})

    # 失败分两类，处置完全不同：
    #
    # **历史不够**（`InsufficientDepth` / `HoleUnreachable`）——次新股只有几十根、
    # 长期停牌股中间有洞。这不是"取数失败"，上游就该给这么多；原版用服务端四桶次新
    # 标签把这类股票提前剔掉，本版靠 `MIN_HISTORY=70` 在 `find_start` 里剔。
    # 把它们当致命错误会**整跑中止**：2026-11-14 真跑时 `sh601091`（上市两个月）
    # 就是 36 根，直接把 566 只的候选池打断。
    #
    # **取不到**（`PartialData` / `ThrottleTimeout` / 源不可达）——那是另一回事，
    # 基准日有成交却拿不到 K 线，绝不能当成停牌放过去。
    failed: dict[str, Exception] = dict(pre.failed)
    if batch:
        failed.update(batch.failed)
    failed = {s: e for s, e in failed.items() if s not in km}   # 兜底成功的不算失败
    depth_bad: dict[str, Exception] = {}
    hard: dict[str, Exception] = {}
    for sym, exc in failed.items():
        (depth_bad if isinstance(exc, (InsufficientDepth, HoleUnreachable))
         else hard)[sym] = exc

    if depth_bad:
        print(f"      ⚠️ {len(depth_bad)} 只历史不足（次新/长期停牌），按「K线不足」剔除："
              f"{', '.join(sorted(depth_bad)[:8])}"
              f"{'…' if len(depth_bad) > 8 else ''}")
    if hard:
        print(f"      ⚠️ {len(hard)} 只 K 线取数失败（已剔除）："
              f"{', '.join(sorted(hard)[:8])}{'…' if len(hard) > 8 else ''}")
    hit_cnt = sum(1 for c in pool if km.get(c))
    print(f"      命中 {hit_cnt}/{len(pool)}")

    critical = sorted(set(hard) & set(cross_by_day[S]))
    if critical:
        raise RuntimeError(
            f"基准日有成交但取不到 K 线：{critical[:8]}"
            f"{'…' if len(critical) > 8 else ''}。"
            f"不能按停牌处理，请重跑或检查上游。")
    st.update({"km": km, "km_missing": sorted(hard), "depth_bad": depth_bad})

    # ---- 阶段间配额恢复等待（2026-11-27 加，见 `stage_gap` 模块的文档）----
    #
    # 只在**本次真抓过数据**时等：全部命中缓存的补跑（比如周末重跑一次）
    # 本来就没发请求，白等纯属浪费。等待时长由 `stage_gap` 按历史观测自动校准。
    st["stage_gap_used"] = None      # 本次没等 → 行情阶段不参与等待时长的学习
    if pre.ok:
        gap, why = _stage_gap(hub)
        if gap > 0:
            print(f"      配额恢复等待 {gap:.0f}s：K 线 {len(pre.ok)} 只刚落库，"
                  f"先让上游滑动窗口回落，再去取行情（{why}）", flush=True)
            time.sleep(gap)
            st["stage_gap_used"] = gap


# ---------------------------------------------------------------- 5 裁决

def _select(st) -> None:
    a, need, S, pool = st["a"], st["need"], st["S"], st["pool"]
    cross_by_day, st_by_day = st["cross_by_day"], st["st_by_day"]
    km = st["km"]
    depth_bad = st.get("depth_bad") or {}
    print("[5/6] 逐条裁决 ...", flush=True)
    hit, watch, rej_raw, rej_code = [], [], {}, {}
    for c in pool:
        # 历史不够的股票不去 find_start：一来它必然返回 None（没有 bar），二来
        # 报告里要能看出"是被上游数据深度剔的，不是被规则剔的"。
        if c in depth_bad:
            why0 = "K线历史不足（上游只有部分历史）"
            rej_raw[why0] = rej_raw.get(why0, 0) + 1
            rej_code[c] = ["FS", why0]
            continue
        name = next((cross_by_day[d][c].get("name") for d in need
                     if c in cross_by_day[d]), "")
        det, why0 = find_start(c, name, km.get(c, []), S)
        if det is None:
            rej_raw[why0] = rej_raw.get(why0, 0) + 1
            rej_code[c] = ["FS", why0]
            continue
        # 次新集合先传空：list_date 要等幸存者出来才批量取（见 _check_new）。
        # ⑧ 的参数从这里一次性传进去，judge 内部不再读全局常量。
        ok, why = judge(det, km[c], S, a.n, cross_by_day, st_by_day, {},
                        a.ma60_gap, C3_RATIO,
                        (a.dd_max, a.dd_lr, a.dd_window, DD_GAP))
        if ok:
            hit.append(det)
        else:
            # 主名单仍按旧规则 ④a/④b 淘汰；若恰好停在旧规则上，再单独用
            # 「跳过旧规则、要求 MA120 趋势」复判一次。通过者进入扩展观察池，
            # 不改变主名单、不参与计数断言，也不影响下游工具。
            if old_rule_failed(why):
                okw, _why_w = judge(
                    det, km[c], S, a.n, cross_by_day, st_by_day, {},
                    a.ma60_gap, C3_RATIO,
                    (a.dd_max, a.dd_lr, a.dd_window, DD_GAP),
                    old_rule=False, new_rule=True)
                if okw:
                    watch.append(det)
            rej_raw[why] = rej_raw.get(why, 0) + 1
            rej_code[c] = ["JD", why]
    st.update({"hit": hit, "watch": watch, "rej_raw": rej_raw,
               "rej_code": rej_code, "rej": {}})


# ---------------------------------------------------------------- 5b 次新复检

def _check_new(st) -> None:
    """对裁决幸存者批量取 profile，用 `list_date` 判次新（上市不足 5 年）。

    原版的四桶标签（5 天/3 月/1 年/3 年）并集就是「未满 3 年」；2026-12-24
    把门槛改成 5 年后，四桶标签已不够用，改用精确到日的 `list_date`。
    `list_date` 是静态事实，d* 日与 S 日用同一判定（5 年边界跨 5 天窗口的
    概率可忽略——真跨了，按日标签也会把两边判成不同结果，未必更对）。

    profile 取回来顺便给下一步用：`industry`（行业标注），一份两用。
    2026-12-04 起不再需要 `is_financial`——`finance` 域连同「毛利率改善」
    标注一起从这条流水线里删掉了（见 `_save_results` 的说明）。
    """
    hub, hit, watch, S = (st["hub"], st["hit"], st.get("watch", []), st["S"])
    st["profile"] = {}
    if not hit and not watch:
        return
    print(f"      次新复检：对 {len(hit) + len(watch)} 只幸存者取 profile ...", flush=True)
    batch = hub.ensure_many("profile", [x["code"] for x in hit + watch],
                            want.profile())
    profile = {sym: r.rows[0] for sym, r in batch.ok.items() if r.rows}
    if batch.failed:
        print(f"      ⚠️ {len(batch.failed)} 只 profile 取数失败"
              f"（次新/行业/金融判定按「未知」处理）："
              f"{', '.join(sorted(batch.failed)[:8])}")
    st["profile"] = profile

    cutoff_new = (dt.date.fromisoformat(S)
                  - dt.timedelta(days=int(NEW_STOCK_YEARS * 365.25))).isoformat()
    def is_new(x):
        p = profile.get(x["code"])
        listed = (p or {}).get("list_date")
        return bool(listed and listed > cutoff_new)

    drop = [x for x in hit if is_new(x)]
    drop_watch = [x for x in watch if is_new(x)]
    for x in drop:
        why = f"⑤ 次新（{profile[x['code']]['list_date']} 上市，未满{NEW_STOCK_YEARS:g}年）"
        st["rej_raw"][why] = st["rej_raw"].get(why, 0) + 1
        st["rej_code"][x["code"]] = ["JD", why]
    st["hit"] = [x for x in hit if x not in drop]
    # 观察池的次新票直接从观察池拿掉即可：它们本来已经被旧规则记进
    # rej_code，不能再往主名单的剔除账里加一行，否则计数断言会重复。
    st["watch"] = [x for x in watch if x not in drop_watch]
    if drop:
        print(f"      次新剔除 {len(drop)} 只")
    if drop_watch:
        print(f"      扩展观察池次新剔除 {len(drop_watch)} 只")


# ---------------------------------------------------------------- 6 行情/换手

def _learn_stage_gap(st, batch) -> None:
    """把行情首轮的结果换算成「下次该等多久」，并落盘。

    只在本次**真等过**的时候学：没等（阶段 4 全部命中缓存）就没有「等得够不够」
    这个信息，硬学只会把上一次的参数误当成本次的结论。人工指定了
    `STOCKHUB_STAGE_GAP_S` 时也不学——人明确表态了就别自动覆盖。
    """
    if os.environ.get("STOCKHUB_STAGE_GAP_S") not in (None, ""):
        return
    gap_used = st.get("stage_gap_used")
    if gap_used is None:
        return
    hub = st["hub"]
    path = _gap_path(hub)
    state = stage_gap.State.load(path)
    lap = stage_gap.observe(state, tried=len(batch.ok) + len(batch.failed),
                            failed=len(batch.failed), date=st["S"],
                            gap_used=gap_used)
    state.save(path)
    print(f"      {stage_gap.describe(lap)}", flush=True)


def _enrich_market(st) -> None:
    a, hub, S, hist = st["a"], st["hub"], st["S"], st["hist"]
    cross_by_day, km = st["cross_by_day"], st["km"]
    hit, watch = st["hit"], st.get("watch", [])
    print("[6/6] 取行情 / 计算换手 / 写结果 ...", flush=True)
    turn_meta = {"启用": False, "原因": "无候选"}
    final, watch_final, rej2 = [], [], {}
    q: dict = {}
    turn_pool_n = 0

    if hit or watch:
        # **整个候选池**都要流通市值，不只是入选股。换手分位是「池内分位」——
        # 只有池里每只都算得出换手，分位才有意义。原先只给入选股取 quote、
        # 却拿 pool 建 cap_snapshot，池内非入选股的 circ_mv 恒为 None、
        # 换手恒为 (None,0)，于是分母缩成了「入选名单」：
        # 池内样本 ≈ 入选数，`--turn-pct` 在名单 <20 只时永远不触发硬过滤。
        # 2026-11-14 与原版对照（11-13 一期池 4302 只）才暴露出来。
        #
        # 2026-12-03 起池子 = 全市场有价股票（闸 1 已删），所以这里的分母就是
        # 「全市场」——同一个换手值不会因为当周涨跌家数多少而换档，正是删闸 1 的收益。
        #
        # 代价是请求数从「入选数/40」变成「池内股票数/40」（5030 只 ≈ 126 批）；
        # quote 的批次已经由 hub 的适配器一次 40 只聚合，不是每股一个请求。
        # **必须走 ensure_bulk，不能 ensure_many**（2026-11-15 修）：
        # `ensure_many` 是"逐只 ensure"的循环，而 quote 的适配器本身支持 40 只/请求
        # （`westock._quote` 里有 `for i in range(0, len(codes), BATCH)`）——逐只
        # 调用等于把这个能力整个丢掉：4304 只 = 4304 次单码请求，必然把服务端打成
        # 限频（真跑实测："quote sh603130 失败：data_quote 上游多次未返回数据"连刷）。
        # `ensure_bulk` 把整批交给适配器，请求数降到 ⌈4304/40⌉ ≈ 83 次。
        pool_codes = list(st["pool"])
        need_q = want.quote(S)
        pre_q = hub.ensure_bulk("quote", pool_codes, need_q)   # 只负责"把缺的补进库"

        # ---- 用这一轮的结果校准下次的配额等待（见 `stage_gap`）----
        #
        # 首轮失败只数就是「上一阶段是不是把窗口挤爆了」最直接的证据：失败多说明
        # 等得不够，一只没挂说明等多了。命中缓存的不计入样本（它们没发请求）。
        _learn_stage_gap(st, pre_q)

        # 再从库里统一读一遍：`ensure_bulk` 的 `Batch.ok` **只含本次真去抓的那些**，
        # 命中的一只也不返回（它没有 `ensure` 那种"从库里读出来"的语义）。
        # 直接拿 `ok` 当结果，会让"库里已有 1035 只"这批凭空消失——
        # 实测症状是"入选股流通市值缺失 38/38 只"，而库里明明存着。
        q = {}
        for sym in pool_codes:
            rows = hub.read("quote", sym, need_q).rows
            if rows:
                q[sym] = rows[0]

        # 入选股缺市值 → 中止（名单里的换手列会错）。
        # 池内非入选股缺市值 → 只让它退出分位分母，不中止：它不影响任何入选股
        # 的换手值，只影响分位的分母规模，而分母规模已经打印出来了。
        missing_cap = [x["code"] for x in hit
                       if not (q.get(x["code"]) or {}).get("circ_mv")]
        if missing_cap:
            raise RuntimeError(
                f"入选股流通市值缺失 {len(missing_cap)}/{len(hit)} 只（如 "
                f"{missing_cap[:5]}）。换手率无法计算，"
                f"终止以免产出不可信名单。")
        missing_watch = [x["code"] for x in watch
                         if not (q.get(x["code"]) or {}).get("circ_mv")]
        if missing_watch:
            sys.stderr.write(
                f"      ⚠️ 扩展观察池 {len(missing_watch)} 只缺行情，"
                f"仍保留在观察池但换手显示为空：{missing_watch[:5]}\n")
        pool_missing = len(pool_codes) - len(q)
        if pool_missing:
            sys.stderr.write(
                f"      ⚠️ 池内 {pool_missing}/{len(pool_codes)} 只取不到行情，"
                f"退出换手分位分母（分位基于剩余 {len(q)} 只计算）\n")

        # 展示用「最新收盘价」直接取 S 日横截面的 close——口径精确对齐基准日，
        # 不受 quote 是「当期一份」的影响（补跑历史日时 quote 里存的其实是
        # 最新交易日的市值，close 用 scan 的更准）。
        scan_s = {r["symbol"]: r for r in hub.scan_cached(S)}

        cap_snapshot = {c: (q.get(c) or {}).get("circ_mv") for c in pool_codes}
        cal20 = hist[-TURN_WINDOW:]
        kept, turn_meta, dropped = apply_turnover(
            hit, st["pool"], km, cap_snapshot, cal20,
            a.turn_pct, a.turn_min, a.turn_max)
        if turn_meta.get("启用"):
            for code, why in dropped:
                rej2[why] = rej2.get(why, 0) + 1
                st["rej_code"][code] = ["TN", why]
            hit = kept
            print(f"      换手过滤：{turn_meta['保留档位']}，剔除线 "
                  f"{turn_meta['剔除线%']}%（池内 {turn_meta['池内样本']} 只），"
                  f"剔除 {len(dropped)} 只、保留 {len(kept)} 只；"
                  f"{turn_meta['自适应']}")
            if len(kept) < a.turn_min:
                sys.stderr.write(
                    f"      ⚠️ 换手过滤后仅 {len(kept)} 只（<{a.turn_min}）："
                    f"可加 --turn-pct 0.6 再放宽，或接受本期名单偏少\n")
        else:
            hit = kept
            print(f"      换手标注：池内 {turn_meta.get('池内样本', 0)} 只，"
                  f"{turn_meta['原因']}；名单按换手分位升序排列")
        turn_pool_n = turn_meta.get("池内样本", 0)

        def enrich(x):
            r = q.get(x["code"], {})
            cap = r.get("circ_mv")
            tmv = r.get("total_mv")
            chg = (cross_by_day.get(x["d_star"], {}).get(x["code"]) or {}).get("pct_chg")
            x.update({
                "chg": chg,
                "r20": round(x["close"] / x["ma20"] * 100 - 100, 2),
                "r60": round(x["close"] / x["ma60"] * 100 - 100, 2),
                "m20_m60": round(x["ma20"] / x["ma60"], 4),
                "float_cap_yi": round(cap / 1e8, 2) if cap else None,
                "total_cap_yi": round(tmv / 1e8, 2) if tmv else None,
                # S 日横截面的收盘价：与基准日严格同日（quote 的 price 在补跑
                # 历史日时会是最新交易日的价，不能用）。
                "price": (scan_s.get(x["code"]) or {}).get("close"),
            })
            return x

        for x in hit:
            final.append(enrich(x))

        # 扩展观察池只标注换手，不参与 `--turn-pct` 硬过滤：它是给人工做
        # 基本面复查的宽口径线索，不应因为主名单的换手档位而消失。主名单
        # 仍然照旧执行换手硬过滤。
        if watch:
            watch, _watch_meta, _watch_dropped = apply_turnover(
                watch, st["pool"], km, cap_snapshot, cal20,
                0.0, a.turn_min, a.turn_max)
        for x in watch:
            watch_final.append(enrich(x))

    for k, v in rej2.items():
        st["rej_raw"][k] = st["rej_raw"].get(k, 0) + v
    for why, n in st["rej_raw"].items():
        k = reason_cat(why)
        st["rej"][k] = st["rej"].get(k, 0) + n

    # 计数断言：pool 里每只股票有且只有一种去向（入选 / 某一阶段被剔）。
    n_rej = sum(st["rej_raw"].values())
    final_codes = {x["code"] for x in final}
    pool = st["pool"]
    if len(pool) != len(final) + n_rej:
        raise RuntimeError(
            f"计数不自洽：候选池 {len(pool)} ≠ 入选 {len(final)} + 剔除 {n_rej}")
    if set(st["rej_code"]) & final_codes:
        raise RuntimeError(
            f"同一只股票既入选又被剔除：{sorted(set(st['rej_code']) & final_codes)[:5]}")
    if set(st["rej_code"]) | final_codes != set(pool):
        miss = sorted(set(pool) - (set(st["rej_code"]) | final_codes))
        extra = sorted((set(st["rej_code"]) | final_codes) - set(pool))
        raise RuntimeError(
            f"逐股去向不完整：池中无去向 {miss[:5]}；池外多出 {extra[:5]}")
    st.update({"q": q, "turn_meta": turn_meta, "final": final,
               "watch": watch_final, "turn_pool_n": turn_pool_n})


# ---------------------------------------------------------------- 7 行业标注

def _annotate_industry(st) -> None:
    final, watch, profile = st["final"], st.get("watch", []), st["profile"]
    both = final + watch
    for x in both:
        x["sw1"] = (profile.get(x["code"]) or {}).get("industry") or "未分类"
    unknown = [x["code"] for x in both if x["sw1"] == "未分类"]
    if unknown:
        sys.stderr.write(
            f"      ⚠️ {len(unknown)} 只无行业归属"
            f"（{', '.join(unknown[:5])}{'…' if len(unknown) > 5 else ''}），"
            f"CSV 记「未分类」\n")


# ---------------------------------------------------------------- 8 落库

def _write(st) -> None:
    """只落 results.db，不再产出 CSV。

    CSV 原来有两个角色：给人看，和给下游三个工具当输入。2026-11-15 起两个
    都被 results.db 接走（`--from-select` 读同一批 `select_result`），
    于是这里只保留三件事：排好顺序、计数、写库。
    """
    final, watch = st["final"], st.get("watch", [])
    # 展示顺序：池内换手分位升序（最冷在前）；分位 None 的排最后。
    for rows in (final, watch):
        rows.sort(key=lambda x: (x.get("turn20_rank") is None,
                                 x.get("turn20_rank") or 0.0, x["code"]))
    st.update({"n_csv": len(final), "n_watch": len(watch)})
    _save_results(st, final, st["S"])


def _save_results(st, final, S) -> None:
    """把入选名单写进结果库（`x` 就是名单里那个 dict，不另做映射层）。

    `gross_margin_up`（毛利率改善）2026-12-04 起不再写：那一列还留在
    `select_result` 里（历史批次的值不动，看板也不再显示），只是这条流水线
    不再为它去取 `finance` 域。
    """
    try:
        from stock_data_fetch import results
    except Exception:                            # noqa: BLE001
        return
    def row_of(x):
        slope = x.get("ma120_slope")
        return {
            "symbol": x["code"], "name": x.get("name"),
            "industry": x.get("sw1"), "launch_date": x.get("d_star"),
            "days_since_launch": x.get("age"), "vol_multiple": x.get("vcross"),
            "launch_gain_pct": x.get("chg"), "ma20_gap_pct": x.get("r20"),
            "ma60_gap_pct": x.get("r60"),
            "ma20_ma60_ratio": x.get("m20_m60"),
            "ma120_slope_pct": round(slope, 2) if slope is not None else None,
            "ma120_ok": x.get("ma120_ok"),
            "turnover20": x.get("turn20"), "pool_turnover_rank": x.get("turn20_rank"),
            "pool_size": st.get("pool_n"), "stars": turn_star(x.get("turn20_rank")),
            "close": x.get("price"), "market_cap_yi": x.get("total_cap_yi"),
            "payload": x,
        }

    rows = [row_of(x) for x in final]
    watch_rows = []
    for x in st.get("watch", []):
        r = row_of(x)
        ratio = x.get("m20_m60")
        r["watch_reason"] = (
            "旧规则不过（MA20/MA60=%s < %.2f），MA120 20日斜率 %+.2f%% 通过"
            % (f"{ratio:.4f}" if ratio is not None else "—", C3_RATIO,
               x.get("ma120_slope") or 0.0))
        watch_rows.append(r)
    results.save("select", rows, S, argv="stock_kline_screen",
                 note=(f"候选池 {st.get('pool_n')} 只 / 入选 {len(final)} 只"
                       f" / 扩展观察池 {len(watch_rows)} 只"),
                 watch_rows=watch_rows)
