"""结果层：`results.db` 的三张表。**SQL 全在这个文件里**，页面只拿整理好的字典。

## 为什么不是 `shared.db`

判据还是架构文档那句：**丢了重跑一遍就有吗？**

* `growth_result`（这一季筛出了谁、凭什么）——重跑就有 → 结果库；
* `growth_report`（PDF 的 URL / 公告号 / 本地路径）——索引丢了扫一遍
  `data/reports/` 就能重建，PDF 本体在磁盘上 → 结果库；
* `growth_note`（读财报的笔记）——**人工判断，丢了补不回来**。按原则一它该进
  原件库（与 `annotation` 同性质），但那样 `web` 就要写 `shared.db`，而原则四
  明令禁止。所以按用户 2026-12-11 的取舍放进结果库，并在 `ARCHITECTURE.md` §6
  记一笔——**这是整个项目里第二张由页面写的表**（第一张是 `excluded`）。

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
    "connect", "DDL", "replace_season", "save_reports", "seasons", "rows",
    "note", "note_meta", "save_note", "note_count", "has_row", "report",
    "latest_period", "season_stat",
]

BUSY_TIMEOUT_MS = 5000

ROLE_BASE = "base"
ROLE_PRIOR = "prior"
ROLE_LABEL = {ROLE_BASE: "当期", ROLE_PRIOR: "上年同期"}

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

create table if not exists growth_report(
    id           integer primary key autoincrement,
    period       text not null,          -- 这份财报属于哪个报告期
    symbol       text not null,
    role         text not null,          -- base=当期 / prior=上年同期
    kind         text not null,          -- 一季报 / 半年报 / 三季报 / 年报
    title        text,                   -- 巨潮的公告标题（原样，不改写）
    ann_id       text,                   -- 公告号，去重与追更正的唯一键
    url          text,
    path         text not null,          -- 本地绝对路径（PDF 本体）
    bytes        integer,
    fetched_at   text not null,
    unique(period, symbol, role)
);

create table if not exists growth_note(
    period       text not null,
    symbol       text not null,
    body         text not null default '',
    chars        integer not null default 0,
    updated_at   text not null,
    primary key(period, symbol)
);

create index if not exists ix_growth_report_symbol on growth_report(symbol, period);

create index if not exists ix_growth_result_sym on growth_result(symbol);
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

def replace_season(conn: sqlite3.Connection, period: str, rows) -> int:
    """用这一轮的结果**整期替换**（先删后插，单事务）。

    为什么不是 upsert：名单是会缩的。上一轮命中、这一轮因为财报更正掉出去的票，
    upsert 会把它留在表里，页面上就成了"永远命中"。整期替换让"这一季的名单"
    只有一份、且只属于最后一次运行——与 `market_regime` 的"周记"同一个语义。

    笔记**不跟着删**：万一某只票这一轮掉出名单、下一轮又回来，人写的东西还在。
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
    return len(rows)


def save_reports(conn: sqlite3.Connection, rows) -> int:
    """写 PDF 索引。同一 `(period, symbol, role)` 只留一条：重下就覆盖路径与字节数。"""
    rows = list(rows or [])
    if not rows:
        return 0
    now = _now()
    with conn:
        conn.executemany(
            "insert into growth_report(period, symbol, role, kind, title, ann_id,"
            " url, path, bytes, fetched_at) values(?,?,?,?,?,?,?,?,?,?)"
            " on conflict(period, symbol, role) do update set"
            "   kind=excluded.kind, title=excluded.title, ann_id=excluded.ann_id,"
            "   url=excluded.url, path=excluded.path, bytes=excluded.bytes,"
            "   fetched_at=excluded.fetched_at",
            [(r.get("period"), r.get("symbol"), r.get("role"), r.get("kind"),
              r.get("title"), r.get("ann_id"), r.get("url"), r.get("path"),
              int(r.get("bytes") or 0), now) for r in rows])
    return len(rows)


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
       sum(case when b.id is not null then 1 else 0 end)  as n_pdf,
       sum(case when n.body is not null then 1 else 0 end) as n_note,
       max(r.judged_at)                               as judged_at
  from growth_result r
  left join growth_report b
         on b.period = r.period and b.symbol = r.symbol and b.role = 'base'
  left join growth_note n
         on n.period = r.period and n.symbol = r.symbol
 group by r.period
 order by r.period desc
"""


def seasons(conn: sqlite3.Connection) -> list[dict]:
    """`[{period, n, n_pdf, n_note, judged_at}]`，新→旧。导航栏就是它。"""
    return [dict(r) for r in conn.execute(_SEASON_SQL).fetchall()]


def season_stat(conn: sqlite3.Connection, period: str) -> dict | None:
    for r in conn.execute(_SEASON_SQL).fetchall():
        if r["period"] == period:
            return dict(r)
    return None


def latest_period(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("select max(period) from growth_result").fetchone()
    return row[0] if row and row[0] else None


_ROW_SQL = """
select r.*,
       b.id    as base_id,    b.path  as base_path,  b.title as base_title,
       b.bytes as base_bytes, b.url   as base_url,   b.kind  as base_kind,
       b.fetched_at as base_at,
       p.id    as prior_id,   p.path  as prior_path, p.title as prior_title,
       p.bytes as prior_bytes, p.url  as prior_url,  p.kind  as prior_kind,
       p.fetched_at as prior_at,
       n.updated_at as note_at, n.chars as note_chars
  from growth_result r
  left join growth_report b
         on b.period = r.period and b.symbol = r.symbol and b.role = 'base'
  left join growth_report p
         on p.period = r.period and p.symbol = r.symbol and p.role = 'prior'
  left join growth_note n
         on n.period = r.period and n.symbol = r.symbol
 where r.period = ?
 order by (coalesce(r.rev_yoy_q, 0) + coalesce(r.cut_yoy_q, 0)) desc, r.symbol
"""


def rows(conn: sqlite3.Connection, period: str) -> list[dict]:
    """一季的全部命中行 + 两份 PDF 的指针 + 笔记元信息（不含正文，正文按需取）。

    正文不进列表：一期几百条、每条几千字，整页塞进去就是几 MB 的 HTML。
    页面在点击时才去 `/growth/note` 取（见 `web/app.py`）。
    """
    return [_shape_row(dict(r)) for r in conn.execute(_ROW_SQL, (str(period),)).fetchall()]


def _shape_row(d: dict) -> dict:
    """把联表的扁平列收成 `base` / `prior` / `note` 三个子字典，模板里好写。"""
    d["base"] = _report_view(d, "base")
    d["prior"] = _report_view(d, "prior")
    d["note"] = {"chars": d.pop("note_chars", None) or 0,
                 "updated_at": d.pop("note_at", None)}
    return d


def _report_view(d: dict, role: str) -> dict | None:
    rid = d.pop(f"{role}_id", None)
    view = {"id": rid,
            "path": d.pop(f"{role}_path", None),
            "title": d.pop(f"{role}_title", None),
            "bytes": d.pop(f"{role}_bytes", None),
            "url": d.pop(f"{role}_url", None),
            "kind": d.pop(f"{role}_kind", None),
            "fetched_at": d.pop(f"{role}_at", None)}
    return view if rid else None


def report(conn: sqlite3.Connection, rid: int) -> dict | None:
    """按主键取一条 PDF 索引（`/growth/pdf/<id>` 用它决定端哪个文件）。"""
    row = conn.execute("select * from growth_report where id=?", (int(rid),)).fetchone()
    return dict(row) if row else None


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


def has_row(conn: sqlite3.Connection, period: str, symbol: str) -> bool:
    """这一季的名单里有没有这只票。笔记写入前的一道闸（见 `web/app.py`）。"""
    row = conn.execute(
        "select 1 from growth_result where period=? and symbol=? limit 1",
        (str(period), str(symbol))).fetchone()
    return row is not None
