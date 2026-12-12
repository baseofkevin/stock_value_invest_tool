"""上游抓取：**已整体迁到数据层**，这里只是保持包内调用点的薄壳。

为什么迁：分层原则第一条是「互联网上的数据只从 `stock_data_fetch` 取」。这个包原来
自带一份 `urllib` 代码，而 `stock_extreme_point` 里还有另一份，两家共用同一个
东财 `push2his` 接口——同一个 URL、同一套 UA / 超时 / Referer 各写了一遍。
上游一改口径就要改两处，实际也漏过一处（`RemoteDisconnected` 只在一侧接住）。
现在 HTTP 实现只有 `stock_data_fetch/market.py` 一份，本包只保留「落到哪张表」
（`store_raw.py`）与「怎么判」（`rules.py`）。

**本包仍然不 import hub / router / coverage / throttle**：那几样是按「一只票 × 一段
区间」设计的，而这里一周只有 5 个请求、数据也不进个股覆盖口径。`market.py` 是纯取数，
不碰库、不过 schema 版本闸——所以这层依赖没有带来任何启动负担。

四个源及边界（中证滞后一两个交易日、乐咕 token、周K 当周是半根）的说明都搬到了
`stock_data_fetch/market.py` 的模块头，**改之前先读那里**。
"""

from __future__ import annotations

from stock_data_fetch import market as _m

#: 沪深300 周K（一次 600 根 ≈ 11 年，`turnover` 是周换手率）。
hs300_week = _m.index_week

#: 沪深300 日K（只喂看板日线视图，**不参与任何判定**）。
hs300_day = _m.index_day

#: 中证官方日频收盘 + 滚动 PE（`peg` 就是 PE(TTM)）。
hs300_perf = _m.index_perf

#: 10 年国债收益率（%）。
bond10y = _m.bond10y

#: 全A破净股家数 / 总数。
below_na = _m.below_na

#: 全市场温度（有知有行，周频）。**只给 /trend 叠图画，不参与任何判定。**
market_temperature = _m.market_temperature

#: 兼容旧调用点的常量。`DAY_LIMIT` 现在是 `market.DAY_LIMIT`。
DAY_LIMIT = _m.DAY_LIMIT

__all__ = ["hs300_week", "hs300_day", "hs300_perf", "bond10y", "below_na",
           "market_temperature", "DAY_LIMIT"]
