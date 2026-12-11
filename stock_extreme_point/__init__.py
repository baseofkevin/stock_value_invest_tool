"""`stock_extreme_point` —— 全市场价格/估值快照（`price`）与每日冷热摘要（`price_stat`）。

这个包**只管一件事**：把某个交易日的全市场价格 + PE + PB + PS 取回来，
落到两个库里，再算出那一天的冷热摘要。四个工具、共享数据层、看板都不在这里。

    python3 -m stock_extreme_point --date 2026-11-16     # 取一天
    ./run.py getextreme --date 2026-11-16              # 日常入口（带进度条与日志）
    ./run.py getextreme --code 002096 --date 2026-11-03 # 单只补数（只改这一只）

数据流向（2026-11-17 定，见 README）：

    shared.db   price                     原始横截面，从上游原样落库
    results.db  price_stat                派生摘要（价格不复制，看板读 shared）

为什么原始和摘要分在两个库
--------------------------
`shared.db` 是"上游数据"（可重取的原始层），`results.db` 是"给人看的结果"。
看板读两个库：价格读 `shared.db`，摘要读 `results.db.price_stat`。

**价格不复制进结果库**（2026-12-04 删掉了那份副本）：同一份原始数据存两处，
谁旧谁新说不清；`--force` 重抓只更新原件、页面却可能还在看旧副本。
分层原则见 `ARCHITECTURE.md`（原件归 shared、结论归 results）。
"""

__all__ = ["__version__"]

__version__ = "1.0.0"
