# 企业质量初筛工具

输入一个股票代码（或一批代码），算出**质量分 Q**、14 条风险检查，最后给一句
**纯质量结论**。**结果写进 `results.db` 的 `quality_result`**，用 `./run.py web`
的「质量」页或 `/stock/<代码>?focus=quality` 看。

2026-12-07 起，估值分 V、机构预期与「能不能买」拆到独立工具 `stock_valuation_screen`。
本工具只回答**生意好不好**，不回答**现在能不能买**。

单股报告五节：**生意本身 / 经营质量与风险 / 综合评分 / 股本股东 / 后续跟踪**，由
`screen/render.py` 实时渲染；入库时把渲染入参压进 `payload.report_src`，
看板 `/stock/<代码>/report/quality` 每次请求现画。

只做定量初筛，不做行业研究、不给目标价、不写故事。数据来自共享数据层
`stock_data_fetch`，本工具不直连任何上游；零第三方依赖。

---

## 快速开始

```bash
cd stock_quality_screen

# 单只
python3 stock_report.py --stock-code 600519

# 批量：读结果库里那一天的选股名单
python3 stock_report.py --from-select 2026-11-13

# 批量：自己的 CSV（只读）
python3 stock_report.py --csv 我的持仓.csv

# 离线重放
python3 stock_report.py --stock-code 600519 --bundle tests/fixtures/mini_bundle.json
```

从仓库根跑统一入口：

```bash
./run.py quality --stock 600519
./run.py quality --date 2026-11-13
./run.py quality --csv 名单.csv --workers 8
```

---

## CLI

`--stock-code` / `--from-select` / `--csv` 三选一，互斥且必填。

| 参数 | 默认 | 说明 |
|---|---|---|
| `--stock-code CODE` | — | `600519` / `sh600519` / `600519.SH` 都认 |
| `--from-select [日期]` | — | 用 `results.db` 里这一天的选股名单（省略日期 = 最近一次） |
| `--csv FILE`（旧名 `--csv-input`） | — | 读 CSV 的代码列 |
| `--bundle FILE` | — | 离线数据包（不联网，测试/复现用） |
| `--workers N` | 4 | 批量并发 |
| `--timeout S` | 90 | 单次取数超时 |
| `--retries N` / `--retry-wait S` | 2 / 60 | 取数失败重试 |
| `--force` | 关 | 批量忽略库里已有结论，全部重算 |
| `--quiet` | 关 | 只报汇总 |

退出码：`0` 成功；`2` 参数/名单/数据错误；`1` 部分票失败；`3` 未预期异常；`130` Ctrl-C。

---

## 输出

批量写完直接更新 `quality_result`：

| 列 | 含义 |
|---|---|
| `symbol` / `name` | 归一化代码（`sh600519`）与名称 |
| `q` / `q_grade` | 质量分 0–100 与档位；金融股为 `NULL` / `不适用` |
| `conclusion` / `reason` | 纯质量结论（如「质量良好」「质量差」「质量存疑：存在致命风险」） |
| `risks_hit` / `risks_watch` / `risks_known` | 风险检查计数 |
| `v` / `v_grade` | **固定写 `NULL` / 空串**；V 在 `valuation_result` |

单只模式最后打一行：

```
质量分 Q 62.3 / 100（良好）
```

Q 的三种形态：`62.3 / 100`（算出来了）、`不适用`（金融股）、`—`（缺数据）。

`payload.detail` 给看板个股页：`q`（分项/覆盖）、`risks`（14 条原文）、
`data_quality`、`tracking`、`decision`。`payload.report_src` 用来实时渲染。

---

## 评分口径

**质量分 Q（100）**，权重在 `config.QUALITY_WEIGHTS`：

| 维度 | 权重 | 看什么 |
|---|---:|---|
| 资本回报 `returns` | 30 | ROIC−WACC 利差、是否高于 WACC、ROE |
| 现金创造 `cash` | 25 | FCF 年数、FCF/净利、CFO/净利、FCF 利润率 |
| 资产负债表 `balance` | 20 | 净有息负债/EBIT、利息保障、商誉/净资产 |
| 持续性 `durability` | 15 | 营收 CAGR、毛利率稳定性、ROE 稳定性、稀释 |
| 会计质量 `accounting` | 10 | 应计、扣非占比 |

缺失项按 0 分计，同时记录 `coverage`；某组全缺时该组不硬扣，按可得项归一。
档位（`config.QUALITY_GRADES`）：优秀 ≥85 / 良好 ≥75 / 中等偏上 ≥65 /
中等 ≥55 / 偏弱 ≥45 / 差 <45。

**14 条风险检查**分四组（安全 / 真伪 / 趋势 / 治理），状态为
`hit`（命中）/ `watch`（提示）/ `clear`（通过）/ `unknown`（未核实）/
`na`（不适用）。**四条致命项**（净资产为负、利息保障 <1、连续 3 年经营现金流为负
且杠杆过高、审计/治理硬伤）任一命中 → 结论「质量存疑：存在致命风险」。

**纯质量结论**（`score._quality_conclusion()`）：

- 金融股 → `金融股不适用`
- 有致命项 → `质量存疑：存在致命风险`
- Q 缺失 → `数据不足，不下结论`
- Q < `QUALITY_HARD_FLOOR`（45） → `质量差（…）`
- 其余 → `质量{档位}`，理由带命中/提示数与 Q 覆盖

**没有买入/回避判断**。买卖结论由 `stock_valuation_screen` 用 Q×V 矩阵给出。

---

## 项目结构

```text
stock_quality_screen/
  config.py                阈值、权重、档位、风险常量
  stock_report.py          CLI：单只 / 批量 / 落库
  screen/
    fetch.py               经 stock_data_fetch 取数
    compute.py             组装报告用的财务/经营数据
    score.py               Q、风险检查、致命项、纯质量结论、跟踪清单
    detail.py              报告数据骨架
    render.py              五节 HTML
    validate.py            上市年限、数据完整性校验
    batch.py               CSV 读取
    fmt.py                 数字格式化
  templates/report.html    报告模板
  tests/                   离线单测
```

---

## 测试

```bash
cd stock_quality_screen
python3 -m unittest discover -s tests
```

2026-12-07：**239 项全绿**。覆盖 Q 方向性、风险检查、致命项、纯质量结论、
配置契约、CLI 落库/续跑、五节渲染、股本股东季度对齐与旧估值结论归一。

---

## 设计取舍

- **Q 与 V 分离**：质量工具只产 Q 与风险，估值工具只产 V 与 Q×V 结论。
  两个结果分表存，看板各画各的；质量报告不再出现 V。
- **金融股不打分**：银行/保险/证券的 FCF、速动比率、有息负债口径不可比，
  标「不适用」并展示风险原文，不硬套五维。
- **未知 ≠ 通过**：风险检查区分 `unknown` 与 `clear`，结论里点名未核实项。
- **股本股东只展示，不参与 Q**：机构持仓、股东户数、北向、QFII 四张图各看各的。
  北向在 2024-08-16 后不再逐日披露，图中间季度留空，不插值；QFII 用机构明细
  的 `ORG_TYPE=02` 合计近似，含境外基金/主权基金/境外企业，不等于“所有外资”。
- **一票否决只认致命项**：其余风险只写进结论和跟踪清单，不改 Q。
