"""路径与可调数值。**阈值只有这一个出处**（`REV_YOY_MIN` / `CUT_YOY_MIN` /
`MV_YI_MAX`）。

与 `stock_review_assess` 平级的第八个模块：按财报季把全市场扫一遍，挑出
「单季营收同比 ≥ 40% 且 单季扣非同比 ≥ 40%、总市值 ≤ 300 亿、上市满 5 年」的票，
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
from stock_data_fetch import universe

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

MIN_LISTED_YEARS = 5.0
"""上市年限门槛（年，**含等于**）。2026-12-24 由用户定：上市满 5 年。

按**报告期末**算，不看今天是几号：同一季重跑时结果不随运行日期漂移。基准日
= 报告期末 − `int(N × 365.25)` 天；`list_date <= 基准日` 才算满，边界口径与
`stock_kline_screen` 曾经使用的 `NEW_STOCK_YEARS` 一致（该模块的次新线已删除）。

缺失怎么办：`stock.list_date` 缺失 → `listing_unknown`（不入选），和市值缺数
一样单列，不并入「不过」。CLI 在腾讯源（auto / westock）下会先对这些候选
取一次 `profile` 补上市日；`eastmoney` / `none` 不碰腾讯，补不到就留未核实。
"""

PERIODS = LIGHT_PERIODS
"""每次全市场扫描要几期。与数据层 `LIGHT_PERIODS` 是同一个数，不另立一个。"""

FETCH_FAIL_FAST = 8
"""连续几批（每批 10 只）**连不上/未给数**就停止本轮取数。

2026-12-11 定为 3，2026-12-12 改成 8。改的原因是那天两轮实测：18:12 那轮跑到第
40 只、10:38 那轮跑到第 74 只就以"连续 3 批一只都没取到"停了，而日志里每一批失败的
原话都是 `msg=服务限频`——**上游是活的，只是这一分钟不给**。把"限频"和"连不上"
混在同一把刀下，等于自己把扫描掐死在 2 分半钟。

现在两道闸分开：本参数只管"连不上 / 鉴权失败 / 接口变了"，限频走
`FETCH_RATE_FAIL_FAST`。8 批也够——真断了的话，每批还要吃 30 秒冷却，8 批 ≈ 4 分钟
足以确认，不必陪着磨几小时。
"""

FETCH_RATE_FAIL_FAST = 24
"""连续几批**被上游限频**才停（2026-12-12 加）。

比 `FETCH_FAIL_FAST` 宽松得多，因为限频的正确处置是"放慢然后接着跑"，不是"放弃"。
24 批 × 每批约 30 秒冷却 ≈ 12 分钟——连这么久都还在限频，说明这个时段的配额确实
用完了，停下来让人稍后重跑，比继续烧配额合理。
"""

FETCH_PACE_S = float(os.environ.get("STOCKHUB_GROWTH_PACE") or 6.0)
"""两次批量取数之间至少隔几秒（2026-12-12 加，**实测值**）。

`data_finance` 的配额是**按分钟**给的，看不出令牌桶的消耗（6 期 × 3 表 = 18 行，
只占 12000 行桶的 0.09%），所以数据层的 `throttle` 管不住它。实测（同一令牌、同一批票）：

    1 秒/次 连发  → 第 8 次请求就 `服务限频`（前 7 次正常）
    6 秒/次 × 5 只 → 20 只全成功，0 次限频

按 6 秒 × 377 批算，全市场一轮 ≈ 38 分钟——慢，但**能跑完**；1 秒/次跑 2 分半就熔断，
看起来快、实际一只也没多拿。可以用环境变量临时压：

    STOCKHUB_GROWTH_PACE=2 python -m stock_super_growth

（配速的代价是"配额恢复得快时白等"，收益是"不会把整轮跑死"。要改就整轮改，
别指望靠重试救回来。）
"""

# ---------------------------------------------------------------- 备用源（东财）

FIN_SOURCE = (os.environ.get("STOCKHUB_GROWTH_SOURCE") or "auto").strip().lower()
"""取财报用哪个源：`auto` / `westock` / `eastmoney` / `none`（2026-12-12 加）。

| 值 | 行为 |
|---|---|
| `auto` | 先走数据层（腾讯自选股），本轮仍缺的票再问东财补齐 |
| `westock` | 只走数据层；东财一行代码都不调（排查"是不是数据层的问题"时用） |
| `eastmoney` | 完全不碰腾讯，只用东财（令牌过期、限频封顶时的逃生出口） |
| `none` | 不联网，只读库里已有的（= `--skip-fetch`） |

为什么需要它：`data_finance` 是本模块**唯一的必需上游**，而它的配额按分钟算、
一天里有一段时间是拿不到的（实测第 8 次请求即限频）。没有备源时，"限频"直接
等于"这一季名单只能覆盖库里已有的 1800 只"。
"""

BACKUP_BATCH = 8
"""东财一次**最多**问几只（2026-12-12 实测）。

`filter=(SECUCODE in (...))` 一次带 8 只曾稳定成功，10 只起回 `服务器繁忙`（软限频）。
但"能带几只"会随配额窗口变：同一分钟里实测 4 只回 32 行、8 只就繁忙。所以这个数是
**起点上限**，不是固定批长——`backup.fetch()` 在忙时会自动减半（8→4→2→1），
成功后逐次 +1 涨回来。调大它只在"配额充足时少发几次请求"上有意义，调大不会更快。
"""

BACKUP_PACE_S = float(os.environ.get("STOCKHUB_GROWTH_BACKUP_PACE") or 1.6)
"""东财批间间隔（秒）。1.6 秒 = 约 37 次/分钟，实测稳定；614 次 ≈ 16 分钟。"""

BACKUP_TRIES = 3
"""单批遇到 `服务器繁忙` 时的重发次数（含第一次）。东财的这个忙是瞬态的，换一会儿就回。"""

# ---------------------------------------------------------------- 股票池

EXCLUDE_ST = True
"""剔 ST / 退市整理。名称取自最新一天的 `price.name`（`stock.name` 不带 ST 前缀）。"""

EXCLUDE_FINANCIAL = True
"""剔金融。银行/保险/券商的"营业收入"与"扣非"跟实业的量价含义不可比。"""

EXCLUDE_INDUSTRIES = universe.EXCLUDE_INDUSTRIES
"""按行业排除。与 `stock_kline_screen` 共用 `universe.EXCLUDE_INDUSTRIES`，
名单只在数据层维护一份，避免两个模块的候选池漂移。"""

# 判定词表与三路取并集的实现放在 `stock_data_fetch/universe.py`（2026-12-13 起
# 与 `stock_kline_screen` 的候选池共用），这里只留开关，避免第二份口径。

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
