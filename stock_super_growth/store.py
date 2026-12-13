"""结果层：`results.db` 的三张表。**SQL 全在这个文件里**，页面只拿整理好的字典。

三张表分别是：`growth_result`（这一季的名单）、`growth_note`（人工笔记）、
`growth_backup`（备用源的筛选级缓存，2026-12-12 加，见文件末尾）。

## 为什么不是 `shared.db`

判据还是架构文档那句：**丢了重跑一遍就有吗？**

* `growth_result`（这一季筛出了谁、凭什么）——重跑就有 → 结果库；
* `growth_note`（读财报的笔记）——**人工判断，丢了补不回来**。按原则一它该进
  原件库（与 `annotation` 同性质），但那样 `web` 就要写 `shared.db`，而原则四
  明令禁止。所以按用户 2026-12-11 的取舍放进结果库，并在 `ARCHITECTURE.md` §6
  记一笔——**这是看板的人工表之一**（与 `excluded` 同一笔例外）。

2026-12-12 起不再下载财报 PDF：`growth_report` 不再建、不再读；
旧库里若还留着那张表也不动，页面只读名单与笔记。

## 为什么自己建表、不挂 `results.py` 的 SCHEMA

`stock_data_fetch/results.py` 管的是"四个工具的周度批次"：`run` 台账、`*_result`
表、首页的"N/4 步"。超级成长是**季度动作**，混进周度批次会让首页天天显示
"第 5 步未跑"。所以本包自己 `create table if not exists`，不跑本包这三张表
就永远不存在，老库零影响——`stock_market_trend/store.py` 先例。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from stock_data_fetch.clock import market_now

from . import config

__all__ = [
    "connect", "DDL", "replace_season", "record_scan", "seasons", "rows",
    "note", "note_meta", "save_note", "note_count", "has_row",
    "latest_period", "season_stat",
    "save_backup", "backup_at", "backup_stat", "BACKUP_COLS",
]

BUSY_TIMEOUT_MS = 5000

DDL = """
create table if not exists growth_result(
    period       text not null,          -- 报告期末 YYYY-MM-DD（= 一个财报季）
    symbol       text not null,
    name         text,
    industry     text,
    rev_yoy_q    real,                   -- 单季营收同比 %（上游原值）
    cut_yoy_q    real,                   -- 单季扣非同比 %
    rev_q        real,                   -- 单季营收（元）
    cut_q        real,                   -- 单季扣非（元）
    cut_cum      real,                   -- 累计扣非（元）
    cut_ttm      real,                   -- 最近四季扣非之和（元）
    mv_yi        real,                   -- 总市值（亿）——筛选日的快照（>300 亿的不会进这张表）
    close        real,
    judged_at    text not null,
    primary key(period, symbol)
);

create table if not exists growth_note(
    period       text not null,
    symbol       text not null,
    body         text not null default '',
    chars        integer not null default 0,
    updated_at   text not null,
    primary key(period, symbol)
);

create index if not exists ix_growth_result_sym on growth_result(symbol);

-- 每季的**扫描规模台账**（2026-12-13 加）。
--
-- 为什么单独一张表、不塞进 `growth_result`：扫描只数是"这一季扫了多大范围"，
-- 不是某只票的属性；塞进名单表就得每行重复一遍，名单为空时还会连数字一起消失。
-- 有了它，页面才能说"全市场扫描 4908 只，才命中 398 只"，而不是只给个分子。
create table if not exists growth_scan(
    period     text primary key,      -- 报告期末 YYYY-MM-DD
    n_market   integer not null,      -- shared.db.stock 里的全市场只数
    n_scanned  integer not null,      -- 剔除金融/ST/退市后实际扫描的只数
    n_hit      integer not null,      -- 命中只数（与 growth_result 行数同源）
    judged_at  text not null
);

-- 备用源（东财 F10 主要指标）的**筛选级**缓存（2026-12-12 加）。
--
-- 为什么不进 `shared.db` 的 `finance`：那边一期一行、三表并排，而这里只有
-- 筛选要的两个单季同比——写进去会用薄 raw_json 覆盖掉 `balance`/`cashflow`，
-- `/review` 的单季扣非与 `/cycle` 的 TTM 会静默变空（详见 `backup.py` 模块头）。
--
-- 主键 (period, symbol) 与 `growth_result` 同形，但**语义不同**：这张表是缓存，
-- 攒着不删（每轮只补没取到的）；`growth_result` 是"这一季的名单"，整期替换。
create table if not exists growth_backup(
    period       text not null,          -- 报告期末 YYYY-MM-DD
    symbol       text not null,
    rev_yoy_q    real,                   -- 单季营业总收入同比 %（上游原值 DJD_TOI_YOY）
    cut_yoy_q    real,                   -- 单季扣非净利润同比 %（上游原值 DJD_DEDUCTDPNP_YOY）
    rev_cum      real,                   -- 累计营业收入（元）
    cut_cum      real,                   -- 累计扣非归母（元）
    rev_q        real,                   -- 单季营业收入（元，相邻累计相减）
    cut_q        real,                   -- 单季扣非（元，相邻累计相减）
    cut_ttm      real,                   -- 最近四季单季扣非之和（元，四季不齐为 NULL）
    src          text not null,          -- 固定 'eastmoney_derived'，见 backup.SOURCE_NAME
    fetched_at   text not null,
    primary key(period, symbol)
);
"""


def connect(path: str | Path | None = None, *, create: bool = True) -> sqlite3.Connection:
    """开 `results.db`。`create=True` 时把三张表建上（幂等）。"""
    p = Path(path or config.results_db())
    if not p.exists() and not create:
        raise FileNotFoundError(p)
    p.parent.mkdir(parents=True, exist_ok=True)   # 全新克隆里 data/ 可能不存在
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute("pragma journal_mode=wal")
    conn.execute(f"pragma busy_timeout={BUSY_TIMEOUT_MS}")
    if create:
        conn.executescript(DDL)
        conn.commit()
    return conn


def _now() -> str:
    return market_now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 写

def _upsert_scan(conn: sqlite3.Connection, period: str, n_market: int,
                 n_scanned: int, n_hit: int, now: str) -> None:
    """写一季的扫描规模台账；重复跑就覆盖成最后一次。"""
    conn.execute(
        "insert into growth_scan(period, n_market, n_scanned, n_hit, judged_at)"
        " values(?,?,?,?,?)"
        " on conflict(period) do update set"
        "   n_market=excluded.n_market, n_scanned=excluded.n_scanned,"
        "   n_hit=excluded.n_hit, judged_at=excluded.judged_at",
        (str(period), int(n_market), int(n_scanned), int(n_hit), now))


def replace_season(conn: sqlite3.Connection, period: str, rows, *,
                   n_market: int | None = None,
                   n_scanned: int | None = None) -> int:
    """用这一轮的结果**整期替换**（先删后插，单事务）。

    为什么不是 upsert：名单是会缩的。上一轮命中、这一轮因为财报更正掉出去的票，
    upsert 会把它留在表里，页面上就成了"永远命中"。整期替换让"这一季的名单"
    只有一份、且只属于最后一次运行——与 `market_regime` 的"周记"同一个语义。

    笔记**不跟着删**：万一某只票这一轮掉出名单、下一轮又回来，人写的东西还在。

    `n_market` / `n_scanned` 是这一轮的**扫描规模**：全市场 `stock` 只数、
    剔除金融/ST/退市后实际扫的只数。给了就同事务写 `growth_scan`；没给
    （老调用/单测）则保持已有台账不动——老库不会凭猜测补出一个数字。
    """
    rows = list(rows or [])
    now = _now()
    with conn:
        conn.execute("delete from growth_result where period=?", (period,))
        conn.executemany(
            "insert or replace into growth_result("
            " period, symbol, name, industry, rev_yoy_q, cut_yoy_q, rev_q, cut_q,"
            " cut_cum, cut_ttm, mv_yi, close, judged_at)"
            " values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(period, r.get("symbol"), r.get("name"), r.get("industry"),
              r.get("rev_yoy_q"), r.get("cut_yoy_q"), r.get("rev_q"),
              r.get("cut_q"), r.get("cut_cum"), r.get("cut_ttm"),
              r.get("mv_yi"), r.get("close"), now) for r in rows])
        if n_market is not None and n_scanned is not None:
            _upsert_scan(conn, period, n_market, n_scanned, len(rows), now)
    return len(rows)


def record_scan(conn: sqlite3.Connection, period: str, *, n_market: int,
                n_scanned: int, n_hit: int | None = None) -> int:
    """补/改一季的扫描规模台账（只给已经跑过、但当时没记规模的老名单用）。

    `n_hit` 不传就从 `growth_result` 现数；这样补台账时不会把命中数抄错。
    """
    if n_hit is None:
        row = conn.execute("select count(*) from growth_result where period=?",
                           (str(period),)).fetchone()
        n_hit = int(row[0] if row else 0)
    with conn:
        _upsert_scan(conn, period, n_market, n_scanned, int(n_hit), _now())
    return int(n_hit)


def save_note(conn: sqlite3.Connection, period: str, symbol: str, body: str) -> dict:
    """UPSERT 一条笔记，返回 `{period, symbol, body, chars, updated_at}`。

    空串**照样落库**：用户把一页笔记删干净了，那就是"写好了：空白"，
    删掉整行会让页面分不清"从没写过"和"写完后清空"（前者该显示引导语）。
    """
    text = str(body or "")
    now = _now()
    with conn:
        conn.execute(
            "insert into growth_note(period, symbol, body, chars, updated_at)"
            " values(?,?,?,?,?)"
            " on conflict(period, symbol) do update set"
            "   body=excluded.body, chars=excluded.chars, updated_at=excluded.updated_at",
            (str(period), str(symbol), text, len(text), now))
    return {"period": str(period), "symbol": str(symbol), "body": text,
            "chars": len(text), "updated_at": now}


# ---------------------------------------------------------------- 读

_SEASON_SQL = """
select r.period                                       as period,
       count(*)                                       as n,
       sum(case when n.body is not null then 1 else 0 end) as n_note,
       max(r.judged_at)                               as judged_at
  from growth_result r
  left join growth_note n
         on n.period = r.period and n.symbol = r.symbol
 group by r.period
 order by r.period desc
"""


def _scan_rows(conn: sqlite3.Connection) -> dict[str, dict]:
    """`{period: {n_market, n_scanned, n_hit}}`；老库没有 `growth_scan` 时给空。"""
    try:
        rows = conn.execute(
            "select period, n_market, n_scanned, n_hit from growth_scan").fetchall()
    except sqlite3.OperationalError:          # 还没跑过带台账的新版 getfinancial
        return {}
    return {r["period"]: dict(r) for r in rows}


def seasons(conn: sqlite3.Connection) -> list[dict]:
    """`[{period, n, n_note, judged_at, n_market, n_scanned}]`，新→旧。

    `n_market` / `n_scanned` 是这一季的扫描规模台账（`growth_scan`）；老库没有
    这张表时是 `None`，页面只显示原来的"命中 / 笔记"，不编一个分母出来。
    """
    scan = _scan_rows(conn)
    out = []
    for r in conn.execute(_SEASON_SQL).fetchall():
        d = dict(r)
        meta = scan.get(d["period"], {})
        d["n_market"] = meta.get("n_market")
        d["n_scanned"] = meta.get("n_scanned")
        out.append(d)
    return out


def season_stat(conn: sqlite3.Connection, period: str) -> dict | None:
    """某一季的统计（与 `seasons()` 同一套字段，含扫描规模台账）。"""
    for r in seasons(conn):
        if r["period"] == period:
            return r
    return None


def latest_period(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("select max(period) from growth_result").fetchone()
    return row[0] if row and row[0] else None


_ROW_SQL = """
select r.*,
       n.updated_at as note_at, n.chars as note_chars
  from growth_result r
  left join growth_note n
         on n.period = r.period and n.symbol = r.symbol
 where r.period = ?
 order by (coalesce(r.rev_yoy_q, 0) + coalesce(r.cut_yoy_q, 0)) desc, r.symbol
"""


def rows(conn: sqlite3.Connection, period: str) -> list[dict]:
    """一季的全部命中行 + 笔记元信息（不含正文，正文按需取）。

    正文不进列表：一期几百条、每条几千字，整页塞进去就是几 MB 的 HTML。
    页面在点击时才去 `/growth/note` 取（见 `web/app.py`）。
    """
    return [_shape_row(dict(r)) for r in conn.execute(_ROW_SQL, (str(period),)).fetchall()]


def _shape_row(d: dict) -> dict:
    """把联表的扁平列收成 `note` 子字典，模板里好写。"""
    d["note"] = {"chars": d.pop("note_chars", None) or 0,
                 "updated_at": d.pop("note_at", None)}
    return d


def note(conn: sqlite3.Connection, period: str, symbol: str) -> dict:
    """读一条笔记。没有时返回空串而不是 None——页面永远拿到同一个形状。"""
    row = conn.execute(
        "select period, symbol, body, chars, updated_at from growth_note"
        " where period=? and symbol=?", (str(period), str(symbol))).fetchone()
    if not row:
        return {"period": str(period), "symbol": str(symbol), "body": "",
                "chars": 0, "updated_at": None}
    return dict(row)


def note_meta(conn: sqlite3.Connection, pairs) -> dict[tuple[str, str], dict]:
    """批量读一堆 `(period, symbol)` 的笔记**元信息**（字数 / 最后保存时间），不含正文。

    给 `/review` 用：那一页一只票一行、报告期各不相同，不能像 `/growth` 那样
    一条 SQL 联表带出来（`growth_result` 里没有非名单票）。正文仍旧只在点开抽屉时
    按需取——一期几百行，正文全塞进首屏就是几 MB 的 HTML。

    返回 `{(period, symbol): {chars, updated_at}}`；没写过的键不出现，调用方按 0 处理。
    分块拼 `where` 是为了不撞 SQLite 的变量上限（400 对 = 800 个参数，留足余量）。
    """
    wanted = [(str(p), str(s)) for p, s in (pairs or []) if p and s]
    if not wanted:
        return {}
    out: dict[tuple[str, str], dict] = {}
    for i in range(0, len(wanted), 400):
        chunk = wanted[i:i + 400]
        where = " or ".join(["(period=? and symbol=?)"] * len(chunk))
        args = [x for pair in chunk for x in pair]
        rows = conn.execute(
            f"select period, symbol, chars, updated_at from growth_note"
            f" where {where}", args).fetchall()
        for r in rows:
            out[(r["period"], r["symbol"])] = {
                "chars": int(r["chars"] or 0), "updated_at": r["updated_at"]}
    return out


def note_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("select count(*) from growth_note where chars > 0").fetchone()
    return int(row[0]) if row else 0


# ---------------------------------------------------------------- 备用源缓存


BACKUP_COLS = ("rev_yoy_q", "cut_yoy_q", "rev_cum", "cut_cum",
               "rev_q", "cut_q", "cut_ttm")


def save_backup(conn: sqlite3.Connection, data) -> int:
    """把备份源取回的 `{symbol: {period: fin}}` 落库，**只增不删**。返回行数。

    为什么不像 `replace_season` 那样整期替换：这是**缓存**，不是结论。
    一个跑了一半的轮次（被限频挡停）若整期替换，会把上一轮辛苦攒的那 1800 只是
    全抹掉——下次还得从零再问一遍上游，而配额恰恰是最缺的东西。
    名单（`growth_result`）才需要"只属于最后一轮"的语义，缓存不需要。
    """
    rows = []
    now = _now()
    for sym, per in (data or {}).items():
        for period, r in (per or {}).items():
            if not period:
                continue
            rows.append((str(period), str(sym),
                         *[r.get(c) for c in BACKUP_COLS],
                         str(r.get("src") or "eastmoney_derived"), now))
    if not rows:
        return 0
    with conn:
        conn.executemany(
            "insert into growth_backup(period, symbol,"
            " rev_yoy_q, cut_yoy_q, rev_cum, cut_cum, rev_q, cut_q, cut_ttm,"
            " src, fetched_at)"
            " values(?,?,?,?,?,?,?,?,?,?,?)"
            " on conflict(period, symbol) do update set"
            "   rev_yoy_q=excluded.rev_yoy_q, cut_yoy_q=excluded.cut_yoy_q,"
            "   rev_cum=excluded.rev_cum, cut_cum=excluded.cut_cum,"
            "   rev_q=excluded.rev_q, cut_q=excluded.cut_q,"
            "   cut_ttm=excluded.cut_ttm, src=excluded.src,"
            "   fetched_at=excluded.fetched_at",
            rows)
    return len(rows)


def backup_at(conn: sqlite3.Connection, period: str) -> dict[str, dict]:
    """读一期的备份缓存，形状与 `review_load.financials_at()` 的 `fin` 一致。

    `screen.screen()` 只认 `rev_yoy_q` / `cut_yoy_q`（及几个展示列），所以这里
    把行直接给出去，不另做一层映射——多一层映射就多一处"两边字段名不一致"的机会。
    """
    try:
        cur = conn.execute(
            "select symbol, period, rev_yoy_q, cut_yoy_q, rev_cum, cut_cum,"
            "       rev_q, cut_q, cut_ttm"
            "  from growth_backup where period=?", (str(period),))
    except sqlite3.OperationalError:          # 老库还没这张表（connect(create=False)）
        return {}
    return {str(r["symbol"]): dict(r) for r in cur.fetchall()}


def backup_stat(conn: sqlite3.Connection, period: str) -> dict:
    """`{n, judged_at}`，给 CLI 打一行"库里已有多少只备份"。没有就 `{n: 0}`。"""
    try:
        row = conn.execute(
            "select count(*) as n, max(fetched_at) as at from growth_backup"
            " where period=?", (str(period),)).fetchone()
    except sqlite3.OperationalError:
        return {"n": 0, "at": None}
    return {"n": int(row["n"] or 0) if row else 0,
            "at": (row["at"] if row else None)}


def has_row(conn: sqlite3.Connection, period: str, symbol: str) -> bool:
    """这一季的名单里有没有这只票。笔记写入前的一道闸（见 `web/app.py`）。"""
    row = conn.execute(
        "select 1 from growth_result where period=? and symbol=? limit 1",
        (str(period), str(symbol))).fetchone()
    return row is not None
