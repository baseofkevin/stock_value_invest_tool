# -*- coding: utf-8 -*-
"""把「库里已有的残缺财报」标成 partial，让下次运行自动重取（**只改 coverage，不联网**）。

为什么需要这个脚本
------------------
2026-12-04 之前的入库口没有三表校验（见 `stock_data_fetch/stmt.py`）：上游降级时只回
一张表，`_merge_statements()` 合并出一行就算"取到了"，于是 `coverage` 记成完整覆盖
（`partial=0`）。这类残缺数据**永远不会自愈**——`hit()` 只看 `partial`，不看内容，
下次运行直接命中缓存，四个工具拿着缺表的 `raw_json` 算结论。

新校验只能拦住**新写入**。库里已经躺着的那批要一次性桥接：扫一遍 `finance`，凡是
某期缺表的票，把它的 finance 覆盖记录改标 `partial=1` + 写一条 `missing_stmt:` 洞。
之后 `run.py all` 走到这只票时命中不了缓存，会自己去重取（cycle 要 40 期、top 要 60 期，
上游一次就能把整段补齐），`merge()` 成功后 `partial` 自动回到 0、洞自动消失。

用法
----
    python3 -m scripts.mark_stmt_gaps              # 只打印，不改库（默认）
    python3 -m scripts.mark_stmt_gaps --apply      # 真正写入 coverage

幂等：已标过 partial 且原因相同的票会跳过，重复跑不会多写洞。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stock_data_fetch import coverage as C          # noqa: E402
from stock_data_fetch import db                      # noqa: E402
from stock_data_fetch import stmt as S              # noqa: E402
from stock_data_fetch.config import Config           # noqa: E402

FP = "type=all;fields=all"
"""覆盖口径。财报只有这一个指纹（期数不进 fp，见 `need.finance`）。"""


def scan(conn: sqlite3.Connection) -> dict[str, tuple[tuple[str, ...], list[str]]]:
    """`{代码: (缺哪几张表, 缺表的期)}`。一期一期看 `raw_json` 的键，不看结构列。"""
    per_sym: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in conn.execute("SELECT symbol, period, raw_json FROM finance"):
        per_sym[row["symbol"]].append((row["period"], row["raw_json"]))

    gaps: dict[str, tuple[tuple[str, ...], list[str]]] = {}
    for sym, rows in per_sym.items():
        rows.sort()
        bad: list[str] = []
        keys: set[str] = set()
        for period, raw in rows:
            gap = S.missing([{"raw_json": raw}])
            if gap:
                bad.append(period)
                keys.update(gap)
        if keys:
            gaps[sym] = (tuple(k for k in S.STMT_KEYS if k in keys), bad)
    return gaps


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="桥接：把缺表的财报覆盖标成 partial")
    ap.add_argument("--apply", action="store_true", help="真正写入（默认只打印）")
    ap.add_argument("--db", default=None, help="shared.db 路径（默认走 STOCKHUB_DB）")
    args = ap.parse_args(argv)

    conn = db.connect(args.db or Config.from_env().db_path)
    try:
        gaps = scan(conn)
        todo: list[tuple[str, str, tuple[str, ...], list[str]]] = []
        for sym, (keys, bad) in sorted(gaps.items()):
            cov = C.read(conn, "finance", sym, FP)
            why = S.describe(keys)
            if cov is not None and cov.partial and any(
                    h.reason == f"missing_stmt:{why}" for h in cov.detail):
                continue                                  # 已经标过，幂等
            todo.append((sym, why, keys, bad))

        print(f"finance 里缺表的股票 {len(gaps)} 只，需要改写 {len(todo)} 只"
              f"{'' if args.apply else '（预览，未写库）'}")
        for sym, why, _keys, bad in todo:
            print(f"  {sym}  {why} × {len(bad)} 期（{bad[0]}..{bad[-1]}）")

        if not args.apply:
            print("\n加 --apply 才会写库。")
            return 0

        with db.tx(conn):
            for sym, why, _keys, bad in todo:
                C.mark_partial(conn, "finance", sym, FP, why=why, span=(bad[0], bad[-1]))
        print(f"\n✅ 已改写 {len(todo)} 只的覆盖记录：下次运行会重取，补齐后自动清洞。")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
