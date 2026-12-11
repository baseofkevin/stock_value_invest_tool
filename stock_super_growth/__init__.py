"""超级成长：按财报季扫全市场，挑"营收与扣非同比都 ≥ 40%、市值 ≤ 300 亿"的票并拉回原始财报。

    python -m stock_super_growth              # 最新已披露财报季
    ./run.py getfinancial                     # 同上（run.py 的入口）

四个文件各管一件事：

| 文件 | 管什么 |
|---|---|
| `config.py` | 阈值与路径（`REV_YOY_MIN` / `CUT_YOY_MIN` / `MV_YI_MAX` 只在这里） |
| `pool.py` | 股票池准入（剔 ST/退市、剔金融），纯函数 |
| `screen.py` | 命中判定，纯函数 |
| `reports.py` | 下哪一份 PDF、叫什么名字、放哪 |
| `store.py` | `results.db` 三张表的 SQL（含页面的读法） |

**取数与口径都不在本包**：财报原件走 `stock_data_fetch.finance.warm_market()`
（只取 6 期的浅拉），同比与扣非的解析走 `stock_review_assess.load.financials_at()`，
巨潮的 HTTP 走 `stock_data_fetch.cninfo`。本包只做"筛谁、下哪份、记什么账"。
"""

from __future__ import annotations

from .cli import main

__all__ = ["main"]
