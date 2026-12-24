# 架构分层：四条原则

> **这份文档是硬的。** 改任何代码之前先对一遍第 2 节的判断树，改完跑第 4 节的
> 三条验收命令。原则不是"最佳实践建议"，是当初定这个项目时就定死的边界——
> 破一次不会立刻坏，但三个月后会以"同一个数字两个来源、说不清谁新"的形式回来
> （第 5 节的三笔账全是这么欠下的）。

---

## 1. 四条原则

| # | 原则 | 一句话判据 |
|---|---|---|
| 一 | `shared.db` = **互联网上取得的原件** | 这行数据是**上游给的**，还是**我们自己算的**？ |
| 二 | `results.db` = **各模块计算/处理的结论** | 丢了能不能重算出来？能 → 结果库；不能 → 原件库 |
| 三 | **`stock_data_fetch` 是唯一的联网入口** | 这段代码里有没有 `urllib` / `http` / socket？有 → 该在数据层 |
| 四 | `web` **只读两库**，写只能写 `results.db` | 这个写操作会不会让看板变成"第二个产出方"？ |

### 原则一：`shared.db` 只放从互联网拿回来的东西

**判据**：把库删掉，这些数据能不能从上游原样再拿一次？能 → 原件库。

现在是 **20 张表**：

* 13 张由数据层建（`stock` / `kline` / `finance` / `finance_revision` / `dividend` /
  `valuation` / `quote` / `snapshot` / `scan` / `coverage` / `watermark` / `meta` /
  `annotation`）；
* 7 张由两个旁路包写（`price` / `index_price` / `market_index_day` /
  `market_index_week` / `market_index_perf` / `market_macro` / `market_temp_week`）。

> `market_temp_week` 是全市场温度（有知有行页面，周频），只给 `/trend` 叠图，
> 不参与任何判定。它同样属于「删了能从上游再拿一次」的原件，所以放原件库。

`coverage` / `watermark` / `meta` 严格说不是"上游给的"，是**取数过程的账本**
（覆盖到哪、取到几点、换过源没有）。它们放在原件库是因为它们只对原件有意义，
而且必须与原件**同事务**写入——搬到结果库就会出现"原件写成功、账本没写"的缝。

`annotation` 是人工判断（垄断性标注），不是上游数据也不是模块结论。放原件库的
理由是它**丢了补不回来**（要一只只读公告），而结果库的口径是"重跑一遍就有"。

### 原则二：`results.db` 只放模块算出来的结论

**判据**：重跑一遍就有吗？有 → 结果库。没有 → 原件库。

现在是 **15 张表**：四个工具各一张（`select_result` / `cycle_result` /
`quality_result` / `valuation_result`）+ 台账 `run` +
大势周记 `market_regime` + 全市场摘要 `price_stat` + 看板的个人排除名单 `excluded` /
反向记录 `excluded_keep`（用户手动取消 >300 亿默认排除的票）+
超级成长四张（`growth_result` 名单 / `growth_note` 笔记 / `growth_note_image`
笔记附图 / `growth_scan` 每季扫描规模台账）+
首页批次备注 `batch_note`（“这批显示的行业重点”，人工填写）+
已研究标记 `researched`（`/growth` 与 `/review` 两处共用，人工点选）。

> **历史遗留**：2026-12-15 删除 `stock_judge_top` 后，旧库里仍保留 `top_result`
> 表与对应的 `run` 行（`tool='top'`）。为保留历史数据，不删表、不迁移；
> 新代码不再创建或读取它们，新初始化的库也不会有这张表。

**绝不允许**的是"顺手复制一份原件过来"。这是最容易被说服自己的一条：
"看板要读，原件库那边连接麻烦，复制一份省事"——省的那点事，代价是
**同一份数据两个来源**，然后某天页面上的收盘价和报告里的收盘价差 3 分钱，
没人说得清哪个对。2026-12-04 删掉 `results.db.price`（30324 KB）就是这个原因，
详见第 5 节案例一。

### 原则三：`stock_data_fetch` 是唯一的联网入口

任何模块需要互联网上的数据，都必须调数据层，不许自己写 `urllib`。

理由不是"整洁"，是**同一个上游只能有一份实现**。反面教材就在第 5 节案例三：
东财的 `push2his` 接口被两个包各写了一遍（同一套 UA / 超时 / Referer / 字段序），
后来上游开始掐连接（`RemoteDisconnected`），一个包接住了、另一个没接住，
后者把连接错误原样抛给用户。这类"改一处漏一处"靠 review 是防不住的。

现在全仓 import 网络库的只有两处：

```bash
# 应该只列出 stock_data_fetch/ 与 scripts/（一次性标注脚本，见第 6 节）
grep -rn "^import urllib\|^import http\|^import requests" --include=*.py . | grep -v test
```

### 原则四：`web` 只读两库，写只能写 `results.db`

看板的职责是一件事：**把两个库里已经算好的东西画出来**。

* 读：`shared.db`（价格原件、`annotation`）+ `results.db`（所有结论），一律 `mode=ro`；
* 写：**只允许**写 `results.db`，而且只写自己的表（现在六张：`excluded`
  是人在页面上点出来的勾，`excluded_keep` 是"这只大市值票我明确不排除"的
  反向记录，`growth_note` 是人写在页面上的读财报笔记，
  `growth_note_image` 是笔记里贴的财报截图（BLOB，跟着笔记同一笔例外），
  `batch_note` 是首页每批的“行业重点”，`researched` 是“这只票研究过了”的标记——
  六张都是"不落盘就白写了"的人工内容，重跑算不出来；见第 6 节第 5 行）；
  市值 > 300 亿默认排除是渲染时现算的规则（不落库），`excluded_keep` 只记人工
  取消勾选那一步；
* **不许**写 `shared.db`：数据层的覆盖表 / 水位 / 同事务不变量一被旁人写，
  整套覆盖判定就失效了；
* **不许**在路由里写 SQL：取数逻辑在 `web/db.py`，路由只关心"页面要哪些数字"；
* **不许**让工具反过来 import `web`：依赖方向永远是 `web → 模块`。

---

## 2. 判断树：这段代码该放哪

```
这段代码在干什么？
│
├─ 发 HTTP 请求 / 解析上游返回
│     → stock_data_fetch/（个股走 hub + sources/，市场级走 market.py）
│     → 只允许一种例外：scripts/ 下的一次性脚本（第 6 节）
│
├─ 从上游数据算出某个结论（指标、档位、评分、摘要）
│     → 对应模块包内（rules.py / metrics_*.py / stat.py / review.py …）
│     → 纯计算、不连库：入参是行，出参是结论。这样才可单测
│
├─ 决定"要不要联网取、取多少、写库"
│     → 数据层的 api.py / hub.py（个股）或模块自己的 cli.py（旁路包）
│
├─ 页面要哪些数字、怎么排列
│     → web/db.py（取数）+ web/templates/（画）
│
└─ 把结论画成 HTML / 写进 results.db
      → 模块自己（output / report），看板只解压 payload、不重画
```

配套的"东西放哪"对照表。库文件本身都在 `data/`：`data/shared.db`（原件）、
`data/results.db`（派生）、`data/backup/`（库备份）；
下表沿用逻辑名：

| 东西 | 放哪 | 谁写 | 谁读 |
|---|---|---|---|
| 日K / 财报 / 分红 / 估值 | `shared.db` 13 张 | `stock_data_fetch` | 各工具、`web/db.py` 少量 |
| 全市场价格横截面 | `shared.db.price` / `index_price` | `stock_extreme_point` | `/extreme` |
| 大势四个原件 | `shared.db.market_*` | `stock_market_trend` | 大势自己的 `rules` |
| 人工垄断标注 | `shared.db.annotation` | `stock_data_fetch.annotation`（CLI）| `stock_review_assess.load` |
| 四个工具的结论 | `results.db` 四张结果表 | 各工具 | `web/db.py` |
| 超级成长名单 | `results.db.growth_result` | `stock_super_growth` | `/growth` |
| 每季扫描规模 | `results.db.growth_scan` | `stock_super_growth` | `/growth`（“全市场扫描多少只，命中多少只”） |
| 读财报的笔记 | `results.db.growth_note` | `web`（与 `excluded` 同一笔例外） | `/growth`、`/review`（挂该票最新报告期） |
| 笔记里的附图 | `results.db.growth_note_image` | `web`（同一笔例外；按文件头认类型，单张 ≤ 6 MB、一条 ≤ 12 张） | `/growth`、`/review` 的笔记抽屉 |
| 每批的行业重点 | `results.db.batch_note` | `web`（同一笔例外） | `/` |
| 已研究标记 | `results.db.researched` | `web`（同一笔例外） | `/growth`、`/review` 全表 |
| 全市场每日摘要 | `results.db.price_stat` | `stock_extreme_point`（`--sync` / `--restat` 也能补）| `/extreme` |
| 排除名单 | `results.db.excluded` | `web`（人工表）| 各工具页 |
| 手动取消默认排除 | `results.db.excluded_keep` | `web`（人工表，与 `excluded` 同一笔）| 选股 / 周期 / 质量 / 估值 / 评估 |

---

## 3. 改代码前问自己五个问题

1. **这段代码发请求了吗？** 发了 → 它必须在 `stock_data_fetch/` 里。
2. **这段代码在算还是在画？** 算 → 模块包内、纯函数、不连库；画 → `web/templates/`。
3. **我要写哪个库？** 写 `shared.db` 的只能是数据层（原件 + 账本）和两个旁路包
   （它们自己的 `market_*` / `price` 表）；`web` 只许写 `results.db` 的 `excluded` /
   `growth_note` / `growth_note_image` / `batch_note` / `researched`。
4. **我是不是在复制一份已经有的数据？** 是 → 停手。改成"从原来那个库读"，
   哪怕要多开一个连接（两个库在同一个文件系统上，多开连接的成本是微秒级）。
5. **我的模块 import 了 `web` 吗？** import 了 → 反向依赖，改掉。模块不知道
   看板的存在；看板不知道模块内部怎么算。

## 4. 改完之后跑三条

```bash
# ① 联网入口只有数据层（应该只剩 stock_data_fetch/ 与 scripts/）
grep -rn "^import urllib\|^import http\|^import requests" --include=*.py . | grep -v test

# ② 路由里没有 SQL（应该零命中）
grep -rn "SELECT \|INSERT \|UPDATE " web/app.py

# ③ 八套测试全绿（看板 / run.py / 跨模块 + 七个工具包）
python3 -m unittest discover -s tests -t .            # 看板 / run.py / 跨模块
python3 -m stock_extreme_point.tests && python3 -m stock_data_fetch.tests
python3 -m stock_kline_screen.tests
python3 -m stock_super_growth.tests                    # 超级成长（74 条，不联网）
(cd stock_cycle_elastic && python3 -m unittest discover -s tests -t .)
(cd stock_quality_screen && python3 -m unittest discover -s tests -t .)
(cd stock_valuation_screen && python3 -m unittest discover -s tests -t .)
```

---

## 5. 三笔旧账（都是破原则欠下的，别重犯）

### 案例一：`results.db.price` —— "复制一份省事"

`/extreme` 原来从 `results.db.price` 读价格，而原件在 `shared.db.price`。
于是同一天的价格在库里存了两份，`--force` 重抓只更新原件、看板还在看旧副本。
**2026-12-04 修**：删掉 `results.db.price`（30324 KB）与 `index_price`，
看板改成读两个库（价格读 shared、摘要读 results）。库从 53.6 MB 降到 26.1 MB，
`/extreme` 页面数字与库里的原件第一次对上。

判据就是原则二那句：**这是上游给的，不是我们算的**——它属于原件库。

### 案例二：`web/db.py` 里的 610 行计算 —— "页面反正要算"

财务派生（收入增速 / 毛利率 / 合同负债同比）和量能曲线（周/日换手三线）
原来写在 `web/db.py` 里，共约 610 行。症状是：同一个指标
（合同负债 / 营业收入）在 `/review` 是一个数、在 `/cycle` 是另一个数，
因为两处各写了一遍口径，改阈值时只改了一处。

**2026-12-04 修**：财务派生搬进 `stock_review_assess/load.py`（模块自己的口径），
量能曲线搬回 `stock_market_trend/series.py`（并复用 `rules.volume_lines` /
`rules.quantile` 的公开函数，删掉 133 行重复常量）。看板只拿结果。

### 案例三：两个 `source.py` —— "这个包不 import 数据层是有道理的"

`stock_market_trend` 与 `stock_extreme_point` 各自带一份 `urllib` 实现，
理由是"只有几个请求，不值得拖进 hub / router / coverage"。

这个理由**对了一半**：确实不该拖进那四样（它们按"一只票 × 一段区间"设计，
横截面套不进去），但"不 import 数据层"被顺手扩大成了"自己写 HTTP"。
结果东财 `push2his` 两个包各写一遍，`RemoteDisconnected` 只在一个包里接住。

**2026-12-04 修**：新增 `stock_data_fetch/market.py`（唯一 HTTP 层，
`index_week` / `index_day` / `index_snapshot` / `index_perf` / `bond10y` /
`below_na` / `market_snapshot` / `market_one`），两个 `source.py` 变成薄壳。
**两个包仍然不 import hub / router / coverage / throttle**——原则三管的是
"联网入口"，不是"必须用整套数据层"。

---

## 6. 允许的例外与已批准的偏离

| 例外 | 内容 | 为什么允许 | 边界 |
|---|---|---|---|
| `scripts/` 七个标注脚本 | 直连巨潮 / 东财 F10 取公告，直写 `shared.db.annotation` | 一次性工具，取的是**公告正文与 PDF**（不是行情数据），跑完即弃，不进任何主流程 | 不参与 `run.py`，不进测试，坏了不修只重跑 |
| 两个旁路包不 import hub | 只借文件路径约定 | 横截面形状与个股覆盖口径不同，也不该被 schema 版本闸连坐 | 取数仍必须走 `stock_data_fetch.market` |
| `web` 写 `excluded` / `excluded_keep` / `growth_note` / `growth_note_image` / `batch_note` / `researched` | 看板唯一的写 | 人在页面上点出来的勾、取消默认排除的判断、敲出来的笔记与附图、行业重点与研究标记，不落盘就白写了；重跑算不出来 | 只写这六张表，只走 `connect_rw()` / `growth_connect()`，一次 UPSERT / DELETE 就关；笔记键（含附图）限定 `/growth` 名单内或该票最新报告期，批次键限定正式周五批次，标记键限定 `shared.db.stock` 里存在的代码；附图只收 PNG/JPEG/GIF/WebP（按文件头判），单张 ≤ 6 MB、一条笔记 ≤ 12 张，**不写文件系统** |
| `stock_data_fetch/cninfo.py` 自己发 HTTP | 巨潮全市场简称清单（给超级成长与选股的 ST/退市过滤） | 是数据层**内部**的实现文件（不是模块自起炉灶）：行情域按代码取数，这里拿的是一份静态清单，形状不同 | 只读、不下载财报、不写库不落盘；2026-12-12 起不再有 PDF 下载 |
| `stock_data_fetch/universe.py` 放纯判断 | 金融 / ST / 退市整理的资格判断（`is_st` / `is_financial` / `reason_of`） | 同一个口径要跨 `stock_super_growth` 与 `stock_kline_screen` 共用；让一个工具包 import 另一个会把依赖方向搞反，复制一份又会漂移 | 只放**跨工具共用的资格判断**，纯函数、不连库、不发请求、不写结果；各工具自己的选股/评分规则仍留包内 |
| 超级成长只取 6 期 | `finance.market_need()` / `warm_market()` 不套 `max(periods, PERIODS)` | 判据只要最新一期那两个同比字段；43 期是 15~30 分钟 / +1 GB，6 期是 15~20 分钟 / +150 MB（`data_finance` 每批 10 只） | 按实际深度记 `cov.n=6`；`finance.pull()` / `warm()` 把 `n<=LIGHT_PERIODS` 的浅覆盖**判成不命中**，其它命令要多少期就取多少期（2026-12-12 去掉"上市 ≥3 年才深取"的闸：`list_date` 只有 profile 会写，拿它判会漏掉九成股票，见 `stock_data_fetch/README.md` §6.6） |
| `stock_review_assess` 不连库 | 由 `web/db.py` 把行传进去 | 让它可单测 | 所以它读 shared 的事交给 `load.py`（只读、打不开返回 None） |

---

## 7. 相关文档

* `README.md` —— 这套工具是什么、一条链、七个模块、往哪读
* `USAGE.md` —— 每个命令的参数与输出
* `stock_data_fetch/README.md` —— 数据层内部：表与 `results.db`、六道闸、域、覆盖口径
* `web/README.md` —— 看板路由与只读约定
* 各模块 `README.md` —— 该模块的口径、阈值、已知局限
