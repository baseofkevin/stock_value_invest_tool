"""补某个交易日的全市场横截面（`scan` 表）。

**为什么需要单独一个脚本**：`scan` 是"一天一份全市场"（约 5030 行），
它不是"按股票"取的，所以 `deepen()` 那套分窗回补对它不适用。而选股主路径
只保证"最近 5 个交易日"的横截面；一旦某个基准日整天没跑（周末、故障、
限频退避），那个基准日的**完整漏斗就永远跑不了**。

2026-12-02 就是这样：K 线已经补到 750 根，但 `scan` 缺 `11-30 / 12-01 /
12-02` 三天，而候选池是"need 窗口（基准日往前 5 个交易日）横截面的并集"——
少了任何一天，候选池就不是全的，750 日窗口的前四闸因此跑不出名单。

**为什么能补历史**：`tool_filter` 支持 `date=` 参数（东财 `clist` 只给"当前"，
补不了上周五）。所以这不只是"补今天"，任何历史交易日都能补。

幂等：已经在 `coverage` 里的日子直接读库，一条网络请求都不发。
逐天容错：某天失败不中断后面的日期，最后统一汇报（退出码非 0 表示有失败）。

跑法：

    python3 -m stock_kline_screen.scripts.backfill_scan --dates 2026-11-30,2026-12-01,2026-12-02
    python3 -m stock_kline_screen.scripts.backfill_scan --date 2026-12-02 --pause 0
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback

from stock_data_fetch.hub import preflight


def parse_dates(a: argparse.Namespace) -> list[str]:
    """`--date` 与 `--dates` 合并去重，保持给定顺序。"""
    out: list[str] = []
    if a.date:
        out.append(a.date)
    if a.dates:
        out.extend(d.strip() for d in a.dates.split(",") if d.strip())
    seen: set[str] = set()
    uniq = []
    for d in out:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="补齐全市场横截面（scan，幂等，支持历史日期）")
    ap.add_argument("--date", help="单个交易日（YYYY-MM-DD）")
    ap.add_argument("--dates", help="逗号分隔的多个交易日")
    ap.add_argument("--pause", type=float, default=1.5, help="天与天之间的静默秒数（抗限频）")
    ap.add_argument("--db", help="共享库路径")
    a = ap.parse_args(argv)

    days = parse_dates(a)
    if not days:
        print("错误：需要 --date 或 --dates", file=sys.stderr)
        return 1

    ok_days: list[str] = []
    fail: list[tuple[str, str]] = []
    t0 = time.time()
    hub = preflight(db_path=a.db) if a.db else preflight()
    with hub:
        for i, day in enumerate(days):
            if i and a.pause:
                time.sleep(a.pause)
            t = time.time()
            try:
                rows = hub.scan(day)
                ok_days.append(day)
                print(f"[OK]   {day}: {len(rows)} 行, {time.time() - t:.1f}s", flush=True)
            except Exception as exc:                       # noqa: BLE001
                fail.append((day, f"{type(exc).__name__}: {exc}"))
                print(f"[FAIL] {day}: {type(exc).__name__}: {exc}", flush=True)
                traceback.print_exc()

    print(f"\n完成：成功 {len(ok_days)} 天 / 失败 {len(fail)} 天，"
          f"耗时 {time.time() - t0:.1f}s")
    for day, msg in fail:
        print(f"  失败：{day} — {msg}", file=sys.stderr)
    if fail:
        print("提示：限频退避后重跑同一条命令即可，已成功的日子会命中缓存。",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
