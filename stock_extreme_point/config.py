"""路径、闸门时间。**可调数值只在这里**，别的模块不许出现魔法数字。

与 `stock_data_fetch` 的关系（2026-12-04 起）
--------------------------------------------
**取数走数据层，建表/落库仍归本包。**

`stock_data_fetch/market.py` 是唯一的 HTTP 层（`market_snapshot` / `market_one` /
`index_snapshot`），本包不再自己写 `urllib`，也不再持有 UA / 超时 / 分页上限——
那些参数跟着实现搬进了数据层那个模块。所以这里只剩三件事：

1. **文件路径**（下面四个函数）：与数据层共用同一套环境变量名，
   「拿一份副本库调试」这一招在本仓库里处处一样；
2. **闸门时间**（`CLOSE_GRACE`）：过了这个时点才认为「今天的数据已经发布」；
3. **建表与写入**（`schema.py` / `store.py`）——这两件事**不在**数据层，
   因为横截面是当期快照，删了就补不回来，不该被那边的 schema 版本闸连坐。

**本包仍然不 import hub / router / coverage / throttle**：横截面是「一天一份的全市场」，
不进个股的 `coverage` 口径（`fp` 指纹、洞、`verdict` 全按「一只票 × 一段区间」设计）；
一天 6 个请求也不需要令牌桶。`market.py` 是纯取数、不碰库、不过 schema 版本闸，
所以这层依赖没有带来任何启动负担。
"""

from __future__ import annotations

import os
from pathlib import Path

#: 仓库根（本包的上一级）。所有默认路径都相对它。
ROOT = Path(__file__).resolve().parents[1]

#: 收盘宽限：过了这个时点才认为"今天的数据已经发布"。
#: 上游是按交易日算的，收盘（15:00）后还要几分钟落库，留 5 分钟。
CLOSE_GRACE = (15, 5)

#: 环境变量名。与数据层同名，是为了"拿副本调试"这一招在两个工具里用起来一样。
ENV_SHARED_DB = "STOCK_SHARED_DB"
ENV_RESULTS_DB = "STOCK_RESULTS_DB"
ENV_CALENDAR = "STOCKHUB_CALENDAR"


#: 库统一放在 `data/` 下（2026-12-12 从项目根移入）。
DATA_DIR = ROOT / "data"


def shared_db(explicit: str | Path | None = None) -> Path:
    """原始层：`price` / `index_price` 两张原件表在这边。"""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_SHARED_DB)
    return Path(env).expanduser() if env else DATA_DIR / "shared.db"


def results_db(explicit: str | Path | None = None) -> Path:
    """结果层：只有 `price_stat`（每日摘要），看板读这里。

    默认值与 `stock_data_fetch.results.DEFAULT_PATH` 指向同一个文件——
    这是**约定**，不是依赖：两边各自算路径，不 import 对方。
    """
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_RESULTS_DB)
    return Path(env).expanduser() if env else DATA_DIR / "results.db"


def calendar_path(explicit: str | Path | None = None) -> Path:
    """交易日历。

    默认取仓库内的 `state/trading_calendar.json`（数据层的 `build_calendar` 写的），
    而不是本机某个别的项目路径——这个包要能在一台没装 kline-screen 的机器上跑。
    文件不存在时不算错：`--date` 照样能用，只是不给日期时定不出目标日。
    """
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_CALENDAR)
    return Path(env).expanduser() if env else ROOT / "state" / "trading_calendar.json"
