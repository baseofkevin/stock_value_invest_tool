"""命中判定。**纯函数、不连库、不打日志**——入参是 `financials_at()` 的字典。

两条线，四种结局，都在这里：

| 情形 | 结局 |
|---|---|
| 两条同比都有、且都 ≥ 40% | `hit`（还要过市值、上市年限两道闸，见下） |
| 两条都有、但有一条不到 | `miss` |
| 缺一条或两条 | `unknown`（**不入选**，也不当成"不过"） |
| 这一季压根没有这家的财报 | 字典里就没有它（调用方按"缺"计） |

**第三条门槛是市值**（`config.MV_YI_MAX = 300 亿`，2026-12-11 由用户定）：
`judge()` 只管两条同比——它拿不到市值，只认 `fin`；市值那道闸在 `mv_gate()`，
由 `screen()` 在 `hit` 之后再过一遍。分开放是因为两件事的可测边界不一样：
同比是"上游给的数字比大小"，市值是"池子快照里有没有这个数"，后者缺失时
要单列一档 `mv_unknown`，而不是塞进 `miss`（会让人以为它增速不够）。

**第四条门槛是上市年限**（`config.MIN_LISTED_YEARS = 5`，2026-12-24 由用户定）：
`listing_gate()` 按报告期末算"上市满 N 年"；上市日缺失同样单列
`listing_unknown`、不入选，和市值缺数一个道理。`listing_candidates()` 只给
CLI 用：挑出"增速、市值都过、只差上市日"的候选，让腾讯源去补 `profile`。

为什么缺数不入选、也不算"不过"：40% 是**绝对线**，缺一条时另一条再高也证明不了
"两条都跑起来了"。把缺数当"不过"会让页面上"这一季命中 N 只"看起来像全部真相；
单列一档 `unknown`，读的人才知道"少的那几只可能是没披露，不是不增长"。

**口径出处**：`rev_yoy_q` / `cut_yoy_q` 来自 `stock_review_assess.load._flatten()`，
与评估页同一个解析、同一组上游字段（`OperatingRevenueGrowRate_Q` /
`NPParentCompanyCutYOY_Q`），这里只做一次比较，不碰 `raw_json`。
"""

from __future__ import annotations

import datetime as dt

from . import config

__all__ = ["judge", "mv_gate", "listing_gate", "listing_candidates", "screen",
           "STATE_HIT", "STATE_MISS", "STATE_UNKNOWN",
           "STATE_MV_OK", "STATE_MV_OVER", "STATE_MV_UNKNOWN",
           "STATE_LISTING_OK", "STATE_LISTING_YOUNG", "STATE_LISTING_UNKNOWN"]

STATE_HIT = "hit"
STATE_MISS = "miss"
STATE_UNKNOWN = "unknown"

STATE_MV_OK = "ok"
STATE_MV_OVER = "mv_over"
STATE_MV_UNKNOWN = "mv_unknown"

STATE_LISTING_OK = "ok"
STATE_LISTING_YOUNG = "listing_young"
STATE_LISTING_UNKNOWN = "listing_unknown"


def judge(fin: dict | None) -> dict:
    """一只票一季的判定。返回 `{state, rev, cut, note}`。

    `note` 是给页面悬停/README 用的一句话，写清"因为哪一条没过"——
    只有数值没有原因时，人会自己去页面里找，然后怀疑是页面算错了。
    """
    if not fin:
        return {"state": STATE_UNKNOWN, "rev": None, "cut": None,
                "note": "这一季库里没有它的财报行（未披露/次新/未取到）"}

    rev = fin.get("rev_yoy_q")
    cut = fin.get("cut_yoy_q")
    rev_ok = rev is not None and rev >= config.REV_YOY_MIN
    cut_ok = cut is not None and cut >= config.CUT_YOY_MIN

    if rev is None or cut is None:
        missing = "、".join(n for n, v in (("营收", rev), ("扣非", cut)) if v is None)
        known = f"已有营收 {rev:+.1f}%" if rev is not None else (
            f"已有扣非 {cut:+.1f}%" if cut is not None else "两条都没有")
        return {"state": STATE_UNKNOWN, "rev": rev, "cut": cut,
                "note": f"缺{missing}同比（{known}），判不了"}

    if rev_ok and cut_ok:
        return {"state": STATE_HIT, "rev": rev, "cut": cut,
                "note": f"营收 {rev:+.1f}%、扣非 {cut:+.1f}%，两条都过 40%"}
    if not rev_ok and not cut_ok:
        return {"state": STATE_MISS, "rev": rev, "cut": cut,
                "note": f"营收 {rev:+.1f}%、扣非 {cut:+.1f}%，两条都没到 40%"}
    lag = "营收" if not rev_ok else "扣非"
    val = rev if not rev_ok else cut
    return {"state": STATE_MISS, "rev": rev, "cut": cut,
            "note": f"{lag}只有 {val:+.1f}%，差 40% 那条线（另一条够了也没用："
                    "这一档要求两条都跑起来）"}


def mv_gate(mv_yi: float | None) -> dict:
    """市值那道闸。`{"state": ok/mv_over/mv_unknown, "note": ...}`。

    边界与两条同比一致：**刚好 300.0 亿要过**（写的是"小于等于"）。`None` 是
    "库里没有这只票的市值"（`price` 快照缺这一行 / 整张快照没跑过），不是 0，
    所以既不算过也不算超，单列 `mv_unknown` 让调用方去提示补数。
    """
    if mv_yi is None:
        return {"state": STATE_MV_UNKNOWN,
                "note": "库里没有它的市值（price 快照缺），判不了"}
    if float(mv_yi) <= config.MV_YI_MAX:
        return {"state": STATE_MV_OK,
                "note": f"市值 {float(mv_yi):.0f} 亿，没过 {config.MV_YI_MAX:.0f} 亿那条线"}
    return {"state": STATE_MV_OVER,
            "note": f"市值 {float(mv_yi):.0f} 亿，超过 {config.MV_YI_MAX:.0f} 亿那条线"}


def _day(value) -> dt.date | None:
    """只认 ISO 日期（前 10 位）；空值 / 脏值 / 非字符串 → None。"""
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def listing_gate(list_date: str | None, asof: str) -> dict:
    """上市年限那道闸。`{"state": ok/listing_young/listing_unknown, "note": ...}`。

    `asof` 是报告期末（不是运行当天）：同一季重跑，结果不随日期漂移。
    基准日 = `asof - int(N × 365.25)` 天，`list_date <= 基准日` 才算满——
    与 `stock_kline_screen.params.NEW_STOCK_YEARS` 的边界口径一致。
    缺失 / 脏日期单列 `listing_unknown`，不当成"刚上市"也不当成"满 5 年"。
    """
    listed = _day(list_date)
    if listed is None:
        return {"state": STATE_LISTING_UNKNOWN,
                "note": "库里没有它的上市日（stock.list_date），判不了"}
    day = _day(asof)
    if day is None:
        return {"state": STATE_LISTING_UNKNOWN,
                "note": f"报告期末 {asof!r} 不是日期，上市年限判不了"}
    cutoff = day - dt.timedelta(days=int(config.MIN_LISTED_YEARS * 365.25))
    years = (day - listed).days / 365.25
    if listed <= cutoff:
        return {"state": STATE_LISTING_OK,
                "note": f"上市 {listed.isoformat()}，到 {day.isoformat()} 已满 {years:.1f} 年"}
    return {"state": STATE_LISTING_YOUNG,
            "note": f"上市 {listed.isoformat()}，到 {day.isoformat()} 只有 "
                    f"{years:.1f} 年（需满 {config.MIN_LISTED_YEARS:g} 年）"}


def listing_candidates(symbols, fins: dict[str, dict], pool_rows: dict[str, dict],
                       period: str) -> list[str]:
    """只用于补数：增速、市值都过，但 `list_date` 缺失的候选。

    和 `screen()` 用同一组闸函数、同一顺序（两条同比 → 市值 → 上市年限），
    只是把"上市未知"的代码挑出来，交给 CLI 去补 `profile`；补完再走一遍
    `screen()`。这里不判"年轻"——年轻的票补了上市日也进不了名单。
    """
    out: list[str] = []
    for sym in symbols or []:
        if judge((fins or {}).get(sym))["state"] != STATE_HIT:
            continue
        meta = (pool_rows or {}).get(sym) or {}
        if mv_gate(meta.get("mv_yi"))["state"] != STATE_MV_OK:
            continue
        if listing_gate(meta.get("list_date"), period)["state"] == STATE_LISTING_UNKNOWN:
            out.append(sym)
    return out


def screen(symbols, fins: dict[str, dict], pool_rows: dict[str, dict],
           period: str) -> tuple[list[dict], dict[str, int]]:
    """`(命中的行, {hit/miss/unknown/mv_over/mv_unknown/listing_young/listing_unknown})`。

    `pool_rows` 是 `{symbol: {name, industry, mv_yi, list_date, close}}`：
    名称/行业只用来补齐展示字段，`mv_yi` 参与**市值闸**，`list_date` 参与
    **上市年限闸**；`fins` 里没有的票算 `unknown`（不是 miss）。

    计数口径：`hit` 是"四条线全过、进了名单"的只数，其余六档互斥且都能解释
    ——`mv_over` 是两条同比过了但市值超线的，`mv_unknown` 是市值缺失的，
    `listing_young` 是增速与市值都过但上市不满 N 年的，`listing_unknown`
    是上市日缺失的。把 `mv_over` 折进 `miss` 会把"增长够快但太大"说成
    "增长不够"；上市年限同理，都要单列，读的人才知道名单为什么少了票。
    """
    hits: list[dict] = []
    stat = {STATE_HIT: 0, STATE_MISS: 0, STATE_UNKNOWN: 0,
            STATE_MV_OVER: 0, STATE_MV_UNKNOWN: 0,
            STATE_LISTING_YOUNG: 0, STATE_LISTING_UNKNOWN: 0}
    for sym in symbols or []:
        fin = fins.get(sym)
        out = judge(fin)
        if out["state"] != STATE_HIT:
            stat[out["state"]] += 1
            continue
        meta = pool_rows.get(sym) or {}
        gate = mv_gate(meta.get("mv_yi"))
        if gate["state"] != STATE_MV_OK:
            stat[gate["state"]] += 1
            continue
        listing = listing_gate(meta.get("list_date"), period)
        if listing["state"] != STATE_LISTING_OK:
            stat[listing["state"]] += 1
            continue
        stat[STATE_HIT] += 1
        hits.append({
            "period": period,
            "symbol": sym,
            "name": meta.get("name") or "",
            "industry": meta.get("industry") or "",
            "rev_yoy_q": out["rev"],
            "cut_yoy_q": out["cut"],
            "rev_q": (fin or {}).get("rev_q"),
            "cut_q": (fin or {}).get("cut_q"),
            "cut_cum": (fin or {}).get("cut_cum"),
            "cut_ttm": (fin or {}).get("cut_ttm"),
            "mv_yi": meta.get("mv_yi"),
            "close": meta.get("close"),
        })
    hits.sort(key=lambda r: (-(r.get("rev_yoy_q") or 0) - (r.get("cut_yoy_q") or 0), r["symbol"]))
    return hits, stat
