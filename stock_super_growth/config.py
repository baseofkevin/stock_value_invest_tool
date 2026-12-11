"""路径与可调数值。**阈值只有这一个出处**（`REV_YOY_MIN` / `CUT_YOY_MIN` /
`MV_YI_MAX`）。

与 `stock_review_assess` 平级的第八个模块：按财报季把全市场扫一遍，挑出
「单季营收同比 ≥ 40% 且 单季扣非同比 ≥ 40% 且 总市值 ≤ 300 亿」的票，把它们**当期**的原始
财报 PDF 拉回本地（上年同期默认不下，`--prior` 才下），并在看板上给每份
财报配一页可实时保存的读书笔记。

三件事的归属，按 `ARCHITECTURE.md` 的判断树分：

| 这件事 | 谁做 |
|---|---|
| 判定要的数字 | `stock_data_fetch.finance`（原件）+ `stock_review_assess.load`（解析口径） |
| 巨潮检索 / PDF 下载（HTTP） | `stock_data_fetch.cninfo`（唯一联网入口） |
| 筛谁、下哪份、放哪、记什么账 | 本包（`screen.py` / `reports.py` / `store.py`） |
| 页面 | `web/`（只读 + 只写笔记） |

**本包不写 `shared.db` 一个字**：原件（财报数字）与原件索引（`growth_report` 里的
URL / 公告号）都归数据层；本包只把"这一季筛出了谁、这些 PDF 落在磁盘哪里"写进
`results.db`——那些丢了重跑一遍就有。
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

# ---------------------------------------------------------------- PDF

REPORT_DIR = "data/reports"
"""PDF 落地根目录（仓库内，已进 `.gitignore`）。原件在磁盘，索引在 `results.db`。"""

DOWNLOAD_PRIOR = False
"""命中一季，除了当期主报告，是否顺手下**上年同期**那份。

默认**不**下（2026-12-12 起，按使用反馈改）：同比两个数上游已经算好、就在当期
那一行里，随手翻基期原文的需求远小于"一季多下几百份、名单和磁盘都翻倍"的代价。
要读基期时单独加 `--prior`，或点开当期 PDF 的"上年同期"数字对照。
年报基期另有开关（`DOWNLOAD_PRIOR_ANNUAL`），默认同样关。
"""

DOWNLOAD_PRIOR_ANNUAL = False
"""年报季要不要连上年年报一起下。默认**不**：一份几 MB，几百只就是几个 GB，
而年报同比在正文里本来就有一张三年对照表。"""

PDF_PAUSE = 0.35
"""两份 PDF 之间的间隔（秒）。巨潮没有公开的限频，但一季几百份连着拖并不礼貌；
0.35 秒 × 400 份 ≈ 2~3 分钟，比被掐断后重试便宜。"""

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


def report_root(explicit: str | Path | None = None) -> Path:
    """PDF 根目录。`STOCK_REPORT_DIR` 是给"拿副本调试 / 放外置盘"用的。"""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get("STOCK_REPORT_DIR")
    return Path(env).expanduser() if env else ROOT / REPORT_DIR
