"""深历史回补：把 `kline` 补到目标深度。

**为什么需要单独一步**（2026-12-03 实测，三条硬事实）：

1. 上游 `data_kline` **单只单次最多回 250 根**。传 `limit=770` 也只回 250 根，
   而且以 `end` 为锚往前倒推：`end=2025-11-17` 回的是 2024-11-07~2025-11-17。
   所以「一次要 750 根」拿不到，只能一窗一窗往前啃。
2. `coverage.hit()` **不看 start**，只看 `cov.end ≥ need.end` 且 `cov.n ≥ min_points`；
   `missing_segments()` 对「早于覆盖起点的一段」也返回空（判成"不缺"）。
   于是常规 `ensure_bulk` 对深历史**一只都不会请求**。
3. 紧接着还有一道保护：「覆盖已到末端但根数不够 → `InsufficientDepth`，不打上游」。
   两个判断都成立，但结论都错——缺的既不是"末端不新"，也不是"上游给不出"。

所以这里绕开覆盖判定，**按 250 根切窗、用 `ensure_bulk(force=True)` 逐窗取**：
每窗 40 只 × 250 根 = 1 万行，正好落在节流桶 `BURST_ROWS`(12000) 之内，
每批只等一次配额（200k 行/分钟 ≈ 3 秒/批），不会被拆成多次等待。

**幂等**：已经够深的股票直接跳过，全市场都够深时一次请求都不发。

**`pause`**：批间额外静默秒数。2026-12-03 实测，全市场回补时按节流桶的
「200k 行/分钟」跑（≈3 秒一批）仍会被上游打回限频、冷却从 30s 一路翻到 240s；
而单纯靠冷却等待会让整跑从 15 分钟变成几小时。加大批间隔是更划算的做法：
`pause=2` 相当于把节奏压到 ~5 秒/批，全市场约 40 分钟跑完，且不再触发冷却。
"""

from __future__ import annotations

import time
from dataclasses import replace

from stock_data_fetch import coverage as C
from stock_data_fetch.need import want


def windows(cal, end: str, target_bars: int, window: int = 250) -> list[tuple[str, str]]:
    """从 `end` 往左切出若干 (start, end) 窗，总跨度约 `target_bars` 个交易日。

    纯函数，不碰网络也不碰库，方便单测。日历不够长时提前停。
    """
    days = cal.days
    out: list[tuple[str, str]] = []
    cur, got = end, 0
    while got < target_bars:
        sub = want.kline(cal, cur, bars=window, min_bars=1)
        if not sub.start or not sub.end:
            break
        out.append((sub.start, sub.end))
        i, j = days.index(sub.start), days.index(sub.end)
        got += j - i + 1
        if i == 0:
            break
        cur = days[i - 1]
    return out


def deepen(hub, symbols, need, *, window: int = 250, batch: int = 40,
           pause: float = 0.0, log=None) -> int:
    """把 `symbols` 的 kline 补到 `need.points` 根。返回本次实际取到的只次。"""
    target = int(need.points or 0)
    if not target or not symbols:
        return 0
    conn = getattr(hub, "conn", None)
    if conn is None:            # 没有库连接（测试替身）→ 无从判断深度，跳过
        return 0
    fp = need.fp
    try:                        # 上市日：窗起点早于上市日的股票，那一段本来就没有
        listed = {r[0]: r[1] for r in conn.execute(
            "SELECT symbol, list_date FROM stock") if r[1]}
    except Exception:           # noqa: BLE001 - 没有 stock 表就退化成"都按需请求"
        listed = {}

    def depth(sym: str) -> int:
        cov = C.read(conn, "kline", sym, fp)
        return cov.n if cov else 0

    def _start(sym: str) -> str:
        cov = C.read(conn, "kline", sym, fp)
        return cov.start if cov and cov.start else "9999-12-31"

    todo = [s for s in symbols if depth(s) < target]
    if not todo:
        return 0
    if log:
        log(f"      深历史回补：{len(todo)} 只不足 {target} 根"
            f"（上游单次最多 250 根，逐窗补）")

    total = 0
    for start, end in windows(hub.cal, need.end, target, window):
        if not todo:
            break
        # 只请求「这一窗确实还缺」的股票：覆盖起点已经早于窗起点的，说明这窗
        # 已经在库里（最新那一窗对大多数票都成立），再打一遍纯浪费配额。
        # 另外，上市日晚于窗起点的票在这窗里本来就没数据（次新），请求也只会
        # 拿回空表——不筛掉它们，每次运行都会为同一批票白打一轮。
        win = [s for s in todo
               if _start(s) > start and not (listed.get(s) or "") > start]
        if not win:
            if log:
                log(f"        窗 {start} ~ {end}：已在库内，跳过")
            continue
        sub = replace(need, start=start, end=end, min_points=1,
                      points=hub.cal.days.index(end) - hub.cal.days.index(start) + 1)
        before = {s: depth(s) for s in win}
        # **必须自己按 40 只切批**：一次把 5030 只交给 `ensure_bulk`，它会算成
        # 「5030 × 244 = 122 万行」的一次申请，被桶容量截成 1.2 万行计费——
        # 于是 126 个真实请求只收了一次配额，等于把上游限频打穿（2026-12-03 实测）。
        # 40 只 × 250 根 = 1 万行，正好落在 BURST_ROWS(12000) 之内，一批一配额。
        ok_n = 0
        for i in range(0, len(win), batch):
            if pause and i:
                time.sleep(pause)        # 见下方 `pause` 的说明：抗限频用
            chunk = win[i:i + batch]
            batch_res = hub.ensure_bulk("kline", chunk, sub, force=True)
            ok_n += len(batch_res.ok)
        total += ok_n
        todo = [s for s in todo if depth(s) < target]
        if log:
            gained = sum(depth(s) - before[s] for s in before)
            log(f"        窗 {start} ~ {end}：请求 {len(win)} 只、落库 {ok_n} 只"
                f"、+{gained} 根，仍不足 {len(todo)} 只")
    return total
