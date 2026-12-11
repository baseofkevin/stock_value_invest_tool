"""路径。**可调数值只在这里**（阈值在 `rules.py`）。

与 `stock_data_fetch` 的关系（2026-12-04 起）
--------------------------------------------
**取数走数据层，落库/建表仍归本包。**

`stock_data_fetch/market.py` 是唯一的 HTTP 层（`index_week` / `index_day` /
`index_perf` / `bond10y` / `below_na`），本包不再自己写 `urllib`，也不再持有
UA / 超时 / 重试 / 各源起点——那些跟着实现搬进了数据层那个模块。
这里只剩**文件路径**（与另外两个包共用同一套环境变量名，是为了
「拿一份副本库调试」这一招在本仓库里处处一样）。

**本包仍然不 import hub / router / coverage / throttle**：这一周只有 5 个请求，
数据也不进个股覆盖口径。`market.py` 是纯取数、不碰库、不过 schema 版本闸，
所以这层依赖没有带来任何启动负担——「结论只作背景板、不参与四个工具判断」
这一定位一个字都没变。
"""

from __future__ import annotations

import os
from pathlib import Path

#: 仓库根（本包的上一级）。
ROOT = Path(__file__).resolve().parents[1]

ENV_SHARED_DB = "STOCK_SHARED_DB"
ENV_RESULTS_DB = "STOCK_RESULTS_DB"


#: 库统一放在 `data/` 下（2026-12-12 从项目根移入）。
DATA_DIR = ROOT / "data"


def shared_db(explicit: str | Path | None = None) -> Path:
    """原件层。本项目里它已经放着 kline / valuation / quote，这一层再加三张表。"""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_SHARED_DB)
    return Path(env).expanduser() if env else DATA_DIR / "shared.db"


def results_db(explicit: str | Path | None = None) -> Path:
    """结果层。看板只读这一个库。"""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_RESULTS_DB)
    return Path(env).expanduser() if env else DATA_DIR / "results.db"
