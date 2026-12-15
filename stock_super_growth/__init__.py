"""超级成长：按财报季扫全市场，挑"营收与扣非同比都 ≥ 40%、市值 ≤ 300 亿"的票。

    python -m stock_super_growth              # 当前财报季（4 月同时更新上年年报与一季报）
    ./run.py getfinancial                     # 同上（run.py 的入口）

五个文件各管一件事：

| 文件 | 管什么 |
|---|---|
| `config.py` | 阈值与路径（`REV_YOY_MIN` / `CUT_YOY_MIN` / `MV_YI_MAX` 只在这里） |
| `pool.py` | 股票池准入（剔 ST/退市、剔金融），纯函数 |
| `screen.py` | 命中判定，纯函数 |
| `store.py` | `results.db` 五张表的 SQL（名单 / 笔记 / 附图 / 扫描台账 / 备用源缓存） |
| `backup.py` | 备用源（东财 F10 主要指标），只出筛选要的两个单季同比 |

**取数与口径都不在本包**：财报原件走 `stock_data_fetch.finance.warm_market()`
（只取 6 期的浅拉），同比与扣非的解析走 `stock_review_assess.load.financials_at()`。
ST 简称仍取自 `stock_data_fetch.cninfo.market_list()`（只读静态清单）。
2026-12-12 起不再下载财报 PDF；同日加了东财备用源（`--source` 可切换），
它**只写 `results.db`**，不进 `shared.db`——理由见 `backup.py` 模块头。
"""

from __future__ import annotations

from .cli import main

__all__ = ["main"]
