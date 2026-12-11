"""股票池的准入判断。**纯函数、不连库**——入参是行，出参是"留还是不留 + 为什么"。

只要三个判断，每个都踩过一个坑：

**1. ST / 退市整理**
`shared.db.stock.name` 里**没有 ST 前缀**（2026-12-11 核实：5031 只里带 `ST` 的
0 只，`安凯客车` 这类已摘帽的也干净）。真正带标记的是**行情当天给的名字**，
也就是 `price.name`。所以判定读后者，读不到时退回 `stock.name`（并在汇总里说明
"这一季没能按 ST 过滤"，不静默当没发生）。

**2. 金融**
`stock.is_financial` 标注不全——招商银行、中国平安都是 `0`（2026-12-11 核实）。
所以三路取并集：`is_financial=1` ∪ `industry ∈ 词表` ∪ `name` 含行业词。
宁可错剔一只"XX金控"，不可放一家银行进来和实业拼扣非增速——那个比较本身没意义。

**3. 次新**
**不判**。`list_date` 只有 568/5031 有值，靠它判会漏 93%；而"缺去年同期"在
门槛那一步就已经落到「未核实」并不入选——结果一样，且不需要一个不可靠的字段。
"""

from __future__ import annotations

from . import config

__all__ = ["reason_of", "filter_rows", "is_st", "is_financial"]


def is_st(quote_name: str | None, stock_name: str | None = None) -> bool:
    """名字里带 `ST` 或 `退` 就算。**两个名字都看**：行情名优先，缺了看静态名。

    `退` 是退市整理期的标记（`XX退`），它的财报还在披露但已经不该进研究池。
    """
    for name in (quote_name, stock_name):
        s = str(name or "").upper()
        if not s:
            continue
        if "ST" in s or "退" in s:
            return True
    return False


def is_financial(row: dict) -> bool:
    """金融股三路取并集，理由见模块头第 2 条。"""
    if int(row.get("is_financial") or 0) == 1:
        return True
    if str(row.get("industry") or "") in config.FIN_INDUSTRIES:
        return True
    name = str(row.get("name") or "")
    return any(w in name for w in config.FIN_NAME_WORDS)


def reason_of(row: dict) -> str | None:
    """`None` = 留在池里；否则是剔除原因（`st` / `financial`），给汇总用。"""
    if config.EXCLUDE_ST and is_st(row.get("quote_name"), row.get("name")):
        return "st"
    if config.EXCLUDE_FINANCIAL and is_financial(row):
        return "financial"
    return None


def filter_rows(rows) -> tuple[list[dict], dict[str, int]]:
    """`(留下的行, {原因: 只数})`。

    **剔掉的不静默消失**：计数回给 CLI 打印。名单少了三十只而没人说一声，
    下次就会有人怀疑是数据丢了（`_bar.html` 那条"已排除 N 只"是同一个道理）。
    """
    kept: list[dict] = []
    dropped: dict[str, int] = {}
    for r in rows or []:
        why = reason_of(r)
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append(r)
    return kept, dropped
