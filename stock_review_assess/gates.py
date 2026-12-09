"""硬门槛：不亏损、增速——逐条给出 过 / 不过 / 未核实。

**只做标识**：结论交给页面显示，**不参与分档、不参与排序、不把谁拿掉**。
"排不排前面"仍然是赔率分的事（`review.py`），两套逻辑刻意不相加。

哪几条算、哪几条显示，都由 `config.GATE_KEYS` 决定。两条都**只吃数据库里
现成的数**，不看任何手写备注：

    ① 不亏损    `shared.db.finance` 里的扣非与归母。
    ② 增速      单季营收同比、单季扣非同比（finance 的 raw_json），两条都要 ≥30%。

原第 ③ 条「供需」（毛利率环比连升两季 / 合同负债同比变厚）2026-12-09 整条下线，
判定代码与三条阈值一并删掉，只剩 `/cycle` 页还在用合同负债做「订单回升」的限定语。

需要人工判断、或者库里没有字段的条件（提价、交期、新产品）**一条都不加**——
加了就只能靠手写备注，等于把判断建立在数据库之外。

这一层不碰文件、不连库，保持可单测（和 `stock_cycle_elastic` 的规则层一样）。

`unknown` 不是"通过"，也不是"不通过"：工具不知道的事不替人做决定，
但也不让它冒充通过——页面上单独列出来。
"""
from __future__ import annotations

from . import config


def _num(value):
    """raw_json 里的数都是字符串（"33.21"），读不出来就算没有。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _gate(key: str, state: str, value: str = "", note: str = "",
          detail: str = "") -> dict:
    """一条门槛的结论。`value` 进表格那一格，`note` 悬停看完整解释。"""
    return {
        "key": key,
        "label": config.GATE_LABELS[key],
        "short": config.GATE_SHORT[key],
        "state": state,
        "state_cn": config.GATE_STATE_CN[state],
        "rule": config.GATE_RULES[key],
        "value": value,
        "note": note,
        "detail": detail,
    }


def _pct(x) -> str:
    return "—" if x is None else f"{x:+.0f}%"


# ---------------------------------------------------------------- 第 1 条

def gate_profit(fin: dict) -> dict:
    """不亏损：利润是真的，而且不是靠非经常性损益撑出来的。

    `cut_ttm` 是最近四季扣非之和；四季凑不齐时退回累计扣非（`cut_cum`）——
    Q3 报告下累计值已经是 9 个月，比 TTM 弱一点，但仍比"单季为正"可靠。
    """
    cut_ttm = _num(fin.get("cut_ttm"))
    cut_cum = _num(fin.get("cut_cum"))
    np_cum = _num(fin.get("np_cum"))
    cut_q = _num(fin.get("cut_q"))

    if cut_ttm is None and cut_cum is None and np_cum is None:
        return _gate("profit", "unknown", note="没有财务数据，判断不了盈亏")

    if np_cum is not None and np_cum <= 0:
        return _gate("profit", "fail",
                     value=f"归母 {np_cum / 1e8:.2f} 亿",
                     note="归母净利润为负：亏损公司不买")

    base = cut_ttm if cut_ttm is not None else cut_cum
    basis = "扣非 TTM" if cut_ttm is not None else "累计扣非"
    if base is not None and base <= 0:
        return _gate("profit", "fail",
                     value=f"{basis} {base / 1e8:.2f} 亿",
                     note=f"{basis}为负：主业没有赚钱，亏损公司不买")

    if cut_q is not None and cut_q <= 0:
        return _gate("profit", "fail",
                     value=f"单季扣非 {cut_q / 1e8:.2f} 亿",
                     note="最新单季扣非为负：不管 TTM 多好看，当期在失血")

    if cut_cum is not None and np_cum is not None and np_cum > 0:
        ratio = cut_cum / np_cum
        if ratio < config.GATE1_DEDUCTED_RATIO_MIN:
            return _gate("profit", "fail",
                         value=f"扣非/归母 {ratio:.0%}",
                         note=f"扣非只占归母的 {ratio:.0%}（低于 "
                              f"{config.GATE1_DEDUCTED_RATIO_MIN:.0%}）：利润靠"
                              "政府补助/资产处置/公允价值变动撑着，不是主业赚的")
        value = f"扣非/归母 {ratio:.0%}"
    else:
        value = f"{basis} {base / 1e8:.2f} 亿" if base is not None else "—"

    parts = []
    if base is not None:
        parts.append(f"{basis} {base / 1e8:+.2f} 亿")
    if cut_cum is not None and np_cum:
        parts.append(f"扣非/归母 {cut_cum / np_cum:.0%}")
    return _gate("profit", "pass", value=value, note="；".join(parts))


# ---------------------------------------------------------------- 第 2 条

def gate_growth(fin: dict) -> dict:
    """增速：收入和扣非利润**各自**都要跑到 30% 以上。

    两条都是绝对线，缺一不可——只看营收会选到"增收不增利"的铺货型公司，
    只看利润会被低基数和一次性收益骗（+161% 可能去年同季在亏损）。
    不用"扣非增速 > 营收增速"这种相对比较：低基数下它会放行
    "营收 +2%、扣非 +4%"的双低增长。
    """
    rev = _num(fin.get("rev_yoy_q"))
    cut = _num(fin.get("cut_yoy_q"))
    if rev is None or cut is None:
        return _gate("growth", "unknown", note="缺单季营收/扣非同比，算不了")

    value = f"营收 {_pct(rev)}｜扣非 {_pct(cut)}"
    if rev < config.GATE2_REV_YOY_MIN:
        return _gate("growth", "fail", value=value,
                     note=f"单季营收同比 {rev:+.1f}%，低于 "
                          f"{config.GATE2_REV_YOY_MIN:.0f}% 的底线：量没起来")
    if cut < config.GATE2_CUT_YOY_MIN:
        return _gate("growth", "fail", value=value,
                     note=f"单季扣非同比 {cut:+.1f}%，低于 "
                          f"{config.GATE2_CUT_YOY_MIN:.0f}% 的底线："
                          "利润没跟上收入（增收不增利，或基数/一次性收益虚高）")
    return _gate("growth", "pass", value=value,
                 note=f"营收 {rev:+.1f}%、扣非 {cut:+.1f}%，都过 "
                      f"{config.GATE2_REV_YOY_MIN:.0f}% 的线——量价或结构在改善")


# ---------------------------------------------------------------- 汇总

#: 门槛 key → 怎么调它。`check()` 只跑 `config.GATE_KEYS` 里列出来的，
#: 所以"页面显示哪几条"和"算哪几条"是同一个开关。
_CHECKERS = {
    "profit": gate_profit,
    "growth": gate_growth,
}


def check(fin: dict | None) -> list[dict]:
    """两条门槛一起查（哪几条见 `config.GATE_KEYS`）。

    `fin` 缺省时两条都给"未核实"，不抛异常。

    `fin` 的形状由 `load.py: financials()` 组装：
        {period, rev_yoy_q, cut_yoy_q, cut_q, cut_cum, np_cum, cut_ttm}
    """
    fin = fin or {}
    out = [_CHECKERS[k](fin) for k in config.GATE_KEYS]
    for g in out:
        g["ok"] = g["state"] == "pass"
        g["blocked"] = g["state"] == "fail"
    return out


def summary(gates: list[dict]) -> dict:
    """门槛的总体状态：`fail` 压过 `unknown`，`unknown` 压过 `pass`。"""
    states = [g["state"] for g in gates]
    if "fail" in states:
        overall = "fail"
    elif "unknown" in states:
        overall = "unknown"
    else:
        overall = "pass"
    return {
        "overall": overall,
        "passed": sum(1 for s in states if s == "pass"),
        "failed": sum(1 for s in states if s == "fail"),
        "unknown": sum(1 for s in states if s == "unknown"),
        "total": len(states),
    }
