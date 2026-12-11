"""取数层：把门槛要的那几样东西从 `shared.db` 拼成扁平字典。

## 为什么单独一层

本包的规则层（`review.py` / `gates.py`）**只吃字典、不连库**——这样它能单测、
能换数据源、也能被 `stock_kline_screen` 那样"纯函数 + 外面喂数据"的写法复用。
但"字典从哪来"总得有人管，原先这段住在 `web/db.py`：页面为了显示一个评估结果，
自己去拼 SQL、`json.loads` 原始财报、算同比和毛利率——**取数逻辑长在展示层里**，
换一个入口（比如以后定时导出、命令行跑评估）就得把 web 抄一遍。

现在收敛到这里，规矩按项目的数据分层来：

    互联网 → `stock_data_fetch`（唯一联网入口）→ `shared.db`
    `shared.db` + `results.db` → 本模块（派生指标）→ `web` 只负责显示

**本层只读、不联网**：`finance.load()` 是"库里有什么给什么"，绝不触发
`ensure()`。页面请求线程里的一次联网会带锁、带节流、还可能在盘中闸上等到超时，
一个刷新就卡住整站；库里缺就是缺，门槛落到「未核实」——这本来就是设计好的语义。
真要补数据，跑 `./run.py all`（它走 `finance.pull()` / `warm()`）。

字段口径与阈值无关：这里只做**加减除**（同比 / 占比 / 毛利率），
判断全在 `gates.py`，所以改阈值永远不用碰这个文件。
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from stock_data_fetch import annotation as A
from stock_data_fetch import db as hub_db
from stock_data_fetch import finance as fin
from stock_data_fetch import quarter
from stock_data_fetch.config import Config

from . import config as cfg
from . import demand

FIN_PERIODS = 5
"""取最近几个报告期。门槛要"最近四季扣非"，Q3 报告下四季要跨到去年年报，
所以 5 个报告期留一格余量（某只票缺一期时不至于整条算不出来）。"""


def shared_path(explicit: str | Path | None = None) -> Path:
    """`shared.db` 的路径。显式传入 > `STOCK_SHARED_DB` > 数据层的默认值。

    保留前两个是为了跟 `web` / 测试的既有约定一致：它们一直用
    `STOCK_SHARED_DB` 指一份副本调试，数据层自己用的是 `STOCKHUB_DB`。
    两个变量都认，谁先设听谁的，默认落到项目根的那一份。
    """
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("STOCK_SHARED_DB")
    if env:
        return Path(env).expanduser()
    return Path(Config().db_path)


def _read(explicit: str | Path | None = None):
    """只读连接；库不存在 / 打不开 → None（调用方按"没数据"处理）。

    页面不能因为读不到标注就 500——这是 `web/db.py` 那三条约定里的第一条，
    搬过来一并保留。
    """
    p = shared_path(explicit)
    if not p.exists():
        return None
    try:
        return hub_db.connect(p, readonly=True)
    except Exception:                       # noqa: BLE001 - 打不开就当没数据
        return None


def _num(value):
    """`raw_json` 里的数都是字符串（`"33.21"`），读不出来就算没有。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _js(text) -> dict:
    """`raw_json` → dict。坏 JSON / 空值一律当 `{}`：缺字段让门槛落 unknown，
    不能因为一只票的脏数据把整页评估打断。"""
    if not text:
        return {}
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _last_year(period: str) -> str:
    """`2026-09-30` → `2025-09-30`。合同负债要同比，不能拿上一季环比。"""
    return f"{int(period[:4]) - 1}{period[4:]}"


def _flatten(items: list[dict], period: str) -> dict | None:
    """把一只票的行（新→旧）按 `period` 拼成扁平字典；那一期不在 → `None`。

    **这是"单季营收同比 / 单季扣非同比"口径的唯一实现。** `financials()`（最新一期）、
    `financials_at()`（指定历史期）和 `stock_super_growth`（按财报季筛名单）都走这里——
    `ARCHITECTURE.md` 案例二就是"同一个指标在 `/review` 一个数、在 `/cycle` 另一个数"，
    40% 这条线现在有两个页面在判（评估的标识与超级成长的名单，2026-12-11 起
    都是"且"），
    数字必须出自同一段解析，只让**关系**不同。
    """
    latest = next((r for r in items if r["period"] == period), None)
    if latest is None:
        return None
    by_period = {r["period"]: r for r in items}
    inc = _js(latest["raw_json"]).get("income") or {}
    # 落在 `period` 及之前的连续四季（新→旧）：`cut_ttm` 要它们四个
    window = [r for r in items if r["period"] <= period][:4]
    cut_qs = [_num(_js(r["raw_json"]).get("cashflow", {})
                   .get("NPDeductNonRecurringPL_Q")) for r in window]
    cut_ttm = (sum(cut_qs) if len(cut_qs) == 4
               and all(x is not None for x in cut_qs) else None)
    prev = by_period.get(_last_year(period)) or {}
    return {
        "period": period,
        "rev_yoy_q": _num(inc.get("OperatingRevenueGrowRate_Q")),
        "cut_yoy_q": _num(inc.get("NPParentCompanyCutYOY_Q")),
        "cut_cum": _num(inc.get("NPDeductNonRecurringPL")),
        "np_cum": _num(inc.get("NPParentCompanyOwners")),
        "cut_q": next((x for x in cut_qs if x is not None), None),
        "cut_ttm": cut_ttm,
        "rev_q": _num(latest.get("OperatingRevenue_Q")),
        "cl": _num(latest.get("ContractLiability")),
        "cl_prev": _num(prev.get("ContractLiability")),
    }


def financials(symbols, db: str | Path | None = None,
               periods: int = FIN_PERIODS) -> dict[str, dict]:
    """`{symbol: fin}`——硬门槛要的那几个数（**每只票各自的最新一期**）。

    把 `raw_json` 里那几个**只在原始字段里才有**的数（单季营收同比、单季扣非
    同比、累计扣非）挖出来，拼成一个扁平字典：

        period / rev_yoy_q / cut_yoy_q / cut_cum / np_cum / cut_q / cut_ttm /
        rev_q / cl / cl_prev

    `cl` / `cl_prev` 是合同负债的最新一季与**去年同季**（不是上一季）：
    合同负债在年末集中确认，环比比出来的多半是季节性，同比才看得出
    "订单在手是变厚还是变薄"。

    覆盖情况（2026-11-16 批 311 只）：财务数据 311/311，单季营收同比 303，
    单季扣非同比 304，合同负债两期齐全 299。缺的那些让门槛落到 `unknown`，
    页面标「未核实」——不猜，也不当通过。
    """
    out: dict[str, dict] = {}
    if not symbols:
        return out
    conn = _read(db)
    if conn is None:
        return out
    try:
        by_sym = fin.load(conn, symbols, periods=periods)
    except sqlite3.OperationalError:
        # 库在、但 `finance` 表还没建（从没取过财报 / 只跑了价格域）：
        # 页面按"没有财报"处理，宁可门槛全落「未核实」也不 500。
        return {}
    finally:
        conn.close()

    for sym, items in by_sym.items():
        fin_row = _flatten(items, items[0]["period"])   # `load()` 已按 period 倒序
        if fin_row is not None:
            out[sym] = fin_row
    return out


def _quarters_back(period: str, count: int) -> list[str]:
    """`period` 往前数 `count` 个报告期（含自己），新→旧。

    走 `stock_data_fetch.quarter.prev_period()`，不在这里手算季末：
    那份表已经定义了"上一期"（`06-30` → `03-31`、`03-31` → 去年 `12-31`），
    两边各算一份迟早会差一个季度。
    """
    out = [str(period)]
    for _ in range(max(0, int(count) - 1)):
        nxt = quarter.prev_period(out[-1])
        if not nxt:
            break
        out.append(nxt)
    return out


def financials_at(symbols, period: str, db: str | Path | None = None, *,
                  quarters: int = FIN_PERIODS) -> dict[str, dict]:
    """`{symbol: fin}`——**指定报告期**，形状与 `financials()` 完全一致。

    与 `financials()` 的差别只有"取哪一期"：那个是每只票各自最新，这个是
    横着对齐到同一个报告期（超级成长按财报季筛名单要的就是后者——同一季里
    一只票的最新期若是 `2026-06-30`，它不该混进 `2026-09-30` 的名单）。

    只读、不联网，缺的票**不出现在返回值里**（调用方按「未核实」处理）。
    取 `quarters` 期是为了 `cut_ttm` 那四个单季；同比本身只需要 `period` 这一行
    （字段是上游算好的）。
    """
    out: dict[str, dict] = {}
    syms = [str(s).lower() for s in (symbols or []) if s]
    if not syms:
        return out
    conn = _read(db)
    if conn is None:
        return out
    periods = _quarters_back(period, quarters)
    marks = ",".join("?" * len(syms))
    pmarks = ",".join("?" * len(periods))
    try:
        rows = conn.execute(
            f"SELECT symbol, period, raw_json, ContractLiability, OperatingRevenue_Q "
            f"FROM finance WHERE symbol IN ({marks}) AND period IN ({pmarks}) "
            f"ORDER BY symbol, period DESC",
            (*syms, *periods)).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()

    by_sym: dict[str, list[dict]] = {}
    for r in rows:
        d = dict(r)
        by_sym.setdefault(str(d["symbol"]).lower(), []).append(d)
    for sym, items in by_sym.items():
        fin_row = _flatten(items, str(period))
        if fin_row is not None:
            out[sym] = fin_row
    return out


def contract_liability(symbols, db: str | Path | None = None) -> dict[str, dict]:
    """`{symbol: {value, prev, yoy, share}}`——合同负债（预收款）的体检。

    **只给页面展示用，不参与任何判断。** 周期页拿它当"需求端先行指标"看：
    产能处在低位、预收款同比在涨，比单看产能分位多一个方向。

    `yoy` 是同比（去年同季，不是环比——合同负债在 Q4 集中确认）；
    `share` 是占年化营收（本季营收 ×4）的比重。两者都算不出来就是 None。

    算式本身在 `demand.metrics()`：`/review` 页已经拿着 `financials()` 的
    字典，用它算同一句话，不能让两边的除法各写一遍。
    """
    out = {}
    for sym, f in financials(symbols, db).items():
        out[sym] = demand.metrics(f.get("cl"), f.get("cl_prev"), f.get("rev_q"))
    return out


def moats(db: str | Path | None = None) -> dict[str, str]:
    """垄断性标注：`{symbol: moat_type}`，来自 `shared.db` 的 `annotation`。

    为什么不去 payload 里读：`stock_quality_screen` 确实算了 `resource_moat`
    （`screen/score.py`），但 `stock_report.py` 存库时只把 `detail` 和
    `report_html` 塞进 payload，`resource_moat` 只出现在 HTML 报告里。
    所以想看标注只有两条路——解析 HTML，或者读这张表。选后者。

    标注是**人工维护**的（`stock_data_fetch.annotation`），`"无标注"` 是结论
    （查过、没有），不是缺口；没进这张表的股票是真的没查过。

    读不到（库不存在 / 没有这张表 / 打不开）就给空 dict：页面上所有票显示
    「未标注」，只是失去那一项加分，不该让整页 500。
    """
    conn = _read(db)
    if conn is None:
        return {}
    try:
        rows = A.load_all(conn)             # 走数据层的读接口，不自己拼 SQL
    except Exception:                       # noqa: BLE001 - 没有这张表 / 库太旧
        return {}
    finally:
        conn.close()
    return {str(sym).lower(): (rec.get("moat_type") or cfg.MOAT_NONE)
            for sym, rec in rows.items()}
