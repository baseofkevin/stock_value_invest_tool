"""只读结果库访问层（两个库：`results.db` 全读，`shared.db` 只读价格与标注）。

**一切都在这里读，别在路由里写 SQL。** 路由关心的是"页面要哪些数字"，
这里关心的是"库里怎么取"——两件事混在一起时，改一个字段名
要翻十几个路由函数。分层原则见 `ARCHITECTURE.md`（看板只读两库、
只往 `results.db` 写）。

三条约定：

1. **取数一律只读**（`mode=ro`）。网站不该成为第二个写库的进程：`results.db`
   是 WAL 模式，工具在写、Front 在读，很容易踩到 "database is locked"。
   只读连接不会加写锁，也不会顺手把 -wal 文件 checkpoint 掉。
   连 schema 升级（`results.py` 的 `_migrate`）也不在这里做——老库缺 `kind`
   列时这里退化成"全按批量算"，页面照常开，升级交给下一次跑工具。
   **唯一的写**是几张人工表（`excluded` 排除名单 / `excluded_keep` 手动取消
   排除的记录、`growth_note` 读财报笔记、`growth_note_image` 笔记附图、
   `batch_note` 每批的行业重点、`researched` 已研究标记）：那是人在页面上
   点的、敲的、贴的，不落盘就白写了。
   写只走 `connect_rw()`，一次 UPSERT / DELETE、写完就关，
   而且不碰工具写的任何表——工具在跑的时候点一下排除，也不会卡住它。
   **`shared.db` 一个字都不写**（它是原件库，见 `ARCHITECTURE.md` 原则一/四）。
2. **批次 = 基准日**（`run.target_date`）。每周五盘后那一批票是一个批次，
   看板默认停在最新批次，也能往上翻历史批次。批次只统计 `kind='batch'`
   的运行，单只随手的结论不混进周五那一批。
3. **单只 = `kind='single'`**。同一只票可能在不同时间被跑过很多次，
   个股页**只摆最近一份**（`symbol_row()`，取 `run.id` 最大的那条）。
   原来还有一张"历次结果"时间线（`symbol_timeline()` + `symbol_history()`
   + `_brief()`），2026-11-15 页面去掉后没有任何调用者，2026-11-17 一并删掉——
   留着只会让下一个读代码的人以为页面还有这一块。
4. **payload 是任意 JSON**：工具加字段不必改库表，网站按需读取。
   读不到就给 None，页面显示 `—`，不报错。
"""
from __future__ import annotations

import base64
import datetime as dt
import gzip
import json
import os
import sqlite3
from pathlib import Path

from stock_data_fetch.clock import market_now
from stock_data_fetch.results import is_official_batch as _official_batch

ROOT = Path(__file__).resolve().parents[1]
#: 库都在 `data/` 下（2026-12-12 从项目根移入），与 `run.py` / 数据层同一套默认值。
DEFAULT_DB = Path(os.environ.get("STOCK_RESULTS_DB") or ROOT / "data" / "results.db")
SHARED_DB = Path(os.environ.get("STOCK_SHARED_DB") or ROOT / "data" / "shared.db")
"""共享库（原件层）。看板只读它两处：`price` / `index_price`（冷热极点页的价格）
和 `annotation`（垄断标注，经 `stock_review_assess.load` 读）。

环境变量是为了"拿副本调试"，与 `STOCK_RESULTS_DB` 同一个用途——线上默认就是 `data/` 那份。
**这个库看板一个字都不写**：它的覆盖表 / 水位 / 同事务不变量一被旁人写，整套覆盖判定就失效。"""

RESULTS_DB = Path(os.environ.get("STOCK_RESULTS_DB") or DEFAULT_DB)
"""结果库（派生结论层）：四张主结果表 + 选股观察池 + `run` + `market_regime` + `price_stat` + `excluded`。

`create_app()` 传进来的路径优先。看板在这里唯一会写的是 `excluded` / `excluded_keep`
（见上面第 1 条）。"""

TRADE_CALENDAR = Path(os.environ.get("STOCKHUB_CALENDAR")
                      or ROOT / "state" / "trading_calendar.json")
"""交易日历。批次页用它区分"能补跑"和"周日/节假日不能补跑"；
读不到就退回按周一至周五判断。"""

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _trading_days() -> set[str]:
    """日历里的交易日；文件缺失/损坏时返回空集合，由调用方按工作日兜底。"""
    try:
        data = json.loads(TRADE_CALENDAR.read_text(encoding="utf-8"))
        return {str(d) for d in (data.get("days") or [])}
    except (OSError, ValueError, TypeError):
        return set()


def _is_trading_day(day: str, days: set[str]) -> bool:
    if days:
        return day in days
    try:
        return dt.date.fromisoformat(day).weekday() < 5
    except ValueError:
        return False

#: 工具 → (表名, 中文名, 一句话说明, 页面路径)
TOOLS = {
    "select": ("select_result", "选股", "全市场有价并集 → 上穿 MA20 + 36 个完整月月线底部；MA120 只做标签", "/select"),
    "cycle": ("cycle_result", "周期弹性", "是不是周期股 / 弹性强弱 / 在周期哪个位置", "/cycle"),
    "quality": ("quality_result", "质量初筛", "质量分 Q + 14 条风险检查", "/quality"),
    "valuation": ("valuation_result", "估值", "估值分 V + 历史分位 + 机构预期", "/valuation"),
}
ORDER = ("select", "cycle", "quality", "valuation")

#: `run.kind` 的取值。老库（schema v1）没有这一列，读的时候按 batch 算。
#: `csv` 是用户自备名单的批量，只在个股页与批次下拉条的「单只 / CSV」组里出现，
#: 不混进周五正式批次（`batch_runs()` / `summary()` / `merged()` 都只认 batch）。
KIND_BATCH = "batch"
KIND_SINGLE = "single"
KIND_CSV = "csv"
KIND_LABEL = {KIND_BATCH: "批量", KIND_SINGLE: "单只", KIND_CSV: "CSV 批量"}


def connect(db: str | Path | None = None) -> sqlite3.Connection:
    p = Path(db or DEFAULT_DB)
    if not p.exists():
        raise FileNotFoundError(p)
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ------------------------------------------------------- 排除名单（本层的人工表）

EXCLUDED_TABLE = "excluded"
"""个人排除名单：`symbol` 主键，只影响看板**显示**。

为什么要有这张表：各工具的结果是机器算的，但"这只票我不看了"是人的判断，
跨页面、跨批次都得成立。它不属于任何一次运行，所以不能塞进 `run` / `*_result`
的 payload（下一次跑就被覆盖），也不该只存在 cookie 里（换个浏览器就没了）。

为什么它**不参与裁决**：`summary()` / `counts()` / 工具自己的名单都不看它，
只在渲染前把行滤掉。所以"取消排除"永远能把票原样看回来——库里一条结论
都没动过，也没有"排除后重跑一遍"这种副作用。

和它成对的是 `excluded_keep`：市值 > 300 亿的票默认按排除处理，用户把其中
一只手动取消勾选后记在这里（"这只大市值票我已经决定不排除"）。两件事分开
存，是因为 `excluded` 表只回答"现在哪些票被排除了"；反向记录塞进同一张表，
所有读 `excluded` 的地方都得先判断它是哪一类。
"""

KEPT_TABLE = "excluded_keep"
"""手动「取消排除」记录：`symbol` 主键。主要针对**默认排除**（市值 > 300 亿）的票。

为什么需要它：默认排除是渲染时按市值现算的，不加一条反向记录，用户取消
勾选后刷新页面又会自动勾回来。写在 `results.db` 而不是 cookie 里，理由和
`excluded` 相同——这是"我做过判断"的人工内容，换浏览器也得在。

`set_excluded(on=False)` 对所有票都记一条：非自动排除的票取消勾选时它是
冗余记录，但无害，也不影响任何显示。
"""


def connect_rw(db: str | Path | None = None) -> sqlite3.Connection:
    """可写连接，**只给人工表用**（`set_excluded()` / `set_batch_note()` /
    `set_researched()`）。

    模块开头那条"取数一律只读"的规矩不为它破例：页面读数据仍然全走
    `mode=ro`；这里开的是**短命**读写连接，一次 UPSERT / DELETE，用完立刻关。
    WAL 下写不挡读，工具那边该写还写。
    """
    p = Path(db or DEFAULT_DB)
    conn = sqlite3.connect(str(p), timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def excluded(conn) -> dict[str, dict]:
    """排除名单 `{symbol: {"name":…, "created_at":…}}`。

    表还没建（老库 / 从没排除过任何票）→ 空 dict，页面照常开。
    这也是 `set_excluded()` 才建表的原因：读的一侧不能因为"少一张表"报错。
    """
    if conn is None or not _has(conn, EXCLUDED_TABLE):
        return {}
    try:
        rows = conn.execute(
            f"select symbol, name, created_at from {EXCLUDED_TABLE}").fetchall()
    except sqlite3.Error:
        return {}
    return {r["symbol"]: {"name": r["name"], "created_at": r["created_at"]}
            for r in rows}


def excluded_map(db: str | Path | None = None) -> dict[str, dict]:
    """自己开只读连接读一遍再关：给"每个请求只要一份"的场景用。

    页面里的取数走路由那条连接（`excluded(conn)`）；这个包一层是给
    `before_request` 准备的——那条路没有现成连接，也不该把连接挂到 `g` 上。
    """
    try:
        conn = connect(db)
    except (FileNotFoundError, sqlite3.Error):
        return {}
    try:
        return excluded(conn)
    finally:
        conn.close()


def kept(conn) -> set[str]:
    """手动「取消排除」的票（`excluded_keep` 表）。

    老库 / 从没取消过 → 空集合。这张表只在 `set_excluded(on=False)` 时
    才建，读的一侧不能因为"少一张表"报错。
    """
    if conn is None or not _has(conn, KEPT_TABLE):
        return set()
    try:
        return {r["symbol"] for r in
                conn.execute(f"select symbol from {KEPT_TABLE}").fetchall()}
    except sqlite3.Error:
        return set()


def kept_set(db: str | Path | None = None) -> set[str]:
    """自己开只读连接读一遍再关，给 `before_request` 用（同 `excluded_map()`）。"""
    try:
        conn = connect(db)
    except (FileNotFoundError, sqlite3.Error):
        return set()
    try:
        return kept(conn)
    finally:
        conn.close()


def set_excluded(symbol: str, on: bool = True, name: str | None = None,
                 db: str | Path | None = None) -> dict[str, dict]:
    """排除 / 恢复一只票，返回**操作之后**的整份排除名单。

    这张表只回答"现在哪些票被排除了"：`on=False` 就是把它从 `excluded`
    删掉。**但**市值 > 300 亿的票是"默认排除"的（渲染时按市值现算），
    所以恢复它时必须同时写一条 `excluded_keep`，否则下次打开页面又会被
    自动勾上——`on=False` 就记成"这只票我明确要留着"。

    返回整份排除名单是为了让路由直接回给前端（`n` = 现在的排除只数），
    省一次"写完再读"的额外请求。
    """
    sym = str(symbol or "").strip()
    if not sym:
        raise ValueError("symbol 不能为空")
    conn = connect_rw(db)
    try:
        with conn:                                # 只管提交/回滚，不关连接
            _ensure_manual_tables(conn)
            if on:
                # 重复点排除不该报错，也不该把 created_at 冲掉：那记的是
                # "我什么时候开始不看它"，比最后一次点击有意义。
                # `name` 用参数再传一次而不是 `excluded.name`——表名恰好和
                # UPSERT 里那张伪表同名，写着容易看错（谁指谁全凭上下文）。
                conn.execute(
                    f"insert into {EXCLUDED_TABLE}(symbol, name, created_at)"
                    " values(?,?,?)"
                    " on conflict(symbol) do update set name=coalesce(?, name)",
                    (sym, (name or "").strip() or None,
                     market_now().strftime("%Y-%m-%d %H:%M:%S"),
                     (name or "").strip() or None))
                conn.execute(f"delete from {KEPT_TABLE} where symbol=?", (sym,))
            else:
                conn.execute(f"delete from {EXCLUDED_TABLE} where symbol=?", (sym,))
                conn.execute(
                    f"insert into {KEPT_TABLE}(symbol, name, created_at)"
                    " values(?,?,?)"
                    " on conflict(symbol) do update set name=coalesce(?, name)",
                    (sym, (name or "").strip() or None,
                     market_now().strftime("%Y-%m-%d %H:%M:%S"),
                     (name or "").strip() or None))
    finally:
        conn.close()
    return excluded_map(db)


def _ensure_manual_tables(conn) -> None:
    """建好 `excluded` / `excluded_keep` 两张人工表（都是第一次写时才建）。"""
    conn.execute(
        f"create table if not exists {EXCLUDED_TABLE} ("
        "  symbol     text primary key,"
        "  name       text,"
        "  created_at text not null)")
    conn.execute(
        f"create table if not exists {KEPT_TABLE} ("
        "  symbol     text primary key,"
        "  name       text,"
        "  created_at text not null)")


# ------------------------------------------------------- 批次行业重点（人工表）

BATCH_NOTE_TABLE = "batch_note"
"""首页批次表的「这批显示的行业重点」：`target_date` 主键 + 正文 + 更新时间。

和 `excluded` / `growth_note` 同一类东西——**人在页面上敲的**，重跑算不出来。
放 `results.db` 是因为看板只被允许写这里（`ARCHITECTURE.md` §6）。
按**基准日**存而不是按 `run.id`：同一批重跑几次，人写的那句"这批看什么"
不该跟着某一次运行消失。
"""


def batch_notes(conn) -> dict[str, dict]:
    """`{基准日: {"body":…, "updated_at":…}}`；表还没建时给空 dict。

    读的一侧不能因为"从没人填过"报错——建表发生在第一次保存的时候。
    """
    if conn is None or not _has(conn, BATCH_NOTE_TABLE):
        return {}
    try:
        rows = conn.execute(
            f"select target_date, body, updated_at from {BATCH_NOTE_TABLE}").fetchall()
    except sqlite3.Error:
        return {}
    return {r["target_date"]: {"body": r["body"] or "",
                               "updated_at": r["updated_at"]} for r in rows}


def set_batch_note(date: str, body: str,
                   db: str | Path | None = None) -> dict:
    """保存 / 清空一批的行业重点。空正文走 DELETE——"没有这一行"就是没重点。

    返回 `{date, body, updated_at}`，让路由直接回给前端，省一次"写完再读"。
    """
    day = str(date or "").strip()
    if not day:
        raise ValueError("date 不能为空")
    text = str(body or "")
    now = market_now().isoformat(timespec="seconds")
    conn = connect_rw(db)
    try:
        with conn:                            # 只管提交/回滚，不关连接
            conn.execute(
                f"create table if not exists {BATCH_NOTE_TABLE} ("
                "  target_date text primary key,"
                "  body        text not null default '',"
                "  updated_at  text not null)")
            if text:
                conn.execute(
                    f"insert into {BATCH_NOTE_TABLE}(target_date, body, updated_at)"
                    " values(?,?,?)"
                    " on conflict(target_date) do update set"
                    "   body=excluded.body, updated_at=excluded.updated_at",
                    (day, text, now))
            else:
                conn.execute(
                    f"delete from {BATCH_NOTE_TABLE} where target_date=?", (day,))
    finally:
        conn.close()
    return {"date": day, "body": text, "updated_at": now if text else None}


# ------------------------------------------------------- 已研究标记（人工表）

RESEARCHED_TABLE = "researched"
"""`/growth` 与 `/review` 全表共用的「这只票研究过了」标记。

按**股票代码**存，不按财报季或批次：研究状态属于这只票，换一季、换一批
都该还在。和 `excluded` 一样，取消标记就是删行——表里只回答"现在哪些
票研究过了"。
"""


def researched(conn) -> dict[str, dict]:
    """`{symbol: {"name":…, "created_at":…}}`；表没建时给空 dict。"""
    if conn is None or not _has(conn, RESEARCHED_TABLE):
        return {}
    try:
        rows = conn.execute(
            f"select symbol, name, created_at from {RESEARCHED_TABLE}").fetchall()
    except sqlite3.Error:
        return {}
    return {r["symbol"]: {"name": r["name"], "created_at": r["created_at"]}
            for r in rows}


def researched_map(db: str | Path | None = None) -> dict[str, dict]:
    """自己开只读连接读一遍再关：`/growth` 那条路没有现成结果库连接。"""
    try:
        conn = connect(db)
    except (FileNotFoundError, sqlite3.Error):
        return {}
    try:
        return researched(conn)
    finally:
        conn.close()


def symbol_known(symbol: str, db: str | Path | None = None) -> bool:
    """这个代码在 `shared.db.stock` 里存在吗？只给写标记前的校验用。

    原件库/`stock` 表打不开时返回 True：那种情况下页面本来就该能开，
    不该因为"校验不了"把人工标记也一起锁死（宁可多记一个键，不误伤正常操作）。
    """
    conn = _price_conn(db)
    if conn is None:
        return True
    try:
        if not _has(conn, "stock"):
            return True
        return conn.execute("select 1 from stock where symbol=? limit 1",
                            (str(symbol).strip(),)).fetchone() is not None
    except sqlite3.Error:
        return True
    finally:
        conn.close()


def stock_list_dates(symbols, db: str | Path | None = None) -> dict[str, str]:
    """一批代码的上市日期：`{symbol: "YYYY-MM-DD"}`（`shared.db.stock.list_date`）。

    超级成长页的「公司上市时间」列与上市年限分布图都从这里取数。只回有值的
    代码；库/表打不开时给空 dict，让页面把该列显示成「—」，不因附件数据缺失
    把整页拖成 500。`list_date` 由取数层的 `profile` 域写入，本函数只读。

    SQLite 的绑定变量数有上限，按 500 只一批查；先在 Python 里去重，
    免得同一只票查两遍。
    """
    syms = list({str(s).strip() for s in symbols if s and str(s).strip()})
    if not syms:
        return {}
    conn = _price_conn(db)
    if conn is None:
        return {}
    out: dict[str, str] = {}
    try:
        if not _has(conn, "stock"):
            return out
        for i in range(0, len(syms), 500):
            part = syms[i:i + 500]
            marks = ",".join("?" for _ in part)
            for sym, day in conn.execute(
                    "select symbol, list_date from stock"
                    f" where symbol in ({marks})"
                    "   and list_date is not null and list_date != ''", part):
                out[str(sym)] = str(day)[:10]
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    return out


def set_researched(symbol: str, on: bool = True, name: str | None = None,
                   db: str | Path | None = None) -> dict:
    """标记 / 取消"已研究"，返回操作后的状态。

    `on=False` 走 DELETE；重复标记不会冲掉 `created_at`（它记的是
    "我什么时候开始研究这只票"，比最后一次点击有意义）。
    """
    sym = str(symbol or "").strip()
    if not sym:
        raise ValueError("symbol 不能为空")
    conn = connect_rw(db)
    try:
        with conn:                            # 只管提交/回滚，不关连接
            conn.execute(
                f"create table if not exists {RESEARCHED_TABLE} ("
                "  symbol     text primary key,"
                "  name       text,"
                "  created_at text not null)")
            if on:
                conn.execute(
                    f"insert into {RESEARCHED_TABLE}(symbol, name, created_at)"
                    " values(?,?,?)"
                    " on conflict(symbol) do update set name=coalesce(?, name)",
                    (sym, (name or "").strip() or None,
                     market_now().isoformat(timespec="seconds"),
                     (name or "").strip() or None))
            else:
                conn.execute(
                    f"delete from {RESEARCHED_TABLE} where symbol=?", (sym,))
    finally:
        conn.close()
    return {"symbol": sym, "researched": bool(on)}


# ---------------------------------------------------------------- 冷热极点（价格在 shared、摘要在 results）
#
# 「冷热极点」页要两个库，因为它摆的是两类东西：
#
#   shared.db.price / index_price   原件（东财按日横截面，`stock_extreme_point` 写的）
#   results.db.price_stat           派生（涨跌家数、PE/PB/PS 中位数，一天一行）
#
# 2026-12-04 之前 results.db 里存着 price 的**整份复制**，页面只读一个库；那是
# "结果库里放原件"的典型反例——同一份数据两处，谁旧谁新没人说得清。现在按
# 分层来：原件归 shared，结论归 results，页面**只读不写**这两个库。
#
# 注意 `price_stat` 的"最新一天"可能比 `price` 落后（极端方式跳过重算时）：
# 页面以 price 的日期为准，摘要缺失就那四张卡不显示，而不是退回更早的摘要——
# 那会让人以为"今天涨跌家数就是上周五那个数"。
#
# 三条与"读标注/读财务"一致的约定：
# 1. 只读（`mode=ro`），打不开就返回 None，页面降级成"还没有数据"而不是 500；
# 2. 表可能不存在（`price` 还没跑过）：所有查询都先探表，缺就返回空；
# 3. **排序字段走白名单**，绝不把 `?sort=` 拼进 SQL。

#: `?sort=` → (列名, 页面上的中文)。顺序就是页面上按钮的顺序。
PRICE_SORTS = {
    "pct": ("pct_chg", "涨跌幅"),
    "pe": ("pe_ttm", "PE"),
    "pb": ("pb_mrq", "PB"),
    "ps": ("ps_ttm", "PS"),
    "mv": ("total_mv", "总市值"),
    "close": ("close", "收盘价"),
    "code": ("symbol", "代码"),
}

#: 一页最多渲染多少行。全市场 5579 行整页吐出去约 1.5MB HTML，
#: 浏览器滚动没问题，但真出现"一天几万行"的异常数据时别把进程拖死。
PRICE_ROW_CAP = 8000


def _price_conn(db: str | Path | None = None):
    """只读打开**原件库**（`shared.db`）。不存在/打不开 → None（页面按"没数据"处理）。"""
    p = Path(db or SHARED_DB)
    if not p.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    conn.row_factory = sqlite3.Row
    return conn


def _stat_conn(db: str | Path | None = None):
    """只读打开**结果库**（`results.db`），只用来读 `price_stat`。"""
    p = Path(db or RESULTS_DB)
    if not p.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    conn.row_factory = sqlite3.Row
    return conn


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone() is not None


#: 摘要行的一个"空壳"：只有日期和行数，其余未知。老库（有 `price` 没 `price_stat`）
#: 与"某天漏跑 `--restat`"都走这条降级路，页面把缺的显示成 `—`。
_EMPTY_STAT = {"n": None, "n_up": None, "n_down": None, "n_flat": None,
               "n_limit_up": None, "n_limit_down": None, "n_pe": None,
               "n_pb": None, "n_ps": None, "pe_median": None,
               "pb_median": None, "ps_median": None, "mv_sum": None,
               "src": None, "updated_at": None}


def price_dates(conn, stat_conn=None) -> list[dict]:
    """可选的日期，新→旧；摘要能补的就补上，补不上的留空。

    **取两张表的并集**，不是"有摘要就只看摘要"：`price_stat` 可以缺天
    （老库、或某天只跑了取数没跑 `--restat`），而那一天在 `price` 里明明有数据。
    只认摘要的话，那些时点会从下拉里**凭空消失**——用户会以为那天没数据。
    反过来（有摘要没明细）虽然不该发生，也一并容忍。

    两个连接：`conn` 是价格原件（`shared.db`），`stat_conn` 是摘要（`results.db`）。
    `stat_conn` 缺省时退回 `conn`——测试里常把两个库造成同一个文件，这样不必
    为老用例改签名。（2026-12-04 把价格挪进 shared 之后，这里一开始只传了价格连接：
    `_has(conn, "price_stat")` 在 shared.db 里永远为假，于是**摘要那几列恒为空**。
    页面目前只用到 `n`（由 `price` 的行数兜底），所以没有症状；但函数返回的结构
    承诺了 `n_up` / `pe_median` 这一组，下一个用它的人会踩空。）
    """
    if conn is None:
        return []
    sconn = stat_conn if stat_conn is not None else conn
    days: dict[str, dict] = {}
    if _has(sconn, "price_stat"):
        for row in sconn.execute(
                "SELECT date,n,n_up,n_down,n_flat,n_limit_up,n_limit_down,n_pe,"
                "       n_pb,n_ps,pe_median,pb_median,ps_median,mv_sum,src,updated_at "
                "FROM price_stat").fetchall():
            days[row["date"]] = dict(row)
    if _has(conn, "price"):
        for row in conn.execute(
                "SELECT date, COUNT(*) AS n FROM price GROUP BY date").fetchall():
            item = days.setdefault(row["date"], {"date": row["date"], **_EMPTY_STAT})
            if item.get("n") is None:             # 摘要缺，用真实的明细行数顶上
                item["n"] = row["n"]
    return sorted(days.values(), key=lambda d: str(d["date"]), reverse=True)


def price_stat(conn, date: str) -> dict | None:
    """某天的摘要行。注意：**日期在、摘要不在**是正常状态（老库），返回 None 由页面降级。"""
    if conn is None or not date or not _has(conn, "price_stat"):
        return None
    row = conn.execute("SELECT * FROM price_stat WHERE date=?", (date,)).fetchone()
    return dict(row) if row else None


def price_index(conn, date: str) -> dict | None:
    """某天的沪深300快照；老库还没 `index_price` 表时返回 None（页面显示 —）。"""
    if conn is None or not date or not _has(conn, "index_price"):
        return None
    row = conn.execute(
        "SELECT date,symbol,name,close,pct_chg FROM index_price WHERE date=?",
        (date,)).fetchone()
    return dict(row) if row else None


def price_rows(conn, date: str, sort: str = "pct", order: str = "desc") -> list[dict]:
    """某天的全市场行。排序字段走白名单，未知值退回涨跌幅。

    `NULL` 一律排在最后（"是不是坏值"作为第一个排序键）——PE 为空的票
    在"按 PE 升序"里挤到最前面只会挡住真正便宜的那批。

    **估值列还要求"正值"**：负 PE 是亏损，绝对值没有意义，`PE 升序` 时
    它会排在最前面，看着像"最便宜的一批"，其实是亏得最狠的。所以 PE/PB/PS
    的坏值判定是 `IS NULL OR <= 0`，与 `price_stat._pos()` 算中位数只取正值
    是同一个口径。
    """
    if conn is None or not date or not _has(conn, "price"):
        return []
    col, _label = PRICE_SORTS.get(sort, PRICE_SORTS["pct"])
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    if col in ("pe_ttm", "pb_mrq", "ps_ttm"):
        bad = f"CASE WHEN {col} IS NULL OR {col} <= 0 THEN 1 ELSE 0 END"
    else:
        bad = f"({col} IS NULL)"
    sql = ("SELECT date,symbol,name,close,pct_chg,pe_ttm,pb_mrq,ps_ttm,"
           "       total_mv,circ_mv "
           f"FROM price WHERE date=? ORDER BY {bad}, {col} {direction}, symbol "
           "LIMIT ?")
    return [dict(r) for r in conn.execute(sql, (date, PRICE_ROW_CAP)).fetchall()]


def price_count(conn, date: str) -> int:
    """那天一共有多少行（与渲染上限无关——页面要能说清"5579 只，显示前 8000 行"）。"""
    if conn is None or not date or not _has(conn, "price"):
        return 0
    return int(conn.execute("SELECT COUNT(*) FROM price WHERE date=?",
                            (date,)).fetchone()[0])


def price_search(conn, q: str, limit: int = 60) -> list[dict]:
    """按代码/名称模糊找股票，每只带上**最近一天**的行情。

    返回的是"候选清单"：一只票一行（`symbol` / `name` / `last_date` / `last_pct` /
    `n_dates`），由页面决定是"唯一命中直接看历史"还是"多命中先给清单"。
    """
    text = str(q or "").strip()
    if conn is None or not text or not _has(conn, "price"):
        return []
    like = f"%{text}%"
    rows = conn.execute(
        "SELECT p.symbol, p.name, p.date AS last_date, p.pct_chg AS last_pct, "
        "       p.close AS last_close, m.n_dates "
        "FROM price p JOIN (SELECT symbol, MAX(date) AS d, COUNT(*) AS n_dates "
        "                   FROM price GROUP BY symbol) m "
        "  ON p.symbol = m.symbol AND p.date = m.d "
        "WHERE p.symbol LIKE ? OR p.name LIKE ?", (like, like)).fetchall()
    out = [dict(r) for r in rows]
    low = text.lower()

    def rank(r: dict) -> tuple:
        sym = str(r["symbol"] or "").lower()
        name = str(r["name"] or "")
        # 精确代码 > 代码后缀 > 名称完全相等 > 名称前缀 > 其余；同档按天数多的在前。
        return (sym != low, not sym.endswith(low), name != text,
                not name.startswith(text), -int(r.get("n_dates") or 0), sym)

    out.sort(key=rank)
    return out[:limit]


def price_history(conn, symbol: str) -> list[dict]:
    """一只票**在 price 表里的所有时点**，新→旧。搜索框唯一命中时展示这个。"""
    if conn is None or not symbol or not _has(conn, "price"):
        return []
    return [dict(r) for r in conn.execute(
        "SELECT date,symbol,name,close,pct_chg,pe_ttm,pb_mrq,ps_ttm,total_mv,circ_mv "
        "FROM price WHERE symbol=? ORDER BY date DESC LIMIT ?",
        (symbol, PRICE_ROW_CAP)).fetchall()]


def _history_range(rows: list[dict], dates: list[dict],
                   start: str | None, end: str | None) -> dict:
    """把一只票的历史行整理成「区间 + 曲线」需要的形状。

    `rows` 是 `price_history()` 的**新→旧**结果；下拉选项只放这只票真实有数据的
    日期，曲线横轴却用全市场交易日做骨架——停牌日插 `None`（前端 `spanGaps:true`
    会把线连过去，空点不画点、不标价，只占横轴位置）。

    起点/终点不合法（不在该股历史里）就退回全部；起 > 止则对调并留一个标记。
    这两种情况都**不静默**，模板会显示一行提示。
    """
    hist = sorted(rows, key=lambda r: str(r["date"]))
    if not hist:
        return {"rows": [], "hist_dates": [], "hist_series": [], "hist_count": 0,
                "hist_all_total": 0, "hist_swapped": False, "hist_reset": False}

    stock_dates = [str(r["date"]) for r in hist]
    valid = set(stock_dates)
    first, last = stock_dates[0], stock_dates[-1]
    # 只丢掉**真的给了但不在这只票历史里**的那一端；比如只给了 start，
    # end 应该落回最新，而不是把用户选的 start 也一起清掉。
    reset = ((start is not None and start not in valid)
             or (end is not None and end not in valid))
    if start not in valid:
        start = first
    if end not in valid:
        end = last
    swapped = False
    if start > end:
        start, end = end, start
        swapped = True

    by_date = {str(r["date"]): r for r in hist}
    selected = [by_date[d] for d in stock_dates if start <= d <= end]
    if not selected:                         # 理论上不会发生，防御一下
        return {"rows": [], "hist_dates": [], "hist_series": [], "hist_count": 0,
                "hist_all_total": len(hist), "hist_swapped": swapped,
                "hist_reset": reset}

    base = selected[0].get("close")
    for r in selected:
        close = r.get("close")
        r["cum"] = (round((float(close) / float(base) - 1) * 100, 4)
                    if base and close is not None and float(base) > 0 else None)

    # 横轴用全市场日期：这段区间里该股没有行 = 停牌/缺数据，曲线要断开。
    spine = [str(d["date"]) for d in dates if start <= str(d["date"]) <= end]
    spine.sort()
    series = []
    for d in spine:
        r = by_date.get(d)
        if r is None:
            series.append({"date": d, "close": None, "pct_chg": None, "cum": None})
        else:
            series.append({"date": d, "close": r.get("close"),
                           "pct_chg": r.get("pct_chg"), "cum": r.get("cum")})

    last_row = selected[-1]
    ret = None
    if base and last_row.get("close") is not None and float(base) > 0:
        ret = round((float(last_row["close"]) / float(base) - 1) * 100, 4)
    return {
        "rows": selected,                     # 表格按时间从早到晚
        "hist_dates": list(reversed(stock_dates)),  # 下拉最新在前
        "hist_series": series,
        "hist_count": len(selected),
        "hist_all_total": len(hist),
        "hist_start": selected[0]["date"],
        "hist_end": last_row["date"],
        "hist_base_close": base,
        "hist_last_close": last_row.get("close"),
        "hist_ret": ret,
        "hist_swapped": swapped,
        "hist_reset": reset,
        "range_start": start,
        "range_end": end,
    }


def extreme_page(*, date: str | None = None, q: str = "", sort: str = "pct",
               order: str = "desc", start: str | None = None,
               end: str | None = None, db: str | Path | None = None,
               stat_db: str | Path | None = None) -> dict:
    """「冷热极点」页要的全部数据。**路由只调这一个函数，不写 SQL。**

    两个库各开一个只读连接：`db` 给价格/指数（默认 `shared.db`），
    `stat_db` 给 `price_stat`（默认 `results.db`）。测试里传同一个临时文件
    就同时当两个库用，所以 `stat_db` 缺省时退回 `db`——这让"只造一个库"的
    老用例仍然成立，不必为测试造两份数据。

    返回的 `shape` 决定模板摆哪块：

    | shape | 什么时候 | 页面上是 |
    |---|---|---|
    | `empty` | 没有 price 表 / 一行都没有 | 一句"先跑 price" |
    | `no_match` | 搜索没命中 | 搜索框 + 一句"没找到" |
    | `pick` | 搜索命中多只 | 候选清单（点一只看历史） |
    | `history` | 搜索唯一命中 | 这只票的区间曲线 + 全部时点 |
    | `market` | 没搜索 | 当天的全市场表（默认视图） |
    """
    conn = _price_conn(db)
    sconn = _stat_conn(stat_db or db)
    try:
        dates = price_dates(conn, sconn)
        cur = date if date in {d["date"] for d in dates} else (dates[0]["date"] if dates else None)
        text = str(q or "").strip()
        sort = sort if sort in PRICE_SORTS else "pct"
        order = "asc" if str(order).lower() == "asc" else "desc"
        out = {
            "dates": dates, "cur_date": cur, "q": text, "sort": sort, "order": order,
            # `cur` = 当前时点在下拉里的那一行（可能只有日期与家数，摘要是空的）。
            # 顶部的四张卡另看 `stat`：摘要缺失时那几张卡不显示，而不是四张 `—`。
            "cur": next((d for d in dates if d["date"] == cur), None),
            "sorts": PRICE_SORTS, "stat": price_stat(sconn, cur) if cur else None,
            "index": price_index(conn, cur) if cur else None,
            "rows": [], "total": 0, "matches": [], "hist_symbol": None,
            "hist_name": None, "hist_dates": [], "hist_series": [],
            "hist_count": 0, "hist_all_total": 0, "hist_ret": None,
            "hist_start": None, "hist_end": None, "hist_base_close": None,
            "hist_last_close": None, "hist_swapped": False, "hist_reset": False,
            "range_start": None, "range_end": None, "shape": "empty",
        }
        if not dates or not cur:
            return out

        if text:
            matches = price_search(conn, text)
            out["matches"] = matches
            if not matches:
                out["shape"] = "no_match"
            elif len(matches) == 1:
                sym = matches[0]["symbol"]
                out["shape"] = "history"
                out["hist_symbol"] = sym
                out["hist_name"] = matches[0].get("name")
                detail = _history_range(price_history(conn, sym), dates,
                                        (start or "").strip() or None,
                                        (end or "").strip() or None)
                out.update(detail)
                out["total"] = detail["hist_count"]
            else:
                out["shape"] = "pick"
            return out

        rows = price_rows(conn, cur, sort, order)
        out["rows"] = rows
        out["total"] = price_count(conn, cur)
        out["shape"] = "market"
        return out
    finally:
        for c in (conn, sconn):
            if c is not None:
                c.close()


# ------------------------------------------------------------------ run 台账

#: 每个表有哪些列。`sqlite3.Connection` 不能挂自定义属性，只能自己缓存；
#: 键用库路径 + 表的修改时间（`pragma table_info` 本身也便宜，但一个页面
#: 会问十几次，缓存能省掉大部分）。
_COLS: dict[tuple[str, str], set[str]] = {}


def _columns(conn, table: str) -> set[str]:
    """表有哪些列（老库缺 `kind` 时要退化成常量）。"""
    key = (conn.execute("pragma database_list").fetchone()[2], table)
    if key not in _COLS:
        _COLS[key] = {r[1] for r in conn.execute(f"pragma table_info({table})")}
    return _COLS[key]


def _kind_expr(conn) -> str:
    """`run.kind` 的 SQL 表达式。

    schema v1 的库没有这一列，而看板是只读连接（不该顺手改库结构）。
    缺列时按 'batch' 常量算：v1 时代只有批量流程，这个假设是准的。
    """
    return "r.kind" if "kind" in _columns(conn, "run") else f"'{KIND_BATCH}'"


def _run(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("kind", "note"):
        d.setdefault(key, None)
    d["kind"] = d["kind"] or KIND_BATCH
    d["kind_label"] = KIND_LABEL.get(d["kind"], d["kind"])
    return d


def run_row(conn, run_id: int) -> dict | None:
    row = conn.execute(f"select r.*, {_kind_expr(conn)} as kind from run r "
                       "where r.id=?", (run_id,)).fetchone()
    return _run(row) if row else None


def runs(conn, limit: int = 60) -> list[dict]:
    """最近的运行（两种 kind 都在内，按时间倒序）。"""
    rows = conn.execute(
        f"select r.*, {_kind_expr(conn)} as kind from run r "
        "order by r.id desc limit ?", (limit,)).fetchall()
    return [_run(r) for r in rows]


def summary(conn, date: str | None = None) -> list[dict]:
    """每个工具在**某个批次**里的运行；没跑的工具也占一行。

    `date` 为空时取最新批次。这是首页四张卡的来源——原来是"每个工具各自
    最近一次运行"，那会把周三单跑的一只票当成周五那一批的一部分。
    """
    date = date or batch_date(conn)
    out = []
    for tool in ORDER:
        row = None
        if date:
            row = conn.execute(
                f"select r.*, {_kind_expr(conn)} as kind from run r "
                "where r.tool=? and r.target_date=? and "
                f"{_kind_expr(conn)}=? order by r.id desc limit 1",
                (tool, date, KIND_BATCH)).fetchone()
        _t, label, desc, href = TOOLS[tool]
        item = {
            "tool": tool, "label": label, "desc": desc, "href": href,
            "run_id": row["id"] if row else None,
            "target_date": row["target_date"] if row else None,
            "started_at": row["started_at"] if row else None,
            "n_ok": row["n_ok"] if row else 0,
            "n_fail": row["n_fail"] if row else 0,
            "n_skip": row["n_skip"] if row else 0,
        }
        out.append(item)
    return out


# ------------------------------------------------------------------ 批次

def is_official_batch(date, days: set[str] | None = None) -> bool:
    """基准日是不是"正式批次"——该周最后一个交易日。

    判据与数据层 `stock_data_fetch.results.is_official_batch()` 同一份，
    这里只负责把看板已有的交易日历传进去。解析不了的日期一律算"不是"。
    """
    if days is None:
        days = _trading_days()
    return _official_batch(date, trading_days=days)


def batch_exists(conn, date) -> bool:
    """这个基准日还在不在批次表里（且是正式批次）。

    只给"cookie 里记着的批次还用不用得上"这一件事用：库被清理过、或者
    cookie 是从另一台机器带过来的，记着的日期可能已经查不到任何结果。
    """
    if not date or not is_official_batch(date):
        return False
    row = conn.execute(
        f"select 1 from run r where {_kind_expr(conn)}=? and r.target_date=?"
        " limit 1", (KIND_BATCH, str(date).strip())).fetchone()
    return row is not None


def batch_date(conn, skip: int = 0) -> str | None:
    """最新（或第 skip 新）的**正式**批次基准日。

    跳过试跑批次不是洁癖：首页列的是本周正式那批，点进选股页却默认停在
    周三的试跑批次上，人会以为"这周的名单变了"。两边必须是同一个"最新批次"。
    """
    rows = conn.execute(
        f"select distinct r.target_date from run r "
        f"where {_kind_expr(conn)}=? order by r.target_date desc",
        (KIND_BATCH,)).fetchall()
    days = _trading_days()
    dates = [r[0] for r in rows if is_official_batch(r[0], days)]
    return dates[skip] if len(dates) > skip else None


#: 历史表**表头**的阈值说明（悬停看）。写在这里而不是模板里：阈值是这套方法的
#: 全部可调项，跟 `stock_market_trend/rules.py` 是同一组数字，改的时候只改两处
#: （那边改判定、这边改说法），别让页面上的"≥80 便宜"跟代码里的 80 对不上。
REGIME_HEAD_TIPS = {
    "trend": "沪深300 周线\n"
             "连续 2 周收盘 < MA20 → 偏弱\n"
             "MA20 < MA60 且 MA60 低于 4 周前 → 空头条件\n"
             "两条同时成立 → 空头确认",
    "erp": "ERP = 100/PE(TTM) − 10 年国债\n"
           "近 10 年分位：≥80 便宜 · ≥95 极值 · ≤20 偏贵",
    "pe": "PE(TTM) = 沪深300 整体滚动市盈率（中证官方）\n"
          "便宜/贵不看这个数，看「ERP 分位」——\n"
          "估值要扣掉国债的机会成本，13 倍贵不贵取决于国债多少",
    "bond": "10 年期国债收益率 = 无风险利率 = 持股的机会成本\n"
            "国债越低，同样 PE 下股票越有吸引力（ERP 被抬高）",
    "below": "全A破净率（股价低于每股净资产的公司占比）\n"
             "近 10 年分位：≥90 恐慌 · ≥70 偏冷",
    "volume": "沪深300 周换手率 · 一个水位派生出四条线\n"
              "水位 = 近 52 周换手中位数\n"
              "地量 ≤1%（固定）· 缩量 <0.9× · 平稳 · 放量 ≥1.1× · 天量 ≥1.5×\n"
              "三条线逐周现算，跟着市场水位走，不用人工校准\n"
              "档位只看近 52 周中位；近 5 年分位只作参考，不参与分档\n"
              "表格每行是当时落库的快照；上方图按当前周线重绘，数据修订后可能不同",
}


def regime(conn, limit: int | None = 8, *, start: str | None = None,
           end: str | None = None) -> dict:
    """A股大势的最近几周（最新在前）。

    `limit=None` 表示不截断（历史页用）；`start` / `end` 是闭区间，
    按**基准日**过滤，不是 `data_asof`——两者不是一回事。

    **不在这里算任何东西**：分位、趋势、状态全是 `stock_market_trend` 跑完就定格的，
    看板只负责摆出来。也不去 `shared.db` 取原件——页面只读这一个库。

    三种"没有"都返回空壳，由页面说人话：
    * 表不存在（从没跑过这个功能）→ `row=None`
    * 表在但没有行（跑过、但三路都没算出来）→ `row=None`
    * 某几列是 NULL（那一路当天没数据）→ 字段为 None，页面显示 `—`
    """
    empty = {"row": None, "weeks": [], "total": 0, "matched": 0,
             "head_tips": REGIME_HEAD_TIPS}
    if conn is None or not _has(conn, "market_regime"):
        return empty

    cols = ("date, computed_at, data_asof, stale, trend_state, trend_score, "
            "trend_close, ma20, ma60, ma60_slope, weeks_below_ma20, erp, "
            "pe_ttm, bond10y, erp_pct, below_na, below_na_pct, turnover, "
            "turnover_q10, volume_dry, payload")

    where, params = [], []
    if start:
        where.append("date >= ?")
        params.append(start)
    if end:
        where.append("date <= ?")
        params.append(end)
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    total = conn.execute("SELECT count(*) FROM market_regime").fetchone()[0]
    matched = conn.execute(
        f"SELECT count(*) FROM market_regime{clause}", params).fetchone()[0]

    sql = f"SELECT {cols} FROM market_regime{clause} ORDER BY date DESC"
    qparams = list(params)
    if limit is not None:
        sql += " LIMIT ?"
        qparams.append(int(limit))
    rows = conn.execute(sql, qparams).fetchall()
    if not rows:
        return {**empty, "total": total, "matched": 0}

    def _row(r) -> dict:
        d = dict(r)
        d["stale"] = bool(d.get("stale"))
        d["volume_dry"] = None if d.get("volume_dry") is None else bool(d["volume_dry"])
        # 量能分档是后加的字段，只存在 payload 里（表结构不动，符合"payload 是
        # 任意 JSON"那条约定）。老行没有这几个键 → 退回「地量 / 未地量」两挡。
        payload_text = d.pop("payload", None)
        sent = _payload_sentiment(payload_text)
        d["volume_state"] = sent.get("volume_state")
        d["turnover_date"] = sent.get("turnover_date")
        d["turnover_pct"] = sent.get("turnover_pct")
        d["turnover_q90"] = sent.get("turnover_q90")
        d["dry_line"] = sent.get("dry_line")
        d["low_line"] = sent.get("low_line")
        d["high_line"] = sent.get("high_line")
        d["heavy_line"] = sent.get("heavy_line")
        d["median52"] = sent.get("median52")
        # 「本周未走完」：档位是按上一完整周判的，页面要说出来
        d["partial_week"] = sent.get("partial_week")
        # ERP 的近 10 年均值在 payload.valuation 里（表里没这列），
        # 给「10Y 国债」格的悬停用——光看 1.59% 不知道高还是低，
        # 对着"这个数曾把 ERP 拉到均值 4.82"才有感觉。
        d["erp_mean"] = _payload_valuation(payload_text).get("mean")
        d["tips"] = _regime_tips(d)
        return d

    weeks = [_row(r) for r in rows]
    # 卡片永远展示“最新一周”，不受历史页筛选影响；筛选只作用于下表。
    latest = conn.execute(
        f"SELECT {cols} FROM market_regime ORDER BY date DESC LIMIT 1").fetchone()
    return {"row": _row(latest), "weeks": weeks, "total": total,
            "matched": matched, "head_tips": REGIME_HEAD_TIPS}


def _payload_valuation(payload) -> dict:
    """从 `market_regime.payload` 里取估值那路（`mean` = ERP 近 10 年均值）。

    与 `_payload_sentiment` 同一约定：payload 是任意 JSON、加字段不改表；
    读不出就给空 dict，调用方按 `None` 处理。
    """
    if not payload:
        return {}
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return {}
    val = data.get("valuation") if isinstance(data, dict) else None
    return val if isinstance(val, dict) else {}


def _payload_sentiment(payload) -> dict:
    """从 `market_regime.payload` 里取情绪那一路。读不出来就给空 dict。

    后加的字段（`volume_state` / `turnover_pct` / `turnover_q90`）不进表，
    只在 payload 里——这条库的约定就是"加字段不改表"，看板按需读取。
    """
    if not payload:
        return {}
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return {}
    sent = data.get("sentiment") if isinstance(data, dict) else None
    return sent if isinstance(sent, dict) else {}


def _regime_tips(w: dict) -> dict[str, str]:
    """历史表四列各自的 `title` 文本（鼠标悬停看明细）。

    为什么不写在模板里：四条提示要拼十几个可空字段，Jinja 里会变成一片
    `{{ x or '—' }}` 的噪音，还不如在这里用普通 Python 写清楚。
    文本口径与页面上那三张卡片**保持一致**——同一行数据，两处说法不能打架。
    """
    def n(v, suffix=""):
        return "—" if v is None else f"{v}{suffix}"

    trend = [f"趋势：{w.get('trend_state') or '—'}"
             f"（{w.get('trend_score') if w.get('trend_score') is not None else '—'}/2）",
             f"收盘 {n(w.get('trend_close'))} · MA20 {n(w.get('ma20'))} / MA60 {n(w.get('ma60'))}",
             f"已 {n(w.get('weeks_below_ma20'))} 周收在 MA20 下方"]
    if w.get("ma60_slope") is not None:
        trend.append(f"MA60 四周 {w['ma60_slope']:+.2f}%")

    erp = [f"赔率：{_regime_state_erp(w.get('erp_pct'))}",
           f"ERP {n(w.get('erp'), '%')} = 100/PE {n(w.get('pe_ttm'))} − 国债 {n(w.get('bond10y'), '%')}",
           f"近 10 年 {n(w.get('erp_pct'), '%')} 分位（≥80 便宜，≥95 极值）"]

    # PE 和国债各拿一格悬停：单看 PE 容易误判"便宜/贵"——13 倍贵不贵，
    # 取决于国债给的机会成本，所以这格只报数、把结论推给 ERP 那列。
    earn = (None if w.get("pe_ttm") in (None, 0)
            else round(100.0 / w["pe_ttm"], 2))
    pe = [f"PE(TTM) {n(w.get('pe_ttm'))} · 沪深300 整体滚动市盈率（中证官方）",
          f"盈利收益率 100/PE = {n(earn, '%')}"
          + (f" − 国债 {n(w.get('bond10y'), '%')} = ERP {n(w.get('erp'), '%')}"
             if earn is not None and w.get('bond10y') is not None else ""),
          "PE 本身不分档：便宜/贵看「ERP 分位」列（估值要扣掉国债的机会成本）"]

    bond = [f"10 年期国债收益率 {n(w.get('bond10y'), '%')}（无风险利率）",
            f"它是 ERP 的减数：持股的机会成本，国债越低，同样 PE 下股票越有吸引力"
            + (f"（现 {n(w.get('bond10y'), '%')} → ERP 抬到 {n(w.get('erp'), '%')}，"
               f"近 10 年均值约 {n(w.get('erp_mean'))}）"
               if w.get('erp_mean') is not None else ""),
            ]
    if w.get("bond10y") is not None and w.get("erp_pct") is not None:
        bond.append(f"当前组合的 ERP 分位 {w['erp_pct']}% 已包含这个国债水平")

    below = [f"情绪：{_regime_state_na(w.get('below_na_pct'))}",
             f"全A破净率 {n(w.get('below_na'), '%')}",
             f"近 10 年 {n(w.get('below_na_pct'), '%')} 分位（≥90 恐慌）"]

    vs = w.get("volume_state")
    if not vs and w.get("volume_dry") is not None:
        # 老行（没有分档字段）：退回两挡说法，别硬猜分位。
        vs = "地量" if w["volume_dry"] else "未地量"
    if vs is None:
        volume = ["量能：—", "缺周换手数据"]
    else:
        part = w.get("partial_week")
        # 量能实际按哪根周线判：新行直接用 payload 里的 turnover_date；老行
        # 没有这个字段时，周中跑退回 partial_week.prev_date，普通行退回基准日，
        # stale 行不猜（下面单独写"沿用上次"）。
        wd = w.get("turnover_date")
        if not wd:
            wd = (part.get("prev_date") if part else
                  (None if w.get("stale") else w.get("date")))
        line = f"沪深300 周换手 {n(w.get('turnover'), '%')}"
        if wd:
            line += f"（按 {wd} 周线）"
        volume = [f"量能：{vs}", line]
        dry = w.get("dry_line")
        low = w.get("low_line")
        high = w.get("high_line")
        heavy = w.get("heavy_line")
        if dry is not None and heavy is not None:
            volume.append(f"地量 ≤{dry}%（固定）· 缩量 <{n(low, '%')}"
                          f"（近一年中位 ×0.9）")
            volume.append(f"放量 ≥{n(high, '%')}（×1.1）· 天量 ≥{heavy}%（×1.5）")
        if w.get("turnover_pct") is not None:
            volume.append(f"参考：近 5 年 {w['turnover_pct']}% 分位（只作参考，不参与分档）")
        if w.get("stale"):
            asof = w.get("data_asof")
            volume.append("⚠ 当时周K未取到，沿用上次"
                          + (f"（数据截至 {asof}）" if asof else ""))
        if part:
            volume.insert(1, f"⚠ 本周未走完：{part.get('date')} 至今只累计了"
                             f" {n(part.get('turnover'), '%')}，档位按上一完整周"
                             f"（{part.get('prev_date') or '—'}）判")
        volume.append("本表是当时快照；上方图按当前周线重绘，数据修订后两者可能不同")

    return {"trend": "\n".join(trend), "erp": "\n".join(erp),
            "pe": "\n".join(pe), "bond": "\n".join(bond),
            "below": "\n".join(below), "volume": "\n".join(volume)}


def _regime_state_erp(pct) -> str:
    if pct is None:
        return "—"
    if pct >= 95:
        return "极值"
    if pct >= 80:
        return "便宜"
    if pct <= 20:
        return "偏贵"
    return "中性"


def _regime_state_na(pct) -> str:
    if pct is None:
        return "—"
    if pct >= 90:
        return "恐慌"
    if pct >= 70:
        return "偏冷"
    return "正常"


def batches(conn, limit: int = 52) -> list[dict]:
    """批次列表（每个基准日一条），新的在前。**只列正式批次。**

    "批次"取的是**基准日**而不是"某天几点跑的"：每周最后一个交易日盘后
    那一批票，各工具的 `target_date` 都是那天，这就是同一批。同一批次里
    重复跑（改了参数重算）会追加新的 run，这里只取每个工具的最新一次，
    但"跑过几次"单独记下来——重跑本身是值得知道的信息。

    非正式交易日的批量结果是平时调参、验数据跑出来的**测试批次**：它们混在这张表里
    只会让"这周的票是哪一行"变成一道推理题。所以这里直接跳过——
    库那边由 `run.py` 在看板启停时清掉（`results.prune_test_batches`）。

    每行还带 `note`：这一批人工填的「行业重点」（`batch_note`，没填过是空串）。
    `scan_n` 是这一批**选股那一步扫了多少只全市场有价股票**（候选池只数），
    来自 `select_result.pool_size`；它回答"全市场扫描了多少只才选出这些"，
    与本批名单的 `n_ok` 不是同一个数。选股还没跑（或老库没记 `pool_size`）时为 `None`。
    """
    rows = conn.execute(
        f"select r.id, r.tool, r.target_date, r.started_at, r.n_ok, r.n_fail, r.n_skip, "
        f"(select max(pool_size) from select_result s where s.run_id = r.id) as pool_size, "
        f"{_kind_expr(conn)} as kind from run r "
        f"where {_kind_expr(conn)}=? order by r.id desc", (KIND_BATCH,)).fetchall()

    days = _trading_days()
    groups: dict[str, dict] = {}
    for row in rows:
        date = row["target_date"]
        if not is_official_batch(date, days):
            continue                                # 平时试跑的，不进批次列表
        g = groups.get(date)
        if g is None:
            if len(groups) >= limit:
                continue
            g = groups[date] = {"date": date, "tools": {}, "runs": 0,
                                "scan_n": None}
        g["runs"] += 1
        if row["tool"] not in g["tools"]:          # 每个工具留最新一次
            g["tools"][row["tool"]] = _run(row)
            if row["tool"] == "select":
                # 选股的 `pool_size` = 全市场有价股票并集（候选池），不是入选只数。
                g["scan_n"] = row["pool_size"]

    notes = batch_notes(conn)
    out = []
    for date in sorted(groups, reverse=True):
        g = groups[date]
        missing = [t for t in ORDER if t not in g["tools"]]
        trading = _is_trading_day(date, days)
        out.append({
            "date": date,
            "tools": {t: g["tools"].get(t) for t in ORDER},
            "missing": missing,
            "miss": {t: _missing_note(t, date, g["tools"], trading)
                     for t in missing},
            "n_tools": len(g["tools"]),
            "runs": g["runs"],
            "scan_n": g["scan_n"],
            # 人工填的「这批显示的行业重点」；没填过就是空串（页面给 placeholder）
            "note": notes.get(date, {"body": "", "updated_at": None}),
        })
    return out


def _tool_command(tool: str, date: str) -> str:
    return f"./run.py {tool} --date {date}"


def _missing_note(tool: str, date: str, tools: dict, trading: bool) -> dict:
    """某个批次缺某一步时，页面要显示的原因和补跑命令。

    "未跑"本身不是错误；但用户需要知道**为什么没跑、能不能补**。这里把
    交易日/周日、缺选股名单这两类原因区分开：周日的批次补不了，缺名单的
    下游工具也不能直接 `--from-select`，得先补选股。
    """
    label = TOOLS[tool][1]
    if not trading:
        try:
            weekday = _WEEKDAYS[dt.date.fromisoformat(date).weekday()]
        except ValueError:
            weekday = ""
        when = f"{date} 是{weekday}，" if weekday else f"{date} "
        return {
            "reason": f"{when}不在交易日历，不能补跑{label}。",
            "commands": [],
        }

    if tool == "select":
        return {
            "reason": f"{date} 还没有批量选股记录，可直接补跑。",
            "commands": [_tool_command("select", date)],
        }

    commands = []
    if "select" not in tools:
        commands.append(_tool_command("select", date))
        reason = f"缺少 {date} 的选股名单，{label}不能直接批量补跑；先补选股。"
    else:
        reason = f"{date} 还没有批量{label}记录，可直接补跑。"
    commands.append(_tool_command(tool, date))
    return {"reason": reason, "commands": commands}


def batch_runs(conn, date: str) -> dict[str, dict]:
    """某批次里每个工具的最新一次批量运行。"""
    out = {}
    for tool in ORDER:
        row = conn.execute(
            f"select r.*, {_kind_expr(conn)} as kind from run r "
            "where r.tool=? and r.target_date=? and "
            f"{_kind_expr(conn)}=? order by r.id desc limit 1",
            (tool, date, KIND_BATCH)).fetchone()
        if row:
            out[tool] = _run(row)
    return out


def batch_stocks(conn, date: str) -> list[dict]:
    """某批次「选股名单」的代码与名称（首页 CSV 下载用）。

    取这一批 `select` 那一步的最新一次批量运行；没跑过选股就返回空列表。
    只导主名单 `select_result`：扩展观察池（`select_watch_result`）不是
    「这批股票」，也不参与下游工具与批次统计。
    """
    run = batch_runs(conn, date).get("select")
    if not run:
        return []
    rows = rows_of(conn, "select", run["id"])
    return sorted(({"symbol": r["symbol"], "name": r["name"] or ""}
                   for r in rows), key=lambda r: r["symbol"])


def recent_singles(conn, tool: str, limit: int = 4) -> list[dict]:
    """某个工具最近的**单只 / CSV**运行，给批次下拉条那组选项用。"""
    return recent_runs(conn, (tool,), limit=limit)


def recent_runs(conn, tools=None, limit: int = 4) -> list[dict]:
    """最近的**单只 / CSV**运行（可跨工具），给批次下拉条那组选项用。

    ## 为什么需要这个函数（2026-12-12）

    工具页取数走 `batch_date()` + `kind='batch'`（见模块头约定 2）：页面永远停在
    最新的周五正式批次。而 `--stock` / `--csv` 写库时是 `kind='single'` / `'csv'`、
    基准日取运行当天——两者都不可能被批次表选中。于是"跑完了、库里也有，
    但页面上一直看不到"。

    这里只负责**列出可选的运行**（`_bar.html` 把 `run:<id>` 写进选项值，
    `app._pick()` 拆回 `run_id`），不动批次口径：首页四张卡、`/`
    仍然只统计周五那一批。

    `tools=None` 是 `/review` 的口径：它合并四个工具，单只结论出自哪个工具
    都行，同一只票的其它工具结果在评估页里由 `merged_symbols()` 补上。

    `stocks` 最多给 3 只（页面上够认出是哪次跑的就够），`more=True` 表示还有。
    同一份名单反复跑（调参、重跑、同一天质量+估值各跑一次）只留最新那次：
    入口是"我跑过哪些票"，不是运行流水账，重复的同一批会把这一条挤满。
    """
    tools = tuple(tools or ORDER)
    kind = _kind_expr(conn)
    kinds = (KIND_SINGLE, KIND_CSV)
    marks = ",".join("?" * len(kinds))
    fetched: list[sqlite3.Row] = []
    for tool in tools:
        fetched.extend(conn.execute(
            f"select r.*, {kind} as kind from run r "
            f"where r.tool=? and {kind} in ({marks}) "
            "order by r.id desc limit ?",
            (tool, *kinds, max(limit * 3, 6))).fetchall())
    fetched.sort(key=lambda r: r["id"], reverse=True)
    out: list[dict] = []
    seen: set[tuple] = set()
    for row in fetched:
        table = TOOLS[row["tool"]][0]
        syms = conn.execute(
            f"select symbol, name from {table} where run_id=? order by symbol",
            (row["id"],)).fetchall()
        key = tuple(s["symbol"] for s in syms)
        if key in seen:
            continue
        seen.add(key)
        item = _run(row)
        item["tool_label"] = TOOLS[row["tool"]][1]
        item["stocks"] = [{"symbol": s["symbol"], "name": s["name"]}
                          for s in syms[:3]]
        item["more"] = len(syms) > 3
        out.append(item)
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ 取数

def _load(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["data"] = _js(row["payload"])
    return d


def _js(text) -> dict:
    """payload 列 → dict；坏数据给空 dict（老库、手改过的库都不该让页面 500）。"""
    if not text:
        return {}
    try:
        val = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return val if isinstance(val, dict) else {}


def inner(row: dict) -> dict:
    """工具自己那份原始 payload。

    历史原因：写入时 `results.save` 存的是"整行 dict"，而调用方又在行里放了
    一个 `payload` 字段，于是 JSON 里套了一层。这里统一向下剥，
    页面只认 `inner()` 的结果，不必知道这层历史。
    """
    data = row.get("data") or {}
    seen = 0
    while isinstance(data.get("payload"), dict) and seen < 3:
        data = data["payload"]
        seen += 1
    return data


def report_html(row: dict | None) -> str:
    """工具**算完时**渲染好的原版报告（gzip+base64，存在 payload.report_html）。

    2026-12-05 起这只是兜底：正常路径是 `report_src()` + `web/report.py` 实时重画。
    旧行（那时还没有渲染入参）只能看这份快照，页面照常打开，只是不随代码更新。
    解不开就给空串，页面退回明细视图。
    """
    blob = (inner(row) or {}).get("report_html")
    if not isinstance(blob, str) or not blob:
        return ""
    try:
        return gzip.decompress(base64.b64decode(blob.encode("ascii"))).decode("utf-8")
    except Exception:                            # noqa: BLE001
        return ""


def report_src(row: dict | None) -> dict:
    """工具入库的「渲染入参」（2026-12-05 起，gzip+base64 存在 payload.report_src）。

    看板拿它调工具的渲染函数**现画**报告（`web/report.py`）。旧行没有这个键，
    返回空 dict，调用方据此退回 `report_html()` 那段快照。
    """
    blob = (inner(row) or {}).get("report_src")
    if not isinstance(blob, str) or not blob:
        return {}
    try:
        val = json.loads(gzip.decompress(base64.b64decode(blob.encode("ascii"))))
    except Exception:                            # noqa: BLE001 - 坏数据当没有
        return {}
    return val if isinstance(val, dict) else {}


def row_of_run(conn, tool: str, run_id: int, symbol: str) -> dict | None:
    """指定那一次运行里这只票的结果（`?run=<id>` 定向到某个时间点）。"""
    table = TOOLS[tool][0]
    row = conn.execute(
        f"select t.*, r.id as run_id, r.target_date, r.started_at, "
        f"{_kind_expr(conn)} as kind "
        f"from {table} t join run r on r.id=t.run_id "
        "where t.run_id=? and t.symbol=?", (run_id, symbol)).fetchone()
    if not row:
        return None
    out = _load(row)
    out["kind_label"] = KIND_LABEL.get(out.get("kind") or KIND_BATCH, out.get("kind"))
    return out


def _pure_quality_row(row: dict) -> dict:
    """旧质量行的 Q×V 结论就地翻成纯质量结论（只影响展示）。

    2026-12-04 之前质量工具还输出「回避 / 观察 / 好公司，等价格」这类买卖
    结论。新工具已经只回答质量档，但旧批次还在库里；看板的图表和明细直接
    读 `conclusion`，不翻就会把估值结论当成质量档画进环形图。
    """
    label = str(row.get("conclusion") or "")
    reason = str(row.get("reason") or "")
    if label.startswith("质量") or label == "金融股不适用":
        return row
    if label == "数据不足，不下结论" and "估值" not in reason:
        return row

    out = dict(row)
    q = row.get("q")
    grade = str(row.get("q_grade") or "")
    data = inner(row) or {}
    fatal = ((data.get("risks") or {}).get("fatal")
             or (data.get("payload") or {}).get("risks", {}).get("fatal")
             or [])
    try:
        qf = None if q is None else float(q)
    except (TypeError, ValueError):
        qf = None
    hits = row.get("risks_hit")
    watches = row.get("risks_watch")
    risk_note = (f"风险检查命中 {hits if hits is not None else '—'} 项、"
                 f"提示 {watches if watches is not None else '—'} 项")

    if "金融" in grade:
        out["conclusion"] = "金融股不适用"
        out["reason"] = "金融股不进入质量打分；请看风险检查原文"
    elif fatal:
        out["conclusion"] = "质量存疑：存在致命风险"
        out["reason"] = "出现致命风险：" + "；".join(str(x) for x in fatal)
    elif qf is None:
        out["conclusion"] = "数据不足，不下结论"
        out["reason"] = "质量分无法计算"
    elif qf < 45:
        out["conclusion"] = f"质量差（{grade or '—'}）"
        out["reason"] = f"质量分 {qf:.1f} 低于 45；{risk_note}"
    else:
        out["conclusion"] = f"质量{grade}" if grade else "质量数据不足"
        out["reason"] = f"质量分 {qf:.1f}（{grade or '—'}）；{risk_note}"
    return out


def rows_of(conn, tool: str, run_id: int) -> list[dict]:
    table = TOOLS[tool][0]
    rows = conn.execute(f"select * from {table} where run_id=?", (run_id,)).fetchall()
    rows = [_load(r) for r in rows]
    if tool == "quality":
        rows = [_pure_quality_row(r) for r in rows]
    return rows


def select_watch_rows(conn, run_id: int) -> list[dict]:
    """扩展观察池（`select_watch_result`）。老库没这张表时返回空列表。

    观察池与主名单同 run、不同表；它**不参与** `merged()` / 批次统计，
    只在选股页单独显示，避免改变下游工具的输入名单。
    """
    try:
        rows = conn.execute(
            "select * from select_watch_result where run_id=? "
            "order by symbol",
            (run_id,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_load(r) for r in rows]


def scope(conn, tool: str, date: str | None = None,
          run_id: int | None = None) -> tuple[dict | None, list[dict]]:
    """某个工具"这一屏要显示哪一次运行"。

    优先级：`run_id`（精确到某一次运行）> `date`（某批次的最新一次批量运行）
    > 最新批次 > 任何最新一次运行。返回 (运行台账, 结果行)。
    """
    meta = None
    if run_id:
        meta = run_row(conn, run_id)
        if meta and meta["tool"] != tool:
            meta = None                            # 别让 ?run= 跨工具串页面
    if meta is None and date:
        meta = batch_runs(conn, date).get(tool)
    if meta is None and not date and not run_id:
        latest = batch_date(conn)
        if latest:
            meta = batch_runs(conn, latest).get(tool)
        if meta is None:                           # 只有单只跑过
            row = conn.execute(
                f"select r.*, {_kind_expr(conn)} as kind from run r "
                "where r.tool=? order by r.id desc limit 1", (tool,)).fetchone()
            meta = _run(row) if row else None
    if meta is None:
        return None, []
    return meta, rows_of(conn, tool, meta["id"])


def _merge_row(sym: str, sel: dict, cyc: dict, qua: dict, val: dict) -> dict:
    """一只票的合并行（四个工具各一格）。`merged()` 与 `merged_symbols()` 共用。

    名称按"最能信的那一格"取：`quality` → `cycle` → `select`，
    和页面上列的先后无关，只跟哪个工具一定有名字有关。
    """
    return {
        "symbol": sym,
        "name": (qua or {}).get("name")
                or (cyc or {}).get("name") or (sel or {}).get("name") or "",
        "select": sel, "cycle": cyc, "quality": qua, "valuation": val,
        "in_select": bool(sel),
    }


def merged(conn, date: str | None = None) -> list[dict]:
    """合并表：一只票一行，四个工具的结论并排（默认最新批次）。"""
    date = date or batch_date(conn)
    runs = batch_runs(conn, date) if date else {}
    by_tool = {t: {r["symbol"]: r for r in rows_of(conn, t, runs[t]["id"])}
               for t in ORDER if t in runs}
    for t in ORDER:
        by_tool.setdefault(t, {})
    out = []
    for sym in sorted(set().union(*[set(v) for v in by_tool.values()])):
        out.append(_merge_row(sym, by_tool["select"].get(sym) or {},
                              by_tool["cycle"].get(sym) or {},
                              by_tool["quality"].get(sym) or {},
                              by_tool["valuation"].get(sym) or {}))
    return out


def merged_symbols(conn, symbols) -> list[dict]:
    """给定代码，四个工具各取**最近一次**结果并排（个股页口径）。

    给 `/review` 看单只 / CSV 用：那次运行可能只有一个工具的结果，其余工具用
    库里的最近一次补上——看到的就是 `/stock/<代码>` 上那几份，不凑数、不猜。
    一只都查不到的代码直接跳过（CSV 里写着但没跑成的票不该占一行空表）。
    """
    out = []
    for sym in sorted({str(s).strip().lower() for s in symbols if str(s).strip()}):
        cells = {t: (symbol_row(conn, t, sym) or {}) for t in ORDER}
        if not any(cells.values()):
            continue
        out.append(_merge_row(sym, cells["select"], cells["cycle"],
                              cells["quality"], cells["valuation"]))
    return out


def latest_review_dates(symbols, db: str | Path | None = None) -> dict[str, str]:
    """`symbol → 最近一个出现在 /review 全表里的正式批次日期`。

    `/growth` 的名单按财报季走，和周五批次不同频；同一只票可能只在**历史**
    某一批里出现过。这里把四张结果表都翻一遍，取最新那个正式周五批次，
    页面据此决定股票名能不能点、点了去哪个 `?date=`。

    只认 `run.kind='batch'` 且基准日是周五的批次（与 `batches()` 同一口径），
    并且**只看每个工具在该日期的最新一次 run**——`merged()` 就是这么取行的，
    老 run 里残留的票不能算"还在全表里"。
    """
    wanted = sorted({str(s).strip().lower() for s in (symbols or []) if s})
    if not wanted:
        return {}
    conn = connect(db)
    try:
        kind = _kind_expr(conn)
        latest: dict[tuple[str, str], int] = {}
        for tool, date, rid in conn.execute(
                f"select r.tool, r.target_date, max(r.id) from run r "
                f"where {kind}=? group by r.tool, r.target_date",
                (KIND_BATCH,)).fetchall():
            if date and is_official_batch(date):
                latest[(tool, date)] = int(rid)
        if not latest:
            return {}
        best: dict[str, str] = {}
        for tool in ORDER:
            run_ids = {rid: date for (t, date), rid in latest.items() if t == tool}
            table = TOOLS[tool][0]
            ids = list(run_ids)
            for i in range(0, len(ids), 400):
                chunk = ids[i:i + 400]
                id_marks = ",".join("?" * len(chunk))
                sym_marks = ",".join("?" * len(wanted))
                rows = conn.execute(
                    f"select distinct s.symbol, s.run_id from {table} s "
                    f"where s.run_id in ({id_marks}) "
                    f"  and s.symbol in ({sym_marks})",
                    (*chunk, *wanted)).fetchall()
                for sym, rid in rows:
                    date = run_ids.get(int(rid))
                    if date and date > best.get(sym, ""):
                        best[sym] = date
        return best
    finally:
        conn.close()


def counts(conn, date: str | None = None) -> dict:
    """批次内每个工具的行数（页面标题与图例用）。"""
    date = date or batch_date(conn)
    runs = batch_runs(conn, date) if date else {}
    return {t: (len(rows_of(conn, t, runs[t]["id"])) if t in runs else 0)
            for t in ORDER}


def market_caps(symbols, db: str | Path | None = None) -> dict[str, float]:
    """`symbol → 总市值（亿元）`，取每只票在 `price` 表里**最新一天**的 `total_mv`。

    为什么取各自最新一行、而不是"当前批次那一天"：`price` 只有跑过
    `./run.py price` 才有新行，停牌或那天没抓到的票，在那一天就是空的；
    而"这只票现在多大"跟页面在看哪一批无关。口径与
    `select_result.market_cap_yi`（启动日快照）一致，都回答同一个问题。

    只为**页面上的市值过滤**服务，所以缺价的票不进字典——调用方按
    「查不到市值就留下」处理：缺行情不是"大市值"的证据，宁可多显示一只，
    也不该把票悄悄藏起来（藏了还没人知道）。

    量级：全市场 5000+ 只按 500 一批分块查，避免 `IN (...)` 超过 SQLite 的
    参数上限（999）。

    **自己开连接**：`price` 在原件库（`shared.db`），而调用方手里那个连接是
    结果库的。2026-12-04 之前两边同库，函数签名才带 `conn`；现在多开一个只读
    连接比"把两个连接都传进来"更不容易用错（传错库的表现是"所有人市值都查不到"，
    静默且难查）。库打不开 → 空字典，页面按"没有市值过滤"处理。
    """
    syms = [str(s) for s in (symbols or []) if s]
    if not syms:
        return {}
    conn = _price_conn(db)
    if conn is None:
        return {}
    out: dict[str, float] = {}
    try:
        if not _has(conn, "price"):
            return {}
        chunk = 500
        for start in range(0, len(syms), chunk):
            part = syms[start:start + chunk]
            marks = ",".join("?" * len(part))
            sql = ("SELECT p.symbol, p.total_mv FROM price p "
                   f"WHERE p.symbol IN ({marks}) AND p.total_mv IS NOT NULL "
                   "  AND p.date = (SELECT MAX(q.date) FROM price q "
                   "                WHERE q.symbol = p.symbol "
                   "                  AND q.total_mv IS NOT NULL)")
            for symbol, total_mv in conn.execute(sql, part).fetchall():
                try:
                    out[symbol] = float(total_mv) / 1e8
                except (TypeError, ValueError):
                    continue
    finally:
        conn.close()
    return out


# ------------------------------------------------------------------ 个股

def symbol_row(conn, tool: str, symbol: str) -> dict | None:
    """某工具上这只票**最近一次**的结果（批量或单只都算）。"""
    table = TOOLS[tool][0]
    row = conn.execute(
        f"select t.*, r.id as run_id, r.target_date, r.started_at, "
        f"{_kind_expr(conn)} as kind "
        f"from {table} t join run r on r.id=t.run_id "
        "where t.symbol=? order by r.id desc limit 1", (symbol,)).fetchone()
    if not row:
        return None
    out = _load(row)
    out["kind_label"] = KIND_LABEL.get(out.get("kind") or KIND_BATCH, out.get("kind"))
    return out


def union_symbols(conn, date: str | None = None) -> list[dict]:
    """某批次里出现过的全部股票（代码 + 名称），用于导航与合并表。"""
    date = date or batch_date(conn)
    runs = batch_runs(conn, date) if date else {}
    seen: dict[str, dict] = {}
    for tool in ORDER:
        if tool not in runs:
            continue
        for r in rows_of(conn, tool, runs[tool]["id"]):
            sym = r["symbol"]
            item = seen.setdefault(sym, {"symbol": sym, "name": r.get("name")})
            if not item.get("name") and r.get("name"):
                item["name"] = r["name"]
    return sorted(seen.values(), key=lambda x: x["symbol"])

# ---------------------------------------------------------------- 超级成长

#: 这两张表归 `stock_super_growth` 所有，读法（连同"哪几列、怎么联表"）也写在那边。
#: 这里只做一层薄壳：路由不写 SQL，模块不知道看板存在——依赖方向还是 web → 模块。
#: 唯一的例外是 `growth_save_note()`：它写的是看板的人工表（与 `excluded` 同一笔
#: 例外），见 `ARCHITECTURE.md` §6。

def growth_connect(db: str | Path | None = None, *, create: bool = False):
    """开一个 `results.db` 连接（行工厂 = `sqlite3.Row`，`store` 那套查询要用）。

    库不存在时**照旧抛 `FileNotFoundError`**，让 `app.py` 那个
    "先跑 ./run.py all" 的 500 页面兜住——不在这里悄悄建一个空库。

    `create` 只在**写笔记**时为真：读页面不跑 DDL，页面才是真的只读
    （`tests/test_web.py::TestReadOnly` 守着这条）。表都还没建的时候
    （从没跑过 `getfinancial`）由 `_growth_read()` 兜成空值，不是 500。
    """
    from stock_super_growth import store as growth_store
    p = Path(db or RESULTS_DB)
    if not p.exists():
        raise FileNotFoundError(p)
    return growth_store.connect(p, create=create)


def _growth_read(fn, empty, *args, db: str | Path | None = None):
    """跑一个只读查询；表不存在（还没跑过 getfinancial）时给 `empty`。

    判的是 `OperationalError` 而不是 `sqlite3.OperationalError` 的 message：
    老库缺 `growth_*` 两张表就是 "no such table"，其余 OperationalError
    （锁超时等）也是同一类"这会儿读不了"，一律按空处理比 500 页体面。
    """
    from stock_super_growth import store as growth_store
    conn = growth_connect(db)
    try:
        return fn(conn, *args)
    except sqlite3.OperationalError:
        return empty
    finally:
        conn.close()


def growth_seasons(db: str | Path | None = None) -> list[dict]:
    """导航用的财报季列表（新→旧），每项带命中数 / 已写笔记数。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.seasons, [], db=db)


def growth_season(period: str, db: str | Path | None = None):
    """一季的统计（命中数等）；这一季没跑过 → `None`。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.season_stat, None, period, db=db)


def growth_rows(period: str, db: str | Path | None = None) -> list[dict]:
    """一季的全部命中行（含笔记字数；正文另取）。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.rows, [], period, db=db)


def growth_industry_counts(period: str,
                           db: str | Path | None = None) -> list[dict]:
    """一季命中行按行业分组计数，按只数从高到低（页面柱状图用）。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.industry_counts, [], period, db=db)


def growth_note_industry_counts(period: str,
                                db: str | Path | None = None) -> list[dict]:
    """一季已写笔记按行业分组计数（只回有笔记的行业；柱图用）。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.industry_note_counts, [], period, db=db)


def growth_note(period: str, symbol: str, db: str | Path | None = None) -> dict:
    """读一条笔记**连同附图列表**。表不在 / 从没写过时给同一个空形状。

    `images` 只有元信息（id / name / mime / bytes），二进制按 id 走
    `growth_note_image()` 单独取——抽屉打开时带缩略图地址即可。
    """
    from stock_super_growth import store as growth_store
    empty = {"period": str(period), "symbol": str(symbol), "body": "",
             "chars": 0, "updated_at": None, "images": []}
    out = _growth_read(growth_store.note, empty, period, symbol, db=db)
    out["images"] = growth_note_images(period, symbol, db=db)
    return out


def growth_note_images(period: str, symbol: str,
                       db: str | Path | None = None) -> list[dict]:
    """一条笔记的全部附图元信息（不含 BLOB），按上传顺序；没有表给空列表。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.images, [], period, symbol, db=db)


def growth_note_image(image_id: int,
                      db: str | Path | None = None) -> dict | None:
    """按 id 取一张附图（含 `data` BLOB）；没有这张图 / 没有表给 `None`。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.image_data, None, image_id, db=db)


def growth_add_note_image(period: str, symbol: str, filename: str | None,
                          data, db: str | Path | None = None) -> dict:
    """存一张附图。校验（文件头 / 单张大小 / 张数）在 `store.add_image()` 里，
    不过时抛 `ValueError`，由路由翻译成 4xx。"""
    from stock_super_growth import store as growth_store
    conn = growth_connect(db, create=True)
    try:
        return growth_store.add_image(conn, period, symbol, filename, data)
    finally:
        conn.close()


def growth_delete_note_image(image_id: int,
                             db: str | Path | None = None) -> bool:
    """删一张附图；没有这张图 / 老库没有表都返回 False（页面不 500）。"""
    from stock_super_growth import store as growth_store
    conn = growth_connect(db)
    try:
        return growth_store.delete_image(conn, image_id)
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def growth_note_meta(pairs, db: str | Path | None = None) -> dict:
    """批量读笔记元信息 `{(period, symbol): {chars, updated_at}}`（不含正文）。

    `/review` 用：那一页的报告期是每只票各自的最新一期，不能直接套 `/growth`
    那条联表查询。表不在 / 从没写过任何笔记时给空 dict。
    """
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.note_meta, {}, pairs, db=db)


def growth_save_note(period: str, symbol: str, body: str,
                     db: str | Path | None = None) -> dict:
    """保存一条读财报笔记。**这是看板唯一新增的写操作**（自动保存每 1.5 秒最多一次）。"""
    from stock_super_growth import store as growth_store
    conn = growth_connect(db, create=True)
    try:
        return growth_store.save_note(conn, period, symbol, body)
    finally:
        conn.close()


def growth_has_row(period: str, symbol: str, db: str | Path | None = None) -> bool:
    """这一季名单里有没有这只票（笔记写入前的闸）。"""
    from stock_super_growth import store as growth_store
    return _growth_read(growth_store.has_row, False, period, symbol, db=db)
