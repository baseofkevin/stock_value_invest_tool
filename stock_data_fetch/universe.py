"""股票池资格判断：金融股 / ST / 退市整理 / 指定行业。**纯函数，不连库、不发请求。**

这些判断原先只在 `stock_super_growth/pool.py` 里（按财报季扫全市场时用）。
2026-12-13 起 `stock_kline_screen` 的候选池也要过同一道闸（用户要求：
扫描时先剔金融股和 ST/退市整理，不把它们带进 K 线/行情阶段）。

为什么放在数据层、而不是让两个工具包互相 import：

* 依赖方向固定为 `工具包 → stock_data_fetch`，选股不该反过来依赖超级成长；
* 两处读的字段完全一样（`stock.is_financial` / `stock.industry` / 行情名），
  放一份才不会出现"超级成长说它是金融股、选股说它不是"。
* 2026-12-30 起行业排除名单也放在这里（`EXCLUDE_INDUSTRIES`），选股与超级成长
  共用同一份，避免两边各存一个元组后慢慢漂移。

**已知局限**（与超级成长 README 同一条）：`stock.is_financial` 标注不全，
`stock.industry` 是通达信口径。东方财富这类"名字里没有金融字样、行业又标成
信息技术"的券商仍可能漏网；要补得换一份带申万一级行业的名单，那是数据层的事。
这里宁可错剔一只"XX金控"，不可放一家银行进实业池。
"""

from __future__ import annotations

__all__ = ["FIN_INDUSTRIES", "FIN_NAME_WORDS", "EXCLUDE_INDUSTRIES",
           "is_st", "is_financial", "is_excluded_industry",
           "reason_of", "filter_rows"]

FIN_INDUSTRIES = ("银行", "非银金融", "金融", "保险", "证券", "多元金融", "信托")
"""行业词表。库里 `industry` 是通达信口径，同一个意思有三种写法。"""

FIN_NAME_WORDS = ("银行", "证券", "保险", "信托", "期货", "金控", "金融")
"""名称兜底：`is_financial` 标注不全（招商银行、中国平安都标过 0），
所以按名称再过一遍。"""

#: 选股与超级成长共用的默认行业排除名单。只按 `stock.industry` 精确名/包含匹配，
#: 不看名称；改这一处，两个模块的候选池同时生效。
#: `休闲、生活及专业服务` 的顿号是数据库 `stock.industry` 的原文。
EXCLUDE_INDUSTRIES = (
    "医药生物",
    "休闲、生活及专业服务",
    "商贸零售",
    "房地产",
    "传媒",
    "交通运输",
    "公用事业",
)


def is_st(quote_name: str | None, stock_name: str | None = None) -> bool:
    """名字里带 `ST` 或 `退` 就算。**两个名字都看**：行情名优先，缺了看静态名。

    `退` 是退市整理期的标记（`XX退`），它的财报/ K 线还在，但已经不该进研究池。
    """
    for name in (quote_name, stock_name):
        s = str(name or "").upper()
        if not s:
            continue
        if "ST" in s or "退" in s:
            return True
    return False


def is_financial(row: dict) -> bool:
    """金融股三路取并集：`is_financial=1` ∪ 行业词表 ∪ 名称含行业词。"""
    if int(row.get("is_financial") or 0) == 1:
        return True
    if str(row.get("industry") or "") in FIN_INDUSTRIES:
        return True
    name = str(row.get("name") or "")
    return any(w in name for w in FIN_NAME_WORDS)


def is_excluded_industry(row: dict, industries=()) -> bool:
    """行业名命中排除词表。支持精确名与包含匹配（如「医药」命中「医药生物」）。

    `industries` 为空 = 不按行业排除。行业字段缺失时返回 False，不臆测。
    """
    ind = str(row.get("industry") or "").strip()
    if not ind:
        return False
    for name in industries or ():
        name = str(name or "").strip()
        if name and (ind == name or name in ind):
            return True
    return False


def reason_of(row: dict, *, exclude_st: bool = True,
              exclude_financial: bool = True,
              exclude_industries=()) -> str | None:
    """`None` = 留在池里；否则是剔除原因（`st` / `financial` / `industry`）。

    `exclude_industries` 是行业排除词表（精确名或包含匹配），默认空 = 不排除。
    """
    if exclude_st and is_st(row.get("quote_name"), row.get("name")):
        return "st"
    if exclude_financial and is_financial(row):
        return "financial"
    if is_excluded_industry(row, exclude_industries):
        return "industry"
    return None


def filter_rows(rows, *, exclude_st: bool = True,
                exclude_financial: bool = True,
                exclude_industries=()) -> tuple[list[dict], dict[str, int]]:
    """`(留下的行, {原因: 只数})`。**剔掉的不静默消失**：计数由调用方打印。"""
    kept: list[dict] = []
    dropped: dict[str, int] = {}
    for r in rows or []:
        why = reason_of(r, exclude_st=exclude_st,
                        exclude_financial=exclude_financial,
                        exclude_industries=exclude_industries)
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append(r)
    return kept, dropped
