"""派生结果的存储层：`results.db`（**与 shared.db 无关，可随时删掉重建**）。

为什么要单独一个库
------------------
`shared.db` 存的是**上游数据**：K 线、财务、估值、覆盖表。它的不变量是
"只追加、raw、覆盖与数据同事务写入"，清理脚本（`maintain`）会动它。
各工具每次跑出来的**结论**（选股名单、弹性档位、Q、V、四因子状态）是另一类
东西：由 shared.db 算出来的、可以整库丢弃重算的派生数据。

混在一起的风险很具体：`maintain.py --apply` 会 VACUUM 并清理 coverage，
如果结果也躺在里面，一次清理就可能把上周的选股名单一起带走，而且
`shared.db` 的备份策略（VACUUM INTO）会把结果一起复制，越滚越大。

为什么**一个库**而不是每个工具一个
----------------------------------
真正要回答的问题是跨工具的："这只票选股进去了吗？Q 多少？估值多少？"
一个库里 JOIN 就完了；多个库要用 ATTACH 拼，还得记住每个路径。
体量也不构成理由：一次全流程 = 4 张表各 38 行左右，一年 52 周也就几万行。

表结构（每工具一张表 + 一张 run 台账）
--------------------------------------
    run            每次运行一行：工具、基准日、起止时间、命令行、批量/单只、成功/失败数
    select_result  选股：启动日、量能倍数、距 MA%、收盘、市值；换手列保留为历史，2026-12-30 起不再写
    select_watch_result 选股扩展观察池：旧规则不过、但 MA120 趋势通过的票
    cycle_result   周期弹性：是否周期股、毛利率 σ/CV/中位、弹性比值与档位、产能分位
    quality_result 质量初筛：Q 与档位、纯质量结论、风险命中/提示/已知
    valuation_result 估值：V 与档位、Q×V 结论、Q、目标价、机构覆盖

每张表都带 `payload`（该工具的完整结果 JSON）：加字段不必改表，
但常用字段单独成列，方便直接 SQL 查。

批量 / 单只（`run.kind`）
-----------------------
看板要回答两种问题："这周五那批票怎么样"和"我刚才单跑的那只现在什么结论"。
两者都写进同一张表，靠 `kind` 区分：

* `batch` —— 一次覆盖正式名单（`--from-select` / 选股全池），周五批次；
* `single` —— 单只模式（`--stock` / `--stock-code` / 一个代码）；
* `csv` —— 用户自备 CSV 的批量，不参与周五试跑清理，个股页仍可读。

没有这一列时只能拿"行数 == 1"去猜，而季报期前后单只跑出来 1 行、
批量也可能只选出 1 只，猜错就会把单只结果混进周五那一批的统计里。

写入约定
--------
* **写失败绝不影响主流程**：结果库是附加产物，磁盘满/锁冲突时只 warn 一行。
* 同一 (tool, target_date) 重复跑 → 追加新的 run，旧 run 保留（留痕，便于对比
  两次运行的差异）。要"只留最新"，用 `results.py --prune` 或直接删库。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

from .clock import market_now

#: 结果库路径：默认 `data/results.db`，可用 `STOCK_RESULTS_DB` 覆盖。
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "data" / "results.db"

TOOLS = ("select", "cycle", "quality", "valuation")

SCHEMA = """
create table if not exists run(
    id          integer primary key autoincrement,
    tool        text not null,
    target_date text not null,
    started_at  text not null,
    finished_at text,
    argv        text,
    kind        text not null default 'batch',
    n_ok        integer not null default 0,
    n_fail      integer not null default 0,
    n_skip      integer not null default 0,
    note        text
);
create index if not exists run_tool_date on run(tool, target_date, started_at);

create table if not exists select_result(
    run_id integer not null references run(id) on delete cascade,
    symbol text not null,
    name text,
    industry text,
    launch_date text,
    days_since_launch integer,
    vol_multiple real,
    launch_gain_pct real,
    ma20_gap_pct real,
    ma60_gap_pct real,
    gross_margin_up text,          -- 2026-12-04 起选股不再写这一列（历史值保留）
    ma20_ma60_ratio real,          -- 旧规则差距：MA20/MA60（2026-12-21 起）
    ma120_slope_pct real,          -- MA120 近 20 日斜率 %（只做标签，2026-12-21 起）
    ma120_ok integer,              -- 1 = MA120 斜率 ≥ -2%（只做标签，不淘汰）
    turnover20 real,
    pool_turnover_rank real,
    pool_size integer,
    stars text,
    close real,
    market_cap_yi real,
    payload text,
    primary key(run_id, symbol)
);
create index if not exists select_lookup on select_result(symbol);

-- 扩展观察池：主名单被旧规则 ④a/④b 挡下、但 MA120 趋势通过，且其余闸门也过的票。
-- 单独一张表，**不混进 select_result**：下游 `--from-select` / 看板合并 /
-- 周期质量估值都按 select_result 的 run_id 取数，混进去会改变它们的名单。
create table if not exists select_watch_result(
    run_id integer not null references run(id) on delete cascade,
    symbol text not null,
    name text,
    industry text,
    launch_date text,
    days_since_launch integer,
    vol_multiple real,
    launch_gain_pct real,
    ma20_gap_pct real,
    ma60_gap_pct real,
    ma20_ma60_ratio real,
    ma120_slope_pct real,
    ma120_ok integer,
    turnover20 real,
    pool_turnover_rank real,
    pool_size integer,
    stars text,
    close real,
    market_cap_yi real,
    watch_reason text,
    payload text,
    primary key(run_id, symbol)
);
create index if not exists select_watch_lookup on select_watch_result(symbol);

create table if not exists cycle_result(
    run_id integer not null references run(id) on delete cascade,
    symbol text not null,
    name text,
    is_cycle integer,
    gm_std_pp real,
    gm_cv_pct real,
    gm_median_pct real,
    elasticity real,
    elastic_label text,
    position_pct real,
    position_label text,
    payload text,
    primary key(run_id, symbol)
);
create index if not exists cycle_lookup on cycle_result(symbol);

create table if not exists quality_result(
    run_id integer not null references run(id) on delete cascade,
    symbol text not null,
    name text,
    q real,
    q_grade text,
    v real,
    v_grade text,
    conclusion text,
    reason text,
    risks_hit integer,
    risks_watch integer,
    risks_known integer,
    payload text,
    primary key(run_id, symbol)
);
create index if not exists quality_lookup on quality_result(symbol);

create table if not exists valuation_result(
    run_id integer not null references run(id) on delete cascade,
    symbol text not null,
    name text,
    q real,                          -- 决策引用的 Q（来自 quality_result，不重算）
    q_grade text,
    v real,
    v_grade text,
    conclusion text,
    reason text,
    target_price real,
    coverage integer,
    payload text,
    primary key(run_id, symbol)
);
create index if not exists valuation_lookup on valuation_result(symbol);
"""

TABLE = {"select": "select_result", "cycle": "cycle_result",
         "quality": "quality_result", "valuation": "valuation_result"}


def path(db: str | Path | None = None) -> Path:
    if db:
        return Path(db).expanduser()
    env = os.environ.get("STOCK_RESULTS_DB")
    return Path(env).expanduser() if env else DEFAULT_PATH


def connect(db: str | Path | None = None) -> sqlite3.Connection:
    p = path(db)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.execute("pragma journal_mode=wal")
    conn.execute("pragma foreign_keys=on")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


#: 结果库当前 schema 版本。与 shared.db 的 user_version 是两套编号，互不相干。
SCHEMA_VERSION = 4


def _migrate(conn) -> None:
    """把老库补到当前 schema。

    v1 → v2：`run` 加 `kind`（批量/单只）。这个库可以整库删掉重跑，
    但"删库"不该是升级的默认要求——手上正好有一批想对比的历史时，
    让人为了看板丢掉它不合适。加列是 additive 的，老行按 'batch' 算。

    v2 → v3：`run` 加 `n_skip`（跳过只数）。跳过不是失败——质量/估值对
    "本地财报不足 3 期"的票本来就该跳过、不该记成失败——但原来的 `n_fail`
    是"没能入库的只数"，把跳过一起算进去了，看板上就成了假失败。老行一律
    按 0 算：那几次确实没分开记，编不出来。

    v3 → v4：`select_result` 加 MA120 标签三列；新增 `select_watch_result`。
    老行这些列留 NULL（历史批次没有这个标签），不影响任何旧查询；看板按
    `—` 显示。新表由上面的 `SCHEMA` 在 `executescript` 里先建好。
    """
    ver = conn.execute("pragma user_version").fetchone()[0]
    if ver >= SCHEMA_VERSION:
        return
    cols = {r[1] for r in conn.execute("pragma table_info(run)")}
    if ver < 2 and "kind" not in cols:
        conn.execute("alter table run add column kind text not null default 'batch'")
    if ver < 3 and "n_skip" not in cols:
        conn.execute("alter table run add column n_skip integer not null default 0")
    if ver < 4:
        sel_cols = {r[1] for r in conn.execute("pragma table_info(select_result)")}
        for name, decl in (("ma20_ma60_ratio", "real"),
                           ("ma120_slope_pct", "real"),
                           ("ma120_ok", "integer")):
            if name not in sel_cols:
                conn.execute(f"alter table select_result add column {name} {decl}")
    conn.execute(f"pragma user_version={SCHEMA_VERSION}")
    conn.commit()


def norm_symbol(code) -> str:
    """统一成 `sh600519` / `sz000001` / `bj920002` 这种带市场前缀的形式。

    各工具内部各有各的写法：kline_screen 用 `sh600519`，cycle 的 `codes.parse`
    给的是 `600519`。结果库要能跨工具 JOIN，
    **必须**在入库时归一，否则同一只票在两张表里是两个 symbol——
    这个坑不报错，只是查询静默查不到。
    """
    raw = str(code or "").strip().lower()
    if not raw:
        return ""
    if raw[:2] in ("sh", "sz", "bj") and len(raw) == 8:
        return raw
    if "." in raw:                                # 600519.SH / 600519.XSHG
        num, _, suffix = raw.partition(".")
        mkt = {"sh": "sh", "xshg": "sh", "ss": "sh", "sz": "sz",
               "xshe": "sz", "bj": "bj", "bse": "bj"}.get(suffix, "")
        return f"{mkt}{num}" if mkt else num
    if raw.isdigit() and len(raw) == 6:
        if raw[0] in ("0", "3"):
            return "sz" + raw
        if raw[0] in ("4", "8"):
            return "bj" + raw
        if raw[:3] in ("920",):
            return "bj" + raw
        return "sh" + raw
    return raw


def _num(v):
    """转成 float；非数值（'—'、'不适用'、'***'）→ None，绝不抛。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


#: `run.kind` 的合法值。`batch` = 正式/选股名单批量，`single` = 单只模式，
#: `csv` = 用户自备 CSV 的批量（不参与周五正式批次清理，也不会被看板删掉）。
KINDS = ("batch", "single", "csv")


def start_run(conn, tool: str, target_date: str, argv: str | None = None,
              note: str | None = None, kind: str = "batch") -> int:
    if kind not in KINDS:
        raise ValueError(f"未知 kind {kind!r}，只支持 {KINDS}")
    cur = conn.execute(
        "insert into run(tool, target_date, started_at, argv, kind, note) "
        "values(?,?,?,?,?,?)",
        (tool, target_date, market_now().isoformat(timespec="seconds"),
         argv, kind, note))
    conn.commit()
    return int(cur.lastrowid)


def finish_run(conn, run_id: int, n_ok: int, n_fail: int, n_skip: int = 0) -> None:
    conn.execute("update run set finished_at=?, n_ok=?, n_fail=?, n_skip=? where id=?",
                 (market_now().isoformat(timespec="seconds"),
                  n_ok, n_fail, int(n_skip), run_id))
    conn.commit()


# ------------------------------------------------------------------ 各工具的映射

def _select_row(r: dict) -> tuple:
    return (
        r.get("symbol") or r.get("代码"), r.get("name") or r.get("名称"),
        r.get("industry") or r.get("一级行业"),
        r.get("launch_date") or r.get("启动日"),
        r.get("days_since_launch") if r.get("days_since_launch") is not None
        else r.get("距启动交易日"),
        _num(r.get("vol_multiple") if r.get("vol_multiple") is not None
             else r.get("启动日量能倍数")),
        _num(r.get("launch_gain_pct") if r.get("launch_gain_pct") is not None
             else r.get("启动日涨幅%")),
        _num(r.get("ma20_gap_pct") if r.get("ma20_gap_pct") is not None
             else r.get("距MA20%")),
        _num(r.get("ma60_gap_pct") if r.get("ma60_gap_pct") is not None
             else r.get("距MA60%")),
        str(r.get("gross_margin_up") or r.get("毛利率改善") or ""),   # 旧列，选股已不填
        _num(r.get("ma20_ma60_ratio")),
        _num(r.get("ma120_slope_pct")),
        (None if r.get("ma120_ok") is None
         else (1 if r.get("ma120_ok") else 0)),
        _num(r.get("turnover20") if r.get("turnover20") is not None
             else r.get("20日换手%")),
        _num(r.get("pool_turnover_rank") if r.get("pool_turnover_rank") is not None
             else r.get("池内换手分位")),
        r.get("pool_size"),
        str(r.get("stars") or r.get("分位星级") or ""),
        _num(r.get("close") if r.get("close") is not None else r.get("最新收盘价")),
        _num(r.get("market_cap_yi") if r.get("market_cap_yi") is not None
             else r.get("总市值（亿）")),
        json.dumps(r, ensure_ascii=False, default=str),
    )


def _watch_row(r: dict) -> tuple:
    return (
        r.get("symbol") or r.get("code"), r.get("name"), r.get("industry"),
        r.get("launch_date"), r.get("days_since_launch"),
        _num(r.get("vol_multiple")), _num(r.get("launch_gain_pct")),
        _num(r.get("ma20_gap_pct")), _num(r.get("ma60_gap_pct")),
        _num(r.get("ma20_ma60_ratio")), _num(r.get("ma120_slope_pct")),
        (None if r.get("ma120_ok") is None
         else (1 if r.get("ma120_ok") else 0)),
        _num(r.get("turnover20")), _num(r.get("pool_turnover_rank")),
        r.get("pool_size"), str(r.get("stars") or ""), _num(r.get("close")),
        _num(r.get("market_cap_yi")), r.get("watch_reason"),
        json.dumps(r, ensure_ascii=False, default=str),
    )


def _cycle_row(r: dict) -> tuple:
    return (
        r.get("symbol") or r.get("code"), r.get("name"),
        1 if r.get("is_cycle") else 0,
        _num(r.get("gm_std")), _num(r.get("gm_cv")), _num(r.get("gm_median")),
        _num(r.get("elasticity")), r.get("elastic_label"),
        _num(r.get("position_pct")), r.get("position_label"),
        json.dumps(r, ensure_ascii=False, default=str),
    )


def _quality_row(r: dict) -> tuple:
    return (
        r.get("symbol") or r.get("code"), r.get("name"),
        _num(r.get("q")), r.get("q_grade"), _num(r.get("v")), r.get("v_grade"),
        r.get("conclusion"), r.get("reason"),
        r.get("risks_hit"), r.get("risks_watch"), r.get("risks_known"),
        json.dumps(r, ensure_ascii=False, default=str),
    )


def _valuation_row(r: dict) -> tuple:
    return (
        r.get("symbol") or r.get("code"), r.get("name"),
        _num(r.get("q")), r.get("q_grade"), _num(r.get("v")), r.get("v_grade"),
        r.get("conclusion"), r.get("reason"),
        _num(r.get("target_price")), r.get("coverage"),
        json.dumps(r, ensure_ascii=False, default=str),
    )


_COLUMNS = {
    "select": ("symbol,name,industry,launch_date,days_since_launch,vol_multiple,"
               "launch_gain_pct,ma20_gap_pct,ma60_gap_pct,gross_margin_up,"
               "ma20_ma60_ratio,ma120_slope_pct,ma120_ok,"
               "turnover20,pool_turnover_rank,pool_size,stars,close,"
               "market_cap_yi,payload"),
    "cycle": ("symbol,name,is_cycle,gm_std_pp,gm_cv_pct,gm_median_pct,"
              "elasticity,elastic_label,position_pct,position_label,payload"),
    "quality": ("symbol,name,q,q_grade,v,v_grade,conclusion,reason,"
                "risks_hit,risks_watch,risks_known,payload"),
    "valuation": ("symbol,name,q,q_grade,v,v_grade,conclusion,reason,"
                  "target_price,coverage,payload"),
}

_MAPPER = {"select": _select_row, "cycle": _cycle_row,
           "quality": _quality_row, "valuation": _valuation_row}

WATCH_TABLE = "select_watch_result"
_WATCH_COLUMNS = ("symbol,name,industry,launch_date,days_since_launch,"
                  "vol_multiple,launch_gain_pct,ma20_gap_pct,ma60_gap_pct,"
                  "ma20_ma60_ratio,ma120_slope_pct,ma120_ok,turnover20,"
                  "pool_turnover_rank,pool_size,stars,close,market_cap_yi,"
                  "watch_reason,payload")


def save(tool: str, rows: list[dict], target_date: str, *, argv: str | None = None,
         db: str | Path | None = None, note: str | None = None,
         kind: str = "batch", n_fail: int = 0, n_skip: int = 0,
         watch_rows: list[dict] | None = None) -> int:
    """把一次运行的结果写进结果库，返回 run_id。

    `n_fail` 是**调用方知道、但没能入库**的只数（利润表为空、取数失败）。
    必须由调用方给：只按 `len(rows)` 反推会把失败记成 0，看板上"38 只全成功"
    就成了一句假话。

    `n_skip` 是**主动跳过**的只数（本地财报不足 3 期这类硬门槛）。跳过不是失败：
    它说明这只票不在工具的处理范围内，而不是"这次没跑成"。分开记，看板才不会
    把「跳过 2 只」显示成「失败 2 只」（2026-12-11 的事）。

    **不抛异常**：任何失败都只在 stderr 留一行，主流程照常结束。
    """
    if tool not in TOOLS:
        raise ValueError(f"未知工具 {tool!r}，只支持 {TOOLS}")
    if watch_rows and tool != "select":
        raise ValueError("watch_rows 只支持 select 工具")
    # kind 写错是调用方的编程错误，不是"落库偶发失败"：必须抛出来，
    # 别被下面那个 `except Exception: warn` 吞掉，否则全库都变成 batch。
    if kind not in KINDS:
        raise ValueError(f"未知 kind {kind!r}，只支持 {KINDS}")
    if not rows and not watch_rows and not n_skip:
        # 一只都没跳过的空批次照旧不记账（当次没有任何可记的事实）；
        # 但"整批都被跳过"必须留一条台账，否则看板上这一天等于没跑。
        return 0
    try:
        conn = connect(db)
    except Exception as e:                      # noqa: BLE001
        _warn(f"结果库打不开（{e}），本次结果未落库")
        return 0
    try:
        run_id = start_run(conn, tool, target_date, argv, note, kind)
        mapper = _MAPPER[tool]
        cols = _COLUMNS[tool]
        sql = (f"insert or replace into {TABLE[tool]}(run_id,{cols}) "
               f"values(?," + ",".join("?" * len(cols.split(","))) + ")")
        n_ok = 0
        for r in rows:
            try:
                vals = list(mapper(r))
                vals[0] = norm_symbol(vals[0])
                if not vals[0]:
                    # 空 symbol 在 SQLite 里是合法主键（空串 ≠ NULL），
                    # 悄悄进库后每次查都是"一行没有代码的怪东西"。直接拒收。
                    _warn("跳过一行没有代码的结果")
                    continue
                conn.execute(sql, (run_id,) + tuple(vals))
                n_ok += 1
            except Exception as e:              # noqa: BLE001
                _warn(f"写入一行失败（{r.get('symbol') or r.get('code')}）：{e}")
        # 扩展观察池和主名单挂在同一个 run 上（同一批、同一基准日），但计入
        # 独立的表；n_ok 仍只数主名单，避免看板把观察池算进「入选 N 只」。
        if watch_rows:
            wsql = (f"insert or replace into {WATCH_TABLE}(run_id,{_WATCH_COLUMNS}) "
                    f"values(?," + ",".join("?" * len(_WATCH_COLUMNS.split(","))) + ")")
            for r in watch_rows:
                try:
                    vals = list(_watch_row(r))
                    vals[0] = norm_symbol(vals[0])
                    if not vals[0]:
                        _warn("跳过一行没有代码的观察池结果")
                        continue
                    conn.execute(wsql, (run_id,) + tuple(vals))
                except Exception as e:          # noqa: BLE001
                    _warn(f"写入一行观察池失败（{r.get('symbol')}）：{e}")
        finish_run(conn, run_id, n_ok, max(0, n_fail) + (len(rows) - n_ok),
                   max(0, n_skip))
        return run_id
    except Exception as e:                      # noqa: BLE001
        _warn(f"结果落库失败：{e}")
        return 0
    finally:
        conn.close()


def _warn(msg: str) -> None:
    import sys
    print(f"[results] {msg}", file=sys.stderr)


# ------------------------------------------------------------------ 报告原文
# 2026-11-15：三个工具不再往磁盘写 HTML 报告，人看报告走看板。但旧版那份单股报告
# 信息密度最高（五个章节、SVG 图、判断含义说明），看板自己重画要几百行且必然走形。
# 所以工具**在算完时就把它渲染好**，压一压存进 payload.report_html，看板原样吐出。
#
# 2026-12-05 起报告改成**实时渲染**：上面这段 HTML 只是**旧行/渲染失败时的兜底**，
# 正常路径是工具在入库时把"渲染入参"（`report_src`，同样是 gzip+base64）一起存下，
# 看板每次请求拿它调工具的渲染函数重画。这样改模板、改文案立刻生效，不必重跑批次。
#   * 渲染入参与渲染出的 HTML 体积相当（都压到 1/4 上下），不是几个 MB；
#   * 渲染放在**子进程**里做：工具各自的 config.py 同名，同一个 Flask 进程里
#     同时 import 三个工具做不到（见 `web/report.py`）。
#   * 旧行没有 `report_src`：看板退回这段 HTML，页面照常能看，只是不随代码更新。
def pack_html(text: str | None) -> str:
    """渲染好的报告 HTML → 可入 JSON 的紧凑串（gzip+base64）。

    `mtime=0`（2026-12-11 加）：`gzip.compress()` 默认把**当前时间**写进头 4 字节，
    于是同一份内容的两次打包会得到不同字节——payload 不再是"内容的指纹"，
    而且跨秒跑两次的结论比对会假失败（`stock_cycle_elastic/tests/test_cli.py::
    test_bundle_snapshot_is_stable` 就这样偶发红过：同一份 bundle 跑两次，
    只有 base64 里那几个字节不同）。固定 mtime 让打包变成纯函数。
    """
    if not text:
        return ""
    import base64
    import gzip
    return base64.b64encode(
        gzip.compress(text.encode("utf-8"), 6, mtime=0)).decode("ascii")


def unpack_html(blob: str | None) -> str:
    """`pack_html()` 的逆操作；坏数据给空串，页面降级而不是 500。"""
    if not blob:
        return ""
    import base64
    import gzip
    try:
        return gzip.decompress(base64.b64decode(blob.encode("ascii"))).decode("utf-8")
    except Exception:                            # noqa: BLE001
        return ""


def pack_json(obj) -> str:
    """渲染入参（dict）→ 可入 payload 的紧凑串（gzip+base64）。

    为什么不像别的字段那样直接塞进 payload：payload 列是**明文 JSON**，
    一份质量报告的入参有 70KB 上下，直接摆进去会把库吹大一倍；
    压完再 base64 大约 1/5，和 `report_html` 一个量级。
    """
    if not obj:
        return ""
    import base64
    import gzip
    try:
        raw = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        # `mtime=0` 的理由同 `pack_html()`：入参相同 → 字节相同，比对才有意义。
        return base64.b64encode(
            gzip.compress(raw, 6, mtime=0)).decode("ascii")
    except (TypeError, ValueError):
        return ""


def unpack_json(blob: str | None) -> dict:
    """`pack_json()` 的逆操作；坏数据给空 dict（页面降级，不 500）。"""
    if not isinstance(blob, str) or not blob:
        return {}
    import base64
    import gzip
    try:
        val = json.loads(gzip.decompress(base64.b64decode(blob.encode("ascii"))))
    except Exception:                            # noqa: BLE001
        return {}
    return val if isinstance(val, dict) else {}


# ------------------------------------------------------------------ 查询

def run_stats(tool: str, target_date: str | None = None,
              kind: str | None = None, db: str | Path | None = None) -> dict:
    """某次运行的台账：成功/失败只数、起止时间、kind；没有记录给空 dict。

    入口脚本用它判断"这一步算不算失败"：35 只成功、3 只因上游缺数据失败，
    不该让整条流程停在那儿；而 0 只成功才是真失败。
    """
    conn = connect(db)
    try:
        sql = "select * from run where tool=?"
        params: list = [tool]
        if target_date:
            sql += " and target_date=?"
            params.append(target_date)
        if kind:
            sql += " and kind=?"
            params.append(kind)
        cur = conn.execute(sql + " order by id desc limit 1", params)
        names = [d[0] for d in cur.description]
        row = cur.fetchone()
        return dict(zip(names, row)) if row else {}
    finally:
        conn.close()


def latest(tool: str, db: str | Path | None = None) -> list[dict]:
    """某工具最近一次运行的全部结果（按 run id 最大）。"""
    conn = connect(db)
    try:
        row = conn.execute("select max(id) from run where tool=?", (tool,)).fetchone()
        if not row or row[0] is None:
            return []
        cur = conn.execute(
            f"select * from {TABLE[tool]} where run_id=? order by symbol", (row[0],))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def latest_for(tool: str, target_date: str | None = None,
               db: str | Path | None = None) -> list[dict]:
    """基准日恰好是 `target_date` 的那一批（取最新一次运行）。

    下游三个工具原来靠"读当天的选股 CSV"接上选股结果，现在改读这里：
    日期对不上就是没有输入，宁可返回空、让调用方报错，也不要悄悄拿
    最近一次运行凑数——那会把 11-13 的名单算成 11-20 的结论。

    `target_date` 给 None 时才退回"最近一次运行"。
    """
    if not target_date:
        return latest(tool, db)
    conn = connect(db)
    try:
        row = conn.execute(
            "select max(id) from run where tool=? and target_date=?",
            (tool, str(target_date)[:10])).fetchone()
        if not row or row[0] is None:
            return []
        cur = conn.execute(
            f"select * from {TABLE[tool]} where run_id=? order by symbol", (row[0],))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def symbols_for(tool: str, target_date: str | None = None,
                db: str | Path | None = None) -> list[dict]:
    """`[{symbol, name}]`——下游工具要的最小清单。"""
    try:
        rows = latest_for(tool, target_date, db)
    except Exception:                              # noqa: BLE001
        return []
    return [{"symbol": r["symbol"], "name": r.get("name")} for r in rows if r.get("symbol")]


def history(tool: str, symbol: str, db: str | Path | None = None) -> list[dict]:
    """某只票在某工具上的历史结果（旧→新），用于看结论怎么变的。"""
    conn = connect(db)
    try:
        cur = conn.execute(
            f"select r.target_date, t.* from {TABLE[tool]} t join run r on r.id=t.run_id "
            "where t.symbol=? order by r.target_date, r.id", (symbol,))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def summary(db: str | Path | None = None) -> list[dict]:
    """每个工具最近一次运行的台账。"""
    conn = connect(db)
    try:
        out = []
        for tool in TOOLS:
            row = conn.execute(
                "select id, target_date, started_at, finished_at, n_ok, n_fail, n_skip "
                "from run where tool=? order by id desc limit 1", (tool,)).fetchone()
            out.append({"tool": tool, "run_id": row[0] if row else None,
                        "target_date": row[1] if row else None,
                        "started_at": row[2] if row else None,
                        "n_ok": row[4] if row else 0,
                        "n_fail": row[5] if row else 0,
                        "n_skip": row[6] if row else 0})
        return out
    finally:
        conn.close()


def dedupe(conn: sqlite3.Connection, *, apply: bool = False,
           today: str | None = None) -> dict:
    """同一 `(tool, target_date)` 的**批量**运行只留最后一次，返回计划/结果。

    为什么需要它
    ------------
    `run` 是追加表：同一批重跑一次，就多一行台账 + 一整批结果行，而 `payload`
    是整份报告的 gzip（实测 quality 27.7 KB/行、cycle 14.4），占表
    体积的 **91%**。2026-11-26 实测：`quality` 在 2026-11-15 跑了 **9 次**，光
    这一天被覆盖的旧 run 就占 24.5 MB——全库 71 MB 里 **39% 是"同一批的上一版"**。
    这些旧版本没有任何读者：看板永远取 `max(id)` 那一次，`?run=` 指到旧 id 也
    只是同一批的中间态。

    只动 `kind='batch'`
    -------------------
    单只运行（`kind='single'`）一次一只票，同一日期跑**两只不同票**是两份不同
    结果，按日期去重会直接丢数据。批量则相反：同一天同一工具重跑，语义就是
    "用这次的替换上次的"，只是历史上舍不得删。

    安全边界
    --------
    * 四条 `*_result` 都有 `on delete cascade` 指向 `run`，删台账即连带删结果；
      这里会先断言 `foreign_keys=on`（没有它 cascade 静默失效，留下孤儿行），
      删完再扫一遍孤儿，双保险。
    * **默认只算不删**：`apply=False` 时库里一行不动，只返回"将删什么"。
    * 被删的 run 数写进保留那条的 `note`（`同批重跑 N 次…`），所以"跑过几次"
      这个信息不会因为合并而消失——只是从"数行数"变成"读 note"。

    返回 `{groups, drop_runs, drop_rows, drop_payload_mb, applied, orphans}`。
    """
    if not conn.execute("pragma foreign_keys").fetchone()[0]:
        conn.execute("pragma foreign_keys=on")
    stamp = today or market_now().date().isoformat()

    groups: list[dict] = []
    for tool in TOOLS:
        table = TABLE[tool]
        rows = conn.execute(
            f"select r.id, r.target_date, "
            f"(select count(*) from {table} t where t.run_id=r.id), "
            f"(select coalesce(sum(length(t.payload)),0) from {table} t where t.run_id=r.id) "
            "from run r where r.tool=? and r.kind='batch' "
            "order by r.target_date, r.id", (tool,)).fetchall()
        by_date: dict[str, list[tuple]] = {}
        for rid, date, n_rows, bytes_ in rows:
            by_date.setdefault(date, []).append((rid, n_rows or 0, bytes_ or 0))
        for date, runs in by_date.items():
            if len(runs) < 2:                      # 只跑过一次，没什么可合并
                continue
            drop = runs[:-1]
            groups.append({
                "tool": tool, "target_date": date, "keep_id": runs[-1][0],
                "drop_ids": [d[0] for d in drop],
                "drop_rows": sum(d[1] for d in drop),
                "drop_payload_mb": round(sum(d[2] for d in drop) / 1048576, 2),
                "kept_rows": runs[-1][1],
                "runs": len(runs), "stamp": stamp,
            })

    out = {
        "groups": groups,
        "drop_runs": sum(len(g["drop_ids"]) for g in groups),
        "drop_rows": sum(g["drop_rows"] for g in groups),
        "drop_payload_mb": round(sum(g["drop_payload_mb"] for g in groups), 2),
        "applied": False, "orphans": 0,
    }
    if not apply or not groups:
        return out

    orphans = 0
    with conn:                                     # 单事务：要么全删要么不删
        for g in groups:
            text = (f"同批重跑 {g['runs']} 次，保留最后一次"
                    f"（{g['stamp']} 合并旧 run）")
            conn.execute(
                "update run set note = case when note is null or note='' then ? "
                "else note || ' / ' || ? end where id=?",
                (text, text, g["keep_id"]))
            conn.execute(
                "delete from run where tool=? and target_date=? and kind='batch' "
                "and id<>?", (g["tool"], g["target_date"], g["keep_id"]))
        # cascade 应该已经把子行带走了；这里再扫一遍，防止 foreign_keys 被外部关掉
        for tool in TOOLS:
            orphans += conn.execute(
                f"delete from {TABLE[tool]} where run_id not in "
                "(select id from run)").rowcount or 0
        orphans += conn.execute(
            f"delete from {WATCH_TABLE} where run_id not in "
            "(select id from run)").rowcount or 0
    out["applied"] = True
    out["orphans"] = orphans
    return out


#: 正式批次的兜底基准日：周五（Python `date.weekday()` 的 4）。
#: 正常情况按「该周最后一个交易日」认，周五休市时可能是周三/周四。
OFFICIAL_WEEKDAY = 4

#: 清理试跑批次时的保护窗（天）。基准日距今在这个范围内的批次一律不动。
#: 节假日（如 2027-01-01 元旦）或交易日历过期/读不到时，刚跑出来的那批
#: 可能一时判不成"正式批次"；多留两周，绝不在这个当口把它删了。
PRUNE_KEEP_DAYS = 14


def _calendar_days() -> set[str]:
    """交易日集合；日历读不到时返回空集（调用方退回只认周五）。"""
    try:
        from .config import resolve_calendar
        state = os.environ.get("STOCKHUB_STATE")
        path = Path(os.environ.get("STOCKHUB_CALENDAR")
                    or resolve_calendar(Path(state).expanduser() if state else None))
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(d) for d in (data.get("days") or [])}
    except (OSError, ValueError, TypeError, ImportError, AttributeError):
        return set()


def is_official_batch(target_date, weekday: int = OFFICIAL_WEEKDAY,
                      trading_days: set[str] | None = None) -> bool:
    """基准日是不是"正式批次"的那一天——**该周最后一个交易日**。

    通常就是周五；周五休市（元旦/国庆等）时是周四或周三。只看周五会把
    `./run.py all` 在节假日前最后交易日产出的那批当成"试跑"，看板不列、
    `prune_test_batches()` 还会把它删掉——2027-01-01 就踩了这一次。

    为什么用基准日、不用"几点跑的"：周五收盘后跑的那批票，各工具的
    `target_date` 都是那个周五，这是同一批的身份；周六补跑、周一补跑
    仍然属于那一批。反过来说，周三为了调参跑的那一遍，基准日也是周三，
    它不该跟周五的批次混在一张表里。给了交易日历之后，"周三"只有在
    周五休市、它确实是本周最后交易日时才算正式。

    解析不了日期的一律算**非正式**（调用方据此只是"不列、不清"两件事里
    选择；`prune_test_batches()` 的删除白名单用的是同一个判断）。
    """
    try:
        d = dt.date.fromisoformat(str(target_date).strip())
    except (TypeError, ValueError):
        return False
    if d.weekday() == weekday:
        return True
    days = _calendar_days() if trading_days is None else trading_days
    if not days:
        return False
    monday = d - dt.timedelta(days=d.weekday())
    sunday = monday + dt.timedelta(days=6)
    week = [x for x in days if monday.isoformat() <= x <= sunday.isoformat()]
    return bool(week) and d.isoformat() == max(week)


def prune_test_batches(conn: sqlite3.Connection, *, apply: bool = False,
                       weekday: int = OFFICIAL_WEEKDAY,
                       trading_days: set[str] | None = None,
                       keep_days: int = PRUNE_KEEP_DAYS) -> dict:
    """删掉基准日不是正式批次的**批量**运行，返回计划/结果。

    背景：正式批次每周最后一个交易日盘后跑一次（`./run.py all`，通常周五），
    平时调参、验数据也会
    跑几遍，那些 run 的基准日是**当天**（周二、周四……）。它们对看板没有意义，
    却会让首页批次表一周多出好几行，分不清哪一行才是"这周的票"。

    边界（都很具体，别随手放宽）：

    * 只删 `kind='batch'`。单只是"我现在看看这只票"，跑在任何一天都合理，
      而且个股页只摆最近一份，删掉就看不回来了。
    * 只按**基准日**判，不看 `started_at`：周六补跑周五那批，基准日仍是周五，
      必须留着。
    * **最近 `keep_days` 天（默认 14 天）内的批次一律跳过**：节假日休市、
      交易日历过期/读不到时，刚跑出来的那批可能被误判成试跑；保护窗保证
      最新数据不会被删，过期的试跑留到下一轮再清。
    * 删 `run` 台账，四张 `*_result` 靠 `on delete cascade` 跟着走；删完再扫
      一遍孤儿行（`foreign_keys` 被外部关掉时 cascade 会静默失效）。
    * **默认只算不删**（`apply=False`）：先让调用方看清"要删哪几天、多少行"。

    返回 `{dates, runs, rows, applied, orphans}`：`dates` 是被点名的基准日。
    """
    if not conn.execute("pragma foreign_keys").fetchone()[0]:
        conn.execute("pragma foreign_keys=on")
    rows = conn.execute(
        "select id, tool, target_date from run where kind='batch' "
        "order by target_date, id").fetchall()
    days = _calendar_days() if trading_days is None else trading_days
    cutoff = ""
    if keep_days and keep_days > 0:
        cutoff = (market_now().date()
                  - dt.timedelta(days=keep_days)).isoformat()

    def _too_recent(date) -> bool:
        if not cutoff:
            return False
        try:
            return dt.date.fromisoformat(str(date).strip()).isoformat() >= cutoff
        except (TypeError, ValueError):
            return False

    drop = [(rid, date) for rid, _tool, date in rows
            if not _too_recent(date)
            and not is_official_batch(date, weekday, days)]
    ids = [rid for rid, _date in drop]
    dates = sorted({date for _rid, date in drop})

    child = 0
    if ids:
        marks = ",".join("?" * len(ids))
        for tool in TOOLS:
            child += conn.execute(
                f"select count(*) from {TABLE[tool]} where run_id in ({marks})",
                ids).fetchone()[0]

    out = {"dates": dates, "runs": len(ids), "rows": child,
           "applied": False, "orphans": 0}
    if not apply or not ids:
        return out

    orphans = 0
    with conn:                                     # 单事务：要么全删要么不删
        for start in range(0, len(ids), 500):      # SQLite 参数上限 999
            part = ids[start:start + 500]
            marks = ",".join("?" * len(part))
            conn.execute(f"delete from run where id in ({marks})", part)
        for tool in TOOLS:
            orphans += conn.execute(
                f"delete from {TABLE[tool]} where run_id not in "
                "(select id from run)").rowcount or 0
        orphans += conn.execute(
            f"delete from {WATCH_TABLE} where run_id not in "
            "(select id from run)").rowcount or 0
    out["applied"] = True
    out["orphans"] = orphans
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m stock_data_fetch.results",
        description="查看结果库 results.db（各工具的结论都落在这一张库里）")
    ap.add_argument("--db", help="结果库路径（默认 results.db）")
    ap.add_argument("--tool", choices=TOOLS, help="只看某个工具")
    ap.add_argument("--symbol", help="某只票的历史（配 --tool）")
    ap.add_argument("--dedupe", action="store_true",
                    help="同一 (工具, 基准日) 的批量运行只留最后一次；"
                         "默认只预览，加 --apply 才删")
    ap.add_argument("--apply", action="store_true", help="配合 --dedupe：真的执行")
    ap.add_argument("--vacuum", action="store_true",
                    help="配合 --dedupe --apply：删完回收磁盘（不加则文件不变小）")
    ap.add_argument("--prune", action="store_true",
                    help="每个工具只保留最近 1 次运行，删掉更早的")
    a = ap.parse_args(argv)
    db = path(a.db)

    if a.dedupe:
        if not db.exists():
            print(f"结果库还不存在：{db}（跑一次 any 工具就会创建）")
            return 0
        conn = connect(db)
        try:
            before = db.stat().st_size / 1048576
            r = dedupe(conn, apply=a.apply)
            if not r["groups"]:
                print("没有需要合并的重复运行：同一批里每个工具都只跑过一次。")
            for g in r["groups"]:
                print(f"  {g['tool']:8s} {g['target_date']}  重跑 {g['runs']} 次 → "
                      f"保留 run {g['keep_id']}，删 {len(g['drop_ids'])} 次"
                      f"（{g['drop_rows']} 行 / {g['drop_payload_mb']:.1f} MB payload）")
            if r["groups"]:
                print(f"\n合计：删 {r['drop_runs']} 次运行 / {r['drop_rows']} 行 / "
                      f"{r['drop_payload_mb']:.1f} MB payload")
            if not a.apply:
                print(f"\n当前文件 {before:.1f} MB。这是预览，库里一行没动。")
                print("确认后加 --apply 执行；再加 --vacuum 才会回收磁盘。")
                return 0
            left = conn.execute("select count(*) from run").fetchone()[0]
            print(f"已删除。台账剩 {left} 次运行"
                  + (f"，另扫掉 {r['orphans']} 行孤儿结果" if r["orphans"] else ""))
            if a.vacuum:
                conn.execute("vacuum")
            after = db.stat().st_size / 1048576
            print(f"文件 {before:.1f} MB → {after:.1f} MB"
                  + ("" if a.vacuum else "（未 VACUUM，磁盘空间还没真正回收）"))
        finally:
            conn.close()
        return 0

    if a.prune:
        conn = connect(db)
        try:
            for tool in TOOLS:
                keep = conn.execute("select max(id) from run where tool=?",
                                    (tool,)).fetchone()[0]
                if keep is None:
                    continue
                cur = conn.execute(
                    "delete from run where tool=? and id<?", (tool, keep))
                conn.execute(f"delete from {TABLE[tool]} where run_id not in "
                             f"(select id from run where tool=?)", (tool,))
                if tool == "select":
                    conn.execute(f"delete from {WATCH_TABLE} where run_id not in "
                                 "(select id from run where tool='select')")
                conn.commit()
                print(f"{tool}: 删掉 {cur.rowcount} 次旧运行")
        finally:
            conn.close()
        return 0

    if not db.exists():
        print(f"结果库还不存在：{db}（跑一次 any 工具就会创建）")
        return 0

    if a.tool and a.symbol:
        rows = history(a.tool, a.symbol, db)
        if not rows:
            print(f"{a.tool} 里没有 {a.symbol} 的记录")
            return 0
        for r in rows:
            print(f"{r['target_date']}  " + "  ".join(
                f"{k}={v}" for k, v in r.items()
                if k not in ("payload", "target_date", "run_id")))
        return 0

    print(f"结果库：{db}（{db.stat().st_size / 1024:.0f} KB）")
    for s in summary(db):
        if a.tool and s["tool"] != a.tool:
            continue
        if s["run_id"] is None:
            print(f"  {s['tool']:8s} 还没有记录")
            continue
        print(f"  {s['tool']:8s} 基准日 {s['target_date']}  成功 {s['n_ok']} / 失败 {s['n_fail']}"
              f"  跑于 {s['started_at']}")
    return 0


if __name__ == "__main__":                       # pragma: no cover
    raise SystemExit(main())
