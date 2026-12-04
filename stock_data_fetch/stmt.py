"""三表齐不齐 —— **适配器与入库口共用的唯一判据**。

## 为什么需要这个判据（2026-12-04 实测，一次真实的静默事故）

上游 `data_finance` 在限频/降级时**不返回空表**，而是**只回其中一张表**：

- `sz301368`（丰立智能）26 期 `raw_json` 里全是 `{"balance": …}`，利润表与现金流量表
  一期都没有；
- 40 只码的批量请求实测只回 12 只、且**12 只全部缺表**（有的只有 `balance`、
  有的只有 `income`）；同一批票隔几分钟单只再问，三表 43 期齐齐整整。

旧判据是"`_merge_statements()` 合并出一行就算取到"。于是这种残缺响应被当成正常结果
落库、`coverage` 记成完整覆盖（`partial=0`），从此**每次运行都命中缓存**——
四个工具拿着"只有资产负债表"的数据算结论，而 `finance.pull()` 最后报的是
「利润表为空（通常为限频，稍后重试）」。**那句话是错的**：缓存里就是残缺的，
重试一万次也一样。查到根因花了半小时，而它本来只要一句"这一期到底来了几张表"。

## 判据为什么是"每一期都必须三表齐"

实测健康的 `data_finance` 响应（10 只 × 43 期，含 2018 年的老期）**每一期都是三表齐全**，
缺表只出现在降级响应里。不采用"最近 N 期齐就算数"的宽松判据，是因为残缺的期恰恰
可能是 cycle 要算同比用的那一期——按"最近几期齐"放行，等于把错误留在最要紧的位置。

## 只判 `finance`

`kline` / `valuation` 没有"表"的概念；`snapshot` 的三个子域各自独立。所以本模块只有
这一个函数，不做什么通用框架。
"""

from __future__ import annotations

import json

STMT_KEYS = ("income", "balance", "cashflow")
"""三张表的键名，顺序固定。`raw_json` 就按这三个键存（见 `westock._merge_statements`）。"""

NAMES = {"income": "利润表", "balance": "资产负债表", "cashflow": "现金流量表"}


def missing(rows: list[dict] | None) -> tuple[str, ...]:
    """这些行里缺哪几张表，按 `STMT_KEYS` 顺序返回（空元组 = 齐全）。

    看的是每行 `raw_json` 的键，不是 15 个结构列：结构列只能看出"有没有数"，
    看不出"这一期到底来了几张表"——只有 `income` 的一期和只有 `balance` 的一期，
    结构列都是"一半 NULL"，长得一模一样。

    `raw_json` 解析不了 → 当**全缺**（宁可重取一次，也不拿一份看不懂的东西入库）。
    """
    gap: set[str] = set()
    for row in rows or []:
        raw = row.get("raw_json")
        try:
            parts = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (TypeError, ValueError):
            gap.update(STMT_KEYS)
            continue
        if not isinstance(parts, dict):
            gap.update(STMT_KEYS)
            continue
        for key in STMT_KEYS:
            if not isinstance(parts.get(key), dict):
                gap.add(key)
    return tuple(k for k in STMT_KEYS if k in gap)


def describe(gap: tuple[str, ...] | list[str] | set[str]) -> str:
    """`("income", "cashflow")` → `"缺 利润表、现金流量表"`（给人看的那一行）。"""
    return "缺 " + "、".join(NAMES.get(k, k) for k in STMT_KEYS if k in set(gap))
