"""超级成长：按财报季扫全市场，挑"营收与扣非同比都 ≥ 40%、市值 ≤ 300 亿"的票。

    python -m stock_super_growth              # 最新已披露财报季
    ./run.py getfinancial                     # 同上（run.py 的入口）

三个文件各管一件事：

| 文件 | 管什么 |
|---|---|
| `config.py` | 阈值与路径（`REV_YOY_MIN` / `CUT_YOY_MIN` / `MV_YI_MAX` 只在这里） |
| `pool.py` | 股票池准入（剔 ST/退市、剔金融），纯函数 |
| `screen.py` | 命中判定，纯函数 |
| `store.py` | `results.db` 两张表的 SQL（`growth_result` 名单 + `growth_note` 笔记） |

**取数与口径都不在本包**：财报原件走 `stock_data_fetch.finance.warm_market()`
（只取 6 期的浅拉），同比与扣非的解析走 `stock_review_assess.load.financials_at()`。
ST 简称仍取自 `stock_data_fetch.cninfo.market_list()`（只读静态清单）。
2026-12-12 起不再下载财报 PDF。
"""

from __future__ import annotations

from .cli import main

__all__ = ["main"]
