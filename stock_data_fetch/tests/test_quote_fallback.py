# -*- coding: utf-8 -*-
"""盘中 quote 回退测试：用 K 线收盘 + 已存股本合成目标日行情。默认离线。

跑法：

    cd /home/kevin/MyData/stock_value_invest_tool && \
        python3 -m stock_data_fetch.tests.test_quote_fallback

覆盖 `quote_fallback.asof()` 的三种股本来源与两种缺数据情形，以及回退行必须
带 `derived:` 口径标记（上层据此在报告里写"收盘价"而不是"实时价"）。
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent
sys.path.insert(0, str(PROJECT))

from stock_data_fetch.quote_fallback import asof                # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE kline(symbol TEXT, date TEXT, close REAL);
    CREATE TABLE quote(symbol TEXT, trade_date TEXT, price REAL, prev_close REAL,
                       pct_chg REAL, volume REAL, amount REAL, turnover REAL,
                       float_shares REAL, total_shares REAL, total_mv REAL,
                       circ_mv REAL, pe_ttm REAL, pb REAL, src TEXT,
                       updated_at TEXT);
    CREATE TABLE valuation(symbol TEXT, trade_date TEXT, total_mv REAL);
    """)
    return c


def main() -> int:
    print("\nquote 回退：股本来自最近一次 quote")
    c = conn()
    c.executemany("INSERT INTO kline VALUES(?,?,?)", [
        ("sz301041", "2026-12-11", 26.92),
        ("sz301041", "2026-12-14", 26.92),
    ])
    c.execute(
        "INSERT INTO quote(symbol,trade_date,price,total_shares,float_shares,"
        "circ_mv,src,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        ("sz301041", "2026-12-11", 26.92, 106680000.0, 79002839.0,
         2127000000.0, "tencent", "2026-12-11T15:31:32+08:00"))
    row = asof(c, "sz301041", "2026-12-14")
    check("能合成目标日行情", row is not None)
    if row:
        check("价格取目标日 K 线收盘", row["price"] == 26.92, str(row["price"]))
        check("总股本取已存 quote", row["total_shares"] == 106680000.0)
        check("总市值 = 收盘 × 总股本",
              abs(row["total_mv"] - 26.92 * 106680000.0) < 1e-6,
              str(row["total_mv"]))
        check("流通市值 = 收盘 × 流通股本",
              abs(row["circ_mv"] - 26.92 * 79002839.0) < 1e-6)
        check("昨收取上一根 K 线", row["prev_close"] == 26.92)
        check("口径标记以 derived: 开头",
              str(row["src"]).startswith("derived:"), str(row["src"]))
        check("不沿用旧 quote 的 PE/PB", row["pe_ttm"] is None and row["pb"] is None)

    print("\nquote 回退：没有 quote 时从同日估值反推股本")
    c2 = conn()
    c2.execute("INSERT INTO kline VALUES('sz301041','2026-12-14',26.92)")
    c2.execute("INSERT INTO valuation VALUES('sz301041','2026-12-14',2871825600.0)")
    row2 = asof(c2, "sz301041", "2026-12-14")
    check("能从 valuation.total_mv 反推总股本", row2 is not None)
    if row2:
        check("反推总股本 ≈ 市值 / 收盘",
              abs(row2["total_shares"] - 2871825600.0 / 26.92) < 1.0,
              str(row2["total_shares"]))
        check("没有流通股本时不编造 circ_mv", row2["circ_mv"] is None)

    print("\nquote 回退：缺数据时不猜")
    c3 = conn()
    c3.execute("INSERT INTO kline VALUES('sz301041','2026-12-14',26.92)")
    check("既无 quote 也无估值 → None", asof(c3, "sz301041", "2026-12-14") is None)
    c4 = conn()
    c4.execute("INSERT INTO quote(symbol,total_shares) VALUES('sz301041',106680000.0)")
    check("没有目标日 K 线 → None", asof(c4, "sz301041", "2026-12-14") is None)

    print(f"\n通过 {PASS} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
