# AGENTS.md — 改这个仓库的硬闸门

> **任何 AI（或人）在改任何文件之前，必须先完整读一遍 [`ARCHITECTURE.md`](ARCHITECTURE.md)。**
> 不许凭记忆，也不许拿"上次就是这么改的"当理由。
>
> 本文只做**速查 + 验收**，不是原则的第二份出处：四原则的来龙去脉、三笔旧账、
> 允许的例外全在架构文档里。**两者冲突时以 `ARCHITECTURE.md` 为准。**

记住一句话：这个项目坏掉的方式不是报错，是**同一个数字出现两个来源，说不清谁新**。

---

## 1. 定位速查（对应 `ARCHITECTURE.md` §2 判断树）

| 这段代码在干什么 | 该放哪 | 不许放哪 |
|---|---|---|
| 发 HTTP / 解析上游返回 | `stock_data_fetch/`（个股 `hub.py` + `sources/`，市场级 `market.py`，巨潮简称清单走 `cninfo.py`） | 任何 `stock_*` 模块包里 |
| 从上游数据算结论（指标 / 档位 / 评分 / 摘要） | 对应模块包内（`rules.py` / `metrics_*.py` / `stat.py` / `review.py`），**纯函数、不连库** | `web/db.py` |
| 决定"要不要联网取、取多少、写库" | 数据层 `api.py` / `hub.py`，或旁路包自己的 `cli.py` | 路由里 |
| 页面要哪些数字、怎么排列 | `web/db.py`（取数） + `web/templates/`（画） | `web/app.py` 里写 SQL |
| 把结论画成 HTML / 写进 `results.db` | 模块自己的 `output` / `report`；看板只解压 payload、不重画 | — |

## 2. 落笔前三问（对应 §3）

1. **这段代码发请求了吗？** 发了 → 必须在 `stock_data_fetch/`（唯一例外：`scripts/` 下的一次性脚本，见 §6 例外表）。
2. **是在算还是在画？** 算 → 模块包内纯函数，入参是行、出参是结论、能单测；画 → `web/templates/`。
3. **我要写哪个库？** `shared.db` 只有数据层（原件 + `coverage`/`watermark`/`meta` 三本账，同事务）和两个旁路包（各自的 `market_*` / `price`）能写；`web` 只许写 `results.db` 的五张人工表：`excluded`、`growth_note`、`growth_note_image`（笔记附图，BLOB）、`batch_note` 与 `researched`。

## 3. 五条红线（§5 三笔旧账换来的，别再欠第四笔）

1. **不把原件复制进 `results.db`。** "看板读着麻烦，复制一份省事"→ 停手。改成从原来那个库读，多开一个连接的成本是微秒级。（案例一：删掉 `results.db.price` 30324 KB）
2. **模块内不出现 `urllib` / `http` / `requests` / socket。** 同一个上游只能有一份实现，否则 `RemoteDisconnected` 只在一个包里被接住。（案例三）
3. **路由里不写 SQL。** `web/app.py` 应零 `SELECT` / `INSERT` / `UPDATE`；取数只在 `web/db.py`。
4. **模块不许 `import web`。** 依赖方向永远是 `web → 模块`。模块不知道看板存在。
5. **`dataflow.html` 是生成物**，别手改；改 `scripts/gen_dataflow.py` 重新生成。

另外两条同等硬：**同一个指标只许有一处口径**（案例二那种"`/review` 一个数、`/cycle` 另一个数"就是从这破的）；**不许先写代码再找位置**——想不清该放哪，说明第 1 节那张表还没看懂。

## 4. 改完必须跑（§4 三条 + 全量测试）

```bash
# ① 联网入口只有数据层：应只剩 stock_data_fetch/ 与 scripts/
grep -rn "^import urllib\|^import http\|^import requests" --include=*.py . | grep -v test

# ② 路由里没有 SQL：应零命中
grep -rn "SELECT \|INSERT \|UPDATE " web/app.py

# ③ 九套测试全绿（看板 / run.py / 跨模块 + 八个工具包）
python3 -m unittest discover -s tests -t .
python3 -m stock_extreme_point.tests && python3 -m stock_data_fetch.tests
python3 -m stock_kline_screen.tests && python3 -m stock_judge_top.tests
python3 -m stock_super_growth.tests
(cd stock_cycle_elastic && python3 -m unittest discover -s tests -t .)
(cd stock_quality_screen && python3 -m unittest discover -s tests -t .)
(cd stock_valuation_screen && python3 -m unittest discover -s tests -t .)
```

**测试红了不许交付**，也不许用"跟这次改动无关"绕过——先确认是不是你引起的，再解释。
①② 的命中数变了（多出来源、多出 SQL）一律视为改错，不是"顺手优化"。

## 5. 真要破原则时：文档先行

顺序不许颠倒：

1. 改 `ARCHITECTURE.md`——写清原则、该进 §6 例外表就进，属于欠账就在 §5 记一笔（谁、何时、为什么）；
2. 再改代码；
3. 两者在**同一个 commit** 里提交。

没有"先破了再说，回头补文档"。评审时只认**文档已经改过**的那种例外。

## 6. 顺手同步文档（改了不写等于给别人埋坑）

| 改了什么 | 同步哪里 |
|---|---|
| 表结构 / 字段 / 覆盖口径 / 六道闸 | `stock_data_fetch/README.md` |
| 路由 / 页面 / 只读约定 | `web/README.md` |
| 命令 / 参数 / 输出 | `USAGE.md` |
| 模块口径 / 阈值 / 已知局限 | 该模块自己的 `README.md` |
| 分层 / 表归属 / 例外 / 新欠的账 | `ARCHITECTURE.md` |
| 模块清单 / 一条链的说明 | `README.md` |

提交信息沿用本仓库习惯：中文，`模块：做了什么`（例：`看板：四页结论胶囊加悬停依据`）。

---

不确定就把判断树走一遍、把五问问一遍；还是不确定，**问人**，别猜着写。
