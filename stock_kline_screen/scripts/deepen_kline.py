"""把全市场的 `kline` 一次性补到 `KLINE_BARS`（750）根。

**为什么单独一个脚本**：回补要 ~250 批、40 分钟量级，塞进每次选股的主路径会让
「跑一次选股」变成「跑一次建库」。主路径里的 `deepen()` 是幂等的、盘中也会顺手补，
但**全量首补**应该是一次显式的维护动作——收盘后跑，跑完就不用再管。

**为什么要 `--pause`**：2026-12-03 实测，按节流桶的 200k 行/分钟（≈3 秒/批）跑，
前十几批就被上游打回限频，冷却 30s → 120s → 240s 一路翻；而冷却期间请求会掉到
备源（东财断连、腾讯 WAF），反而一条都取不回来。默认 2 秒批间隔 = ~5 秒/批，
全市场约 40 分钟，不触发冷却。

跑法：

    python3 -m stock_kline_screen.scripts.deepen_kline            # 默认 2 秒间隔
    python3 -m stock_kline_screen.scripts.deepen_kline --pause 0  # 网络好的时候
"""

from __future__ import annotations

import argparse
import sys
import time

from stock_data_fetch.hub import preflight
from stock_data_fetch.need import want

from ..deepen import deepen
from ..params import DEEPEN_WINDOW, KLINE_BARS


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="K 线深历史回补（分窗，幂等）")
    ap.add_argument("--date", help="基准交易日（默认最近已收盘的交易日）")
    ap.add_argument("--bars", type=int, default=KLINE_BARS, help="目标根数")
    ap.add_argument("--window", type=int, default=DEEPEN_WINDOW,
                    help="每窗根数（上游单只单次上限 250，别调大）")
    ap.add_argument("--batch", type=int, default=40, help="每批只数（40 × 250 = 1 万行）")
    ap.add_argument("--pause", type=float, default=2.0, help="批间静默秒数（抗限频）")
    ap.add_argument("--db", help="共享库路径")
    a = ap.parse_args(argv)

    hub = preflight(db_path=a.db) if a.db else preflight()
    S = a.date or hub.target
    with hub:
        pool = [r[0] for r in hub.conn.execute(
            "SELECT DISTINCT symbol FROM kline WHERE date=? ORDER BY symbol", (S,))]
        if not pool:
            print(f"错误：库里没有 {S} 的 K 线，先用选股跑一遍再回补", file=sys.stderr)
            return 1
        need = want.kline(hub.cal, S, bars=a.bars, min_bars=1)
        t0 = time.time()
        n = deepen(hub, pool, need, window=a.window, batch=a.batch, pause=a.pause,
                   log=lambda m: print(f"[{time.time() - t0:6.0f}s] {m}", flush=True))
        print(f"完成：{len(pool)} 只、取到 {n} 只次、"
              f"耗时 {(time.time() - t0) / 60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    sys.exit(main())
