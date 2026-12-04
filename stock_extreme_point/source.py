"""上游抓取：**已整体迁到数据层**，这里只是保持包内调用点与测试的薄壳。

为什么迁：分层原则第一条是「互联网上的数据只从 `stock_data_fetch` 取」。这个包原来
自带一份 `urllib` 代码，`stock_market_trend` 里还有另一份，两家共用同一个东财
`push2his` 接口——同一个 URL、同一套 UA / 超时 / Referer 各写了一遍，上游一改口径
就要改两处。现在 HTTP 实现只有 `stock_data_fetch/market.py` 一份，本包只保留
「落到哪张表」（`store.py` / `schema.py`）与「怎么算摘要」（`stat.py`）。

**本包仍然不 import hub / router / coverage / throttle**：横截面是「一天一份的全市场」
的当期快照，不进个股的 `coverage` 口径（`fp` 指纹、洞、`verdict` 全按「一只票 × 一段
区间」设计）；一天只有 6 个请求，也不需要令牌桶。`market.py` 是纯取数，不碰库、
不过 schema 版本闸——所以这层依赖没有带来启动负担，也不影响「独立工具」的定位。

「横截面必须等收盘后才有」「missing 一律 NULL 不填 0」「B 股要剔除」这些边界
都搬到了 `stock_data_fetch/market.py` 的模块头，**改之前先读那里**。
"""

from __future__ import annotations

from stock_data_fetch.market import (B_SHARE_PREFIX, COLUMNS, INDEX_NAME,
                                     INDEX_SYMBOL, SourceError, _row,
                                     _symbol_of, _url, normalize_symbol)
from stock_data_fetch.market import market_one as fetch_symbol
from stock_data_fetch.market import market_snapshot as fetch_day
from stock_data_fetch.market import index_snapshot as fetch_index

__all__ = ["fetch_day", "fetch_symbol", "fetch_index", "normalize_symbol",
           "SourceError", "COLUMNS", "B_SHARE_PREFIX", "INDEX_SYMBOL", "INDEX_NAME"]
