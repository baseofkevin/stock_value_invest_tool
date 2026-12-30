# stock_value_invest_tool

个人价值投资量化工具箱：周五收盘后跑一遍 **选股 → 周期弹性 → 质量初筛 → 估值与机构预期 → A股大势**，
结论进 `results.db`，`./run.py runweb` 看板读；买入后按需单只查质量或估值。

> **改这个仓库的任何文件（AI 或人）之前，先读 [`AGENTS.md`](AGENTS.md)**——它把你按到
> [`ARCHITECTURE.md`](ARCHITECTURE.md)：四条分层原则（`shared.db` 只放原件、`results.db`
> 只放结论、联网只走 `stock_data_fetch`、看板只读两库）是硬边界，破例要先改文档再改代码。

## 跑

```bash
./run.py all     # 全流程：日历 → 财报预热 → 选股 → 周期 → 质量 → 估值 → 大势（20 分钟起），跑完即止，默认不起看板
./run.py runweb     # 看结果
```

财报季（披露期内可反复跑，法定截止日 4 月底 / 8 月底 / 10 月底；4 月年报与一季报一起更新）另跑 **`./run.py getfinancial`**：算全 A 的营收与扣非同比、
筛出都 ≥40%、总市值 ≤300 亿、上市满 5 年的，看板「超级成长」按季读、逐只写笔记（不再下载财报 PDF）。它不进 `all`——
跑一次共享库只多 150 MB 上下，但依赖「报告期」而非「交易日」，跟行情链不同频。

裸跑 `./run.py` 只打印帮助；屏幕上只有进度条，**逐只失败与报表只进 `logs/run-<时间戳>.log`**。
单跑一步、补跑某批、吃自己的 CSV、单只随手看、定时任务 → [`USAGE.md`](USAGE.md)。

## 结构

选股是名单的源头（写 `select_result`）；周期 / 质量 / 估值批量时读同一基准日的名单，
那天没跑选股就退 2。冷热极点、A股大势、综合评估、超级成长不在链上——冷热极点看某日全市场，
大势与综合评估只做背景板与排序参考，超级成长按**财报季**走（`getfinancial`），跟行情日历无关。

| 模块 | 干什么 | 入口 |
|---|---|---|
| `stock_kline_screen` | 选股：上穿 MA20 + 均线结构 + 36 个完整月月线底部 | `select` |
| `stock_cycle_elastic` | 周期弹性：是否周期股 / 弹性强弱 / 位置 | `cycle` |
| `stock_quality_screen` | 质量初筛：Q + 14 项风险 + 股本股东 + 纯质量结论 | `quality` |
| `stock_valuation_screen` | 估值与机构预期：V（历史分位 + 机构预期 + 现金底线综合）+ 目标价 / 预测 / 评级 + Q×V 结论 | `valuation` |
| `stock_review_assess` | 综合评估：赔率分排序（页面现算，不落库） | `review` |
| `stock_super_growth` | 超级成长：财报季营收与扣非同比**都** ≥40%、**市值 ≤300 亿**、**上市满 5 年** | `getfinancial`（别名 `growth`） |
| `stock_extreme_point` | 冷热极点：某日全市场价 / PE / PB / PS | `getextreme` |
| `stock_market_trend` | A股大势：趋势 / ERP 赔率 / 破净+量能 | `gettrend` |

`data/shared.db` 是上游原件（丢了只能重新联网抓），`data/results.db` 是派生结论（重跑就有）；
库文件与 `./run.py backup` 的备份统一收在 `data/`（已进 `.gitignore`），
备份/搬家/换机器只搬这一个目录。
表结构、命中判定、节流与六道闸见 [`stock_data_fetch/README.md`](stock_data_fetch/README.md)，
看板路由与页面要点见 [`web/README.md`](web/README.md)。

## 选股规则图解

当前 ⑧ 已改为**近 36 个完整月的月线底部**：高低点取完整月的月末收盘，S 所在月不计入，
当前价仍用 S 日收盘。下图以中国软件（sh600536）为例：

![中国软件 月线 ⑧ 底部位置示意](stock_kline_screen/charts/monthly_8_gate_sh600536.png)

图中横虚线是 36 个月最高/最低月收盘，橙色虚线是 `r` 的 0.55 上限。更完整的说明见
[`stock_kline_screen/README.md`](stock_kline_screen/README.md) 的 §3.7；④b 的图解见同一文件的 §3.5。

## 文档与测试

口径、阈值、踩过的坑都在各模块自己的 `README.md` 里（八个工具包 + `stock_data_fetch` + `web`）；
`archive/notes/` 是投资笔记，`dataflow.html` 是生成物（`scripts/gen_dataflow.py`），别手改。

Python 3.13，只有看板需要 Flask。各包自带离线测试：

```bash
python3 -m stock_data_fetch.tests          # 数据层
python3 -m stock_kline_screen.tests        # 选股
python3 -m stock_super_growth.tests        # 超级成长（74 条，不联网）
python3 -m unittest discover -s tests -t . # 入口 / 看板 / 综合评估 / 大势
```

其余四个包（周期 / 质量 / 估值 / 冷热极点）在自己的目录里跑 `discover`，
八套全绿的清单在 `ARCHITECTURE.md` §4。

备份、体检、清理：`./run.py backup`、`python3 -m stock_data_fetch.doctor`、
`python3 -m stock_data_fetch.maintain --apply`（细节在 `USAGE.md`）。
