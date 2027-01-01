"""股票池的准入判断。**纯函数、不连库**——入参是行，出参是"留还是不留 + 为什么"。

池子里只判三个资格，每个都踩过一个坑（上市年限在 `screen.listing_gate()` 判，不在这里）：

**1. ST / 退市整理**
`shared.db.stock.name` 里**没有 ST 前缀**（2026-12-11 核实：5031 只里带 `ST` 的
0 只，`安凯客车` 这类已摘帽的也干净）。真正带标记的是**行情当天给的名字**，
也就是 `price.name`。所以判定读后者，读不到时退回 `stock.name`（并在汇总里说明
"这一季没能按 ST 过滤"，不静默当没发生）。

**2. 金融**
`stock.is_financial` 标注不全——招商银行、中国平安都是 `0`（2026-12-11 核实）。
所以三路取并集：`is_financial=1` ∪ `industry ∈ 词表` ∪ `name` 含行业词。
宁可错剔一只"XX金控"，不可放一家银行进来和实业拼扣非增速——那个比较本身没意义。

**3. 行业排除**
`config.EXCLUDE_INDUSTRIES` 与 `stock_kline_screen` 共用同一份数据层名单
（`universe.EXCLUDE_INDUSTRIES`），只按 `stock.industry` 精确名/包含匹配；
行业字段缺失不臆测。默认排除医药生物、休闲生活及专业服务、商贸零售、房地产、
传媒、交通运输、公用事业。

**4. 上市年限不在这里判**
`stock.list_date` 到报告期末是否满 5 年，由 `screen.listing_gate()` 在判定层做；
池子只负责 ST / 金融这类"算不算可比"的资格。`list_date` 缺失的候选在那边记
`listing_unknown`（不入选），腾讯源下会先补 `profile`，不靠"缺去年同期"顺手挡住。
"""

from __future__ import annotations

from stock_data_fetch import universe

from . import config

__all__ = ["reason_of", "filter_rows", "is_st", "is_financial"]


def is_st(quote_name: str | None, stock_name: str | None = None) -> bool:
    """名字里带 `ST` 或 `退` 就算。实现与选股共用 `stock_data_fetch.universe`。"""
    return universe.is_st(quote_name, stock_name)


def is_financial(row: dict) -> bool:
    """金融股三路取并集，理由见模块头第 2 条。"""
    return universe.is_financial(row)


def reason_of(row: dict) -> str | None:
    """`None` = 留在池里；否则是剔除原因（`st` / `financial` / `industry`）。"""
    return universe.reason_of(row, exclude_st=config.EXCLUDE_ST,
                              exclude_financial=config.EXCLUDE_FINANCIAL,
                              exclude_industries=config.EXCLUDE_INDUSTRIES)


def filter_rows(rows) -> tuple[list[dict], dict[str, int]]:
    """`(留下的行, {原因: 只数})`；剔掉的不静默消失，计数回给 CLI 打印。"""
    return universe.filter_rows(rows, exclude_st=config.EXCLUDE_ST,
                                exclude_financial=config.EXCLUDE_FINANCIAL,
                                exclude_industries=config.EXCLUDE_INDUSTRIES)
