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
from pathlib import Path

from stock_data_fetch import annotation as A
from stock_data_fetch import db as hub_db
from stock_data_fetch import finance as fin
from stock_data_fetch.config import Config

from . import config as cfg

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


def _gm(row) -> float | None:
    """单季毛利率（%）。成本缺失（银行/券商没有营业成本）就是 None。"""
    rev, cost = _num(row["OperatingRevenue_Q"]), _num(row["OperatingCost_Q"])
    if rev is None or cost is None or rev <= 0:
        return None
    return (rev - cost) / rev * 100.0


def _last_year(period: str) -> str:
    """`2026-09-30` → `2025-09-30`。合同负债要同比，不能拿上一季环比。"""
    return f"{int(period[:4]) - 1}{period[4:]}"


def financials(symbols, db: str | Path | None = None,
               periods: int = FIN_PERIODS) -> dict[str, dict]:
    """`{symbol: fin}`——硬门槛要的那几个数。

    把 `raw_json` 里那几个**只在原始字段里才有**的数（单季营收同比、单季扣非
    同比、累计扣非）挖出来，拼成一个扁平字典：

        period / rev_yoy_q / cut_yoy_q / cut_cum / np_cum / cut_q / cut_ttm /
        gm_q（最近三季毛利率）/ rev_q / cl / cl_prev

    `cl` / `cl_prev` 是合同负债的最新一季与**去年同季**（不是上一季）：
    合同负债在年末集中确认，环比比出来的多半是季节性，同比才看得出
    "订单在手是变厚还是变薄"。

    覆盖情况（2026-11-16 批 311 只）：财务数据 311/311，单季营收同比 303，
    单季扣非同比 304，季度成本 292，合同负债两期齐全 299。缺的那些让门槛
    落到 `unknown`，页面标「未核实」——不猜，也不当通过。
    """
    out: dict[str, dict] = {}
    if not symbols:
        return out
    conn = _read(db)
    if conn is None:
        return out
    try:
        by_sym = fin.load(conn, symbols, periods=periods)
    finally:
        conn.close()

    for sym, items in by_sym.items():
        latest = items[0]                   # `load()` 已按 period 倒序
        by_period = {r["period"]: r for r in items}
        inc = _js(latest["raw_json"]).get("income") or {}
        cut_qs = [_num(_js(r["raw_json"]).get("cashflow", {})
                       .get("NPDeductNonRecurringPL_Q")) for r in items[:4]]
        cut_ttm = (sum(cut_qs) if len(cut_qs) == 4
                   and all(x is not None for x in cut_qs) else None)
        prev = by_period.get(_last_year(latest["period"])) or {}
        out[sym] = {
            "period": latest["period"],
            "rev_yoy_q": _num(inc.get("OperatingRevenueGrowRate_Q")),
            "cut_yoy_q": _num(inc.get("NPParentCompanyCutYOY_Q")),
            "cut_cum": _num(inc.get("NPDeductNonRecurringPL")),
            "np_cum": _num(inc.get("NPParentCompanyOwners")),
            "cut_q": next((x for x in cut_qs if x is not None), None),
            "cut_ttm": cut_ttm,
            "gm_q": [_gm(r) for r in items[:3]],
            "rev_q": _num(latest["OperatingRevenue_Q"]),
            "cl": _num(latest["ContractLiability"]),
            "cl_prev": _num(prev.get("ContractLiability")),
        }
    return out


def contract_liability(symbols, db: str | Path | None = None) -> dict[str, dict]:
    """`{symbol: {value, prev, yoy, share}}`——合同负债（预收款）的体检。

    **只给页面展示用，不参与任何判断。** 周期页拿它当"需求端先行指标"看：
    产能处在低位、预收款同比在涨，比单看产能分位多一个方向。

    `yoy` 是同比（去年同季，不是环比——合同负债在 Q4 集中确认）；
    `share` 是占年化营收（本季营收 ×4）的比重。两者都算不出来就是 None。
    """
    out = {}
    for sym, f in financials(symbols, db).items():
        cl, prev, rev = f.get("cl"), f.get("cl_prev"), f.get("rev_q")
        yoy = cl / prev - 1.0 if (cl is not None and prev and prev > 0) else None
        share = cl / (rev * 4.0) if (cl is not None and rev and rev > 0) else None
        out[sym] = {"value": cl, "prev": prev, "yoy": yoy, "share": share}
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
