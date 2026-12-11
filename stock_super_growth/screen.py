"""命中判定。**纯函数、不连库、不打日志**——入参是 `financials_at()` 的字典。

一条规则，四种结局，都在这里：

| 情形 | 结局 |
|---|---|
| 两条同比都有、且都 ≥ 40% | `hit` |
| 两条都有、但有一条不到 | `miss` |
| 缺一条或两条 | `unknown`（**不入选**，也不当成"不过"） |
| 这一季压根没有这家的财报 | 字典里就没有它（调用方按"缺"计） |

为什么缺数不入选、也不算"不过"：40% 是**绝对线**，缺一条时另一条再高也证明不了
"两条都跑起来了"。把缺数当"不过"会让页面上"这一季命中 N 只"看起来像全部真相；
单列一档 `unknown`，读的人才知道"少的那几只可能是没披露，不是不增长"。

**口径出处**：`rev_yoy_q` / `cut_yoy_q` 来自 `stock_review_assess.load._flatten()`，
与评估页同一个解析、同一组上游字段（`OperatingRevenueGrowRate_Q` /
`NPParentCompanyCutYOY_Q`），这里只做一次比较，不碰 `raw_json`。
"""

from __future__ import annotations

from . import config

__all__ = ["judge", "screen", "STATE_HIT", "STATE_MISS", "STATE_UNKNOWN"]

STATE_HIT = "hit"
STATE_MISS = "miss"
STATE_UNKNOWN = "unknown"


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


def screen(symbols, fins: dict[str, dict], pool_rows: dict[str, dict],
           period: str) -> tuple[list[dict], dict[str, int]]:
    """`(命中的行, {hit/miss/unknown: 只数})`。

    `pool_rows` 是 `{symbol: {name, industry, mv_yi, close}}`——只用来补齐展示字段，
    不参与判定；`fins` 里没有的票算 `unknown`（不是 miss）。
    """
    hits: list[dict] = []
    stat = {STATE_HIT: 0, STATE_MISS: 0, STATE_UNKNOWN: 0}
    for sym in symbols or []:
        fin = fins.get(sym)
        out = judge(fin)
        stat[out["state"]] += 1
        if out["state"] != STATE_HIT:
            continue
        meta = pool_rows.get(sym) or {}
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
