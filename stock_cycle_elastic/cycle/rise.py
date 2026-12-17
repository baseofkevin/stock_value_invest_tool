"""涨因拆解：把「一段涨幅」拆成 **营收 / 利润率 / 大盘 / 情绪** 四段。

## 为什么是这四项

股价（市值）可以写成两个恒等式，两条都成立：

    市值 = 营收TTM × PS        市值 = 扣非净利TTM × 扣非倍数
    扣非净利 = 营收 × 扣非净利率

于是任何一段涨幅 T = ln(市值_顶 / 市值_底) 都能**精确**拆成：

    T = 营收项 R + 利润率项 P + 大盘项 M + 情绪项 S

    R = ln(营收_顶 / 营收_底)                    ← 「营业收入」泳道
    P = ln(净利率_顶 / 净利率_底) = ln(扣非_顶/扣非_底) − R   ← 「扣非净利润」÷「营业收入」
    M = β × ln(沪深300_顶 / 沪深300_底)          ← 「沪深300」泳道，β 用窗口内周收益回归
    S = T − R − P − M                            ← 「PS / PE」泳道里除大盘以外的部分

四项相加**恒等于** T，不是加权、不是拟合。所以图上看到"营收没动、扣非暴跌、
PS 翻了三倍"，表里那行的 R+P 就必然是负的、S 必然占满 —— 图和表不会打架。

四项的好处是每一段都能落到一条泳道上，读者能自己验算；代价是
`P` 需要底和顶的扣非都为正（底部亏损时无对数），此时退回归母净利，
两者都不可用时标「利润率不可拆」—— **不含糊地用 0 顶替**。

## 判档（四档 + 三面旗）

档位只看一件事：**基本面（R+P）占总涨幅 T 的几成**（记 `f`）。

    Ⅰ 景气扩张   f ≥ 0.6 且 营收贡献占基本面一半以上   —— 量在涨
    Ⅱ 弹性兑现   f ≥ 0.6 且 利润率贡献占基本面一半以上 —— 价/成本在涨，周期股的正脸
    Ⅲ 估值先行   0.2 ≤ f < 0.6                        —— 业绩只给了一部分，其余靠倍数
    Ⅳ 纯情绪     f < 0.2                              —— 再按「峰值后 104 周兑现率」分已兑现/未兑现

三面旗是可叠加的风险提示，不改变档位：

    现金未跟上   利润率在涨（P>10%），但经营现金流 TTM 涨幅不到 P 的 30%
    利润率驱动   营收贡献不足基本面的 20%，全靠利润率 —— 多半是涨价或费用，不是需求
    ROE 恶化     ln(PE)−ln(PB) 上升超过 0.25（= ROE 跌超 22%），倍数扩张来自分母变差

## 边界（写在代码里，也写在页面脚注里）

* **估值序列起于 2018-01**（东财 RPT_VALUEANALYSIS_DET 的上限），更早的顶
  （2014/2015）不在库内，所以叫「覆盖期内」不叫「全历史」。
* 财报按 **InfoPublDate（披露日）**对齐，不用报告期末 —— 否则等于让市场提前
  1~4 个月知道业绩，回看时会凭空多出"业绩先行"的假结论。
* 顶层设计见 `ARCHITECTURE.md`：本文件**纯计算**，入参是行、出参是结论，
  不连库、不联网、不 import render，因此可以离线单测（`tests/test_rise.py`）。
"""

from __future__ import annotations

import datetime as dt
import math

# ---------------------------------------------------------------------------
# 参数（不是 config.py 里的 11 个判定阈值 —— 那是「周期弹性初筛」的判定，
# 这里是「涨因拆解」的判据，两套互不覆盖。README.md「涨因拆解」有全表。）
# ---------------------------------------------------------------------------

#: 找顶：左右各 13 周内最高
PEAK_WIN = 13
#: 找底：向前最多 104 周（2 年）
PEAK_LOOKBACK = 104
#: 顶 / 底至少差 1.5 倍，否则不算"一段行情"
PEAK_MIN_RISE = 1.5
#: 顶之后 26 周内至少回撤 25%，否则可能是中途整理不是顶
PEAK_MIN_DRAWDOWN = 0.25
#: 两个顶至少隔 26 周
PEAK_GAP = 26
#: 最多保留 8 个顶（按市值从大到小取，再按时间排）。
#: 2026-12-05 由 4 改 8：31 只实测里 14 只的候选超过 4 段（最多的一只有 11 段），
#: 按 4 截断等于把早年那些真高点从图上抹掉，人一看"历史高点没标"。
PEAK_TOP_N = 8
#: 灰点门槛：只标"接近历史高位"的局部最高（市值 ≥ 全序列最高市值的这个比例）。
#: 不设这个门槛不行——457 周里 ±13 周的局部最高有几十个，全点出来就是噪音，
#: 图和表都读不了。0.6 的含义：历史上到过最高市值六成以上的那几个高点。
UNMARKED_SHARE = 0.6

#: 兑现检验：峰值后 104 周
VERIFY_WEEKS = 104
#: 兑现检验的"峰值隐含净利"用峰值前 260 周的中位倍数折算
VERIFY_MEDIAN_WINDOW = 260
#: 兑现率 ≥ 0.8 记为「已兑现」
VERIFY_PASS = 0.8

#: β 回归窗口（周）与最少样本
BETA_WINDOW = 104
BETA_MIN_PAIRS = 30
BETA_FLOOR = 0.3
BETA_CEIL = 2.0

#: 扣非倍数超过 150 倍视为失真，不进中位数
MULTIPLE_EXTREME = 150.0

#: 档位阈值：基本面占比
TIER_BASIC_SHARE = 0.6
TIER_PARTIAL_SHARE = 0.2
#: Ⅰ/Ⅱ 的分界：利润率贡献占基本面的一半
TIER_MARGIN_HALF = 0.5

#: 旗：现金涨幅至少要跟上利润率涨幅的这个比例
FLAG_CASH_RATIO = 0.3
#: 旗：营收贡献低于基本面的这个比例 → 「利润率驱动」
FLAG_MARGIN_ONLY = 0.2
#: 旗：ln(PE)−ln(PB) 超过这个值 → ROE 恶化（对数差 ≈ ROE 跌幅）
FLAG_ROE_DROP = 0.25

#: 一个月按 45 天补披露日（极少见：上游没给 InfoPublDate 的老行）
PUBLISH_FALLBACK_DAYS = 45


# ---------------------------------------------------------------------------
# 小工具（全部纯函数）
# ---------------------------------------------------------------------------


def _num(v):
    """上游的数是浮点、字符串或 None，统一成 float | None。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _date(v):
    """`2016-03-31` / `2016/03/31 00:00:00 +0800 CST` → date。"""
    if not v:
        return None
    text = str(v)[:10].replace("/", "-")
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        return None


def _median(values):
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None
    n = len(clean)
    return clean[n // 2] if n % 2 else (clean[n // 2 - 1] + clean[n // 2]) / 2.0


def ttm(cumulative, period):
    """累计值 → TTM：本期累计 + 上年年报 − 上年同期。

    只认**累计**口径（年报/中报/季报都是年初至今）。上游若给的就是单季，
    这里会算错——所以调用方只传 `OperatingRevenue` / `NPDeductNonRecurringPL`
    / `NetOperateCashFlow` 这类明确标注"累计"的字段。
    """
    value = cumulative.get(period)
    if value is None:
        return None
    if period[5:7] == "12":
        return value
    last_year = int(period[:4]) - 1
    prev_same = cumulative.get(f"{last_year}{period[4:]}")
    prev_annual = cumulative.get(f"{last_year}-12-31")
    if prev_same is None or prev_annual is None:
        return None
    return value - prev_same + prev_annual


# ---------------------------------------------------------------------------
# 序列组装
# ---------------------------------------------------------------------------


def _fundamentals(finance):
    """财报三表 → 按披露日排序的 TTM 序列。

    返回 `[{pub, period, rev, ded, cf, npt, margin, shares, gm, eps}]`：
    `ded` 扣非净利TTM、`npt` 归母净利TTM（P 的退路）、`shares` 实收资本（股本）；
    `gm` 毛利率TTM、`eps` 基本每股收益TTM（解释泳道，不参与四段归因）。
    """
    income = finance.get("income") or []
    balance = finance.get("balance") or []
    cashflow = finance.get("cashflow") or []

    rev, ded, npt, cf, cost, eps = {}, {}, {}, {}, {}, {}
    pub = {}
    for row in income:
        period = row.get("period")
        if not period:
            continue
        rev[period] = _num(row.get("OperatingRevenue"))
        ded[period] = _num(row.get("NPDeductNonRecurringPL"))
        npt[period] = _num(row.get("NPParentCompanyOwners"))
        cost[period] = _num(row.get("OperatingCost"))
        eps[period] = _num(row.get("BasicEPS"))
        stamp = _date(row.get("InfoPublDate"))
        if stamp:
            pub[period] = stamp
    for row in cashflow:
        period = row.get("period")
        if not period:
            continue
        cf[period] = _num(row.get("NetOperateCashFlow"))
        stamp = _date(row.get("InfoPublDate"))
        if stamp and period not in pub:
            pub[period] = stamp

    shares = None
    for row in sorted(balance, key=lambda r: str(r.get("period") or "")):
        value = _num(row.get("PaidInCapital"))
        if value and value > 0:
            shares = value          # 取最新一期：股价泳道按"当前股本"折算

    periods = sorted(p for p in rev if rev.get(p) is not None)
    out = []
    for period in periods:
        # TTM：上游 `OperatingRevenue` / `NPDeductNonRecurringPL` /
        # `NetOperateCashFlow` / `OperatingCost` / `BasicEPS` 都是**年初至今累计**，
        # 直接画会在 Q1 断崖（1 季度的数只有全年四分之一），图和表都会变成假的。
        revenue = ttm(rev, period)
        if revenue is None or revenue <= 0:
            continue
        deducted = ttm(ded, period)
        cost_ttm = ttm(cost, period)
        eps_ttm = ttm(eps, period)
        stamp = pub.get(period)
        if stamp is None:
            anchor = _date(period)
            if anchor is None:
                continue
            stamp = anchor + dt.timedelta(days=PUBLISH_FALLBACK_DAYS)
        out.append({
            "pub": stamp.isoformat(),
            "period": period,
            "rev": revenue,
            "ded": deducted,
            "cf": ttm(cf, period),
            "npt": ttm(npt, period),
            "margin": (deducted / revenue) if deducted is not None else None,
            "gm": ((revenue - cost_ttm) / revenue) if cost_ttm is not None else None,
            "eps": eps_ttm,
            "shares": shares,
        })
    out.sort(key=lambda r: r["pub"])
    return out


def _index_map(index_rows):
    """沪深300 周线：`{date: close}`，只留有效点。"""
    out = {}
    for row in index_rows:
        day = str(row.get("date") or "")[:10]
        close = _num(row.get("close"))
        if day and close:
            out[day] = close
    return out


def weekly_series(valuation, finance, index_rows):
    """周频估值 + 财报 TTM + 指数 → 画图/计算共用的周序列。

    每项：`d`(周五日期) / `pe` / `pb` / `ps` / `mv` / `idx`(沪深300) /
    `px`(市值÷股本) / `rev` / `ded` / `cf` / `npt` / `margin` / `gm` / `eps`。
    """
    import bisect

    index = _index_map(index_rows)
    index_dates = sorted(index)
    fundamentals = _fundamentals(finance)
    shares = next((f["shares"] for f in reversed(fundamentals) if f.get("shares")), None)

    series = []
    cursor = 0
    current = None
    for row in valuation:
        day = str(row.get("trade_date") or "")[:10]
        mv = _num(row.get("total_mv"))
        if not day or not mv or mv <= 0:
            continue
        at = bisect.bisect_right(index_dates, day) - 1
        while cursor < len(fundamentals) and fundamentals[cursor]["pub"] <= day:
            current = fundamentals[cursor]
            cursor += 1
        series.append({
            "d": day,
            "pe": _num(row.get("pe_ttm")),
            "pb": _num(row.get("pb_mrq")),
            "ps": _num(row.get("ps_ttm")),
            "mv": mv,
            "idx": index[index_dates[at]] if at >= 0 else None,
            "px": (mv / shares) if shares else None,
            "rev": (current or {}).get("rev"),
            "ded": (current or {}).get("ded"),
            "cf": (current or {}).get("cf"),
            "npt": (current or {}).get("npt"),
            "margin": (current or {}).get("margin"),
            "gm": (current or {}).get("gm"),
            "eps": (current or {}).get("eps"),
        })
    return series, fundamentals, shares


# ---------------------------------------------------------------------------
# 找顶与归因
# ---------------------------------------------------------------------------


def find_peaks(series):
    """历史大顶的周下标（升序）。判据见文件头的 PEAK_* 常量。"""
    n = len(series)
    candidates = []
    for i in range(PEAK_WIN, n - PEAK_WIN):
        mv = series[i]["mv"]
        if not mv:
            continue
        window = [q["mv"] for q in series[i - PEAK_WIN:i + PEAK_WIN + 1] if q["mv"]]
        if mv < max(window):
            continue
        back = [q["mv"] for q in series[max(0, i - PEAK_LOOKBACK):i] if q["mv"]]
        if not back or mv / min(back) < PEAK_MIN_RISE:
            continue
        forward = [q["mv"] for q in series[i + 1:i + 1 + PEAK_GAP] if q["mv"]]
        if forward and min(forward) / mv > 1 - PEAK_MIN_DRAWDOWN:
            continue
        candidates.append(i)

    merged = []
    for i in candidates:
        if merged and i - merged[-1] < PEAK_GAP:
            if series[i]["mv"] > series[merged[-1]]["mv"]:
                merged[-1] = i
        else:
            merged.append(i)
    if len(merged) > PEAK_TOP_N:
        merged = sorted(merged, key=lambda i: series[i]["mv"], reverse=True)[:PEAK_TOP_N]
    return sorted(merged)


def _why_unmarked(series, index):
    """这一周"是个高点却没进归因表"的原因，一句话，给页面脚注用。

    顺序即优先级：先看是不是落在序列两端（那是**看不见**，不是不够格），
    再看涨幅/回撤/底部这些硬门槛，最后才是"够格但超出段数上限"。
    """
    n = len(series)
    if index < PEAK_WIN:
        return f"开头 {PEAK_WIN} 周内，左侧没有可比数据"
    if index >= n - PEAK_WIN:
        return f"末尾 {PEAK_WIN} 周内，右侧没有可比数据"
    mv = series[index]["mv"]
    back = [q["mv"] for q in series[max(0, index - PEAK_LOOKBACK):index] if q["mv"]]
    if not back or mv / min(back) < PEAK_MIN_RISE:
        rise_x = (mv / min(back)) if back and min(back) else 0
        return f"较前两年低点只涨 {rise_x:.2f} 倍（门槛 {PEAK_MIN_RISE:g} 倍）"
    forward = [q["mv"] for q in series[index + 1:index + 1 + PEAK_GAP] if q["mv"]]
    if forward and min(forward) / mv > 1 - PEAK_MIN_DRAWDOWN:
        return (f"此后 {PEAK_GAP} 周只回撤 {1 - min(forward) / mv:.0%}"
                f"（门槛 {PEAK_MIN_DRAWDOWN:.0%}），还没见顶")
    if base_of(series, index) is None:
        return "前 104 周没有可用底部（或底部离顶不足 5 周）"
    return f"符合判据，但只保留市值最大的 {PEAK_TOP_N} 段"


def unmarked_highs(series, chosen):
    """图上的灰点：局部最高、接近历史高位，但**没进归因表**的那几周。

    为什么要它：选顶的判据（涨 1.5 倍 + 回撤 25% + 序列两端各留 13 周 +
    最多 8 段）是给"能拆解的一段行情"用的，不是给"历史高点"用的。两者
    不完全重合，于是页面上会出现"最高点没标"的观感——灰点就是补上这个
    信息差：位置标出来，但不做拆解、不进表，口径不动。

    `chosen` 是已入表的顶日期列表；灰点一律排除它们。
    """
    picked = set(chosen)
    n = len(series)
    # `chosen` 是日期，判"相隔不足 26 周"要下标：先翻一遍，别在循环里反复查
    chosen_at = [i for i, row in enumerate(series) if row["d"] in picked]
    top = max((q["mv"] for q in series if q["mv"]), default=None)
    if not top:
        return []
    out = []
    for i in range(n):
        mv = series[i]["mv"]
        # 已入表的顶不重复标灰点（`picked` 是日期，别拿下标去比）
        if not mv or series[i]["d"] in picked or mv < top * UNMARKED_SHARE:
            continue
        window = [q["mv"] for q in series[max(0, i - PEAK_WIN):i + PEAK_WIN + 1]
                  if q["mv"]]
        if mv < max(window):                   # 左右 13 周内有更高的 → 不是局部最高
            continue
        # 已经标了顶的那一段（相隔不足 26 周）不再点灰点：那一片在图上有竖虚线了，
        # 再补一个灰点只是把"附近还有个次高点"重复说一遍，反而更乱。
        if any(abs(at - i) < PEAK_GAP for at in chosen_at):
            continue
        out.append({"d": series[i]["d"], "px": series[i].get("px"), "mv": mv,
                    "why": _why_unmarked(series, i)})
    return out


def base_of(series, index):
    """顶之前 104 周内的最低市值那一周；离顶太近（<5 周）不算一段行情。"""
    start = max(0, index - PEAK_LOOKBACK)
    candidates = [k for k in range(start, index) if series[k]["mv"]]
    if not candidates:
        return None
    low = min(candidates, key=lambda k: series[k]["mv"])
    return low if low < index - 4 else None


def beta_at(series, upto):
    """周市值收益对周指数收益的 β（窗口 BETA_WINDOW，最少 BETA_MIN_PAIRS 对）。

    **市值收益**而不是复权股价：库里 2023-10 之前没有 K 线，而拆解要的是
    "这只票相对大盘的弹性"，市值口径对分红拆分不敏感，正好可用。
    """
    index = {r["d"]: r["idx"] for r in series if r["idx"]}
    market = {r["d"]: r["mv"] for r in series if r["mv"]}
    days = [d for d in sorted(index) if d <= upto][-BETA_WINDOW:]
    pairs = []
    for a, b in zip(days, days[1:]):
        if a in market and b in market and a in index and b in index:
            pairs.append((math.log(market[b] / market[a]), math.log(index[b] / index[a])))
    if len(pairs) < BETA_MIN_PAIRS:
        return 1.0
    mean_x = sum(x for x, _ in pairs) / len(pairs)
    mean_y = sum(y for _, y in pairs) / len(pairs)
    var = sum((y - mean_y) ** 2 for _, y in pairs)
    if var < 1e-12:
        return 1.0
    cov = sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    return max(BETA_FLOOR, min(BETA_CEIL, cov / var))


def _log_ratio(top, bottom):
    if top and bottom and top > 0 and bottom > 0:
        return math.log(top / bottom)
    return None


def _verify_ratio(series, index, peak_mv):
    """兑现率：峰值后 104 周的实际扣非 TTM ÷ 峰值市值隐含的扣非。

    隐含扣非 = 峰值市值 ÷ 峰值前 260 周的**中位扣非倍数**。用中位数而不是
    峰值当期倍数，是为了不让峰值那天的极端情绪替自己作证。
    """
    end = min(index + VERIFY_WEEKS, len(series) - 1)
    if end <= index:
        return None, None
    actual = series[end].get("ded")
    multiples = []
    for row in series[max(0, index - VERIFY_MEDIAN_WINDOW):index]:
        profit = row.get("ded")
        if not profit or profit <= 0 or not row.get("mv"):
            continue
        ratio = row["mv"] / profit
        if 0 < ratio <= MULTIPLE_EXTREME:
            multiples.append(ratio)
    median = _median(multiples)
    if not median or not actual or actual <= 0:
        return None, None
    implied = peak_mv / median
    return actual / implied, median


def attribute(series, peak_at, base_at):
    """对一段（底→顶）做四段分解 + 倍数一致性 + 兑现检验。"""
    top, bottom = series[peak_at], series[base_at]
    total = math.log(top["mv"] / bottom["mv"])

    revenue = _log_ratio(top.get("rev"), bottom.get("rev"))
    margin_term = None
    basis = None
    for key, label in (("ded", "扣非"), ("npt", "归母")):
        profit = _log_ratio(top.get(key), bottom.get(key))
        if profit is not None:
            margin_term = profit - (revenue or 0.0)
            basis = label
            break

    beta = beta_at(series, top["d"])
    market = 0.0
    if top.get("idx") and bottom.get("idx"):
        market = beta * math.log(top["idx"] / bottom["idx"])
    mood = total - (revenue or 0.0) - (margin_term or 0.0) - market

    basic = (revenue or 0.0) + (margin_term or 0.0)
    share = (basic / total) if (abs(total) > 1e-9 and basis) else None
    verify, median_multiple = _verify_ratio(series, peak_at, top["mv"])

    return {
        "peak": top["d"],
        "base": bottom["d"],
        "weeks": peak_at - base_at,
        "total": total,
        "revenue": revenue,
        "margin": margin_term,
        "market": market,
        "mood": mood,
        "share": share,
        "basis": basis,
        "beta": beta,
        "verify": verify,
        "median_multiple": median_multiple,
        "pe": _log_ratio(top.get("pe"), bottom.get("pe")),
        "pb": _log_ratio(top.get("pb"), bottom.get("pb")),
        "ps": _log_ratio(top.get("ps"), bottom.get("ps")),
        "cash": _log_ratio(top.get("cf"), bottom.get("cf")),
        "pe_top": top.get("pe"),
        "pe_base": bottom.get("pe"),
        "pb_top": top.get("pb"),
        "pb_base": bottom.get("pb"),
        "ps_top": top.get("ps"),
        "ps_base": bottom.get("ps"),
        "margin_top": top.get("margin"),
        "margin_base": bottom.get("margin"),
        "mv_top": top["mv"],
        "rev_top": top.get("rev"),
        "ded_top": top.get("ded"),
        "at": peak_at,
    }


def tier(attr):
    """四档判定，返回 `(档位, 一句话解释)`。"""
    share = attr.get("share")
    if share is None:
        return "口径受限", "底或顶的利润为负，只能拆营收与倍数"
    if attr["total"] <= 0:
        return "—", ""
    basic = (attr.get("revenue") or 0.0) + (attr.get("margin") or 0.0)
    if share >= TIER_BASIC_SHARE:
        if attr.get("margin") is not None and basic and attr["margin"] >= TIER_MARGIN_HALF * basic:
            return "Ⅱ 弹性兑现", "利润率主导"
        return "Ⅰ 景气扩张", "营收主导"
    if share >= TIER_PARTIAL_SHARE:
        return "Ⅲ 估值先行", "业绩只给了一部分"
    passed = (attr.get("verify") or 0) >= VERIFY_PASS
    return ("Ⅳ 纯情绪·已兑现" if passed else "Ⅳ 纯情绪·未兑现"), "业绩没跟上"


def flags(attr):
    """三面风险旗（可叠加，不改档位）。"""
    out = []
    margin = attr.get("margin")
    if margin is not None and margin > 0.1:
        cash = attr.get("cash")
        if cash is None or cash < FLAG_CASH_RATIO * margin:
            out.append("现金未跟上")
        revenue = attr.get("revenue") or 0.0
        if revenue < FLAG_MARGIN_ONLY * (revenue + margin):
            out.append("利润率驱动")
    pe, pb = attr.get("pe"), attr.get("pb")
    if pe is not None and pb is not None and pe - pb > FLAG_ROE_DROP:
        out.append("ROE 恶化")
    top = attr.get("pe_top")
    if top is not None and top > MULTIPLE_EXTREME:
        out.append("PE 失真")
    if top is not None and top <= 0:
        out.append("亏损期")
    return out


# ---------------------------------------------------------------------------
# 对外唯一入口
# ---------------------------------------------------------------------------

#: 画图降采样**目标**点数。实际会因保峰多留，振荡剧烈时可能接近原序列；
#: 最长估值序列也就 459 周，10 条全留的 HTML 体积仍然可接受，形状优先。
CHART_POINTS = 300


#: 抽稀时要保形的列：每条的局部极值、全局极值都留，避免一周尖峰被等步长跳过。
_THIN_KEYS = ("idx", "px", "rev", "ded", "cf", "pe", "pb", "ps", "gm", "eps")


def _thin(series, keep_dates):
    """等间隔抽稀 + **保峰位、局部极值、财报换期日和末点**。

    只按步长取点会漏掉一周的急涨急跌：457 周取每 2 周，尖峰刚好落在奇数周就
    消失。这里在等步长基础上，把每条泳道的局部最高/最低、全局最高/最低，
    以及营收/扣非/现金流的换期日并进来；点数会多于 300（极端振荡时接近原序列），
    但形状不会说谎。
    """
    n = len(series)
    if n <= CHART_POINTS:
        return list(series)
    step = max(1, -(-n // CHART_POINTS))   # ceil：457 周 → 每 2 周一个点
    kept = {i for i in range(0, n, step)}
    kept.add(n - 1)
    dates = {r["d"]: i for i, r in enumerate(series)}
    for day in keep_dates:
        if day in dates:
            kept.add(dates[day])

    for key in _THIN_KEYS:
        points = [(i, r.get(key)) for i, r in enumerate(series) if r.get(key) is not None]
        if not points:
            continue
        lo = min(points, key=lambda p: p[1])
        hi = max(points, key=lambda p: p[1])
        kept.update((lo[0], hi[0]))
        # 局部极值：左右都在它下面（顶）或上面（底），一周尖峰也算。
        for j in range(1, len(points) - 1):
            i0, v0 = points[j - 1]
            i1, v1 = points[j]
            i2, v2 = points[j + 1]
            if v1 != v0 and v1 != v2 and (v1 - v0) * (v2 - v1) <= 0:
                kept.add(i1)

    # 财报是阶梯：换期那一周必须留，否则线性插值会把台阶画斜。
    for key in ("rev", "ded", "cf", "gm", "eps"):
        previous = object()
        for i, row in enumerate(series):
            value = row.get(key)
            if value is None:
                continue
            if value != previous:
                kept.add(i)
            previous = value

    return [series[i] for i in sorted(kept)]


def build(valuation, finance, index_rows):
    """入参是行，出参是结论。**不连库、不联网**。

    `valuation`：`valuation` 表的周频行（trade_date / pe_ttm / pb_mrq / ps_ttm / total_mv）；
    `finance`：`{income, balance, cashflow}` 三张表的原文行（带 `period`）；
    `index_rows`：沪深300 周线（date / close）。
    """
    series, fundamentals, shares = weekly_series(valuation, finance, index_rows)
    meta = {
        "weeks": len(series),
        "start": series[0]["d"] if series else "",
        "end": series[-1]["d"] if series else "",
        "fund_start": fundamentals[0]["period"] if fundamentals else "",
        "shares": shares,
        "gaps": [],
    }
    if len(series) < 40:
        meta["gaps"].append("估值序列不足 40 周，不做涨因拆解")
        return {"ok": False, "reason": meta["gaps"][-1], "series": [], "peaks": [], "meta": meta}
    if not any(r["idx"] for r in series):
        meta["gaps"].append("库内没有沪深300 周线，大盘项无法拆分")
    if not any(r.get("rev") for r in series):
        meta["gaps"].append("库内财报不能回推 TTM，只能拆大盘与情绪")

    peaks = []
    for at in find_peaks(series):
        low = base_of(series, at)
        if low is None:
            continue
        item = attribute(series, at, low)
        if item["total"] <= 0:
            continue
        label, why = tier(item)
        item["tier"] = label
        item["tier_note"] = why
        item["flags"] = flags(item)
        peaks.append(item)

    keep = [p["peak"] for p in peaks]
    # 灰点（局部最高但没拆解的）：要在**抽稀前**算，且它的日期也得进 keep_dates，
    # 否则抽稀把它抽掉，图上就找不到那个点，index 也对不上。
    unmarked = unmarked_highs(series, keep)
    charted = _thin(series, keep + [h["d"] for h in unmarked])
    dates = {r["d"] for r in charted}
    for item in peaks:
        item["charted"] = item["peak"] in dates

    return {
        "ok": True,
        "reason": "",
        "series": charted,
        "peaks": peaks,
        "unmarked": unmarked,
        "meta": meta,
    }


def summary(payload):
    """一句话结论（程序生成，不含润色），给页面 h2 下面那行。"""
    peaks = payload.get("peaks") or []
    if not peaks:
        return "覆盖期内没有满足条件的行情段（涨 1.5 倍且回撤 25%）。"
    counted = [p for p in peaks if p["share"] is not None]
    if not counted:
        return (f"覆盖期内 {len(peaks)} 段行情，利润为负无法拆解，只能看倍数。")
    pure = [p for p in counted if p["share"] < TIER_PARTIAL_SHARE]
    solid = max(counted, key=lambda p: p["share"])
    head = f"覆盖期内 {len(peaks)} 段行情"
    if solid["share"] < TIER_PARTIAL_SHARE:
        return (f"{head}，没有一段由业绩主导（基本面占比最高 {solid['share']:.0%}，"
                f"{solid['peak']}）。")
    parts = [head]
    if pure:
        parts.append(f"{len(pure)} 段基本面贡献不足 {TIER_PARTIAL_SHARE:.0%}")
    parts.append(f"最实的一段是 {solid['peak']}（基本面占 {solid['share']:.0%}，{solid['tier']}）")
    return "，".join(parts) + "。"
