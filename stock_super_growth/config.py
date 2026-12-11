"""路径与可调数值。**阈值只有这一个出处**（`REV_YOY_MIN` / `CUT_YOY_MIN` /
`MV_YI_MAX`）。

与 `stock_review_assess` 平级的第八个模块：按财报季把全市场扫一遍，挑出
「单季营收同比 ≥ 40% 且 单季扣非同比 ≥ 40% 且 总市值 ≤ 300 亿」的票，
在看板上按季列出名单，并给每只票配一页可实时保存的读书笔记。

几件事的归属，按 `ARCHITECTURE.md` 的判断树分：

| 这件事 | 谁做 |
|---|---|
| 判定要的数字 | `stock_data_fetch.finance`（原件）+ `stock_review_assess.load`（解析口径） |
| 股票简称（ST 过滤用） | `stock_data_fetch.cninfo.market_list`（唯一联网入口） |
| 筛谁、记什么账 | 本包（`screen.py` / `store.py`） |
| 页面 | `web/`（只读 + 只写笔记） |

**本包不写 `shared.db` 一个字**：财报到原件库、命中名单到 `results.db`——
名单丢了重跑一遍就有。2026-12-12 起不再下载财报 PDF，页面也不再展示本地文件。
"""

from __future__ import annotations

import os
from pathlib import Path

from stock_data_fetch.finance import LIGHT_PERIODS

ROOT = Path(__file__).resolve().parents[1]

ENV_SHARED_DB = "STOCK_SHARED_DB"
ENV_RESULTS_DB = "STOCK_RESULTS_DB"

# ---------------------------------------------------------------- 三道门槛

REV_YOY_MIN = 40.0
"""单季营收同比门槛（%）。上游字段 `OperatingRevenueGrowRate_Q`。"""

CUT_YOY_MIN = 40.0
"""单季扣非同比门槛（%）。上游字段 `NPParentCompanyCutYOY_Q`。"""

GATE_RELATION = "and"
"""两门槛的关系：**且**（2026-12-11 由用户定）。

与 `/review` 的 `gates.gate_growth()` **同一条口径**（那边 2026-12-11 也从
「或」改成了「且」）：两页回答的是同一个问题——"这一季两条腿是不是都跑起来了"。
差别只剩池子、坐标和本包多出来的市值闸，`README.md` §一 列了那张表。
"""

MV_YI_MAX = 300.0
"""总市值上限（亿元，**含等于**）。2026-12-11 由用户定：名单只要 ≤ 300 亿的票。

**为什么放判定、不放池子准入**（与 ST / 金融不同）：池子管的是"这家公司算不算
可比"（ST 的报表口径、金融的营收含义都跟实业不是一回事），市值管的是"这一季
值不值得看"——它是一条选股线，不是资格线。而且它依赖 `price.total_mv` 那份快照，
放进池子会让"没跑过 `getextreme`"直接变成"池子是空的"。

**缺失怎么办**：没有 price 行时 `mv_yi` 是 None → 记 `mv_unknown`（不入选、也不
算"超市值"），由 CLI 单列一行计数并提示补 `getextreme`。把 None 当"≤ 300 亿"
会让名单里混进没核实过的票，那份名单就不再是"≤ 300 亿"了。
"""

PERIODS = LIGHT_PERIODS
"""每次全市场扫描要几期。与数据层 `LIGHT_PERIODS` 是同一个数，不另立一个。"""

FETCH_FAIL_FAST = 3
"""连续几批（每批约 40 只）一只都没取到，就停止本轮取数（2026-12-11 加）。

上游 `data_finance` 整段限频时，一轮全市场要 120 多批，每批还会吃 30 秒冷却——
2026-12-11 实测：29 分钟只走了 20 批、全部失败、一条数据没进库。既然这几批
已经证明"现在拿不到"，继续磨下去只会让人对着转圈等几小时；停下来、用库里
已有的财报判定，并明确告诉用户"稍后重跑会补"，比假装还在取数好。
"""

# ---------------------------------------------------------------- 股票池

EXCLUDE_ST = True
"""剔 ST / 退市整理。名称取自最新一天的 `price.name`（`stock.name` 不带 ST 前缀）。"""

EXCLUDE_FINANCIAL = True
"""剔金融。银行/保险/券商的"营业收入"与"扣非"跟实业的量价含义不可比。"""

FIN_INDUSTRIES = ("银行", "非银金融", "金融", "保险", "证券", "多元金融", "信托")
"""行业词表。库里 `industry` 是通达信口径，同一个意思有三种写法（见 `pool.py`）。"""

FIN_NAME_WORDS = ("银行", "证券", "保险", "信托", "期货", "金控", "金融")
"""名称兜底：`is_financial` 标注不全是**已核实的已知问题**（招商银行标的是 0），
所以按名称再过一遍。宁可错剔一只"XX金融"，不可漏进一家银行。"""

# ---------------------------------------------------------------- 路径


#: 库统一放在 `data/` 下（2026-12-12 从项目根移入）。
DATA_DIR = ROOT / "data"


def shared_db(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_SHARED_DB)
    return Path(env).expanduser() if env else DATA_DIR / "shared.db"


def results_db(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(ENV_RESULTS_DB)
    return Path(env).expanduser() if env else DATA_DIR / "results.db"
