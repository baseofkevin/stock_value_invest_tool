"""`ensure_bulk()` 的增量语义测试（离线，不联网）。

**为什么单独建一个文件**：`ensure_bulk` 是各工具取 K 线的主路径（一次 4000+ 只），
但在这之前**一条测试都没有**——`grep ensure_bulk stock_data_fetch/tests/*.py` 零命中。
结果是它悄悄跟单只路径 `_pull()` 分了叉：

    `_pull()`     先 `missing_segments()` 算出"缺哪一段"，只取那一段（增量）
    `ensure_bulk()` 直接拿 `need` 整段去取（永远 300 根 × 全部股票）

2026-11-15 实测后果：日增量该回 4304 行，实际请求 1,291,200 行（300 倍），
一次批量就把上游配额桶打穿，4304 只要跑 50–75 分钟。本文件把那三条语义钉住：

1. 只缺最后一天 → 只请求那一天（`start = 覆盖末端之后的下一个交易日`；
   日历末端不够时退回自然日 +1，见 `coverage._next_trading`），不是整段；
2. 完全没有覆盖 → 才整段取；
3. 批量里大面积丢码 → 拆半再取（原版 `_kline_fetch` 的做法），而不是整批重试。

跑法：

    cd /home/kevin/MyData/stock_value_invest_tool && \
    STOCKHUB_TMP=/home/kevin/DeepSeekHarness/.review-tmp \
    /home/kevin/.workbuddy/binaries/python/versions/3.13.12/bin/python3 \
        -m stock_data_fetch.tests.test_bulk
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent
sys.path.insert(0, str(PROJECT))

from stock_data_fetch import api, sources                        # noqa: E402
from stock_data_fetch import finance                              # noqa: E402
from stock_data_fetch import coverage as C                       # noqa: E402
from stock_data_fetch import db                                  # noqa: E402
from stock_data_fetch.calendar import TradingCalendar            # noqa: E402
from stock_data_fetch.config import DEFAULT_CALENDAR, DEFAULT_SCHEMA  # noqa: E402
from stock_data_fetch.need import want                           # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(f"{name}{('：' + detail) if detail else ''}")
        print(f"  ❌ {name}" + (f"（{detail}）" if detail else ""))


def mkdtemp(prefix: str) -> Path:
    root = Path(os.environ.get("STOCKHUB_TMP") or PROJECT / ".testtmp")
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root))


class FakeHub:
    """只实现 `ensure_bulk()` 真正用到的那几个属性。"""

    def __init__(self, conn, cal, target):
        self.conn = conn
        self.cal = cal
        self.target = target
        self.throttle = object()          # 真值即可，免得去构造 Throttle
        self.cfg = None
        self.pruned = []


class RecordingRouter:
    """记录每次 `fetch()` 拿到的 need，并按指定行为返回行。

    `drop_first`：第一次调用故意只回一半，用来触发拆半重取。
    """

    def __init__(self, bar_for, drop_first=False, raise_on=None):
        self.calls: list[tuple[list[str], object]] = []
        self.rounds: list[int] = []
        self.bar_for = bar_for
        self.drop_first = drop_first
        self.raise_on = raise_on or (lambda syms: False)
        self.spec = sources.get("westock")

    def fetch(self, domain, codes, need, *, rounds=3, tries=3):
        # `rounds` 必须跟着真 `Router.fetch` 的签名走（2026-12-11 加：`warm_market`
        # 传 `rounds=1` 关掉重试/冷却）。桩不认这个 kwarg，`_fetch_split` 会抛
        # TypeError、被 `ensure_bulk` 当成"上游没回"，症状是 `calls` 恒为 0。
        self.calls.append((list(codes), need))
        self.rounds.append(rounds)
        self.last_tries = tries
        if self.raise_on(codes):
            raise RuntimeError("假装上游这次没回（偶发）")
        got = sources.Got()
        use = list(codes)
        if self.drop_first and len(self.calls) == 1:
            use = codes[: max(1, len(codes) // 4)]      # 只回 1/4，触发大面积丢码
        for sym in use:
            row = self.bar_for(sym, need.end)
            if row:
                got.rows[sym] = row if isinstance(row, list) else [row]
        return got, self.spec


def seed_bars(conn, cal, sym, end, n):
    """往库里塞 n 根 bar，最后一天是 `end`。"""
    days = [d for d in cal.days if d <= end][-n:]
    with db.tx(conn):
        conn.executemany(
            "INSERT OR REPLACE INTO kline(symbol,date,open,high,low,close,volume,amount) "
            "VALUES(?,?,?,?,?,?,?,?)",
            [(sym, d, 10.0, 10.5, 9.5, 10.2, 1e6, 1e7) for d in days])
    return days


def main() -> int:
    tmp = mkdtemp("bulk-")
    db_path = tmp / "t.db"
    db.create_db(db_path, DEFAULT_SCHEMA)
    conn = db.connect(db_path)
    cal = TradingCalendar.load(DEFAULT_CALENDAR)

    # 锚点必须固定在**日历内部**，不能用 `cal.days[-1]`。
    # 2026-11-17 改：默认日历已由 `build_calendar.py` 生成到当天（末端 2026-11-17），
    # 旧写法 `end = cal.days[-1]` 会把锚点推到 11-17——比下面的 horizon(11-16) 还晚，
    # 于是用例 1 变成"已命中、零请求"，`rows.calls[0]` 直接 IndexError。
    end = "2026-11-13"                          # 周五，日历内部的固定锚点
    need = want.kline(cal, end, bars=300, min_bars=250)
    horizon = "2026-11-16"                      # 下一交易日（人为越过覆盖末端）

    # ---------------------------------------------------------------- 用例 1
    print("\n用例 1：只缺最后一天 → 只请求那一天")
    sym = "sh600000"
    seed_bars(conn, cal, sym, end, 300)
    with db.tx(conn):
        C.merge(conn, cal=cal, need=need, symbol=sym, src="eastmoney")
    check("种下后命中", C.hit(C.read(conn, "kline", sym, need.fp), need) is True)

    need2 = dataclasses.replace(need, end=horizon)
    rows = RecordingRouter(lambda s, e: {"date": e, "open": 11.0, "high": 11.5,
                                         "low": 10.5, "close": 11.2,
                                         "volume": 2e6, "amount": 2e7})
    api._router = lambda hub, throttle: rows                # 打桩，不打上游
    hub = FakeHub(conn, cal, horizon)
    out = api.ensure_bulk(hub, "kline", [sym], need2)

    check("确实取了一次", len(rows.calls) == 1, str(len(rows.calls)))
    codes, used = rows.calls[0]
    # 起点 = 覆盖末端（2026-11-13 周五）之后的**下一个交易日** 11-16。
    # 2026-11-17 改：旧断言写死 "2026-11-14"，那是 `_next_trading()` 的**退路**——
    # 当时日历末端正好是 11-13，`cal.on_or_after("2026-11-14")` 返回 None 才退回自然日 +1。
    # 日历现在覆盖到 11-17，对齐到交易日 11-16 才是主线行为（也是更省的请求）。
    check("请求的是增量段（起点=覆盖末端之后的下一个交易日）", used.start == "2026-11-16",
          str(used.start))
    check("请求段终点=need.end", used.end == horizon, str(used.end))
    check("配额估算按增量算（points ≤ 3，而不是 300）", int(used.points) <= 3,
          str(used.points))
    check("落库成功", sym in out.ok, str(list(out.failed)))
    cov = C.read(conn, "kline", sym, need2.fp)
    check("覆盖末端推进到新日期", cov.end == horizon, str(cov.end))
    check("加了一根（300 → 301）", cov.n == 301, str(cov.n))
    check("改完之后命中，不再重复取", C.hit(cov, need2) is True)

    # ---------------------------------------------------------------- 用例 2
    print("\n用例 2：完全没有覆盖 → 按上游单次上限切成多个窗口，拼起来才是整段")
    #
    # 2026-12-03 改：旧断言是"一次请求拿完整 300 根"。但上游 `data_kline` 单次最多回
    # 250 根、且**只回请求区间里最近的 250 根**（`westock.MAX_KLINE_ROWS`），
    # 所以"一次拿 300 根"从来就没成立过——它只是安静地少给了 50 根。
    # 现在的契约是：切窗，每窗 ≤ 上限，首尾拼起来正好覆盖 `need` 的整段。
    fresh = "sh600001"
    rows2 = RecordingRouter(lambda s, e: {"date": e, "open": 9.0, "high": 9.5,
                                          "low": 8.5, "close": 9.2,
                                          "volume": 1e6, "amount": 1e7})
    api._router = lambda hub, throttle: rows2
    api.ensure_bulk(hub, "kline", [fresh], need)
    cap = sources.max_rows_for("kline")
    check("新股没被并成一个整段批次（那样要不到最老的一段）", len(rows2.calls) >= 2,
          str(len(rows2.calls)))
    check("每窗跨度都不超过上游单次上限",
          all(cal.count(n.start, n.end) <= cap for _, n in rows2.calls),
          f"cap={cap} 实得={[cal.count(n.start, n.end) for _, n in rows2.calls]}")
    check("窗口首尾拼起来正好覆盖 need 的整段",
          rows2.calls[0][1].start == need.start and rows2.calls[-1][1].end == need.end,
          f"{rows2.calls[0][1].start}..{rows2.calls[-1][1].end} vs {need.start}..{need.end}")
    check("配额按各窗实际根数算（合计 300，不是 300×窗数）",
          sum(int(n.points) for _, n in rows2.calls) == cal.count(need.start, need.end),
          str([int(n.points) for _, n in rows2.calls]))

    # ---------------------------------------------------------------- 用例 3
    print("\n用例 3：批量大面积丢码 → 拆半重取")
    #
    # 用例 3/4 测的是**重取与拆半**，不是切窗。用 250 根的 `need250`
    # （跨度恰好等于上游上限）让它们落在单一窗口上，断言才不会被窗口切分干扰。
    need250 = want.kline(cal, end, bars=250, min_bars=250)
    batch = ["sh601000", "sh601001", "sh601002", "sh601003"]
    rows3 = RecordingRouter(lambda s, e: {"date": e, "open": 8.0, "high": 8.5,
                                          "low": 7.5, "close": 8.2,
                                          "volume": 1e6, "amount": 1e7},
                            drop_first=True)
    api._router = lambda hub, throttle: rows3
    out3 = api.ensure_bulk(hub, "kline", batch, need250)
    check("第一次只回了 1/4，触发了补取", len(rows3.calls) > 1, str(len(rows3.calls)))
    check("四只全部落库", len(out3.ok) == 4, str(list(out3.failed)))
    refetched = [c for codes_, _ in rows3.calls[1:] for c in codes_]
    check("补取只针对丢掉的代码", sorted(refetched) == sorted(batch[1:]),
          f"补取={refetched} 期望={batch[1:]}")

    # ---------------------------------------------------------------- 用例 4
    print("\n用例 4：少数几只没回（停牌）→ 不拆半、不重取")
    batch4 = ["sh603000", "sh603001", "sh603002", "sh603003",
              "sh603004", "sh603005", "sh603006", "sh603007"]

    def bar_but_skip_suspended(s, e):
        if s in ("sh603007",):                 # 模拟停牌：上游不回这一只
            return None
        return {"date": e, "open": 7.0, "high": 7.5, "low": 6.5, "close": 7.2,
                "volume": 1e6, "amount": 1e7}

    rows4 = RecordingRouter(bar_but_skip_suspended)
    api._router = lambda hub, throttle: rows4
    out4 = api.ensure_bulk(hub, "kline", batch4, need250)
    check("只取了一次（没有为一只停牌股拆半重问）", len(rows4.calls) == 1,
          str(len(rows4.calls)))
    check("7 只成功、1 只进 failed", len(out4.ok) == 7 and len(out4.failed) == 1,
          f"ok={len(out4.ok)} failed={len(out4.failed)}")

    # ---------------------------------------------------------------- 用例 5
    print("\n用例 5：某一组上游抛异常 → 只把该组记失败，不许打断整跑")
    # 两组要落在**不同的缺段**上，否则会合并成一组、一起成败：
    #   好组覆盖到 11-06 → 缺 (11-09, 11-13)
    #   坏组覆盖到 11-05 → 缺 (11-06, 11-13)
    batch5 = ["sh605000", "sh605001"]
    bad5 = ["sh605002", "sh605003"]
    for sym5 in batch5:
        seed_bars(conn, cal, sym5, "2026-11-06", 300)
        with db.tx(conn):
            C.merge(conn, cal=cal, need=dataclasses.replace(
                need, end="2026-11-06", start="2025-08-18"), symbol=sym5, src="eastmoney")
    for sym5 in bad5:
        seed_bars(conn, cal, sym5, "2026-11-05", 300)
        with db.tx(conn):
            C.merge(conn, cal=cal, need=dataclasses.replace(
                need, end="2026-11-05", start="2025-08-18"), symbol=sym5, src="eastmoney")
    rows5 = RecordingRouter(lambda s, e: {"date": e, "open": 6.0, "high": 6.5, "low": 5.5,
                                          "close": 6.2, "volume": 1e6, "amount": 1e7},
                            raise_on=lambda syms: "sh605002" in syms)
    api._router = lambda hub, throttle: rows5
    try:
        out5 = api.ensure_bulk(hub, "kline", batch5 + bad5, need)
        raised = None
    except Exception as exc:                     # noqa: BLE001
        raised, out5 = exc, None
    check("没有把异常抛给调用方", raised is None, repr(raised))
    if out5 is not None:
        check("坏组进了 failed", set(bad5) <= set(out5.failed), str(list(out5.failed)))
        check("好组照样落库", set(batch5) <= set(out5.ok), str(list(out5.ok)))
        check("两组确实分成两批取", len(rows5.calls) == 2, str(len(rows5.calls)))

    # ---------------------------------------------------------------- 用例 6
    print("\n用例 6：覆盖已到末端但根数不够（次新股）→ 不打上游，直接判深度不足")
    newbie = "sh605100"
    seed_bars(conn, cal, newbie, "2026-11-13", 40)        # 只有 40 根，永远到不了 71
    with db.tx(conn):
        C.merge(conn, cal=cal, need=need, symbol=newbie, src="eastmoney")
    cov_nb = C.read(conn, "kline", newbie, need.fp)
    check("种下的次新股 n=40 且不命中", cov_nb.n == 40 and C.hit(cov_nb, need) is False,
          f"n={cov_nb.n}")
    rows6 = RecordingRouter(lambda s, e: None)
    api._router = lambda hub, throttle: rows6
    out6 = api.ensure_bulk(hub, "kline", [newbie], need)
    check("一次上游都没打", len(rows6.calls) == 0, str(len(rows6.calls)))
    check("记的是 InsufficientDepth 而不是「取数失败」",
          isinstance(out6.failed.get(newbie), api.InsufficientDepth),
          type(out6.failed.get(newbie)).__name__)

    # ---------------------------------------------------------------- 用例 7
    print("\n用例 7：成片历史缺口 → 聚成 1 个窗口，且跨度不超过上游单次上限")
    #
    # 2026-12-03 改：旧断言是"小分组并成 1 个整段批次，points ≥ 250"。那条断言正是
    # 这次要修的病：整段批次跨度 750 根，上游只会回最近 250 根，**一个深洞都补不上**，
    # 而且 415 只 × 750 根一次打穿 12000 行的配额桶（真实 pipeline 就是这么卡死的）。
    # 新契约：聚窗，但窗口跨度必须 ≤ 上游单次上限；缺口日期必须落在窗口内。
    hole_syms = [f"sh6052{i:02d}" for i in range(10)]
    gone_days: list[str] = []
    for i, sym7 in enumerate(hole_syms):
        seed_bars(conn, cal, sym7, "2026-11-06", 300)
        with db.tx(conn):
            C.merge(conn, cal=cal, need=dataclasses.replace(
                need, end="2026-11-06", start="2025-08-18"), symbol=sym7, src="eastmoney")
        gone = conn.execute("SELECT date FROM kline WHERE symbol=? ORDER BY date LIMIT 1 OFFSET ?",
                            (sym7, 100 + i * 7)).fetchone()[0]
        gone_days.append(gone)
        with db.tx(conn):
            conn.execute("DELETE FROM kline WHERE symbol=? AND date=?", (sym7, gone))
            C.merge(conn, cal=cal, need=dataclasses.replace(
                need, end="2026-11-06", start="2025-08-18"), symbol=sym7, src="eastmoney")
    blocked = [s for s in hole_syms if not C.hit(C.read(conn, "kline", s, need.fp), need)]
    check("10 只都被缺口挡住（各自的缺口日期不同）", len(blocked) == 10, str(blocked))
    rows7 = RecordingRouter(lambda sym, e: {"date": e, "open": 7.0, "high": 7.5, "low": 6.5,
                                            "close": 7.2, "volume": 1e6, "amount": 1e7})
    api._router = lambda hub, throttle: rows7
    api.ensure_bulk(hub, "kline", hole_syms, need)
    # 11 组（10 个单日洞 + 1 个共用的末端段）聚成 1 个窗口：一次请求。
    # 并批前这里是 11 组、11 次请求——正是把 westock 打成限频的那个形状。
    check("请求数从 11 降到 1（聚窗生效）", len(rows7.calls) == 1,
          f"{len(rows7.calls)} 次：{[(len(c), str(n.start), str(n.end)) for c, n in rows7.calls]}")
    cap7 = sources.max_rows_for("kline")
    win7 = rows7.calls[0][1]
    check("窗口跨度不超过上游单次上限", cal.count(win7.start, win7.end) <= cap7,
          f"{cal.count(win7.start, win7.end)} 根 vs 上限 {cap7}")
    check("所有缺口日期都落在窗口内（否则这一轮补不上）",
          all(win7.start <= d <= win7.end for d in gone_days),
          f"窗口 {win7.start}..{win7.end}，缺口 {min(gone_days)}..{max(gone_days)}")

    # ---------------------------------------------------------------- 用例 9
    print("\n用例 9：要 750 根 → 切成多个 ≤250 根的窗口（回归：曾并成一个整段批次）")
    #
    # 这就是真实 pipeline 的死法：`KLINE_BARS=750`，408 个深历史洞被并成
    # 「415 只 × 750 根 = 311,250 行」的单一请求 → 打穿配额桶 + 一个洞都补不上。
    deep = "sh605400"
    need750 = want.kline(cal, end, bars=750, min_bars=71)
    rows9 = RecordingRouter(lambda s, e: {"date": e, "open": 5.0, "high": 5.5, "low": 4.5,
                                          "close": 5.2, "volume": 1e6, "amount": 1e7})
    api._router = lambda hub, throttle: rows9
    api.ensure_bulk(hub, "kline", [deep], need750)
    cap9 = sources.max_rows_for("kline")
    total9 = cal.count(need750.start, need750.end)
    check("750 根被切成多个窗口", len(rows9.calls) >= 3, str(len(rows9.calls)))
    check("每窗跨度 ≤ 上游单次上限",
          all(cal.count(n.start, n.end) <= cap9 for _, n in rows9.calls),
          f"cap={cap9} 实得={[cal.count(n.start, n.end) for _, n in rows9.calls]}")
    check("窗口首尾拼起来正好覆盖 750 根的整段",
          rows9.calls[0][1].start == need750.start
          and rows9.calls[-1][1].end == need750.end,
          f"{rows9.calls[0][1].start}..{rows9.calls[-1][1].end} "
          f"vs {need750.start}..{need750.end}")
    check("配额合计 = 整段根数（不是 750×窗数）",
          sum(int(n.points) for _, n in rows9.calls) == total9,
          f"{sum(int(n.points) for _, n in rows9.calls)} vs {total9}")

    # ---------------------------------------------------------------- 用例 8
    print("\n用例 8：缺口重取过还是缺 → 记一次退避，下一轮不再白打（原来永不收敛）")
    holed8 = "sh605300"
    # 覆盖要到 need.end（否则"末端不足"本身就该重取，测不出退避的效果）
    seed_bars(conn, cal, holed8, "2026-11-13", 300)
    gone8 = conn.execute("SELECT date FROM kline WHERE symbol=? ORDER BY date LIMIT 1 OFFSET 120",
                         (holed8,)).fetchone()[0]
    with db.tx(conn):
        conn.execute("DELETE FROM kline WHERE symbol=? AND date=?", (holed8, gone8))
        C.merge(conn, cal=cal, need=need, symbol=holed8, src="eastmoney")
    check("缺口存在且阻塞命中",
          C.read(conn, "kline", holed8, need.fp).blocking == 1,
          str(C.read(conn, "kline", holed8, need.fp).detail))

    # 上游"重取一遍还是缺那一天"：直接把库里现有的 299 根再回一遍。
    same8 = [r for r in api.read(hub, "kline", holed8, need).rows]
    rows8 = RecordingRouter(lambda sym, e: same8)
    api._router = lambda hub, throttle: rows8
    api.ensure_bulk(hub, "kline", [holed8], need)
    cov8 = C.read(conn, "kline", holed8, need.fp)
    check("重取过这一段仍缺 → retry 记到 1", cov8.detail and cov8.detail[0].retry == 1,
          str(cov8.detail))
    check("记了下次再试的时间（不再每轮都打）",
          bool(cov8.detail and cov8.detail[0].next_try_at), str(cov8.detail))
    n8 = len(rows8.calls)
    api.ensure_bulk(hub, "kline", [holed8], need)
    check("紧接着再跑一次不再打上游", len(rows8.calls) == n8, str(len(rows8.calls) - n8))

    # ---------------------------------------------------------------- 用例 10
    print("\n用例 10：根数够（n ≥ min_points）+ 洞在退避 → 拿现有数据放行，不记深度不足")
    #
    # 用例 8 的收尾正好是这个状态：n=299、1 个停牌洞、next_try_at 还没到。
    # 改之前这里会被判成 `InsufficientDepth`，日志写"只有 299 根，达不到 250 根"
    # ——自相矛盾；而且**退避期一过它就又变成"有待补段"**，于是同一份数据
    # 在不同的时刻跑会得到不同的名单（2026-12-03 真实 pipeline 里 411 只票
    # 就是这么被写进"K线历史不足"的）。
    cov10 = C.read(conn, "kline", holed8, need.fp)
    check("前提：根数够、且有阻塞洞在退避",
          cov10.n >= need.min_points and cov10.blocking > 0
          and all(h.next_try_at for h in cov10.detail if not h.permanent),
          f"n={cov10.n} / 需 {need.min_points} / 洞={cov10.detail}")
    n10 = len(rows8.calls)
    out10 = api.ensure_bulk(hub, "kline", [holed8], need)
    check("不记 InsufficientDepth（不进 failed）", holed8 not in out10.failed,
          type(out10.failed.get(holed8)).__name__)
    check("进 ok，且拿得到库里的 K 线", holed8 in out10.ok and len(out10.ok[holed8].rows) > 0,
          f"ok={list(out10.ok)} rows={len(out10.ok[holed8].rows) if holed8 in out10.ok else 0}")
    check("单列在 passed 里（日志的『落库 N 只』不虚报）", holed8 in out10.passed,
          str(out10.passed))
    check("仍然一次上游都没打（停牌洞上游给不出）", len(rows8.calls) == n10,
          str(len(rows8.calls) - n10))

    # ---------------------------------------------------------------- 用例 11
    print("\n用例 11：连续多批一只都没取到 → fail_fast 熔断，不磨完整个池子")
    #
    # 2026-12-11 实测：`data_finance` 整段限频时，全市场 123 批 × 每批 3 次重试
    # × 30 秒冷却，29 分钟只走了 20 批、一条数据没进库。breaker 要在第 3 批就停。
    many = [f"sh{610000 + i}" for i in range(200)]
    boom = RecordingRouter(lambda sym, end: None, raise_on=lambda codes: True)
    api._router = lambda hub, throttle: boom
    seen = []
    out11 = api.ensure_bulk(hub, "kline", many, need250, fail_fast=3,
                            on_batch=lambda *a: seen.append(a))
    check("第 3 批失败后就不再问了", len(boom.calls) == 3, str(len(boom.calls)))
    check("剩下的票全部记进 failed（没静默丢）", len(out11.failed) == len(many),
          f"{len(out11.failed)}/{len(many)}")
    check("Batch 标记 aborted", out11.aborted is True)
    check("进度回调每批一次、带批数与总数",
          len(seen) == 3 and seen[0] == (1, 5, 0, 40), str(seen[:1]))

    # ---------------------------------------------------------------- 用例 12
    print("\n用例 12：warm_market 把 fail_fast / on_batch 透传，且保持 rounds=1")
    captured = {}
    captured_need = {}
    real_bulk = api.ensure_bulk

    def fake_bulk(hub_, domain, syms_, need_, **kw):
        captured.update(kw)
        captured_need["value"] = need_
        return api.Batch()

    api.ensure_bulk = fake_bulk
    try:
        finance.warm_market(hub, ["sh600000"], target=end, fail_fast=2,
                            end="2026-09-30", on_batch=lambda *a: None)
    finally:
        api.ensure_bulk = real_bulk
    check("fail_fast / on_batch / tries 透传，rounds 仍为 1",
          captured.get("fail_fast") == 2 and captured.get("rounds") == 1
          and captured.get("tries") == 2
          and callable(captured.get("on_batch")), str(captured))
    check("warm_market(end=) 把覆盖目标设成指定报告期，不再按 target 推",
          captured_need["value"].end == "2026-09-30",
          str(getattr(captured_need.get("value"), "end", None)))

    conn.close()
    print("\n" + "=" * 50)
    print(f"通过 {PASS} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print("  失败：" + f)
    print(f"临时目录（可删）：{tmp}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
