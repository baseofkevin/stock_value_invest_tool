# -*- coding: utf-8 -*-
"""报告第一节第 4 小节「企业的基本面底」：盈利和现金流是否不再恶化（纯展示）。

`compute_scores()` 算完之后调用，输出一小块结构化结论，供 `render.py`
（原版报告）与 `screen/detail.py`（看板个股页）共用。**不进 Q / V /
决策矩阵**，不改任何结论，也不读写数据库。

## 为什么单独一个模块
`score.py` 已经 1500 多行，管的是打分与 14 条风险检查；这里要的是另一件事：
不是「这家公司好不好」，而是「它的盈利和现金流**还在不在往下走**」——
一阶水平由 Q 分与风险检查负责，这里只判二阶方向（止跌 / 边际改善 / 继续恶化）。
两者口径相关但结论不同，混进 `_risk_checks()` 会让 14 项检查变成 17 项，
`validate.py` 与看板的「风险检查 14 条」都要跟着改。

## 三条观察（2026-12-09 精简后的口径）
1. 盈利与现金流止跌：单季扣非、OCF(TTM) 的同比方向；
2. ROE 与利润率稳住：ROETTM、单季毛利率/净利率同比点差；
3. 应收存货不膨胀 + 长期 OCF ≥ 净利润：季度 (应收+存货)/营收(TTM) 同比
   + 近 5 年年报净现比。

这一版删掉了「单季归母净利同比」「年报 ROE 趋势」「应收增速差」「存货增速差」
四行：它们要么与扣非/ROETTM 重复，要么把第二节风险检查的结论搬过来、读起来
像同一条证据出现了两遍。

判定规则：方向看最近 3 季里是否**至少连续 2 季同向**（不设固定 pct 容差）；
组内**至少 2 项确认**才算确认，`unknown` 不投正面票。

市占率、定价权、客户留存等护城河判定**不做**：库里没有行业总量与客户数据，
代理指标会让人误读成「护城河没破」的结论，因此整条不留、也不留占位。

## 口径（最容易出错的地方）
财报三表里不带 `_Q` 的字段是「年初至今累计」，Q1→Q4 天然递增；`ROEWeighted`
同样是累计口径。拿它们跨季直比，会读出一串永远在涨的假改善。所以本模块
只读 `compute._quarter_series()` 给的单季 `_Q` / TTM 值，并且一律与**上年同季**
比较（按日期找同月同日，缺季度时也不会错位）。单季 OCF 季节性强，只展示、
不参与方向判定，方向用 TTM。
"""
from __future__ import annotations

from typing import Any

import config
from screen.fmt import num, pct, signed_pct, yi_suffix
from screen.util import median, num as to_num

TONE = {
    "improving": "clear", "bottomed": "clear", "stable": "clear", "clean": "clear",
    "mixed": "watch", "weak": "watch", "alert": "watch",
    "deteriorating": "hit", "abnormal": "hit",
    "unknown": "unknown", "na": "na",
}
LABEL = {
    "improving": "边际改善", "bottomed": "止跌", "stable": "稳住", "clean": "未见异常",
    "mixed": "方向不明", "weak": "走弱", "alert": "提示",
    "deteriorating": "仍在恶化", "abnormal": "异常",
    "unknown": "数据不足", "na": "不适用",
}
_GROUP_DEFS = (
    ("profit_cash", "① 盈利与现金流止跌", "最近 3 季至少连续 2 季同向"),
    ("returns_margin", "② ROE 与利润率稳住", "无系统性下滑"),
    ("balance_cash", "③ 应收存货与现金含量", "近 3 季至少 2 季不膨胀；长期 OCF ≥ 净利润"),
)


# ---------------------------------------------------------------- 序列工具

def _same_quarter_index(points: list[dict[str, Any]], i: int) -> int | None:
    """找上年同季那行的下标；按日期精确匹配，中间缺季度也不会错位成 i-4。"""
    d = str(points[i].get("date") or "")
    if len(d) < 10:
        return None
    try:
        target = f"{int(d[:4]) - 1}{d[4:]}"
    except ValueError:
        return None
    for j, p in enumerate(points):
        if p.get("date") == target:
            return j
    return None


def _same_quarter_last_year(points: list[dict[str, Any]], i: int) -> dict[str, Any] | None:
    j = _same_quarter_index(points, i)
    return points[j] if j is not None else None


def _yoy(cur: Any, prev: Any) -> float | None:
    """同比增速（%）。基数取绝对值：亏损基数下「减亏」为正、「扩大」为负。

    基数为 0 时不算增速（除以 0 没有意义），让那一年标数据不足，
    而不是造一个 ±inf 出来。
    """
    a, b = to_num(cur), to_num(prev)
    if a is None or b is None or b == 0:
        return None
    return (a - b) / abs(b) * 100.0


def _point_diff(cur: Any, prev: Any) -> float | None:
    """百分数指标的同比点差（pct 点）：毛利率 56.5% vs 53.7% → +2.8pct。"""
    a, b = to_num(cur), to_num(prev)
    return None if (a is None or b is None) else a - b


def _series(points: list[dict[str, Any]], key: str, *, growth: bool) -> list[float | None]:
    out = []
    for i, p in enumerate(points):
        prev = _same_quarter_last_year(points, i)
        if prev is None:
            out.append(None)
        elif growth:
            out.append(_yoy(p.get(key), prev.get(key)))
        else:
            out.append(_point_diff(p.get(key), prev.get(key)))
    return out


def _ratio_series(points: list[dict[str, Any]]) -> list[float | None]:
    """(应收账款/票据 + 存货) / 营收(TTM)，单位 %。

    口径与质量报告第二节的「应收增速差」一致：**不含应收款项融资**
    （那是票据结算，不是赊销）。旧数据里的 receivable_fin 不再计入。
    """
    out = []
    for p in points:
        vals = [to_num(p.get(k)) for k in ("ar", "inventory")]
        vals = [v for v in vals if v is not None]
        rev = to_num(p.get("revenue_ttm"))
        out.append((sum(vals) / rev * 100.0) if (vals and rev) else None)
    return out


def _seq_text(values: list[float | None], *, growth: bool) -> str:
    parts = []
    for v in values:
        if v is None:
            parts.append("—")
        elif growth:
            parts.append(signed_pct(v / 100.0))
        else:
            parts.append(f"{v:+.1f}pct")
    return "、".join(parts) or "—"


def _direction(values: list[float | None],
               good: str, bad: str, mid: str = "bottomed") -> tuple[str, str]:
    """给一串同比值判方向：连续两季同向才给方向。

    只看最近 3 个季度（中间缺一季就不判），但**不设固定 pct 容差**：
    相邻两季的差值必须同号。
    两季都上升（且最新为正）→ good；两季都上升但最新仍为负 → mid（止跌）；
    两季都下降且最新为负 → bad；两季都下降但最新仍为正 → mid（企稳）；
    一升一降（或有一季走平）→ 方向不明。

    这里判的是「还在不在恶化」，不是「增速高不高」：同比 +16%→+15.4%→+14.8%
    是增速小幅回落但仍在增长，只能算企稳（mid），不能叫「边际改善」。
    """
    raw = list(values)
    while raw and raw[0] is None:          # 只去掉序列开头的缺口
        raw.pop(0)
    vals = raw[-config.FB_TREND_POINTS:]
    if len(vals) < config.FB_TREND_POINTS or any(v is None for v in vals):
        return "unknown", f"最近 {config.FB_TREND_POINTS} 季同比不完整，不判定"
    d1, d2 = vals[1] - vals[0], vals[2] - vals[1]
    last = vals[-1]
    if d1 > 0 and d2 > 0:
        return (good if last >= 0 else mid), ""
    if d1 < 0 and d2 < 0:
        return (bad if last < 0 else mid), ""
    if d1 == 0 and d2 == 0:
        return mid, ""                # 两季完全走平，按企稳处理
    return "mixed", ""


def _check(label: str, value_text: str, threshold_text: str,
           status: str, detail: str) -> dict[str, Any]:
    return {"label": label, "value_text": value_text, "threshold_text": threshold_text,
            "status": status, "status_label": LABEL.get(status, status),
            "tone": TONE.get(status, "unknown"), "detail": detail}


def _aggregate(statuses: list[str], good: str) -> tuple[str, str]:
    """子项状态 → 组状态。坏的优先；至少 2 项确认才算确认。

    「确认」只认各组的正面状态（improving / bottomed / stable / clean）。
    unknown 是缺口，不是正面票：只有 1 项确认、其余 unknown 时，整组落到
    「数据不足 / 未确认」，不能再显示「止跌 / 稳住 / 未见异常」。
    """
    if not statuses:
        return "unknown", "数据不足"
    if all(s == "na" for s in statuses):
        return "na", "不适用"
    if any(s in ("deteriorating", "abnormal") for s in statuses):
        return "deteriorating", "仍在恶化 / 有异常"
    if any(s in ("weak", "alert", "mixed") for s in statuses):
        return "mixed", "部分指标走弱或方向不明"
    positive = {"improving", "bottomed", "stable", "clean"}
    n_good = sum(1 for s in statuses if s in positive)
    if n_good >= 2:
        note = "部分指标数据不足" if any(s == "unknown" for s in statuses) else LABEL[good]
        return good, note
    if n_good:
        return "unknown", f"有效确认项仅 {n_good} 项（需 ≥2 项）"
    return "unknown", "数据不足"


def _group(key: str, label: str, threshold: str, statuses: list[str], good: str,
           checks: list[dict[str, Any]], detail: str) -> dict[str, Any]:
    status, note = _aggregate(statuses, good)
    return {"key": key, "label": label, "threshold": threshold,
            "status": status, "status_label": LABEL.get(status, status),
            "tone": TONE.get(status, "unknown"), "headline": note,
            "detail": detail, "checks": checks}


def _empty(reason: str, status: str = "unknown") -> dict[str, Any]:
    """数据不足 / 不适用时仍返回三条组，页面表格形状不变。"""
    return {
        "available": True,
        "not_applicable": status == "na",
        "reason": reason,
        "as_of": "",
        "rows": [],
        "groups": [_group(k, lab, thr, [status], "clean", [], reason)
                   for k, lab, thr in _GROUP_DEFS],
        "verdict": reason,
        "verdict_tone": TONE.get(status, "unknown"),
    }


# ---------------------------------------------------------------- 三组判定

def _profit_cash(points: list[dict[str, Any]]) -> dict[str, Any]:
    """① 单季扣非 / OCF(TTM) 的同比方向。"""
    specs = (
        ("单季扣非净利同比", "deducted_q", True),
        ("经营现金流(TTM)同比", "ocf_ttm", True),
    )
    checks, statuses = [], []
    for label, key, growth in specs:
        vals = _series(points, key, growth=growth)
        status, short = _direction(vals, "improving", "deteriorating")
        tail = vals[-config.FB_TREND_POINTS:]
        detail = short or f"近 {config.FB_TREND_POINTS} 季 {_seq_text(tail, growth=True)}"
        last = next((v for v in reversed(vals) if v is not None), None)
        value_text = signed_pct(last / 100.0) if last is not None else "—"
        checks.append(_check(label, value_text,
                             "最近 3 季至少连续 2 季同向", status, detail))
        statuses.append(status)
    good = "improving" if all(s == "improving" for s in statuses) else "bottomed"
    group = _group(_GROUP_DEFS[0][0], _GROUP_DEFS[0][1], _GROUP_DEFS[0][2],
                   statuses, good, checks,
                   "同比口径：(本期 − 上年同季) ÷ |上年同季|；亏损基数下减亏为正。"
                   "单季经营现金流季节性强，只展示，方向以 TTM 为准。")
    return {"group": group, "rows": {
        "deducted_yoy": _series(points, "deducted_q", growth=True),
        "ocf_ttm_yoy": _series(points, "ocf_ttm", growth=True),
    }}


def _returns_margin(points: list[dict[str, Any]]) -> dict[str, Any]:
    """② ROETTM / 单季毛利率、净利率同比点差。"""
    checks: list[dict[str, Any]] = []
    statuses: list[str] = []

    # ROETTM：TTM 口径可跨季比，仍与上年同季对照
    roe_now = to_num(points[-1].get("roe_ttm"))
    prev = _same_quarter_last_year(points, len(points) - 1)
    roe_prev = to_num(prev.get("roe_ttm")) if prev else None
    if roe_now is None or roe_prev is None:
        st = "unknown"
        val, detail = "—", "ROETTM 缺失，无法与上年同季比较"
    else:
        st = "stable" if (roe_now - roe_prev) >= -config.FB_ROE_SLIP_MAX else "weak"
        val = pct(roe_now)
        detail = (f"ROETTM {pct(roe_now)} vs 上年同季 {pct(roe_prev)}"
                  f"（{roe_now - roe_prev:+.1f}pct）")
    checks.append(_check("ROE(TTM)", val, f"≥ 上年同季 −{config.FB_ROE_SLIP_MAX:g}pct",
                         st, detail))
    statuses.append(st)

    # 单季毛利率 / 净利率：用点差，不用增速（30%→31% 是 +1pct，不是 +3.3%）
    for label, key in (("单季毛利率同比", "gross_q"), ("单季净利率同比", "net_q")):
        vals = _series(points, key, growth=False)
        st, short = _direction(vals, "stable", "weak", mid="stable")
        tail = vals[-config.FB_TREND_POINTS:]
        detail = short or f"近 {config.FB_TREND_POINTS} 季 {_seq_text(tail, growth=False)}"
        last = next((v for v in reversed(vals) if v is not None), None)
        checks.append(_check(label, f"{last:+.1f}pct" if last is not None else "—",
                             "连续 2 季不再走低", st, detail))
        statuses.append(st)

    return _group(_GROUP_DEFS[1][0], _GROUP_DEFS[1][1], _GROUP_DEFS[1][2],
                  statuses, "stable", checks,
                  "累计 ROE / 利润率年内自然递增，不可跨季直比；这里只用 ROETTM 与"
                  "单季口径，并且按上年同季比较。")


def _balance_cash(points: list[dict[str, Any]],
                  annual: list[dict[str, Any]]) -> dict[str, Any]:
    """③ 季度占款比同比 + 长期净现比。"""
    checks: list[dict[str, Any]] = []
    statuses: list[str] = []

    # (应收账款/票据 + 存货) / 营收(TTM)：近 3 季至少 2 季同比点差超阈值视为膨胀
    ratios = _ratio_series(points)
    diffs = [None] * len(points)
    for i in range(len(points)):
        j = _same_quarter_index(points, i)
        if j is not None:
            diffs[i] = _point_diff(ratios[i], ratios[j])
    raw = list(diffs)
    while raw and raw[0] is None:          # 只去掉序列开头的缺口
        raw.pop(0)
    tail = raw[-config.FB_TREND_POINTS:]
    if len(tail) < config.FB_TREND_POINTS or any(v is None for v in tail):
        st, detail = "unknown", "最近 3 季应收存货占比不完整，不判定"
    else:
        limit = config.FB_AR_INV_RATIO_SLIP * 100.0
        over = sum(1 for v in tail if v > limit)
        # 单季尖峰不算：最近 3 季里至少 2 季超阈值才算膨胀
        st = "alert" if over >= 2 else "clean"
        detail = (f"近 {config.FB_TREND_POINTS} 季同比点差 "
                  f"{_seq_text(tail, growth=False)}；{over} 季超 "
                  f"+{limit:g}pct，当前占比 "
                  f"{pct(next((v for v in reversed(ratios) if v is not None), None))}")
    last_ratio = next((v for v in reversed(ratios) if v is not None), None)
    checks.append(_check("应收+存货/营收(TTM)", pct(last_ratio),
                         f"近 {config.FB_TREND_POINTS} 季最多 1 季 > +"
                         f"{config.FB_AR_INV_RATIO_SLIP * 100:g}pct", st, detail))
    statuses.append(st)

    # 长期净现比：近 N 年年报 OCF / 归母净利
    # 亏损年份不参与比值（负分母没有经济含义），但要把剔除数量说出来；
    # 可用盈利年份不足 3 年就判 unknown，避免用一两年样本硬下结论。
    pairs, loss_years = [], 0
    for y in annual[-config.FB_CASH_NI_LONG_YEARS:]:
        np_, ocf = to_num(y.get("net_profit")), to_num(y.get("ocf"))
        if np_ is None or ocf is None:
            continue
        if np_ <= 0:
            loss_years += 1
            continue
        pairs.append(ocf / np_)
    if not pairs:
        st, val, detail = "unknown", "—", (
            f"近 {config.FB_CASH_NI_LONG_YEARS} 年年报净利润均非正，"
            "净现比不适用")
    elif len(pairs) < config.FB_CASH_NI_MIN_YEARS:
        st, val, detail = "unknown", "—", (
            f"可用盈利年份仅 {len(pairs)} 年"
            f"（需 ≥{config.FB_CASH_NI_MIN_YEARS} 年）"
            + (f"；另有 {loss_years} 年亏损/零利润已剔除" if loss_years else ""))
    else:
        med = median(pairs)
        above = sum(1 for v in pairs if v >= config.FB_CASH_NI_TARGET)
        st = ("alert" if (med is not None and med < config.FB_CASH_NI_LONG_MIN)
              else "clean")
        val = num(med, 2) if med is not None else "—"
        detail = (f"近 {len(pairs)} 个盈利年份 CFO/归母净利中位数 {val}，"
                  f"{above}/{len(pairs)} 年 ≥ {config.FB_CASH_NI_TARGET:g}"
                  + (f"；{loss_years} 年亏损/零利润已剔除" if loss_years else "")
                  + "；OCF 为合并口径、净利润为归母口径，少数股东占比高时仅作参考")
    checks.append(_check("长期净现比（年报）", val,
                         f"中位数 ≥ {config.FB_CASH_NI_LONG_MIN:g}"
                         f"（目标 {config.FB_CASH_NI_TARGET:g}）", st, detail))
    statuses.append(st)

    # 最新 TTM 净现比：与第二节「现金流质量」同源，但不重算四档结论
    ocf_ttm = to_num(points[-1].get("ocf_ttm"))
    np_ttm = to_num(points[-1].get("np_ttm"))
    ttm = (ocf_ttm / np_ttm) if (ocf_ttm is not None and np_ttm and np_ttm > 0) else None
    if ttm is None:
        st, detail = "unknown", "TTM 净现比数据不足"
    elif ttm < config.CASH_NI_WEAK:
        st, detail = "abnormal", f"TTM 净现比 {num(ttm, 2)}，低于 {config.CASH_NI_WEAK:g}"
    elif ttm < config.CASH_NI_OK:
        st, detail = "alert", f"TTM 净现比 {num(ttm, 2)}，低于 {config.CASH_NI_OK:g}"
    else:
        st, detail = "clean", f"TTM 净现比 {num(ttm, 2)}"
    checks.append(_check("最新净现比(TTM)", num(ttm, 2),
                         f"≥ {config.CASH_NI_OK:g}", st, detail))
    statuses.append(st)

    return _group(_GROUP_DEFS[2][0], _GROUP_DEFS[2][1], _GROUP_DEFS[2][2],
                  statuses, "clean", checks,
                  "（应收+存货）/营收(TTM) 看近 3 季中至少 2 季的同比点差，"
                  "单季尖峰不算膨胀；「长期」取近 5 年年报中位数（亏损年剔除），"
                  "「OCF ≥ 净利润」的目标线为 1.0。")


# ---------------------------------------------------------------- 展示行

def _quarter_rows(points: list[dict[str, Any]],
                  yoy: dict[str, list[float | None]]) -> list[dict[str, Any]]:
    show = points[-config.FB_SHOW_QUARTERS:]
    offset = len(points) - len(show)
    rows = []
    for i, p in enumerate(show):
        k = offset + i
        d_yoy = yoy["deducted_yoy"][k]
        o_yoy = yoy["ocf_ttm_yoy"][k]
        rows.append({
            "label": p.get("label") or p.get("date") or "",
            "date": p.get("date") or "",
            "deducted_q": yi_suffix(p.get("deducted_q")),
            "deducted_yoy": signed_pct(d_yoy / 100.0) if d_yoy is not None else "—",
            "ocf_ttm": yi_suffix(p.get("ocf_ttm")),
            "ocf_ttm_yoy": signed_pct(o_yoy / 100.0) if o_yoy is not None else "—",
            "roe_ttm": pct(p.get("roe_ttm")),
            "gross_q": pct(p.get("gross_q")),
            "net_q": pct(p.get("net_q")),
        })
    return rows


def _verdict(groups: list[dict[str, Any]]) -> tuple[str, str]:
    """三组状态 → 小结。结论必须由①②③的 status/tone 合成，不能另写一套。

    先把具体是哪一组点出来，再给总判断；组内「至少 2 项确认」的缺口
    （headline=部分指标数据不足）也要在小结里显式保留，不能因为组 tone=clear
    就把缺口吞掉。
    """
    def names(tones: set[str]) -> str:
        return "、".join(g["label"] for g in groups if g["tone"] in tones)

    hit = names({"hit"})
    if hit:
        return f"部分指标仍在恶化或有异常（{hit}）：基本面底尚未确认。", "hit"
    watch = names({"watch"})
    if watch:
        return (f"部分指标走弱或方向不明（{watch}），尚未确认止跌；"
                "建议下季继续跟踪。", "watch")
    unknown = names({"unknown"})
    if unknown:
        return (f"部分指标数据不足或确认项不足（{unknown}），"
                "基本面底无法确认。", "unknown")
    partial = "、".join(
        g["label"] for g in groups
        if g["tone"] == "clear" and g.get("headline") == "部分指标数据不足")
    if partial:
        return (f"三组观察未见继续恶化，但部分指标数据不足（{partial}），"
                "尚不能视为完全确认。", "clear")
    if any(g["tone"] == "na" for g in groups):
        return "金融股口径不适用，本块不判定。", "na"
    return ("三条观察均未见继续恶化；这只是边际证据，"
            "不构成「基本面见底」结论。", "clear")


# ---------------------------------------------------------------- 主入口

def build(data: dict[str, Any] | None) -> dict[str, Any]:
    """`compute_scores()` 的输出 → 报告/看板共用的基本面底明细。

    任何输入缺口都返回结构完整的降级结果，绝不抛异常：这一块是纯展示，
    不该因为某个字段缺失就让整只股票出不了报告。
    """
    if not data:
        return _empty("没有计算数据")
    # 与 score._is_financial() 同源：金融股时 quality.not_applicable 为 True
    if (data.get("quality") or {}).get("not_applicable"):
        return _empty("金融股口径不适用：单季经营现金流、应收与存货不可比", "na")
    fin = data.get("financials") or {}
    points = list((fin.get("quarter_series") or {}).get("points") or [])
    if len(points) < config.FB_MIN_QUARTERS:
        return _empty(f"季度序列仅 {len(points)} 期，少于 {config.FB_MIN_QUARTERS} 期，不判定")

    annual = sorted(fin.get("annual") or [], key=lambda x: x.get("year") or 0)
    pc = _profit_cash(points)
    groups = [pc["group"], _returns_margin(points),
              _balance_cash(points, annual)]
    verdict, tone = _verdict(groups)
    last = points[-1]
    return {
        "available": True,
        "not_applicable": False,
        "reason": "",
        "as_of": f"{last.get('date') or ''}（{last.get('label') or ''}）",
        "rows": _quarter_rows(points, pc["rows"]),
        "groups": groups,
        "verdict": verdict,
        "verdict_tone": tone,
    }
