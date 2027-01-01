# web — results.db 的本地看板（Flask + Chart.js）

把 `results.db` 渲染成一组页面：批次总览、四个工具的结论页、综合评估、超级成长、
冷热极点、A股大势历史、个股合并页。**只读**——工具照旧把结果写进去，刷新页面即最新；
唯一的写是**人在页面上产生的**东西：`excluded`（已读名单）与 `excluded_keep`
（手动取消默认已读的记录）、`growth_note`（读财报的笔记）、`growth_note_image`
（笔记里贴的财报截图，BLOB）、`batch_note`（每批的行业重点）与 `researched`
（已研究标记），都不落盘就白写了。

```bash
./run.py runweb                  # 常用入口；默认 127.0.0.1:5000 + debug
./run.py runweb --port 8000
./run.py runweb --no-debug       # 关掉调试模式（不自动重载）
python3 -m web                # 等价（不经过 run.py）
python3 -m web --db /tmp/copy.db   # 指到另一份结果库（run.py 没这个参数）
```

启动后打印一行 `看板：http://127.0.0.1:5000   结果库 <path>`，`Ctrl-C` 退出。
需要先装 Flask（不是标准库）：`python3 -m pip install flask`；没装时 `run.py runweb`
会打印这一行并以 **2** 退出，不是抛 traceback。

## 为什么是服务端渲染

数据量是"几十只票"，一次查询 2ms。为了这点数据引一个前端框架、再写一套
fetch / loading / empty 状态，除了把 `db.py` 的 SQL 搬到浏览器端，什么也没换来。
Jinja 直接吐 HTML，Chart.js 只负责画那几张图（`static/chart.umd.min.js`，本地文件，
不依赖 CDN）。

## 只读约定

`web/db.py` 里所有连接都是 `file:...?mode=ro`：

- 网站不该成为第二个写库的进程：`results.db` 是 WAL 模式，工具在写、页面在读，
  很容易踩到 `database is locked`。只读连接不加写锁，也不会顺手把 `-wal`
  checkpoint 掉。
- **schema 升级也不在这里做**：老库缺 `run.kind` 列时 `_kind_expr()` 退化成
  常量 `'batch'`，页面照常开，升级交给下一次跑工具（`stock_data_fetch/results.py`
  的 `_migrate`）。
- `tests/test_web.py` 里有 `TestReadOnly` 专门守着这条（2 项）。

**例外只有五处入口：`/exclude`、`/growth/note`（含附图 `/growth/note/image`）、
`/batch/note` 与 `/researched`。** 都是"不落地就没了"的人工内容，重跑工具算不出来
（`/exclude` 会写 `excluded` / `excluded_keep` 两张表，见下）：

1. **`/exclude`**：选股页的「已读」要把票记下来，`results.db` 里有 `excluded`
   （`symbol` 主键 + `name` + `created_at`）和它的反向记录 `excluded_keep`
   （用户手动取消默认已读的票，同结构）：

- 写只走 `connect_rw()`：一次 UPSERT / DELETE，写完立刻关。WAL 下写不挡读，
  工具那边该写还写。
- 四张 `*_result` 表、`run`、`price` 一行都不碰；`summary()` / `counts()`
  也不看这张表——排队/统计口径保持"工具算出多少只就是多少只"。
- 表不存在（老库、从没排过）时读的一侧按空处理，页面照常开；
  建表发生在第一次点「已读」的时候。
- **市值 > 300 亿的票默认按已读处理**（阈值复用评估包 `BUY_MCAP_MAX`）：
  选股页默认勾上「已读」，周期 / 质量 / 估值 / 评估里也同样灰显 + 两道白线。用户手动
  取消勾选时，票会记进 `excluded_keep`——刷新、换浏览器都保持"未读"；
  再次勾上则删掉这条记录。

2. **`/growth/note`**（2026-12-11 加）：读财报的笔记。**SQL 不在 `db.py`，
  在 `stock_super_growth/store.py`**——这张表连同 `growth_result`
   都是那个包建的，`db.py` 只把 `growth_save_note()` 五行的薄壳（
   `growth_connect()` / `growth_seasons()` / `growth_rows()` …）透传过去。

- 写只走 `growth_connect()`（同一个 `connect_rw()` 路径），一次 UPSERT 立刻关。
- 只写 `growth_note` 一张（附图是另一张 `growth_note_image`，见下面第 5 条）；
  `growth_result` 由 `getfinancial` 独占。
- 可写的 `(period, symbol)` 有两类：`/growth` 名单内（`growth_has_row()`），
  或**该票在 `shared.db.finance` 里的最新报告期**（`/review` 的笔记列就这么挂，
  见下面 `/review` 一节）。其余一律 404，不让页面变成"任意键值都能写"的入口；
  正文上限 20 万字符，超了 413。
- 为什么笔记不进 `shared.db`：那是数据层的地盘（原则四），所以按用户 2026-12-11
  的取舍放结果库，`ARCHITECTURE.md` §6 记了这笔账。

3. **`/batch/note`**（2026-12-12 加）：首页批次表的「这批显示的行业重点」。
   `results.db` 里多一张 `batch_note`（`target_date` 主键 + `body` + `updated_at`），
   DDL 与读写都在 `db.py`（和 `excluded` 一样是看板自己的人工作表）。
   - 写只走 `connect_rw()`，一次 UPSERT 立刻关；空正文直接删行（等于清空）。
   - `target_date` 必须还查得到且是正式批次（`db.batch_exists()`），否则 404——
     不给任意键值留入口；正文上限 5000 字符，超了 413。
   - 首页读取时一张表一次取完（`db.batch_notes()`），没有额外查询。

4. **`/researched`**（2026-12-12 加）：`/growth` 与 `/review` 全表的「研究」标记。
   `results.db` 里多一张 `researched`（`symbol` 主键 + `name` + `created_at`），
   按**股票**记、不按财报季/批次记——"研究过了"是这只票的状态，换一季、换一批
   都该还在。正反向都走同一个 POST：`on=0` 走 DELETE（取消标记）。
   - 写只走 `connect_rw()`，一次 UPSERT / DELETE 立刻关。
   - `symbol` 必须是 `shared.db.stock` 里存在的代码（库/表不在时不拦），
     否则 404；不给任意键值留入口。
   - 两页读取时 `db.researched()` 一次取完整张表，再按行挂布尔值。

5. **`/growth/note/image`**（2026-12-13 加）：读财报笔记的**附图**。
   `results.db` 里多一张 `growth_note_image`（`id` 自增 + `period` + `symbol`
   + `name` + `mime` + `bytes` + `data` BLOB + `created_at`），DDL 与读写都在
   `stock_super_growth/store.py`，`db.py` 只做薄壳。
   - 三条路由：`POST /growth/note/image`（multipart：`period` / `symbol` / `image`
     一个文件）、`GET /growth/note/image/<id>`（吐二进制）、
     `POST /growth/note/image/<id>/delete`。
   - 三道闸与正文共用：报告期 / 代码写法、`_note_target_exists()`（名单内或该票
     最新报告期）；图片本身再判文件头（只收 PNG / JPEG / GIF / WebP，**不收 SVG**，
     不信任客户端 `Content-Type`）、单张 ≤ 6 MB（413）、一条笔记 ≤ 12 张（400）。
   - 图存 **BLOB、不落 `data/` 文件**：这样"web 只写 `results.db`"（原则四）不用
     开新口子，备份结果库时笔记和图一起走。出图带入库时认出来的 `Content-Type` +
     `X-Content-Type-Options: nosniff`，浏览器不会把上传的文件当 HTML/JS 执行。
   - 附图按 id 缓存（内容不变，删掉不复用 id）；列表徽标上的「N 图」来自
     `store.rows()` / `note_meta()` 的批量计数，正文和图都只在抽屉打开时按需取。

## 页面地图（25 条路由）

| 路由 | 页面 | 数据来源 | 备注 |
|---|---|---|---|
| `/` | **首页** | `run` + 四张结果表 + `market_regime` + `shared.db.market_temp_week` | 全流程总览 + 每周五那批票四步齐不齐 + 顶部 A股大势横幅（三路 + 温度共四张卡） |
| `/batches` | — | — | `redirect` 到 `/`（保留只为旧书签） |
| `/select` | 选股 | `select_result` + `select_watch_result` | 名单 + 行业分布 + 市值分布（名称可点进 `/stock/<代码>`）；名称后有「已读」开关（**市值 > 300 亿默认勾上**）；MA120 只做标签，扩展观察池单独列在页面下方 |
| `/exclude` | — | 写 `results.db` 的 `excluded` / `excluded_keep` | 标记 / 取消一只票的已读（`?symbol=&on=1&back=`）；JSON 或 302 回原页 |
| `/batch/note` | — | 写/读 `results.db.batch_note` | 首页批次表「这批显示的行业重点」：POST `{date, body}` 保存；非正式周五批次 404、超 5000 字符 413、`no-store` |
| `/batch/<date>/stocks.csv` | — | 读 `results.db.select_result` | 下载该批次选股主名单（代码 + 名称）的 CSV；UTF-8 BOM、`attachment`、`no-store`；日期格式不对或该批没有选股记录 404；不含扩展观察池 |
| `/researched` | — | 写/读 `results.db.researched` | `/growth` 与 `/review` 全表的「研究」标记：POST `{symbol, on}`；`on=0` 取消；代码不在 `shared.db.stock` 时 404 |
| `/mvcap` | — | cookie `mv_cap` | 市值区间开关（`?on=1&lo=100&hi=200&back=`）；**跨模块生效**，默认上限 300 亿 |
| `/cycle` | 周期 | `cycle_result` + `shared.db.finance` | 三个判断的分布 + 毛利率波动 × 弹性散点；额外挂合同负债限定语 |
| `/quality` | 质量 | `quality_result` | Q 分布 + 纯质量结论分布 |
| `/valuation` | 估值 | `valuation_result` | V 分档分布（点柱子按档筛明细）+ 结论分布 |
| `/review` | 评估 | `db.merged()`（单只/CSV 时 `db.merged_symbols()`）+ `shared.db` 的 `annotation` / `finance` | **不查新表**，全在 `stock_review_assess.build()` 里现算；「提示」列的订单那条复用 `finance` 里的合同负债 |
| `/extreme` | 冷热极点 | `shared.db` 的 `price` / `index_price` + `results.db.price_stat` | 按日横截面 + 每日摘要，独立的下拉（不共用批次选择器） |
| `/growth` | 超级成长 | `results.db.growth_seasons()` | 无数据时渲空状态（带 `getfinancial` 命令块）；有数据**直接在 /growth 渲染最新季**（不再 302）；门槛写明两条同比 ≥40%、市值 ≤300 亿、上市满 5 年（`growth_config` 同源）；页头写明四季的**开始日**（最早可执行 `getfinancial`，`start` 过滤器）与**披露截止日**（`deadline`），并显示本季**已标记「已研究」**的只数；同时注明 4 月年报与一季报窗口重叠、不传 `--period` 时两季一起更新；并给出默认 `./run.py getfinancial` 与显式 `./run.py getfinancial --period 2026Q4` 的执行说明（显式指定只更新那一季）；命中名单上方并排两张柱图：命中只数（`growth_industry_counts()`）、已写笔记只数（`growth_note_industry_counts()`，只列有笔记的行业）；点柱子筛选下方名单、再点或「显示全部」恢复（点笔记柱只留该行业已写笔记的股票）；名单新增**公司上市时间**列（显示上市年限，缺日期为「—」）；股票名在评估历史里出现过时链到 `/review?date=&symbol=#review-all-table` 并定位 |
| `/growth/<period>` | 同上 | `growth_result` + `growth_note` + `growth_note_image`（只数张数）+ `growth_scan` | 报告期（`2026-09-30`）；不是表里的季就 404，不静默退回最新 |
| `/growth/note` | — | 写/读 `results.db.growth_note` | `?period=&symbol=` GET 取正文**和附图列表**；POST 存正文；`/growth` 名单内或**该票最新报告期**（`/review` 那列）才可写，其余 404、超 20 万字符 413、`no-store` |
| `/growth/note/image` | — | 写 `results.db.growth_note_image` | multipart `period` / `symbol` / `image`；只收 PNG/JPEG/GIF/WebP、单张 ≤ 6 MB（413）、每条 ≤ 12 张（400），键的闸与正文共用 |
| `/growth/note/image/<id>` | — | 读 `results.db.growth_note_image.data` | 吐二进制；`Content-Type` 用入库时认出来的 mime + `nosniff`，长缓存 |
| `/growth/note/image/<id>/delete` | — | 删 `results.db.growth_note_image` 一行 | POST；没有这张图 404 |
| `/trend` | A股大势 | `results.db.market_regime` + `shared.db.market_index_week` / `market_index_day` / `market_temp_week` | 全量历史表 + 量能曲线（周/日两个视图，各自可翻历史区间）+ 周视图叠加全市场温度/万得全A |
| `/trend/week.json` | 同上 | `shared.db.market_index_week` / `market_temp_week` | 周视图翻页/换跨度/跳日期时按需取的一段（JSON，含同窗口的 `temperature`） |
| `/trend/day.json` | 同上 | `shared.db.market_index_day` | 日视图翻页/换跨度/跳日期时按需取的一段（JSON） |
| `/stock/<code>` | 个股 | 四张结果表（按 `db.ORDER`） | 四边结论并排、标签切换；`?focus=` 决定打开时停在哪一页 |
| `/stock/<code>/report/<tool>` | 原版单股报告 | `payload.report_src`（**实时渲染**），旧行退回 `payload.report_html` | 每次请求用工具自己的渲染器现画；`?run=` 指定哪一次；响应头 `X-Report-Rendered: live|snapshot` |
| `/dataflow` | 代码流程 | 仓库根目录的 `dataflow.html` | 图由 `scripts/gen_dataflow.py` 生成；**只读根目录那一份**，不往 `static/` 存副本（副本最容易忘记更新） |
| `/dataflow` | 代码执行流程 | 仓库根的 `dataflow.html` | 同上，补另一个配色的浮标 |

导航（`nav`，9 项，写在 `context_processor` 里）：
首页 / 选股 / 弹性 / 质量 / 估值 / 评估 / A股大势 / **超级成长** / 冷热极点。

`/batches` 与 `/dataflow` **不在**导航里：前者只是旧首页地址的跳转，后者是"给自己看的流程图"。
高亮判据是 `request.path == href` 或 `request.path.startswith(href)`
（`/stock/...` 不会点亮任何一项，符合预期）。

## 两种"时间"要分开看

| | 字段 | 含义 |
|---|---|---|
| **批次** | `run.target_date` | 那个周五。四个工具同一天的结果是一批，页面上永远整批看，**不把周三单跑的一只票掺进周五的统计** |
| **运行** | `run.started_at` + `run.id` | 实际跑的时刻。同一只票可能被跑过很多次 |

个股页**只取 `run.id` 最大的那一次**（`db.symbol_row()`）。周三单只重算过，就不该
再显示周五那批的旧数。早期有一版把历次记录排成时间线，2026-11-15 去掉了：一只票
几十条，看完仍然不知道该信哪条。

`run.kind` 有三个值：`batch`（`KIND_LABEL` → "批量"）/ `single`（"单只"）/
`csv`（"CSV 批量"）。批次列表只统计 `kind='batch'`，单只与 CSV 的结论不混进
周五那一批。老库（schema v1）没有这一列时按 `batch` 算。

**单只 / CSV 在哪选**（2026-12-12 加）：顶部「批次」下拉条里，周五批次后面多了一个
`optgroup`「单只 / CSV（不在批次里）」，选项文字带「单只」/「CSV 批量」标识和股票名。

- 四个工具页用 `db.recent_singles(conn, tool)`：只看本工具，同一份名单只留最新一次；
- `/review` 用 `db.recent_runs(conn)`：**跨四个工具**合并，因为评估页本来就是四格并排；
- 选项的 `value` 是 `run:<id>`；`_pick()` 认这个前缀，等同于 `?run=<id>`，
  所以不写 JS、`noscript` 的提交按钮也能用；
- 选中后 `scope()` 精确到那一次运行，`cur_date` 变成它的 `target_date`，
  但批次统计（首页四张卡、`/`）**一点不动**；
- `/review` 选中单只 / CSV 时走 `db.merged_symbols()`：把那次运行的代码列出来，
  四个工具各取**这只票最近一次**结果补齐（与 `/stock/<代码>` 同一份数），
  所以只跑过 quality 的票，评估页里 V / 周期 / 选股几格照样有值（有就显示、没有就 `—`）；
- 没有这个入口时，`--stock` / `--csv` 跑完在页面上**一只都看不到**：批次表按
  `target_date` 的周五 + `kind='batch'` 取数，而它们的 `target_date` 是运行当天、
  `kind` 也不是 `batch`，永远选不中（数据其实已经进库，只剩 `/stock/<代码>` 和
  手敲 `?run=<id>` 两条路）。

### 正式批次 = 基准日是该周最后一个交易日

批次表（`db.batches()`）和"最新批次"（`db.batch_date()`）都只认 `target_date`
落在**该周最后一个交易日**的行——通常就是周五；周五休市（元旦/国庆等）时
是周四或周三：

- 判的是**基准日**，不是 `started_at`。周五当天没跑、下周二用
  `./run.py all --date 2026-11-27` 补跑，`target_date` 还是那个周五 → 正式批次，
  照常列、照常留。周六补跑同理。
- 周中（周五仍然开市时）跑出来的批量是**测试批次**（调参、验数据），首页不列，
  也不当默认批次——否则首页列 11-27，点进选股页却停在 12-03 那个试跑。
- `stock_data_fetch.results.prune_test_batches()` 负责删：只删 `kind='batch'`
  且基准日非正式交易日的行，四张 `*_result` 跟着 `on delete cascade` 走；单只运行
  （`kind='single'`）不碰。
- 执行时机在 `run.py cmd_web()`：**启动时**扫一次（兜底上次被 kill -9 的残留）、
  **退出时**（Ctrl-C / SIGTERM / 正常返回）再扫一次。
- **保护窗**：基准日距今 14 天内的批次一律不删（`PRUNE_KEEP_DAYS`）。节假日
  休市（如元旦）、交易日历过期/读不到时，刚跑的那批可能一时判不成"正式
  批次"；这条兜底保证最新数据不会被误删，两周内的试跑留到下一轮再清。
- 判"本周最后交易日"用的是 `state/trading_calendar.json`；日历读不到时退回
  只认周五（数据层的 `OFFICIAL_WEEKDAY`）。

## 通用查询参数

四个工具页（`/select` `/cycle` `/quality` `/valuation`）和 `/review` 共用 `_pick()`：

| 参数 | 含义 |
|---|---|
| `?date=YYYY-MM-DD` | 看**指定批次**。那天没跑过工具时结果为空、页面照常开（`_bar` 上写"基准日 <该日期>"），不会 500 |
| `?run=<id>` | 看**那一次运行**；`date` 没给时用它的 `target_date` 补上 |
| `?latest=1` | 回到最新批次，并**忘掉**记住的那一批（清 cookie） |
| 两者都不给 | 停在最新批次 |

`/review` 另认 **`?symbol=sh600519`**：只在当前 `date` 的全表里真有这只票时，
把它对应的行定位并高亮（`focus_symbol` → `stock-jump.js`）；没有这只票就忽略，
不硬滚到一个不存在的位置。`/growth` 的股票名就带这个参数过来。

**批次是跟着人走的**：`?date=` / `?run=` 定下来的基准日会写进 cookie
（`batch_date`，一年期），导航链接因此不用带任何参数——在选股页切到 11-20，
点「周期」「质量」「估值」「评估」过去还是 11-20。实现见 `_pick()`
+ `_remembered_date()` + `after_request` 的 `remember_batch()`。

两条自我约束：

- **只看最新时不写 cookie**。否则新一批跑出来以后还钉在上一个周五上，
  首页永远看不到新数据——这比"不记住"更难发现。所以"跟随"只在人主动
  挑过批次之后成立，`_bar` 上那条「回到最新批次」就是出口。
- **cookie 里的日期要在 `run` 表里还查得到**（`db.batch_exists()`，且必须是
  周五批次）。看板每次启停都会清试跑批次，手敲的日期也可能已经没了；
  拿一个查不到数据的日期去渲染，页面会空得像坏了，所以对不上就退回最新。

`/stock/<code>` 另有 `?focus=quality|valuation|cycle`（不在 `TAB_TOOLS` 里就当没给），
`/stock/<code>/report/<tool>` 有 `?run=`，`/extreme` 和 `/trend` 有自己的一套
（见下两节）。

参数脏了（`?date=abc`、`?run=xyz`）不会 500：`_iso_or_none()` / `int()` 的
`try/except` 一律当"没给"处理。

### 市值区间开关（`/mvcap`，同样跨页）

首页那条「只看市值区间」不是 URL 参数，而是**存在 cookie `mv_cap` 里**：
开了它，`/select` `/cycle` `/quality` `/valuation` `/review` 一起只留区间内的票。
用 URL 参数会跟着换页丢掉，而这是一个"我想一直只看小盘"的开关。

- `?on=1&lo=100&hi=200` 只看 100–200 亿；`lo` 留空只限上限、`hi` 留空只限下限；
  两个都留空走默认上限 `MV_CAP_DEFAULT = 300` 亿；不带 `on` 就是关闭（删 cookie）。
- 临时看别的档位不必开关：任何页面加 `?min_mv=&max_mv=` 直接覆盖 cookie。
- 市值来源两处：选股结果自带 `market_cap_yi`；其余三张表没有这个字段，
  由 `db.market_caps()` 从 `shared.db.price` 最新一天补（`_caps_for()`）。
- 被过滤掉的票不是消失，是**藏起来**：页面照常给出隐藏只数，清掉开关即恢复全量。

## 各页要点

### `/`（首页；旧 `/batches` 302 到 `/`）

三块：

1. **A股大势横幅** — `db.regime(conn)` 默认 `limit=8`，摆最近 8 周的三路状态；
   卡片是**四张并排**（趋势 / 赔率 / 情绪 / 温度）。第四张是 2026-12-12 加的
   `series.latest_temperature()`：读 `shared.db.market_temp_week` 最近一期
   **非空**度数（上游首行无温度，不能直接取最后一行），按 30 / 70 标
   低估 / 中估 / 高估。它**只作背景、不进三路判定**，所以卡里写明「不参与
   三路判定」；表不存在时这张卡不出现，不报错。趋势卡的标题后面也挂了
   同一期的 **万得全A** 收盘（青字，来源同上），因为它和沪深300 是同窗口的
   另一条价格线；取不到就只显示「趋势 · 沪深300 周线」。
   右上角主词是**基准日**（= 你跑的那天），`数据截至` 降为副行——它取三路里最旧
   的一天，常年比基准日早一到几天（乐咕晚一天 + 周换手要等本周收盘）。把 `数据截至`
   当主词，会让人看着「跑在 11-23、数据截至 11-20」以为面板停在上一行；
2. **批次卡片列表** — `db.batches(conn, limit=52)`，每个基准日一条，显示
   四步各自的 `n_ok/n_skip/n_fail`、缺哪几步（`missing` + `miss` 里的补跑命令）
   与最后一列 **「这批显示的行业重点」**（人工填写，`batch_note` 按基准日存；
   文本框失焦或点「保存」时落到 `results.db`，刷新页面还在）。
   每个格子写"成功 `n_ok` 只"，后面按需追加"跳过 `n_skip` 只""失败 `n_fail` 只"——
   **跳过不是失败**：那是工具主动不处理（如本地财报不足 3 期），
   记在 `run.n_skip`（schema v3）里，别再把它算进 `n_fail`；
   **只列正式批次**（见上一节），试跑批次由 `run.py` 在看板启停时清掉；
   每个批次还多一列 **「全市场扫描」**（`b.scan_n`，取自该批选股的
   `select_result.pool_size`）——它回答“全市场有价股票剔掉金融/ST/退市后，
  扫了多少只才选出这些”，与本批名单的 `n_ok` 不是一个数；缺选股记录时显示 `—`；
   **「名单 CSV」**列给一个「下载 CSV」按钮，下载这一批选股主名单的
   代码 + 名称（走 `/batch/<date>/stocks.csv`）；没选股记录的批次显示 `—`；
   2026-12-13 前的老批次这个数是**未剔金融/ST**的旧口径，不能和新批次直接比；
   原来的「完整度」「本批运行」两列 2026-12-12 删除——`n_tools/4` 与 `runs`
   仍在接口里，只是不再占表格两列；
3. **汇总 / 计数** — `db.summary()` / `db.counts()`。

横幅下面「近 8 周怎么变的」是**七列**：基准日 / 沪深300（状态 + 收盘）/
万得全A / ERP 分位 / 破净分位 / 温度 / 量能；`/trend` 的「全部记录」同口径，
另外保留数据截至、PE、10Y 国债、计算于。万得全A 与温度按**基准日**精确查
`shared.db.market_temp_week`（`series.temperature_map()`）：周内补跑的那几行
查不到就显示「—」，不拿邻近周顶替。温度格按温带染字色（绿 / 黄 / 红），
只染字、不加底色。

缺步的提示会区分"能补跑"和"周日/节假日不用补"：`_is_trading_day()` 先读交易日历
（`state/trading_calendar.json`，可用 `STOCKHUB_CALENDAR` 指到别处），读不到就退回
按周一至周五判断。补跑命令由 `_tool_command()` 生成，是 `./run.py <tool> --date <day>`。

### `/trend`（A股大势历史）

- `db.regime(conn, limit=None, start=, end=)`：`limit=None` = 不截断；
  `start` / `end` 是**闭区间**、按**基准日**过滤（不是 `data_asof`）——
  所以筛选结果不会因为中证晚一天而改变，那一天的判断仍然属于跑它的那个周五。
- 两个参数反着给（`start > end`）会自动交换，不报错。
- 页面顶部的卡片**永远展示最新一周**，不受筛选影响；筛选只作用于下面那张历史表。
- 量能曲线来自 `db.turnover_series()`：**这是唯一读 `shared.db` 画图的地方**
  （`market_regime` 一次运行一行，凑不出 260 根周线）。
  同一块面板上还有 `db.day_series()` 画的**日线视图**，读 `shared.db.market_index_day`。
  两个函数返回**同一种形状**（点列 + 三条 `*_series` + `dry/low/high/heavy_line`），
  所以 `trend.html` 里只有一套绘图代码，切换只是换个视图对象重画一遍。

**周/日是两个口径，不是粗细两个版本。** 日换手率按日累计，一周的量约等于五天之和，
所以同一个"近一年中位数"在两边差约 5 倍：周是 52 周 / 地量 1.0% / 取整 0.1%，
日是 252 交易日 / 地量 0.2% / 取整 0.01%。这两个数**不能互换**，也不能共用一个 Y 轴。

日线视图**不参与档位判定**：表格里的"量能"仍由 `stock_market_trend.rules.sentiment()`
按周线判。页面上写明这一点（`VIEWS.day.note`），否则会出现"图上放量、表里平稳"的错觉。
`market_index_day` 不存在时 `day_series()` 返回 `available=False`，"日"按钮置灰并
提示补跑命令，而不是画一张空图。

**两个视图各有一条区间浏览器。** 周线从 2015-03 起 600 多根，默认只画 260 根（5 年）；
日K 从 2014-07 起 3000 根，默认只画 250 根。想看更早的，两边都是同样三条路：

- `‹ 前一段 / 后一段 ›`：按当前跨度整段整段地翻，**紧邻不重叠**
  （`first - 1 天` / `latest + 1 天` 做锚点，交易日/周由 SQL 自己找）；
- 跨度：周线 `5 / 3 / 1 年` = 260 / 156 / 52 周；日线 `1 / 3 / 5 年`
  = 250 / 750 / 1250 个交易日（`DAY_MAX_N = 1300` 封顶——不是怕慢，
  是 1300 根摊在 1000px 上已经 1.3 点/像素，再密只剩一团墨）；
- 「看这周 / 这天以前」日期框：`end=那天` 往前取一整段；周线另有「回最新」。

两条工具条**各管各的**（`.span-btn` 归日线、`.wspan-btn` 归周线）：共用一套会让
日线的"1 年"和周线的"1 年"互相点亮。切到哪个视图就只出现哪一条（`syncRange()` /
`syncWeek()`），跨视图时各自记住自己翻到哪儿，不会被对方带着走。

**周视图还叠了两条只画的参考线**：全市场温度（有知有行，0–100，**没有刻度**，
用隐藏的 `y2` 铺满绘图高度，三段温带底色 0–30 / 30–70 / 70–100 因此固定在
底部 30% / 中间 40% / 顶部 30%）和万得全A（与沪深300 共用右轴，同为单位「点」）。
两者都来自 `week_payload()` 的 `temperature` 键，与量能**同一窗口、逐日对齐**，
所以翻页时不会错位；上游缺的周留 `None`（`spanGaps` 连过去），不拿最近值硬补。
日视图不画这两条——周频数据拉成日线是造假；它们也不参与任何档位判定。
四条主线（换手率、沪深300、万得全A、温度）在图上各有一个名字标签：
标签自动落在没数据点的空白处，再用细箭头指回自己的曲线，不压线、不重叠；
四条量能档位线仍只靠图例说明。

翻页分别走 `/trend/week.json` 与 `/trend/day.json?n=&start=&end=`，按需取那一段、
不整页刷新——口径与首屏是**同一个函数**，参数脏了或落在数据之外就给空壳（前端保持
当前这一屏，不把图清空），不 500。日视图每点多带一个 `rank`：相对**它自己往前
252 个交易日**的分位，不是相对所选窗口——否则跨度从 1 年切到 5 年，悬停里那句
"近 1 年 X% 分位"就跟着窗口漂成假话。

窗口的四种口子两个函数完全一致：都不给 = 最后 n 根 / 只给 `end` = 以它为末根往前 n /
只给 `start` = 以它为首根往后 n / 两个都给 = 这段全部。**滚动线一律向左多取一个窗口**
（周 52 根、日 252 根），否则窗口左端会出现"窗口不够、线偏低"的假台阶。
两处 `offset` 都写成 `max(0, len(rows) - n)`：数据不足 n 根时减法结果是负数，
`slice` 会从**左边**裁掉一截，窗口凭空少一段（2026-12-04 修的就是这个）。

#### 换手率曲线上的两处"断崖"（图上 ①②）

曲线上有两段掉得很急，图上用 ①② 红点标出、注脚写在图下面：

| 位置 | 周换手 | 该周交易日 | 日均换手 |
|---|---|---|---|
| 2025-01-24 周 | 2.23% | 5 | 0.45% |
| **2025-01-27 周** | **0.44%**（−80%） | **1**（1/28 除夕起休市） | 0.44% |
| 2026-09-04 周 | 3.03% | 5 | 0.61% |
| 2026-09-30 周 | 1.44% | 3 | 0.48% |
| **2026-10-09 周** | **1.16%**（六周 −62%） | **2**（国庆后） | 0.58% |

口径提醒：**周换手率是"该周各交易日之和"**，假期把交易日砍一半，柱子自然矮一半。
所以这两段"急速下跌"主要是**日历**，日均没跟着塌——2025-01-27 那周的日均与前一周
持平，2026-10-09 那周的日均反而从 0.48% 回升到 0.58%。这就是注脚里先写日均、
再写情绪的原因：不这么写，很容易把"少了两天"读成"资金跑了"。

情绪面（公开报道，非本库推导）：2025 年初是春节前落袋为安 + 降准降息预期落空 +
美元走强人民币破 7.3（当周沪深300 −5.17%）；2026 年 9–10 月是 AI 的定价坐标从
"能做多大"换成"何时回本"——云厂商自由现金流转负、资本开支靠举债，科技成长去泡沫、
资金切向红利。

图上不画说明框，只画 18px 的圆点：260 根周线本来就密，一个 248×80 的白框压上去
正好盖住要看的曲线（第一版就是这么做的，被当场否掉）。

### `/extreme`（冷热极点）

刻意**不共用** `_bar.html` 那个批次选择器：它的选项是"哪天跑过工具"，这里是
"哪天有全市场价格"，两者天然不同步——`price` 每个交易日都能有，而各工具一周
才跑一批。混用一个下拉会让人误以为"没跑工具的日子没行情"。

| 参数 | 默认 | 含义 |
|---|---|---|
| `?date=` | 最新有数据的那天 | 不在 `price_dates()` 里就退到最新 |
| `?q=` | 空 | 代码/名称片段搜索 |
| `?sort=` | `pct` | 排序字段，走白名单 `PRICE_SORTS`，未知值退回 `pct` |
| `?order=` | `desc` | 只有 `asc` 认，其余一律 `desc` |
| `?start=` / `?end=` | 空 | **只在 `?q=` 唯一命中时**生效：那只票历史曲线的区间 |

`?q=` 把页面切成五种形态（`db.extreme_page()` 返回的 `shape`）：

| shape | 什么时候 | 页面上是 |
|---|---|---|
| `empty` | 没有 `price` 表 / 一行都没有 | 一句"先跑 price" |
| `no_match` | 搜索没命中 | 搜索框 + "没找到" |
| `pick` | 命中多只 | 候选清单（点一只看历史） |
| `history` | 唯一命中 | 这只票的区间曲线 + 全部时点 |
| `market` | 没搜索 | 当天的全市场表（默认视图） |

排序时 `NULL` 一律排最后；PE/PB/PS 的"坏值"判定是 `IS NULL OR <= 0`（负 PE 是
亏损，绝对值没意义，`PE 升序` 时它会排最前面，看着像"最便宜的一批"其实是亏得
最狠的）。这与 `price_stat` 算中位数只取正值、`_fmt_pos()` 把负值显示成 `—`
是同一套口径。

`price_dates()` 取的是 `price`（`shared.db`）与 `price_stat`（`results.db`）两张表的
**并集**，不是"有摘要就只看摘要"——`price_stat` 可以缺天（老库、或某天只跑了取数没跑
`--restat`），而那天在 `price` 里明明有数据；只认摘要的话那些时点会从下拉里凭空消失。

> 两个表在两个库，所以 `price_dates(conn, stat_conn)` 要两个连接。2026-12-04 刚把价格
> 挪进 `shared.db` 时这里只传了一个连接，摘要列（`n_up` / `pe_median` …）就恒为空——
> 页面只用到 `n`（由 `price` 行数兜底），所以当时没有症状，属于"结构承诺了、实现没给"。
> `TestExtremePage.test_dates_union_reads_both_libraries` 守着这条。

### `/select` 的「已读」（唯一会写库的开关）

名称后面那颗小方块。勾上 → `POST /exclude` → 写 `excluded` 表 → 本页及
周期 / 质量 / 估值 / 评估都**仍然显示**这只票，只是整行灰显、并划两道白线；
取消勾选立刻恢复。**市值 > 300 亿的票默认就是勾上的**，
手动取消后写 `excluded_keep` 记住，刷新不再自动勾上。

- **五处都留着那行**：选股页的行带勾选框（唯一取消入口）；其余四处照常给出
  这只票的结论，由模板给 `<tr>` 加 `excluded` 类，CSS 负责灰显 + 两道白线。
  不再调用 `_drop_excluded()` 整行滤掉。
- **选股页的图和计数只算在册的**：行业柱、市值柱、「名单 N 只」都按未读的票重算。
  勾/取消时整页**不刷新**（`buildCharts()` 重画两张图），当前的行业 / 市值筛选
  状态原样保住——为勾一只票丢掉筛选，比多一次请求难受得多。
- **不改任何结论**：四张结果表一行不动，已读/未读都不改写工具算出的结论；
  其余四页的列表、图表与计数仍按全批计算（已读行只是灰显 + 两道白线）。
- 顶栏 `_bar.html` 的「已读 N 只」只数**本页名单里**已读的票。历史批次里
  勾过、但不在本批的票不显示在本页——它们属于别的批次，回到那一批的选股页
  就能看到灰显的行并取消。本页没有就隐藏。选股页本页不再放「去选股页取消已读」
  这个自链接（`/extreme` 除外：那是全市场价格，已读只管名单，那里一只都不藏）。
- 无 JS 也能用：`GET /exclude?symbol=sh600519&on=1&back=/select` 走 302 回原页，
  `back` 只接受站内路径（同 `/mvcap`）。

### `/review`（评估）

不查任何新表：`db.merged(conn, date)` 把四个工具的结论并成一只票一行，然后交给
`stock_review_assess.build(rows, moats, financials)` 现算。

从批次下拉条选了**单只 / CSV**（`?date=run:<id>`，见「单只 / CSV 在哪选」）时换成
`db.merged_symbols(conn, symbols)`：按那次运行的代码，四个工具各取这只票**最近一次**
结果补齐（与 `/stock/<代码>` 同一份数），所以只跑过 quality 的票，评估页里
V / 周期 / 选股几格照样有值（有就显示、没有就 `—`）；批次统计不受影响。三类外部数据里只有两项
来自 `shared.db`：

```text
垄断性  shared.db.annotation  → db.moats()
财务    shared.db.finance     → db.financials(symbols)（只取门槛要用的字段）
```

`stock_review_assess` 自己不连库（只吃字典），所以能单测、也能换数据源；
`web/review.py` 是 14 行兼容层（`from stock_review_assess.review import *` +
几个常量），留着只因为 `tests/test_web.py` 有 19 个用例写的是
`from web import review`。**新代码请直接 `from stock_review_assess import build`。**

表里有一列 **「基本面底」（在「赔率分」前面，2026-12-09 加）**：把估值页
「4、企业的基本面底」的 `verdict_tone` 翻成**确认 / 恶化 / 未确认 / —**——
`clear`（至少两项确认且没再恶化）→ 确认；`hit`（仍在恶化/异常）→ 恶化；
`watch`（方向不明）/ `unknown`（确认项不足）→ 未确认；不适用、季度不足、
老行没这块明细 → —（灰）。悬停给三组观察与逐项读数（同比、阈值、近三季轨迹）。

判据仍在估值工具，但**不再读入库时那份 `detail.fundamental_bottom`**：`/review`
用 `db.report_src()` 取出估值渲染入参，交给 `web/fb_worker.py` 按当前代码批量
重算（`report.fundamental_bottoms()`），没有 `report_src` 的老行才退回快照。
所以删观察项、改聚合规则会立刻反映到这一列，不会留下旧悬停。`review._quality()`
把整块带出来（`item["fb"]`），文案在 `tips._cell_fb()`，看板这层只翻译。

同一版把超级成长股标识的第 ③ 条「供需」**整条下线**（`GATE_KEYS` 只剩
`profit` / `growth`）：标识列只剩两个小方块、顶部只剩两张卡、规则明细里那一行也删了。

2026-12-11 两处改动：① 标识的「增速」由**或**改回**且**（营收与扣非两条都要
≥40%，与 `/growth` 名单同一条口径），判定在 `stock_review_assess/gates.py`，
规则文案在 `config.GATE_RULES`；② `/growth` 表新增「东财」列，复用全局
`quoteurl` 过滤器与 `_quote_url()`，与 `/cycle` 等页同一套地址拼法。

表里 **Q / V 两个数字格挂了悬停**（2026-12-09 加）：Q 说的是质量工具的结论
（档位、质量结论与理由、Q 分项、45 分硬地板），V 说的是估值工具的结论
（档位与口径、历史分位、六项分项与原始值、机构覆盖）。两格**各说各的**——
V 里不出现 Q、不出现 Q×V 买卖结论，与个股估值页同一个口径。文案在
`tips.review()` 的 `q` / `v` 两段里拼，取数跟着 `review._quality()` 走
（`q_conclusion` / `q_groups` / `v_parts` / `v_hist` 这些字段就是为它留的），
渲染层不重新判一次档。数字本身没有胶囊的边框，所以用一条虚下划线
（`.num-tip`）提示"这里能停鼠标"。

2026-12-12 全表加了一列 **「读财报的笔记」**：与 `/growth` **共用**
`results.db.growth_note`、同一个抽屉（`templates/_note_drawer.html`）和同一份
`static/growth-note.js`，所以自动保存、草稿、重试、字数徽标都一样。唯一不同是
"挂哪一期"——这一页没有当前财报季，所以每只票挂到**它自己在
`shared.db.finance` 里的最新报告期**（就是门槛已经用过的 `fin["period"]`，
不额外查一次库），按钮下面那行小字写着日期；没有财报期的票显示「—」。
写入闸也据此放宽：`/growth/note` 现在认"名单内"或"该票最新报告期"，
旧报告期仍然 404。

2026-12-13 起笔记可以**贴图**（财报截图）：抽屉里选文件、`Ctrl+V` 粘贴或把图片
拖进来，立刻上传到 `results.db.growth_note_image`，缩略图排在输入框下方，
右上角 × 删除、点开在新标签页看原图。两页共用同一套（同一个抽屉、同一份 JS、
同一张按 `(period, symbol)` 挂的表），`/review` 看到的图和 `/growth` 的同一篇
笔记是同一批。按钮徽标变成「已写 N 字 · M 图」（只有图时是「M 张图」）。

两页的笔记格另有**悬停提示**（`static/note-tip.js`，2026-12-25 加）：鼠标停在
「读财报的笔记」格上，按 `(period, symbol)` 现取 `GET /growth/note`，把正文、
附图张数与上次保存时间弹出来；长文可在气泡里滚动，点击仍打开抽屉。气泡优先
放在笔记列外侧（与整列按钮横向隔开），不会遮住任何一行的笔记按钮。
保存正文或增删附图后 `growth-note.js` 发 `sng:note-changed`，提示丢掉对应缓存，
下次悬停读到最新内容。

同一版全表（以及 `/growth` 名单）第一列加了 **「研究」标记**：点一下 = 已研究，
再点 = 取消。按**股票**存在 `results.db.researched`，不跟财报季/批次走；
两页共用 `db.researched()` 与 `static/researched.js`，刷新、换季、换批都还在。

### `/cycle`（周期）的合同负债

比 `_page()` 多一步：给每行挂 `demand`（`_demand_suffix()`），数据来自
`shared.db` 的合同负债（`db.contract_liability()`）。

这一列**只做展示**，不改任何标签：判断③ 的分位是**产能周转率（供给端）**，
算法是干净的，塞一个资产负债表项进去这个数就没法复算了。所以做法与工具里已有的
`capacity_direction` 一样——**只加限定语，不改标签**。

门限：合同负债占年化营收 ≥ **2%** 才认（这批 113 只的中位数是 1.5%），同比
≥ `GATE3_CL_YOY_MIN` 记"回升"、≤ `GATE3_CL_YOY_FAIL` 记"走弱"，中间不给话。
门槛比 `/review` 当年那道 5% 松——那边是"供需"标识（2026-12-09 下线），这边只是一句话，
严了就等于没有。措辞还跟着位置走：低位讲"能不能起来了"，高位讲"是不是还在撑着"。

**判定不在这条路由里**：2026-12-10 起门限与措辞搬进
`stock_review_assess/demand.py`（`judge()`），`_demand_suffix()` 只负责拼
`cycle.html` 要的 `{text, tone, tip}` 三个键。原因是 `/review` 的「提示」列也要
这条结论，两页各写一份的话，同一只票的说法迟早会分叉。位置标签为空（非周期股）
时这里仍然不加这句——`/cycle` 的位置列只有周期股有。

### `/stock/<code>` 与 `/stock/<code>/report/<tool>`

四边结论并排，用标签切换（`TAB_TOOLS = ["quality", "valuation", "cycle"]`，
顺序固定，`?focus=` 只决定打开时停在哪一页）。四张结果表全部 404 才算查不到。

`views` 优先用 `payload.views_full`（比 `views` 多 `headline` / `metrics`）：
单只页那张卡要说清"为什么是这个结论"，只有状态词是不够的。

`/report/<tool>` 返回单股报告。**2026-12-05 起是实时渲染**：工具入库时把「渲染
入参」压进 `payload.report_src`（`results.pack_json`），看板每次请求解出来，交给
`web/report.py` 在**子进程**里调该工具自己的渲染函数重画。改模板、加章节、改阈值
立刻生效，不必重跑批次。标签栏会标「实时渲染」；2026-12-05 之前跑的行没有入参，
退回 `payload.report_html` 那段入库快照，标「入库快照」，两边都没有才 404。

**为什么渲染放子进程**：各工具各有一个**顶层同名** `config.py`
（`cycle/render.py`、`screen/render.py` 都是 `import config`），一个 Flask 进程里
只能有一个 `config`，第二个工具会读到别人的阈值。`web/render_worker.py` 每次
渲染起一个 Python，`sys.path` 只放该工具目录，和命令行跑出来完全同一条路。
单份约 0.7 秒，按「工具目录代码指纹 + 入参摘要」缓存；改一行模板指纹就变，
缓存自然失效。

`report_html` 仍然保留：旧行要能看、子进程失败也要有东西兜底。渲染失败绝不 500——
`web/report.py` 返回空串，路由退回快照。

**续跑复用的门槛是"有入参"，不是"算过"**（2026-12-05）：三个工具的复用路径只把库里
的 payload 原样搬进新批次，搬不出入参来。所以 `--force` 之外的续跑要求行里已有
`report_src`，缺了就按"没算过"重算——否则"改了模板 / 新加一章，页面一动不动"，
而且重跑多少次都不会变好。旧行第一次续跑会全量重算一遍，之后恢复成秒级复用。

### `/dataflow`

"整页原样端出 + 补一个返回浮标"，按**文件 mtime 缓存**（`FLOW_CACHE`）：
重画一次图 mtime 一变缓存自然失效，不用手工清。

- 读**仓库根**的 `dataflow.html`（由 `scripts/gen_dataflow.py` 生成）。
  不在 `static/` 复制副本：图是会重画的，副本最容易忘记更新。它没有 CSS 变量可借，
  浮标颜色写死（墨绿 `#2f6152`）。
- 浮标由 `_with_back_home()` 在 `</body>` 前插入；找不到 `</body>` 就原样返回
  （宁可不加，也不弄坏页面）。
- 文件缺失 → `abort(404)` 带 description，不是 500。

## 呈现约定（几条反复用到的东西）

- **原则条**：每页正文最前面（顶栏与 hero 之间）一条通栏，装《股市真规则》的两段清单
  ——上行青绿「The Five Rules ✅」、下行红「Seven Mistakes to Avoid ❌」，中间一条虚线。
  这两段是全站最该被记住的知识，所以摆在最先看到的位置，而不是压成灰色注脚。
- **四张股票汇总表**（周期 / 质量 / 估值 / 评估）都收在**固定高度的滚动框**里，表头吸顶；
  表上方有「**定位股票**」下拉（按名称排序），选中直接跳到那一行并短暂高亮。
- **「东财」列**：点「打开 ↗」跳东方财富行情页。沪深 `sh600519` / 北交所 `bj/920992`
  地址格式不同，由 `app.py` 的 `_quote_url()` 统一生成。
- **名称能不能点**：五个股票汇总页（选股 / 周期 / 质量 / 估值 / 评估）点了都进
  `/stock/<代码>`（带 `?focus=`）。选股页原先**故意不可点**（理由是"那页看的是名单和排序依据"），
  2026-12-05 按用户要求放开——名单里看到一只票，第一反应就是点进去看它。

## 出错怎么显示

| 情况 | 结果 |
|---|---|
| `results.db` 不存在 | `db.connect()` 抛 `FileNotFoundError` → 500 页，提示"先把各工具跑一遍" |
| 路由不存在 / 个股查不到 / 报告没存 | 404 页（`error.html`），带"上面的导航能回去" |
| 老库缺表缺列 | 不报错，页面对应块显示 `—` 或整块不渲染 |

`error.html` 只有一个 `code` + 一句 `msg`，两个 handler 共用。

## 目录与文件

```text
web/
  __init__.py        11 行，导出 create_app / main
  __main__.py        4 行，python3 -m web 的入口
  app.py           1288 行：应用工厂 + 22 条路由 + 格式化工具
  db.py            1391 行：所有 SQL 与页面数据组装（**路由里不写 SQL**）
                    末尾 100 行是超级成长的薄壳（SQL 在 stock_super_growth/store.py）
  report.py         实时渲染单股报告：子进程隔离 + 按代码指纹缓存
  render_worker.py  子进程入口（python3 render_worker.py <tool> ← stdin JSON）
  review.py          14 行：兼容层，规则已搬到 stock_review_assess/
  templates/        20 个 Jinja 模板（1 个壳 + 19 个整页/片段）
  static/           style.css / chart.umd.min.js / chart-filter.js /
                    stock-jump.js / price-history.js / growth-note.js /
                    note-tip.js / tip.js
```

模板分两类：`base.html` 是所有页面的壳（顶栏 + 导航 + 《股市真规则》五条规则 +
脚注），`_` 开头的是片段（`_bar.html` 批次选择器、`_gates.html` 硬门槛、
`_stock_*.html` 个股页的四个标签块），其余是整页。

### `payload` 套了两层，要剥

工具写库时 `results.save()` 存的是"整行 dict"，而调用方又在行里放了一个
`payload` 字段，于是库里的 JSON 是**套了一层**的。所以：

```text
db._load(row)   → row["data"] = json.loads(payload 列)      读不出来给 {}
db.inner(row)   → 沿 data["payload"] 向下剥，最多 3 层        页面只认这个
db.report_src(row)  → inner(row)["report_src"] → gzip → base64 → 渲染入参 dict
db.report_html(row) → inner(row)["report_html"] → gzip → base64 → HTML（旧行兜底）
```

`_js()` 遇到坏 JSON 返回空 dict，`inner()` 剥不到就返回原 dict——老库、手改过的库
都不该让页面 500。

模板里能用的格式化工具由 `create_app()` 一次性注入（`app.jinja_env.filters`），
不用在模板里 import：

| 过滤器 | 作用 |
|---|---|
| `pct` | `0.0123` → `+1.2%`（带符号） |
| `spct` | 已经是百分数的值 → `+2.31%`；`|v| < 0.005` 时不带符号 |
| `num` | 千分位数字，`None` → `—` |
| `ratio` | 两位小数（PB / PS 这类比值） |
| `yi` | 元 → 亿元（市值 1.1e14 写成"元"没人读得出来） |
| `pe` | PE(TTM)：`<= 0` 显示**亏损**而不是负号数字；`None` 是 `—`（亏损和没数据是两回事） |
| `pos` | 只对正值有意义的比率（PB / PS）：负值给 `—` |
| `date` / `clock` / `weekday` | 取前 10 位 / `11-15 15:23` / `周五` |
| `tone` | 状态词 → 色调 class（见下） |
| `poslabel` / `cycle_state` | `low/high/neutral/na` → 低位/高位/中位/不适用；`周期·高位` → `高位` |
| `quoteurl` | `sh600519` → 东财行情页（认不出返回空串，模板据此不渲染链接） |
| `detail` / `hasreport` | 从 payload 里取"明细" / 判断能不能出报告（有 `report_src` 或 `report_html`） |

`quoteurl` 的路径**不统一**：沪深是 `quote.eastmoney.com/sh600519.html`，
北交所是 `quote.eastmoney.com/bj/920992.html`（少了那道斜杠会 404）；末尾
`#fullScreenChart` 是"打开就是全屏 K 线"。

### 状态词 → 色调

`TONE_MAP` 是一个**有序**元组，`tone()` 按顺序做**子串**匹配，命中第一个就返回，
认不出来的一律 `info`（刻意不用 `warn`，免得虚报风险）。

实测（`tone()` 的真实返回）：

| 状态词 | 色调 | | 状态词 | 色调 |
|---|---|---|---|---|
| 天量 | `hot` | | 地量 | `good` |
| 放量 | `warn` | | 缩量 | `ok` |
| 平稳 | `muted` | | 偏强 / 通过 / 低估 | `good` |
| 偏贵 / 高位 / 命中 / 回避 | `warn` | | 偏弱 / 低位 / 走平 | `muted` |
| 中性 / 中位 / 观察 | `info` | | **空头确认 / 极值 / 便宜 / 恐慌 / 偏冷 / 正常** | `info`（未收录） |

最后一行是现状：这几个词不在 `TONE_MAP` 里，落到兜底的 `info`。**只影响配色，
不影响任何判定**——状态词本身是 `stock_market_trend` 定格的。

## CLI 参数

| 入口 | 参数 |
|---|---|
| `python3 -m web` | `--host`（默认 `127.0.0.1`）/ `--port`（默认 `5000`）/ `--db`（默认 `results.db`）/ `--debug` \| `--no-debug`（**默认 debug 开**） |
| `./run.py runweb` | `--host` / `--port` / `--debug` \| `--no-debug`——**没有 `--db`** |

差别的原因：`run.py` 把 `DB_PATH = ROOT/results.db` 直接传给 `create_app()`，
而 `create_app()` 的入参优先级最高（高于 `STOCK_RESULTS_DB`）。所以：

```text
想给看板换一份库  →  python3 -m web --db /tmp/copy.db
                     （或者改 web/db.py 认的 STOCK_RESULTS_DB 再走 -m web）
```

`./run.py runweb` 永远读 `data/results.db`。共用 `STOCK_RESULTS_DB` 的是
`run.py` 里另一处（`_price_count()` 那行提示），别混淆。

`--host 0.0.0.0` 能让局域网访问，但那意味着把持仓和结论摊给同网段所有人——
默认 `127.0.0.1` 是有意的。

## 已知边界（现状，不改代码）

1. **`TONE_MAP` 有重复项**：`("加速", "warn")` 在前、`("加速", "info")` 在后，
   子串匹配命中第一个，所以第二条**永远不会生效**（`加速` 恒为 `warn`）。
   无害，但读到会以为有两套配色。
2. **`/trend` 的筛选不影响顶部卡片**：卡片固定展示最新一周，这是有意的
   （"现在怎么样"不该被历史筛选带走），但页面上没有额外提示，容易以为筛选也没生效。
3. **`/extreme` 的 `?start` / `?end` 只在唯一命中时生效**，`market` 形态下传了
   也没用；参数不会报错，只是被忽略。
4. **`web/db.py` 的模块级 `RESULTS_DB` / `SHARED_DB` 在 import 时求值**。
   用 `create_app(path)` 换库时，走 `app.config["DB_PATH"]` 的那些页面正常，
   但任何**不传 db 参数**的调用仍读 import 时的路径。目前只有 `/extreme` 的价格
   读取与 `market_caps()` 属于这类（都读 `shared.db`，与结果库无关，所以实际没影响，
   但测试里换库要记得同时改 `webdb.SHARED_DB`）——新增函数时记得显式传 `db`。
5. **量能曲线不在 `web/db.py` 里算了**（2026-12-04 搬回 `stock_market_trend/series.py`）。
   曾经这里有一份 `rules.py` 常量与四个派生函数的副本，靠一条"两边同值"的断言钉住；
   搬回模块之后那条断言连同副本一起删了——**改阈值只改 `rules.py` 一处**。
6. **除了「排除」（含 `excluded_keep`）「读财报笔记（含附图）」「批次行业重点」「研究标记」，没有别的写操作**；也没有登录和分页。
   `/` 最多 52 批、`/extreme` 一次拉一天的全市场（约 5500 行），
   图表靠前端过滤（`chart-filter.js`）。
7. **笔记没有版本历史**：`growth_note` 一行一版（`updated_at` 只留最后一次），
   覆盖就是覆盖。草稿在浏览器 `localStorage` 里，换机器看不到——
   这是"实时保存"换来的代价，想留历史得自己往 `archive/notes/` 里存。

## 测试

```bash
cd /home/kevin/MyData/stock_value_invest_tool
STOCKHUB_TMP=$PWD/.testtmp python3 -m unittest tests.test_web -v
```

**216 项，2026-12-24 实跑全绿**（`tests/test_web.py`，不是一个包内的 tests 目录）。
按类拆开：

| 类 | 项数 | 盯什么 |
|---|---|---|
| `TestReviewRules` | 30 | 综合评估规则本身（借 `from web import review` 引，规则在 `stock_review_assess/`） |
| `TestExtremePage` | 16 | 五种 `shape`、排序白名单、区间筛选、坏值排最后 |
| `TestStockReports` | 12 | gzip payload 解压、`?run=` 定位、缺失时 404 |
| `TestPages` | 13 | 四个工具页能开、空库不炸；三条纪律文案与三处红框 |
| `TestGrowthPage` | 15 | **超级成长**：空状态、选季、名单与门槛、行业/笔记柱图与筛节点、无「当期财报」列、名字按评估历史定位、笔记写读、读页面不建表 |
| `TestBatchNotes` | 5 | 首页批次表：列替换、按基准日保存/清空、非周五 404、超长 413、读页面不建表 |
| `TestResearched` | 4 | 两页「研究」标记：渲染、写读、反选删行、非法/未知代码拒绝、读页面不建表 |
| `TestReviewNotes` | 4 | `/review` 笔记列：挂最新报告期、写读、旧期仍 404、与 `/growth` 共用同一篇 |
| `TurnoverSeriesTest` | 9 | 三条线逐周重算、窗口不足、`partial_index`、**与 `rules` 常量对齐** |
| `TestNavAndLinks` | 9 | 9 项导航、高亮、链接不 404 |
| `TestExclude` | 8 | 「已读」开关（唯一那处写库的边界）：五处都显示、灰显类、随时可取消 |
| `TestAutoExcludeBigCap` | 5 | 市值 > 300 亿默认勾选、取消后记住、其余页面同样灰显、300 亿边界 |
| `TestBatches` | 8 | 批次分组、缺步提示、`n_tools/4` |
| `WeekWindowTest` | 6 | 周线区间浏览：四种口子、滚动线向左多取一个窗口 |
| `TestStockDetail` | 6 | 个股页四边并排、`?focus=` |
| `TestReviewFundamentalBottom` | 6 | 「基本面底」列：位置、确认/恶化/未确认、实时重算、三组读数、供需已下线 |
| `TestBatchFollow` | 6 | 批次跟着人走：cookie 记住/清掉/过期退回最新 |
| `TestRegimeBanner` | 5 | 横幅三路/缺一路/表不存在 |
| `TestFridayBatches` | 6 | 正式批次按该周最后一个交易日认（含周五休市的周四） |
| `DemandSuffixTest` | 5 | 合同负债限定语的 6 种措辞与门限 |
| `DaySeriesTest` | 5 | 日线视图：区间、分位按自己的 252 天算 |
| `TestRegimeHistory` | 4 | 闭区间筛选、卡片不受筛选影响 |
| `TestLabels` | 4 | 状态词 → 中文 / 色调 |
| `TestReviewPage` | 3 | 综合评估页能开 |
| `ContractLiabilityTest` | 3 | 合同负债取数与同比 |
| `TestReadOnly` | 2 | **不写库**（页面 GET 不改库文件大小与 mtime） |
| `AnnotationStateTest` | 2 | 垄断性标注降级 |
| `TestStockHistorySections` | 1 | 去掉的"历次结果"没有回来 |
| `TestReviewQvTips` | 1 | Q / V 两格的悬停真的挂上了（渲染层漏 `data-tip` 时页面看着一切正常） |

合计 374（`python3 -m unittest discover -s tests -t .` 跑的是 `tests/` 整个目录）。
每个用例在 `setUp()` 里 `tempfile.mkdtemp()` 造一个临时 `results.db`
并把 `STOCK_RESULTS_DB` 指过去，不碰仓库里那两份真库；`tearDown()` 复原环境变量。
