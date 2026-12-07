# 估值与机构预期工具

输入一个股票代码（或一批代码），算出**估值分 V**，把机构目标价、预测净利、
评级分布、历史估值分位与现金底线摆在一起，再结合质量工具给出的 Q 给出
**Q×V 买卖结论**。结果写进 `results.db` 的 `valuation_result`，看板在
「估值」页与 `/stock/<代码>?focus=valuation` 展示。

2026-12-07 从 `stock_quality_screen` 拆出。**Q 不在本工具重算**：批量时读同一天
`quality_result` 的行，单只时读该股票最近一次质量结果。没有质量结果 → 结论只能
是「数据不足」。数据来自共享数据层 `stock_data_fetch`；零第三方依赖。

单股报告三节：**估值与机构预期 / 估值分与结论 / 后续跟踪**；第二节只摆
**估值分 V 与估值结论**（质量分 Q 只在第一节出现），由
`screen/render.py` 实时渲染；入库时把渲染入参压进 `payload.report_src`，
看板 `/stock/<代码>/report/valuation` 每次请求现画。

---

## 快速开始

```bash
cd stock_valuation_screen

# 单只（Q 读最近一次质量结果）
python3 valuation_report.py --stock-code 600519

# 批量：读结果库当天选股名单 + 当天质量结果
python3 valuation_report.py --from-select 2026-11-13

# 批量：自己的 CSV（Q 仍读质量结果）
python3 valuation_report.py --csv 我的持仓.csv
```

从仓库根跑统一入口：

```bash
./run.py valuation --stock 600519
./run.py valuation --date 2026-11-13
./run.py valuation --csv 名单.csv --workers 8
```

> 跑 `all` 时顺序固定为 `quality → valuation`，不要颠倒。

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

`valuation_result` 每批每只一行：

| 列 | 含义 |
|---|---|
| `symbol` / `name` | 归一化代码与名称 |
| `q` / `q_grade` | 从质量结果带过来的 Q；质量没跑为 `NULL` |
| `v` / `v_grade` | 估值分 0–100 与档位；机构预期不足时用历史分位/现金底线兜底，全不可用才 `NULL` |
| `conclusion` / `reason` | Q×V 结论与理由 |
| `target_price` / `coverage` | 机构目标价与覆盖家数 |

单只模式摘要行：

```
  估值分 V 83.8 / 100   质量分 Q 78.0 / 100（取自质量初筛）
```

`payload.detail` 给看板个股页：`quality_ref`、`v`（分项 + 历史分位）、
`valuation`（PE/PB/PS 分位与走势）、`forecast`（目标价、预测、评级）、
`cash_valuation`、`fundamental_bottom`、`decision`、`tracking`。

---

## 评分口径

**估值分 V（100）**，`config.VALUATION_WEIGHTS`：

| 分项 | 权重 | 原始值 → 0–100 |
|---|---:|---|
| 机构目标价空间 `target_upside` | 40 | 目标价 / 现价 − 1，−30%~+30% 线性 |
| 预测 PE 相对当前 PE `forecast_pe` | 20 | 当前 PE / 预测 PE − 1，−20%~+20% |
| 预期未来净利增速 `profit_growth` | 40 | 未来 1–3 年净利增速均值，−15%~+25% |

实际得分按**可得分项的权重重新归一**（例如没有目标价时，只在预测 PE 20 +
增速 40 之间按 20:40 折算），所以 V 与权重表直接相加的口径略有差异。

**V 的成立条件与兜底顺序**：

1. 机构口径：目标价或预测 PE 至少有一类，且未来增速可算；
2. 机构预期不足 → 用 **PE/PB/PS 历史分位**：V = 100 − 可用分位中位数。
   样本 ≥52 周即可；严格参考分要求的「至少 2 个口径、跨度 ≤45pp」在兜底时放宽，
   只有一个口径或口径分歧大也按中位数算，并在报告里注明“兜底”；
3. 历史分位也不可用 → 用 **3 年现金底线**：V 由安全边际（−50%→0 分，+50%→100 分）
   线性映射；
4. 三者都不可用才 V = `NULL`、档位「数据不足」。金融股 V 标不适用。

报告第二节会写明本次 V 用的是「机构预期 / PE/PB/PS 历史分位 / 3 年现金底线」，
不会把兜底口径伪装成机构口径。

**Q×V 决策矩阵**（`config.DECISION_MATRIX`；V 门槛含端点，从高到低取第一条）：

| Q 档 | V 门槛 → 结论 |
|---|---|
| `Q ≥ 75` | V≥65 推荐买入 ／ V≥50 等价格 ／ V≥35 偏贵 ／ 其余 太贵 |
| `65 ≤ Q < 75` | V≥80 推荐买入 ／ V≥70 可买 ／ V≥50 观察 ／ 其余 回避 |
| `55 ≤ Q < 65` | V≥75 小仓买入 ／ V≥50 观察 ／ 其余 回避 |
| `45 ≤ Q < 55` | V≥80 小仓试错 ／ V≥65 观察 ／ 其余 回避 |
| `Q < 45` | 一律回避（质量硬地板） |

矩阵之外：Q 或 V 缺失 → `数据不足，不下结论`；金融股 → 不适用；致命风险 →
回避；质量报告第二节命中 ≥2 项或现金流/现金短债比命中 → 买入类降为回避；
提示 ≥2 项或命中 1 项 → 买入类降为「观察」。可买还需机构覆盖 ≥3 家、
Q 数据覆盖 ≥80%、关键风险检查无 `unknown`。

**跟踪清单**由本次估值与机构预期生成，后续核对是否越线。

---

## 项目结构

```text
stock_valuation_screen/
  config.py                 V 权重、区间、分位档、决策矩阵、基本面底阈值
  valuation_report.py       CLI：单只 / 批量 / 读 Q / 落库
  screen/
    fetch.py                经 stock_data_fetch 取数（行情/财务/一致预期/评级/历史估值）
    compute.py              组装报告用的财务、估值与现金数据
    score.py                V、历史分位、预期 flags、Q×V 决策、跟踪清单
    detail.py               报告数据骨架
    render.py               三节 HTML
    fundamental_bottom.py   基本面底（单季/TTM，只展示）
    validate.py             上市年限、年度报告、V 可算性校验
    batch.py                CSV 读取
    fmt.py                  数字格式化
  templates/report.html     报告模板
  tests/                    离线单测
```

---

## 测试

```bash
cd stock_valuation_screen
python3 -m unittest discover -s tests
```

2026-12-07：**198 项全绿**。覆盖 V 三块打分、历史分位、机构预期不足时的
历史分位/现金底线兜底、决策矩阵与数据闸门、配置契约、CLI 读 Q/落库/续跑、
基本面底与渲染章节。

---

## 设计取舍

- **Q 只读不重算**：质量口径一处维护；估值批量按 symbol 传入当天 Q，单只回退到
  最近一次质量结果。
- **机构口径优先，兜底必须标注**：有机构目标价/预测 PE/增速时只用机构口径；
  没有时按「历史分位 → 3 年现金底线」兜底，报告第二节写明本次用的是哪一种，
  避免把「跌了很多」伪装成「机构认为便宜」。
- **未知不升级为可买**：Q/V 缺失、覆盖不足、关键检查未核实都降为观察或数据不足。
- **基本面底仍只展示**：不进入 V，也不改结论。
