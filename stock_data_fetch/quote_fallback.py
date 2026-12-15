# -*- coding: utf-8 -*-
"""盘中 quote 不可联网时，用库内原件事后合成某一天的行情快照。

## 为什么需要它

`quote` 域是**实时行情**，上游没有历史版本，所以 `hub.check_online()` 在交易时段
一律拦住它（`hub._HISTORY_DOMAINS` 故意不含 quote）。这条规则本身是对的：
盘中拿到的价格不能冒充昨天收盘价。

但质量 / 估值工具在盘中要的是**上一个交易日**的报告，而它们真正从 quote 里拿的
只有两样：**股本**（用于市值、每股现金底线）与**兜底价格**。前者变化很慢，
最近一次 quote 里有；后者在 `kline` 里本来就有那天的收盘价。于是没必要为了一个
实时报价让整份报告失败。

本模块只做**读取 + 合成**，不联网、不写 shared.db：

* 收盘价 → `kline`（raw，不复权，与估值/选股/顶部同一口径）；
* 总股本 → 最近一条 `quote.total_shares`；没有时退到同日 `valuation.total_mv / 收盘价`；
* 流通股本 → 最近一条 `quote.float_shares`；没有时按该行 quote 的 `circ_mv / price` 反推。

所以合成行的 `src` 以 `derived:` 开头，调用方据此在报告上标明口径，不能把它
当成上游返回的实时行情。真实 quote 能取到时，本模块不参与。
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .clock import market_now_iso


def _num(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None                 # 过滤 NaN


def _shares_from_valuation(conn: sqlite3.Connection, symbol: str,
                           day: str, close: float) -> float | None:
    """同日估值序列的 `total_mv / 收盘价`。估值域是周频，没那天就返回 None。"""
    row = conn.execute(
        "SELECT total_mv FROM valuation WHERE symbol=? AND trade_date=?",
        (symbol, day)).fetchone()
    if not row or not row[0]:
        return None
    mv = _num(row[0])
    return (mv / close) if (mv and close > 0) else None


def asof(conn: sqlite3.Connection, symbol: str, day: str) -> dict[str, Any] | None:
    """用 `day` 的 K 线收盘 + 最近一次 quote 的股本合成一行 quote。

    返回的字典列名与 `quote` 表一致（归一列名），可直接交给上层做 `_back_translate()`。
    缺少 `day` 的收盘价、或拿不到任何股本口径时返回 None——不猜股本，也不拿别的
    日子的价格顶替。
    """
    row = conn.execute(
        "SELECT close FROM kline WHERE symbol=? AND date=?", (symbol, day)).fetchone()
    close = _num(row[0]) if row else None
    if close is None or close <= 0:
        return None

    prev_row = conn.execute(
        "SELECT close FROM kline WHERE symbol=? AND date<? ORDER BY date DESC LIMIT 1",
        (symbol, day)).fetchone()
    prev_close = _num(prev_row[0]) if prev_row else None

    qrow = conn.execute("SELECT * FROM quote WHERE symbol=?", (symbol,)).fetchone()
    q = dict(qrow) if qrow is not None else {}

    total_shares = _num(q.get("total_shares"))
    if not total_shares:
        total_shares = _shares_from_valuation(conn, symbol, day, close)

    float_shares = _num(q.get("float_shares"))
    if not float_shares:
        # quote 行里只有市值，没有流通股本时，用该行自己的价格反推；只在同一行
        # 的价格有效时这么做，避免把别的日子的市值套到今天的价格上。
        q_price = _num(q.get("price"))
        q_circ = _num(q.get("circ_mv"))
        if q_price and q_price > 0 and q_circ and q_circ > 0:
            float_shares = q_circ / q_price

    if not total_shares or total_shares <= 0:
        return None

    total_mv = close * total_shares
    circ_mv = (close * float_shares) if float_shares else None
    pct_chg = (((close - prev_close) / prev_close * 100.0)
               if (prev_close and prev_close > 0) else None)

    return {
        "symbol": symbol,
        "trade_date": day,
        "price": close,
        "prev_close": prev_close,
        "pct_chg": pct_chg,
        "volume": None,
        "amount": None,
        "turnover": None,
        "float_shares": float_shares,
        "total_shares": total_shares,
        "total_mv": total_mv,
        "circ_mv": circ_mv,
        # PE/PB 不沿用旧 quote：它们是上一日的口径，不能冒充 day 的估值。
        "pe_ttm": None,
        "pb": None,
        "src": "derived:kline_close+quote_shares",
        "updated_at": market_now_iso(),
    }
