"""量能曲线的取数 + 组装：`turnover_series()`（周）与 `day_series()`（日）。

## 为什么在这里，不在 web

这两条曲线**不是"展示"**：三条量能线（缩量 / 放量 / 天量）是从换手率序列
现算出来的派生值，口径必须与判定用的 `rules.volume_lines` 一模一样，否则会出现
"表里说平稳、图上说放量"。把算法放在展示层有两个后果：

1. `web/db.py` 里必须**再存一份**常量与取整方向（2026-12-04 之前就是这样，
   靠 `tests/test_web.py` 的几条断言把两边钉在一起，改一边忘一边要等测试挂）；
2. 换一个消费者（导出、命令行、另一个页面）就得把这段再抄一遍。

所以逻辑回到产出它的模块，`web` 只负责把返回的字典丢进模板。数据来源仍是
`shared.db` 的 `market_index_week` / `market_index_day`——那是本包自己写的原件表，
读它是"读自己的产出"，不违反"联网只走 stock_data_fetch"。

## 两条序列是**两条**，不是粗细两个版本

    周：一年 = 52 周，水位 = 近 52 周中位数，地量线 1.0%，取整 0.1% / 0.5%
    日：一年 = 252 个交易日，水位 = 近 252 日中位数，地量线 0.2%，
        取整 0.01% / 0.05%

日换手率按日累计，一周约等于五天之和，所以同分位的日值大致是周值的 1/5
（2026-11-24 用 3000 根真实日K实测：周中位 1.90 / 日 0.40）。两套线数值不可互换，
但**算法是同一份**（`rules.volume_lines` 的 `win/dry/step/heavy_step` 旋钮）。

## 容错

库不存在、表不存在、打不开、查出错 → 返回空壳（`n=0` / `available=False`），
页面少画一张图而不是 500。这是 `web/db.py` 那三条只读约定的延续，现在搬到这里，
消费者（web）不需要再包一层 try。
"""

from __future__ import annotations

from stock_data_fetch.clock import market_today

import datetime as dt
import sqlite3
import statistics
from pathlib import Path

from . import config
from . import rules

TURNOVER_WEEKS = 260
"""画多少根周线 = 5 年。

这个窗口只管画多点历史，不决定"地量/天量"那条线（那由 `rules.TURNOVER_HEAVY_WIN`
= 52 周决定）。分位仍算出来当参考值，图上不画。
"""

TURNOVER_DAYS = 250
"""日线视图画多少个交易日 ≈ 1 年。

日线不用周线那个 260 根的窗口：260 个**交易日**只有一年出头，画成折线已经很密，
再放长就看不见日与日的差别，日视图也就失去了意义。想看更长历史用周视图。
"""

TURNOVER_DAY_WIN = 252
"""日口径的水位窗口：近 252 个交易日 ≈ 1 年。

与 `rules.TURNOVER_HEAVY_WIN = 52` 是**同一段时间的两种刻度**，不是两个规则。
"""

TURNOVER_DAY_DRY_LINE = 0.2
"""日口径地量线（%）。

周口径 1.0% 取的是"十年 10% 分位"；日换手率按日累计，一周约等于五天之和，
所以同分位的日值大致是周值的 1/5。2026-11-24 用 3000 根真实日K（2014-07 起）实测：

| | 中位 | 10% 分位 |
|---|---|---|
| 周（601 周） | 1.90 | 1.17 |
| 日（3000 日） | 0.40 | 0.24 |

同分位比值 0.21。周口径的 1.0 压在它自己 10% 分位（1.17）下方，所以日口径同样
取在日频 10% 分位（0.24）下方一点：0.2。两边是同一个逻辑——"缩到十年少见的
位置才算地量"，不是简单按五分之一折算。只影响日视图，不影响任何判定。
"""

#: 有知有行给全市场温度划的温带：0–30 低估、30–70 中估、70–100 高估。
#:
#: 这是**上游的定义**，不是本项目的判断阈值。温度只画在图上、不参与三路
#: 判定，所以它属于展示口径，和 `TURNOVER_DAY_DRY_LINE` 一样留在本模块，
#: 不进 `rules.py`。
TEMP_BAND_LOW = 30
TEMP_BAND_HIGH = 70

WEEK_MAX_N = 2000
"""周线窗口一次最多画多少根（`start` + `end` 都给了时作上限）。

260 周摊在 1000px 上已经 3.8px/根，再多就只剩一团墨；2000 根只是防呆上限
（全表 600 多根），别指望真用它看全体历史——那是表格和翻页的事。
"""

DAY_MAX_N = 1300
"""日视图一次最多画多少根。「5 年」那档是 1250 根，留 50 根余量。

上限不是怕慢（1250 根连滚动三线约 110ms），是怕线太密：1300 根摊在 1000px 上
已经 1.3 点/像素。想看更早的用"看这天以前"跳过去。
"""

_DAY_STEP = 100
_DAY_HEAVY_STEP = 20
"""日口径的取整粒度：0.01% / 0.05%。

周口径是 0.1% / 0.5%（`step=10` / `heavy_step=2`），按量级等比例缩到 1/10。
不这么缩日线会退化成一根根台阶：日换手率常在 0.4~0.8 之间，按 0.1 取整只剩
四五个可能取值。
"""

_INDEX = "sh000300"
"""量能曲线画的是沪深300 的换手率——它是"全市场水位"最稳的代表。"""

_COLS = "date, turnover, pct_chg, close"


def _read(path: str | Path | None):
    """只读打开 `shared.db`；不存在 / 打不开 → None。"""
    p = Path(path or config.shared_db())
    if not p.exists():
        return None
    try:
        return sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def _window(conn, *, table: str, n: int, lookback: int,
            start: str | None, end: str | None) -> tuple[list, int, str | None, str | None]:
    """按四种口子捞一段，并返回"为了算线而多捞的那截"在列表里的下标。

    | 传入 | 画哪一段 |
    |---|---|
    | 都不传 | 最后 `n` 根 |
    | 只给 `end` | `end`（含）往前 `n` 根 |
    | 只给 `start` | `start`（含）往后 `n` 根 |
    | 两个都给 | 这段区间的全部，`n` 只作上限 |

    **向左多捞 `lookback` 根**：窗口最左那根的三条线也要有完整窗口，否则图左端
    会出现一段"窗口不够、线偏低"的假台阶。多捞的那截只用来算线，不返回。

    四种分支都用 `desc + limit` 命中尾部（或前部）再 reverse，是为了让 SQLite
    走主键索引；换成 `asc + offset` 会全表扫。
    """
    base = f"from {table} where symbol=? and turnover is not null"
    bounds = conn.execute(
        f"select min(date), max(date) {base}", (_INDEX,)).fetchone()
    db_first, db_last = bounds[0], bounds[1]

    if start and end:
        span = conn.execute(
            f"select count(*) {base} and date >= ? and date <= ?",
            (_INDEX, start, end)).fetchone()[0]
        rows = conn.execute(
            f"select {_COLS} {base} and date <= ? order by date desc limit ?",
            (_INDEX, end, span + lookback)).fetchall()
        rows.reverse()
        offset = max(0, len(rows) - span)
    elif start:
        pre = conn.execute(
            f"select {_COLS} {base} and date < ? order by date desc limit ?",
            (_INDEX, start, lookback)).fetchall()
        pre.reverse()
        body = conn.execute(
            f"select {_COLS} {base} and date >= ? order by date asc limit ?",
            (_INDEX, start, n)).fetchall()
        rows = pre + body
        offset = len(pre)
    elif end:
        rows = conn.execute(
            f"select {_COLS} {base} and date <= ? order by date desc limit ?",
            (_INDEX, end, n + lookback)).fetchall()
        rows.reverse()
        offset = max(0, len(rows) - n)       # 数据不足 n 根时 offset 会是负数，别去裁左端
    else:
        rows = conn.execute(
            f"select {_COLS} {base} order by date desc limit ?",
            (_INDEX, n + lookback)).fetchall()
        rows.reverse()
        offset = max(0, len(rows) - n)
    return rows, offset, db_first, db_last


def turnover_series(n: int = TURNOVER_WEEKS, db: str | Path | None = None,
                    today: str | None = None, *, start: str | None = None,
                    end: str | None = None) -> dict:
    """沪深300 某一段**周线**换手率 + 逐周三档线 + 周收盘价。读不到就给空壳。

    `dry_line` 是一个数（1%）；`low` / `high` / `heavy` 都是**逐周**的值——
    缩量线 / 放量线 / 天量线 = 该周往前 52 周的换手中位数 × 0.9 / 1.1 / 1.5，
    所以图上它们是三条跟着市场起伏的折线。`q10` / `q90` / `q95` 只是同期分位，
    留给需要"排第几"的地方参考，图上不画。

    收盘价是给同一张图画「价」用的：量能和价格共用一根时间轴，才能看出放量
    到底是涨着放还是跌着放。

    `partial_index` 指向「本周还没走完」的那根（周中才有，周五盘后为 None）。
    它照样画（价格是真的），但量能不能按它判，页面上画成空心点、悬停说明。
    """
    empty = {"weeks": [], "q10": None, "q90": None, "q95": None,
             "dry_line": rules.TURNOVER_DRY,
             "low_line": None, "high_line": None, "heavy_line": None,
             "low_series": [], "high_series": [], "heavy_series": [],
             "median52": None, "partial_index": None,
             "n": 0, "latest": None, "latest_value": None,
             "latest_close": None, "close_min": None, "close_max": None,
             "first": None, "db_first": None, "db_last": None}

    conn = _read(db)
    if conn is None:
        return empty
    win = rules.TURNOVER_HEAVY_WIN
    n = max(win, min(int(n), WEEK_MAX_N))
    try:
        rows, offset, db_first, db_last = _window(
            conn, table="market_index_week", n=n, lookback=win,
            start=start, end=end)
    except sqlite3.Error:
        return empty
    finally:
        conn.close()
    if not rows or offset >= len(rows):
        return empty

    vals = [float(t) for _, t, _, _ in rows]
    total = len(rows)
    # 最后一根如果是「本周至今」，它自己的几天换手不能参与自己的 52 周中位——
    # 那是拿一天的量去拉低水位。按"不含它自己"算，等于这条线停在上一完整周，
    # 与 `rules.split_partial` 摘掉它再判的口径完全一致。
    # 只认**全表最后一根**：翻到 2019 年的窗口时，末尾那根早就定稿了。
    last_day = str(rows[-1][0])
    part_idx = (total - 1
                if last_day == str(db_last)
                and rules.is_running_week(last_day, today) else None)
    lines = [rules.volume_lines(vals[:i] if i == part_idx else vals[:i + 1])
             for i in range(total)]
    low = [None if x is None else x["low"] for x in lines]
    high = [None if x is None else x["high"] for x in lines]
    heavy = [None if x is None else x["heavy"] for x in lines]
    cut = slice(offset, None)
    rows, vals = rows[cut], vals[cut]
    low, high, heavy = low[cut], high[cut], heavy[cut]
    # 截断后再把下标挪回窗口内（`offset` 之前那截只用来算线）
    if part_idx is not None:
        part_idx -= offset
        if part_idx < 0:
            part_idx = None
    closes = [float(c) for _, _, _, c in rows if c is not None]
    recent = vals[-win:]
    return {
        "weeks": [{"date": str(d), "turnover": round(float(t), 2),
                   "pct_chg": None if c is None else round(float(c), 2),
                   "close": None if k is None else round(float(k), 2)}
                  for d, t, c, k in rows],
        "q10": round(rules.quantile(vals, 10), 2),
        "q90": round(rules.quantile(vals, 90), 2),
        "q95": round(rules.quantile(vals, 95), 2),
        "dry_line": rules.TURNOVER_DRY,
        "low_line": low[-1],
        "high_line": high[-1],
        "heavy_line": heavy[-1],
        "low_series": low,
        "high_series": high,
        "heavy_series": heavy,
        "median52": round(statistics.median(recent), 2) if len(recent) >= 26 else None,
        "partial_index": part_idx,
        "n": len(rows),
        "latest": str(rows[-1][0]),
        "latest_value": round(float(rows[-1][1]), 2),
        "latest_close": None if rows[-1][3] is None else round(float(rows[-1][3]), 2),
        "close_min": round(min(closes), 2) if closes else None,
        "close_max": round(max(closes), 2) if closes else None,
        # 这一段的两头，外加全表的两头——前端靠后者决定"前一段/后一段"置不置灰。
        "first": str(rows[0][0]),
        "db_first": str(db_first) if db_first else None,
        "db_last": str(db_last) if db_last else None,
    }


def day_series(n: int = TURNOVER_DAYS, db: str | Path | None = None,
               today: str | None = None, *, start: str | None = None,
               end: str | None = None) -> dict:
    """沪深300 某一段**交易日**的日换手率 + 日收盘 + 逐日三档线。

    与 `turnover_series()` 是两条独立序列、两套口径（见模块头），不是粗细版本。

    `rank` 是**每点相对它自己往前 252 个交易日**的分位，不是相对所选窗口。否则
    跨度从 1 年切到 5 年，悬停里那句"近 1 年 X% 分位"就变成了"近 5 年"，同一根
    日K 的说法跟着窗口漂。

    **不参与判定**：判定仍走 `rules.sentiment()` 的周口径。日视图只是背景细节，
    页面上写明这一点，所以图和表不会出现"图上放量、表里平稳"的错觉——那不是
    矛盾，是两个刻度。

    表不存在（还没跑过带日K 的新版 trend）→ `available=False`，页面把"日"按钮
    置灰并说明怎么补，而不是画一张空图。
    """
    empty = {"available": False, "points": [], "n": 0,
             "dry_line": TURNOVER_DAY_DRY_LINE,
             "low_line": None, "high_line": None, "heavy_line": None,
             "low_series": [], "high_series": [], "heavy_series": [],
             "median": None, "q90": None,
             "latest": None, "latest_value": None, "latest_close": None,
             "first": None, "db_first": None, "db_last": None,
             "is_today": False}

    conn = _read(db)
    if conn is None:
        return empty
    win = TURNOVER_DAY_WIN
    n = max(20, min(int(n), DAY_MAX_N))
    try:
        if not conn.execute(
                "select 1 from sqlite_master where type='table' "
                "and name='market_index_day'").fetchone():
            return empty
        rows, offset, db_first, db_last = _window(
            conn, table="market_index_day", n=n, lookback=win,
            start=start, end=end)
    except sqlite3.Error:
        return empty
    finally:
        conn.close()
    if not rows or offset >= len(rows):
        return empty

    vals = [float(t) for _, t, _, _ in rows]
    kw = {"win": win, "dry": TURNOVER_DAY_DRY_LINE,
          "step": _DAY_STEP, "heavy_step": _DAY_HEAVY_STEP}
    lines = [rules.volume_lines(vals[:i + 1], **kw) for i in range(len(vals))]
    low = [None if x is None else x["low"] for x in lines]
    high = [None if x is None else x["high"] for x in lines]
    heavy = [None if x is None else x["heavy"] for x in lines]
    # 分位按"该点往前 252 个交易日"算（含窗口外那截 lookback），切窗口不改变它。
    ranks = [round(sum(1 for x in vals[max(0, i - win + 1):i + 1] if x < cur)
                   / len(vals[max(0, i - win + 1):i + 1]) * 100)
             for i, cur in enumerate(vals)]

    cut = slice(offset, None)
    rows, vals = rows[cut], vals[cut]
    low, high, heavy = low[cut], high[cut], heavy[cut]
    ranks = ranks[offset:]

    ref = today or market_today().isoformat()
    last_date = str(rows[-1][0])
    recent = vals[-win:]
    return {
        "available": True,
        "points": [{"date": str(d), "turnover": round(float(t), 2),
                    "pct_chg": None if c is None else round(float(c), 2),
                    "close": None if k is None else round(float(k), 2),
                    "rank": rk}
                   for (d, t, c, k), rk in zip(rows, ranks)],
        "dry_line": TURNOVER_DAY_DRY_LINE,
        "low_line": low[-1],
        "high_line": high[-1],
        "heavy_line": heavy[-1],
        "low_series": low,
        "high_series": high,
        "heavy_series": heavy,
        "median": round(statistics.median(recent), 2) if len(recent) >= 126 else None,
        "q90": round(rules.quantile(vals, 90), 2),
        "n": len(rows),
        "latest": last_date,
        "latest_value": round(float(rows[-1][1]), 2),
        "latest_close": None if rows[-1][3] is None else round(float(rows[-1][3]), 2),
        # 这一段的两头，外加全表的两头——前端靠后者决定"前一段/后一段"该不该置灰。
        "first": str(rows[0][0]),
        "db_first": str(db_first) if db_first else None,
        "db_last": str(db_last) if db_last else None,
        # 最后一根是不是"今天"。日K 收盘才定稿，盘中跑出来的那根不完整，
        # 页面据此提示一句，但不改任何值、不判档。
        "is_today": last_date == ref,
    }


def temperature_series(n: int = TURNOVER_WEEKS, db: str | Path | None = None,
                       *, start: str | None = None,
                       end: str | None = None) -> dict:
    """全市场温度 + 万得全A，按**量能周线的同一批日期**对齐。

    为什么按 `market_index_week` 的日期对齐：两张图共用一根 X 轴，温度必须和
    换手率落在同一列。有知有行自己的周网格也是「周五或节前最后一个交易日」，
    与东财周K 同源；但**春节、国庆那种被砍短的周它整周不记**（近 260 周里 16
    周如此）。这里不猜、也不取最近值硬补：缺就是 `None`，前端 `spanGaps` 连
    过去。把三周前的温度贴到本周，比留个缺口更失真。

    读不到（还没跑过带温度的新版、表不存在、库打不开）→ 空壳，页面少画两条线，
    不给 500；这与 `turnover_series()` 的容错是同一套约定。
    """
    empty = {"available": False, "weeks": [], "degree": [], "wind_all_a": [],
             "n": 0, "band_low": TEMP_BAND_LOW, "band_high": TEMP_BAND_HIGH}

    conn = _read(db)
    if conn is None:
        return empty
    # 与 turnover_series() 用同一条下限：那边 n 会被 `TURNOVER_HEAVY_WIN`(52)
    # 抬起，这边不跟着抬，`week_payload(n=3)` 就会给出 3 根温度配 5 根换手率
    # ——两条线错位比缺数据更难发现。
    n = max(rules.TURNOVER_HEAVY_WIN, min(int(n), WEEK_MAX_N))
    try:
        if not conn.execute(
                "select 1 from sqlite_master where type='table' "
                "and name='market_temp_week'").fetchone():
            return empty
        rows, offset, _, _ = _window(
            conn, table="market_index_week", n=n, lookback=0,
            start=start, end=end)
        if not rows or offset >= len(rows):
            return empty
        dates = [str(r[0]) for r in rows][offset:]
        # 全表 1000 行出头，整表读进内存比拼 260 个占位符干净，也不受
        # SQLITE_MAX_VARIABLE_NUMBER 影响。
        temp = {str(d): (deg, wa) for d, deg, wa in conn.execute(
            "select date, degree, wind_all_a from market_temp_week")}
    except sqlite3.Error:
        return empty
    finally:
        conn.close()

    degree, wind = [], []
    for d in dates:
        deg, wa = temp.get(d, (None, None))
        degree.append(None if deg is None else int(deg))
        wind.append(None if wa is None else round(float(wa), 2))
    return {"available": any(x is not None for x in degree),
            "weeks": dates, "degree": degree, "wind_all_a": wind,
            "n": len(dates),
            "band_low": TEMP_BAND_LOW, "band_high": TEMP_BAND_HIGH}


def latest_temperature(db: str | Path | None = None) -> dict | None:
    """最新一期的全市场温度，给首页横幅上的数字标签用。

    与 `temperature_series()` 同一个库、同一套分档（30 / 70），区别只是这里
    只要一行。**跳过 `degree is null`**：上游第一行 2004-12-31 没有温度，直接
    `order by date desc limit 1` 会拿到空值，把整块标签藏掉。

    读不到 / 没表 / 一行都没有 → `None`，页面不摆这块标签，不给 500。
    """
    conn = _read(db)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "select date, degree, wind_all_a from market_temp_week "
            "where degree is not null order by date desc limit 1").fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row:
        return None
    degree = int(row[1])
    if degree < TEMP_BAND_LOW:
        band, label = "low", "低估"
    elif degree >= TEMP_BAND_HIGH:
        band, label = "high", "高估"
    else:
        band, label = "mid", "中估"
    return {"date": str(row[0]), "degree": degree,
            "wind_all_a": None if row[2] is None else round(float(row[2]), 2),
            "band": band, "band_label": label,
            "band_low": TEMP_BAND_LOW, "band_high": TEMP_BAND_HIGH}


def temperature_map(db: str | Path | None = None) -> dict[str, dict]:
    """`date -> {degree, wind_all_a, band, band_label}`，给表格按基准日查。

    首页「近 8 周怎么变的」和历史页「全部记录」都是按**基准日**一行；温度、
    万得全A 是同一周的另一份读数，键就是那一周的最后交易日。**只按日期精确
    匹配**：补跑的基准日不是周五、或者上游那周没记录，查不到就是查不到，
    表格显示「—」，不拿邻近周顶替（那会让一行里两个日期悄悄错开）。

    读不到 / 没表 → 空字典，表格照常显示其它列。
    """
    conn = _read(db)
    if conn is None:
        return {}
    try:
        rows = conn.execute(
            "select date, degree, wind_all_a from market_temp_week").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    out = {}
    for d, deg, wa in rows:
        if deg is None:
            continue
        degree = int(deg)
        if degree < TEMP_BAND_LOW:
            band, label = "low", "低估"
        elif degree >= TEMP_BAND_HIGH:
            band, label = "high", "高估"
        else:
            band, label = "mid", "中估"
        out[str(d)] = {"degree": degree,
                       "wind_all_a": None if wa is None else round(float(wa), 2),
                       "band": band, "band_label": label}
    return out


def week_payload(n: int = TURNOVER_WEEKS, db: str | Path | None = None,
                 today: str | None = None, *, start: str | None = None,
                 end: str | None = None) -> dict:
    """周视图的完整载荷 = 量能 + 温度叠加。

    温度是同一根 X 轴上的另一条线，两者**必须来自同一个窗口**，否则翻页之后
    温度和换手率会错位。合成一个 dict 是为了让首屏和 `/trend/week.json` 走同
    一条路径：两处各拼一次，迟早漏一处——这个仓库已经为此付过学费。
    """
    out = turnover_series(n=n, db=db, today=today, start=start, end=end)
    out["temperature"] = temperature_series(n=n, db=db, start=start, end=end)
    return out


__all__ = ["turnover_series", "day_series", "temperature_series", "week_payload",
           "TURNOVER_WEEKS", "TURNOVER_DAYS",
           "TURNOVER_DAY_WIN", "TURNOVER_DAY_DRY_LINE", "WEEK_MAX_N", "DAY_MAX_N",
           "TEMP_BAND_LOW", "TEMP_BAND_HIGH", "latest_temperature",
           "temperature_map"]
