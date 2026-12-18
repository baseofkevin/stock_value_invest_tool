# -*- coding: utf-8 -*-
"""估值分 V、历史分位、机构预期与「质量 × 估值」决策。

2026-12-07 从 `stock_quality_screen/screen/score.py` 拆出。本模块只负责：

* 综合口径 V 分（历史估值 50 = PE/PB/PS 40 + 换手率 10，机构预期 30，现金底线 20）；
* PE/PB/PS 历史分位、换手率历史分位、机构预期、现金底线可计分项合成；
* 结合质量工具传来的 Q / 致命项 / 风险检查，给出买卖结论。

Q 分、14 条风险检查、跟踪清单仍在质量工具里，本模块不重算。
"""
from __future__ import annotations

from typing import Any

import config
from screen.fmt import num as _n
from screen.fundamental_bottom import build as build_fundamental_bottom
from screen.util import cagr, inverse, linear, mean, median, num


def _years(data: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted((data.get("financials") or {}).get("annual") or [],
                  key=lambda x: x.get("year") or 0)


# ---------------------------------------------------------------- 机构预期
def _forecast_metrics(data: dict[str, Any]) -> dict[str, Any]:
    """从机构预测中提取 V 分所需的三个原始值。

    - 目标价空间 = 目标价 / 现价 - 1；
    - 预测 PE 变化 = 当前 PE / 预测 PE - 1，正数表示预测 PE 更低；
    - 未来净利增速 = 未来 1~3 年 net_profit_yoy 均值，缺失时用复合增速兜底。
    """
    fc = data.get("forecast") or {}
    forecasts = [f for f in (fc.get("forecasts") or []) if isinstance(f, dict)]
    meta = data.get("meta") or {}

    price = num(meta.get("price"))
    target = num(fc.get("target_price"))
    target_upside = ((target / price - 1.0) * 100.0
                     if (target is not None and target > 0 and price and price > 0) else None)

    current_pe = num(meta.get("pe"))
    forecast_pe = None
    forecast_pe_year = None
    for f in forecasts:
        pe = num(f.get("pe"))
        if pe is not None and pe > 0:
            forecast_pe = pe
            forecast_pe_year = f.get("year")
            break
    pe_change = ((current_pe / forecast_pe - 1.0) * 100.0
                 if (current_pe is not None and current_pe > 0
                     and forecast_pe is not None and forecast_pe > 0) else None)

    annual = (data.get("financials") or {}).get("annual") or []
    # financials.annual 是「最新在前」的降序列表，基数必须取 annual[0]；
    # 取 annual[-1] 会退到最早一年：年数被拉长、且用更小的旧基数，成长股增速会被高估。
    base = annual[0] if annual else {}
    base_np = num(base.get("net_profit"))
    growth = None
    growth_count = 0
    growth_reason = ""
    if base_np is None:
        growth_reason = "缺少最近年报净利润"
    elif base_np <= 0:
        growth_reason = "最近年报亏损，增速不参与"
    else:
        values = [num(f.get("net_profit_yoy")) for f in forecasts[:3]]
        values = [v for v in values if v is not None]
        if values:
            growth = mean(values)
            growth_count = len(values)
        else:
            last = None
            last_year = None
            for f in reversed(forecasts):
                np_yi = num(f.get("net_profit_yi"))
                if np_yi is not None and np_yi > 0:
                    last = np_yi * 1e8
                    last_year = f.get("year")
                    break
            base_year = base.get("year")
            years = (last_year - base_year) if (last_year is not None and base_year is not None) else None
            if last is not None and years is not None and years > 0:
                growth = ((last / base_np) ** (1.0 / years) - 1.0) * 100.0
                growth_count = years
            else:
                growth_reason = "机构预测不足"
    if growth is None and not growth_reason:
        growth_reason = "机构预测不足"

    return {
        "target_price": target,
        "target_upside": target_upside,
        "current_pe": current_pe,
        "forecast_pe": forecast_pe,
        "forecast_pe_year": forecast_pe_year,
        "pe_change": pe_change,
        "growth": growth,
        "growth_count": growth_count,
        "growth_reason": growth_reason,
    }


def _historical_valuation(data: dict[str, Any]) -> dict[str, Any]:
    """历史分位参考分：只回答“当前估值在自身历史里贵不贵”。

    它是综合 V 历史块中的 PE/PB/PS 分位（权重 40），只回答“当前估值在自身
    历史里贵不贵”；换手率历史分位另占 10，机构预期、现金底线分别回答另外两个问题。严格口径要求 ≥2 个指标、跨度 ≤45pp、
    样本 ≥52 周；不满足时这块不计分，而不是把缺失当 0 分。可计分子项不足两项时，
    才由 `_fallback_valuation()` 复用同一批 metrics 兜底（样本够即可，放宽口径限制）。
    口径与报告第一节的“估值位置”一致：
    取可用分位中位数；PE 为负时该口径的 percentile 本来就是 None。
    """
    val = data.get("valuation") or {}
    metrics = val.get("metrics") or {}
    sample = val.get("sample") or {}
    try:
        points = int(sample.get("points") or 0)
    except (TypeError, ValueError):
        points = 0
    items: list[dict[str, Any]] = []
    for key in ("pe", "pb", "ps"):
        m = metrics.get(key) or {}
        p = num(m.get("percentile"))
        if p is None:
            continue
        items.append({
            "key": key,
            "label": m.get("label") or key.upper(),
            "percentile": round(p, 1),
            "current": num(m.get("current")),
            "points": int(m.get("points") or 0),
        })

    base: dict[str, Any] = {
        "available": False,
        "method": "historical_percentile",
        "score": None,
        "grade": "",
        "verdict": "",
        "median_percentile": None,
        "sample_weeks": points,
        "spread": round(max(x["percentile"] for x in items)
                        - min(x["percentile"] for x in items), 1) if items else None,
        "metrics": items,
        "reason": "",
    }
    if not items:
        base["reason"] = "没有可用的 PE/PB/PS 历史分位"
        return base
    if points < config.VAL_MIN_SAMPLE_WEEKS:
        base["reason"] = (f"历史分位样本仅 {points} 周（不足 "
                          f"{config.VAL_MIN_SAMPLE_WEEKS} 周），不给分")
        return base
    if len(items) < config.HIST_VAL_MIN_METRICS:
        base["reason"] = (f"可用历史分位只有 {len(items)} 个口径"
                          f"（少于 {config.HIST_VAL_MIN_METRICS} 个），不给分")
        return base

    spread = max(x["percentile"] for x in items) - min(x["percentile"] for x in items)
    if spread > config.VAL_SPREAD_STRONG:
        base["reason"] = (f"分位跨度 {spread:.0f}pp（超过 "
                          f"{config.VAL_SPREAD_STRONG:.0f}pp），口径分歧过大，不给分")
        return base
    mid = median([x["percentile"] for x in items])
    if mid is None:
        base["reason"] = "历史分位中位数无法计算"
        return base
    band, verdict = "—", ""
    for low, high, name, word in config.VAL_BANDS:
        if low <= mid < high:
            band, verdict = name, word
            break
    base.update({
        "available": True,
        "score": round(max(0.0, min(100.0, 100.0 - mid)), 1),
        "grade": band,
        "verdict": verdict,
        "median_percentile": round(mid, 1),
    })
    return base


def _grade(total: float | None) -> str:
    if total is None:
        return "数据不足"
    if total >= 80:
        return "明显低估"
    if total >= 65:
        return "低估"
    if total >= 50:
        return "合理"
    if total >= 35:
        return "偏高"
    return "明显高估"


def _fallback_valuation(data: dict[str, Any],
                        historical: dict[str, Any],
                        turnover: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """可计分子项不足两项时的替代估值：历史分位优先，现金底线兜底。

    两者都衡量“当前价格贵不贵”，只换口径，不改变 V 的方向（越高越便宜）：
      · 历史分位：V = 100 − PE/PB/PS 分位中位数；
      · 现金底线：V 由「市值低于 3 年现金底线的安全边际」线性映射。
    """
    metrics = [m for m in (historical.get("metrics") or [])
               if isinstance(m, dict) and num(m.get("percentile")) is not None]
    points = int(historical.get("sample_weeks") or 0)
    # 严格参考分要求 ≥2 个口径、跨度 ≤45pp；但机构预期已经缺失时，只要样本够，
    # 单一/分歧大的历史分位仍然是可用的替代口径（按中位数兜底并注明）。
    if metrics and points >= config.VAL_MIN_SAMPLE_WEEKS:
        mid = median([num(m.get("percentile")) for m in metrics])
        if mid is not None:
            score = round(100.0 - mid, 1)
            raw = " · ".join(
                f"{m.get('label')} P{num(m.get('percentile')):.0f}" for m in metrics)
            raw += f" → 中位 P{mid:.0f}"
            strict = historical.get("available")
            note = ("可计分子项不足两项，机构预期也不能单独计分，改用自身历史估值位置"
                    if strict else
                    "可计分子项不足两项；历史分位口径不足/分歧较大，按可用分位中位数兜底")
            return {
                "score": score,
                "grade": _grade(score),
                "parts": [{
                    "key": "historical_median",
                    "label": "PE/PB/PS 历史分位中位数",
                    "score": score,
                    "max": 100.0,
                    "raw": raw + ("" if strict else "（兜底）"),
                }],
                "coverage": 0.0,
                "method": "historical_percentile",
                "method_label": "PE/PB/PS 历史分位",
                "fallback": True,
                "fallback_reason": note,
                "historical": historical,
                "turnover": turnover or {},
            }

    cv = data.get("cash_valuation") or {}
    anchors = [a for a in (cv.get("anchors") or []) if isinstance(a, dict)]
    if not anchors:
        return None
    anchor = next((a for a in anchors
                   if a.get("years") == config.CASH_FALLBACK_YEARS), None)
    if anchor is None:
        anchor = min(anchors, key=lambda a: a.get("years") or 999)
    margin = num(anchor.get("margin_pct"))
    if margin is None:
        return None
    low, high = config.CASH_MARGIN_RANGE
    score = round(linear(margin, low, high, 100), 1)
    years = anchor.get("years")
    times = num(anchor.get("cap_times"))
    raw = f"安全边际 {margin:+.1f}%"
    if times is not None:
        raw += f"；市值/底线 {times:.2f}x"
    return {
        "score": score,
        "grade": _grade(score),
        "parts": [{
            "key": "cash_anchor",
            "label": f"{years} 年现金底线安全边际",
            "score": score,
            "max": 100.0,
            "raw": raw,
        }],
        "coverage": 0.0,
        "method": "cash_anchor",
        "method_label": f"{years} 年现金底线",
        "fallback": True,
        "fallback_reason": "可计分子项不足两项，机构预期也不能单独计分，改用现金扣除与底线估值",
        "historical": historical,
        "turnover": turnover or {},
    }


def _history_part(historical: dict[str, Any]) -> dict[str, Any]:
    """历史估值位置：严格口径可用时才计分。"""
    metrics = [m for m in (historical.get("metrics") or [])
               if isinstance(m, dict) and num(m.get("percentile")) is not None]
    if historical.get("available"):
        raw = " · ".join(
            f"{m.get('label')} P{num(m.get('percentile')):.0f}" for m in metrics)
        mid = num(historical.get("median_percentile"))
        if mid is not None:
            raw += f" → 中位 P{mid:.0f}"
        score = num(historical.get("score"))
    else:
        raw = historical.get("reason") or "历史分位不足，未计分"
        score = None
    return {
        "key": "historical_percentile",
        "label": config.VALUATION_WEIGHT_TEXT["historical_percentile"],
        "score": round(score, 1) if score is not None else None,
        "max": config.VALUATION_WEIGHTS["historical_percentile"],
        "raw": raw,
    }


def _turnover_valuation(data: dict[str, Any]) -> dict[str, Any]:
    """历史换手率分位：低换手 = 高分（冷门/无人问津），权重 10。

    数据在 compute._turnover() 里按库内日 K 的成交量 ÷ 当前流通股本算出；
    这里只消费，不连库。样本不足时不计分，也不把缺失当 0 分。
    """
    t = data.get("turnover") or {}
    available = bool(t.get("available"))
    return {
        "available": available,
        "score": num(t.get("score")) if available else None,
        "percentile": num(t.get("percentile")),
        "current": num(t.get("current")),
        "sample_weeks": int(t.get("sample_weeks") or t.get("points") or 0),
        "reason": t.get("reason") or ("" if available else "没有历史换手率数据"),
        "basis": t.get("basis") or "",
    }


def _turnover_part(turnover: dict[str, Any]) -> dict[str, Any]:
    """换手率历史分位：严格样本够才计分；当前值取 20 日均换手。"""
    if turnover.get("available"):
        current = num(turnover.get("current"))
        percentile = num(turnover.get("percentile"))
        raw = []
        if current is not None:
            raw.append(f"当前20日均 {_n(current, 3)}%")
        if percentile is not None:
            raw.append(f"历史分位 P{percentile:.0f}")
        raw_text = " · ".join(raw) or "换手率历史分位"
        score = num(turnover.get("score"))
    else:
        raw_text = turnover.get("reason") or "换手率历史样本不足，未计分"
        score = None
    return {
        "key": "turnover_percentile",
        "label": config.VALUATION_WEIGHT_TEXT["turnover_percentile"],
        "score": round(score, 1) if score is not None else None,
        "max": config.VALUATION_WEIGHTS["turnover_percentile"],
        "raw": raw_text,
    }


def _display_parts(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """展示用分项：把 PE/PB/PS 与换手率两行合成「PE/PB/PS/换手率 历史分位」。

    计分仍按 40 + 10 两行分别算（缺失时各自不计分），这里只合并展示，
    避免同一历史块在报告里出现两个层级相同的名字。
    """
    special = {"historical_percentile", "turnover_percentile"}
    history = [p for p in parts if p.get("key") in special]
    if not history:
        return parts
    rest = [p for p in parts if p.get("key") not in special]
    available = [p for p in history if p.get("score") is not None]
    if available:
        max_w = sum(float(p.get("max") or 0) for p in available)
        score = (sum(float(p["score"]) * float(p.get("max") or 0)
                     for p in available) / max_w) if max_w else None
    else:
        max_w = sum(float(p.get("max") or 0) for p in history)
        score = None
    short = {"historical_percentile": "PE/PB/PS", "turnover_percentile": "换手率"}
    raw_pieces = []
    for p in history:
        text = str(p.get("raw") or "").strip()
        name = short.get(p.get("key"), str(p.get("label") or ""))
        if p.get("score") is None:
            raw_pieces.append(f"{name}未计分：{text}" if text
                              else f"{name}未计分")
        elif text:
            raw_pieces.append(f"{name}：{text}")
    combined = {
        "key": "historical_percentile",
        "label": config.HISTORY_GROUP_LABEL,
        "score": round(score, 1) if score is not None else None,
        "max": max_w,
        "raw": "；".join(raw_pieces),
    }
    return [combined] + rest


def _cash_parts(data: dict[str, Any]) -> list[dict[str, Any]]:
    """现金扣除与现金底线：扣现金 PE（越低越便宜）+ 3 年安全边际。"""
    cv = data.get("cash_valuation") or {}
    ex_pe = num(cv.get("ex_cash_pe"))
    negative = bool(cv.get("negative_ex_cash"))
    if negative:
        ex_score = 100.0
        ex_raw = "扣现金市值为负（现金 > 市值）"
    elif ex_pe is not None and ex_pe > 0:
        ex_score = inverse(ex_pe, *config.CASH_PE_RANGE, 100)
        ex_raw = f"扣现金 PE {_n(ex_pe)}x（市值 − 货币资金）"
    else:
        ex_score = None
        ex_raw = "缺少扣现金 PE（净利润或市值不可用）"

    anchor = None
    for item in cv.get("anchors") or []:
        if isinstance(item, dict) and item.get("years") == config.CASH_FALLBACK_YEARS:
            anchor = item
            break
    margin = num((anchor or {}).get("margin_pct"))
    cap_times = num((anchor or {}).get("cap_times"))
    if cap_times is None and margin is not None:
        # 安全边际 = 1 − 市值/底线；缺倍数时用同一口径反推，不另造阈值。
        cap_times = 1.0 - margin / 100.0
    if cap_times is None:
        anchor_score = None
        anchor_raw = f"缺少 {config.CASH_FALLBACK_YEARS} 年现金底线"
    else:
        anchor_score = inverse(cap_times, *config.CASH_CAP_TIMES_RANGE, 100)
        anchor_raw = f"市值/底线 {cap_times:.2f}x"
        if margin is not None:
            anchor_raw += f"（安全边际 {margin:+.1f}%）"

    return [
        {"key": "ex_cash_pe",
         "label": config.VALUATION_WEIGHT_TEXT["ex_cash_pe"],
         "score": round(ex_score, 1) if ex_score is not None else None,
         "max": config.VALUATION_WEIGHTS["ex_cash_pe"],
         "raw": ex_raw},
        {"key": "cash_anchor",
         "label": config.VALUATION_WEIGHT_TEXT["cash_anchor"],
         "score": round(anchor_score, 1) if anchor_score is not None else None,
         "max": config.VALUATION_WEIGHTS["cash_anchor"],
         "raw": anchor_raw},
    ]


def _valuation_score(data: dict[str, Any]) -> dict[str, Any]:
    """估值分 V：历史位置 + 机构预期 + 现金底线三块综合计分。

    权重见 `config.VALUATION_WEIGHTS`：
      历史 50（PE/PB/PS 40 + 换手率 10）；机构 30（目标价 10 / 预测 PE 10 / 增速 10）；
      现金 20（扣现金 PE 10 / 3 年现金底线 10）。
    缺失项按可用权重归一；只有单项可算时退回原来的历史分位/现金底线单口径。
    """
    m = _forecast_metrics(data)

    def _score(value: float | None, key: str) -> float | None:
        if value is None:
            return None
        low, high = config.VALUATION_RANGES[key]
        return linear(value, low, high, 100)

    target_score = _score(m["target_upside"], "target_upside")
    pe_score = _score(m["pe_change"], "forecast_pe")
    growth_score = _score(m["growth"], "profit_growth")

    if m["target_price"] is not None and m["target_upside"] is not None:
        target_raw = f"目标价 {_n(m['target_price'])} 元（{m['target_upside']:+.1f}%）"
    elif m["target_price"] is not None:
        target_raw = f"目标价 {_n(m['target_price'])} 元（现价缺失）"
    else:
        target_raw = "无目标价"
    if m["current_pe"] is not None and m["forecast_pe"] is not None:
        year = f"{m['forecast_pe_year']}E" if m["forecast_pe_year"] else "预测"
        pe_raw = f"当前 {_n(m['current_pe'])}x → {year} {_n(m['forecast_pe'])}x"
    else:
        pe_raw = "缺少当前 PE 或预测 PE"
        chart = ((data.get("valuation") or {}).get("chart") or {})
        if m["current_pe"] is None and chart.get("pe_negative_latest"):
            pe_raw = "口径日 PE 为负，不参与"
    growth_raw = (f"未来 {m['growth_count']} 年均值 {m['growth']:+.1f}%"
                  if m["growth"] is not None else m["growth_reason"])

    # 机构三项目前仍要求「有增速 + 目标价或预测 PE 至少一个」，缺一项则
    # 整块不计分；宁可少一块，也不拿半套机构数据凑满权重。
    institution_ready = (growth_score is not None
                         and (target_score is not None or pe_score is not None))
    if not institution_ready:
        target_score = pe_score = growth_score = None

    historical = _historical_valuation(data)
    turnover = _turnover_valuation(data)
    parts = [
        _history_part(historical),
        _turnover_part(turnover),
        {"key": "target_upside", "label": config.VALUATION_WEIGHT_TEXT["target_upside"],
         "score": target_score, "max": config.VALUATION_WEIGHTS["target_upside"],
         "raw": target_raw},
        {"key": "forecast_pe", "label": config.VALUATION_WEIGHT_TEXT["forecast_pe"],
         "score": pe_score, "max": config.VALUATION_WEIGHTS["forecast_pe"],
         "raw": pe_raw},
        {"key": "profit_growth", "label": config.VALUATION_WEIGHT_TEXT["profit_growth"],
         "score": growth_score, "max": config.VALUATION_WEIGHTS["profit_growth"],
         "raw": growth_raw},
    ] + _cash_parts(data)
    for part in parts:
        if part["score"] is not None:
            part["score"] = round(part["score"], 1)

    available = [p for p in parts if p["score"] is not None]
    display_parts = _display_parts(parts)
    max_available = sum(p["max"] for p in available)
    blocks = {
        "history" if p["key"] in ("historical_percentile", "turnover_percentile") else
        "institution" if p["key"] in ("target_upside", "forecast_pe", "profit_growth") else
        "cash"
        for p in available
    }
    total = None
    if len(available) >= 2 and max_available:
        total = sum(p["score"] * p["max"] / 100.0 for p in available) / max_available * 100.0
    if total is None:
        fallback = _fallback_valuation(data, historical, turnover)
        if fallback is not None:
            return fallback
        return {
            "score": None,
            "grade": "数据不足",
            "parts": parts,
            "display_parts": display_parts,
            "coverage": 0.0,
            "method": "combined",
            "method_label": "综合口径",
            "fallback": False,
            "fallback_reason": "",
            "historical": historical,
            "turnover": turnover,
        }

    if len(blocks) >= 2:
        method_label = "综合口径"
    elif blocks == {"institution"}:
        method_label = "机构预期"
    elif blocks == {"history"}:
        method_label = config.HISTORY_GROUP_LABEL
    else:
        method_label = "现金底线"
    return {
        "score": round(total, 1),
        "grade": _grade(total),
        "parts": parts,
        "display_parts": display_parts,
        "coverage": round(max_available, 1),
        "method": "combined",
        "method_label": method_label,
        "fallback": False,
        "fallback_reason": "",
        "historical": historical,
        "turnover": turnover,
    }


# ---------------------------------------------------------------- 决策
def _gate_level(risks: dict[str, Any]) -> str | None:
    """闸门会把买入类结论压到哪一档：'avoid' / 'watch' / None（不触发）。"""
    checks = risks.get("checks") or []
    hits = [c for c in checks if c.get("status") == "hit"]
    watches = [c for c in checks if c.get("status") == "watch"]
    if any(c.get("key") in config.RISK_HEADLINE_KEYS for c in hits) or len(hits) >= 2:
        return "avoid"
    if len(watches) >= 2 or len(hits) == 1:
        return "watch"
    return None


def _risk_gate(result: dict[str, Any], risks: dict[str, Any]) -> dict[str, Any] | None:
    """决策矩阵的一致性闸门：质量工具的第二节信号必须在结论层生效。

    只在**买入方向**生效：太贵、回避这些负面结论本来就更谨慎，不需要再降一次，
    也避免“数据缺失”被变成“更保守等于更好”。
    """
    if result.get("key") not in config.BUY_KEYS:
        return None
    checks = risks.get("checks") or []
    hits = [c for c in checks if c.get("status") == "hit"]
    watches = [c for c in checks if c.get("status") == "watch"]
    headline = [c for c in hits if c.get("key") in config.RISK_HEADLINE_KEYS]
    level = _gate_level(risks)

    def _names(items: list[dict[str, Any]], limit: int = 3) -> str:
        names = [c.get("name") or c.get("key") for c in items]
        more = f" 等 {len(names)} 项" if len(names) > limit else ""
        return "、".join(names[:limit]) + more

    if level == "avoid":
        if headline:
            reason = f"第二节一票否决位命中（{_names(headline)}）"
            if len(hits) > len(headline):
                reason += f"，另有 {len(hits) - len(headline)} 项命中"
        else:
            reason = f"第二节命中 {len(hits)} 项（{_names(hits)}）"
        return {"key": "avoid", "label": "回避", "hits": len(hits), "watches": len(watches),
                "note": f"第二节：命中 {len(hits)} 项、提示 {len(watches)} 项 → 买入类结论降级为回避",
                "reason": f"{reason}，按质量与估值本可「{result['label']}」，"
                          f"但风险信号未消化，结论降为回避"}
    if level == "watch":
        part = []
        if hits:
            part.append(f"命中 {len(hits)} 项（{_names(hits)}）")
        if watches:
            part.append(f"提示 {len(watches)} 项")
        return {"key": "watch", "label": "观察，第二节有信号",
                "hits": len(hits), "watches": len(watches),
                "note": f"第二节：{'、'.join(part)} → 买入类结论降级为观察",
                "reason": f"第二节{'、'.join(part)}，按质量与估值本可「{result['label']}」，"
                          f"先看第二节原文再决定"}
    return None


def _decision(q_score: float | None, v: dict[str, Any],
              quality_ctx: dict[str, Any]) -> dict[str, Any]:
    """质量调整后的估值门槛：Q 越低，要求的 V 越高；Q<45 禁止买入。

    `quality_ctx` 由质量工具的结果带进来：Q 分、致命项、风险检查、买入阻断。
    没有质量结果时 Q 为空，结论只能是「数据不足」。
    """
    qs, vs = q_score, v.get("score")
    fatal = list(quality_ctx.get("fatal") or [])
    risks = {"checks": quality_ctx.get("risks") or []}
    if quality_ctx.get("not_applicable"):
        return {"key": "unknown", "label": "金融股不适用，不做初筛",
                "reason": "银行/保险/证券的 FCF、速动比率与有息负债口径与工商企业不可比，"
                          "质量工具不输出 Q 分；本工具只展示机构预期与估值位置"}
    if not quality_ctx.get("available"):
        return {"key": "unknown", "label": "数据不足，不下结论",
                "reason": "这一批没有这只票的质量结果，Q 分取不到；先跑质量初筛再跑估值"}
    if fatal:
        return {"key": "avoid", "label": "回避", "reason": "出现致命风险：" + "；".join(fatal)}

    # Q 的地板必须先于「缺 V」判定：缺数据不能让结论更宽松。
    if qs is not None and qs < config.QUALITY_HARD_FLOOR:
        return {"key": "avoid", "label": "回避",
                "reason": f"质量分 {qs:.1f} 低于 {config.QUALITY_HARD_FLOOR:.0f}，禁止买入"}

    if vs is None:
        return {"key": "unknown", "label": "数据不足，不下结论",
                "reason": "估值分无法计算：机构预期不足，且历史分位/现金底线也不可用"}
    if qs is None:
        return {"key": "unknown", "label": "数据不足，不下结论",
                "reason": "质量分无法计算；先补齐质量初筛"}

    result: dict[str, Any] | None = None
    for tier in config.DECISION_MATRIX:
        if qs < tier["q_min"]:
            continue
        for rule in tier["rules"]:
            if rule["v_min"] is None or vs >= rule["v_min"]:
                result = {"key": rule["key"], "label": rule["label"], "reason": rule["reason"]}
                break
        break
    if result is None:
        return {"key": "avoid", "label": "回避",
                "reason": f"质量分 {qs:.1f} 超出决策矩阵覆盖范围"}

    gate = _risk_gate(result, risks)
    if gate:
        return gate

    blockers = list(quality_ctx.get("blockers") or [])
    coverage = int(quality_ctx.get("institution_coverage") or 0)
    if coverage < config.BUY_MIN_INSTITUTION_COVERAGE:
        blockers.append(f"机构覆盖 {coverage} 家（少于 {config.BUY_MIN_INSTITUTION_COVERAGE} 家）")
    if result["key"] in config.BUY_KEYS and blockers:
        return {"key": "watch", "label": "观察，等待数据完整",
                "reason": f"按质量与估值可{result['label']}，但" + "；".join(blockers) + "，暂不买入"}
    return result


def _expectation_flags(data: dict[str, Any], v: dict[str, Any]) -> list[str]:
    """预期差提示：机构预测与公司自身历史/估值分位不一致时点一句。"""
    fc = data.get("forecast") or {}
    flags: list[str] = []
    if not fc.get("available"):
        return flags
    ys = _years(data)
    hist = None
    if len(ys) >= 4:
        hist = cagr(ys[-4].get("net_profit"), ys[-1].get("net_profit"), 3)
    forecasts = fc.get("forecasts") or []
    nxt = next((f for f in forecasts if f.get("net_profit_yoy") is not None), None)
    if nxt and hist is not None and nxt["net_profit_yoy"] > hist + 15:
        flags.append(f"机构预期下一年净利增速 {nxt['net_profit_yoy']:.1f}%，"
                     f"明显高于公司近 3 年实际增速 {hist:.1f}%，预期偏乐观。")
    target = fc.get("target_price")
    price = (data.get("meta") or {}).get("price")
    if target and price:
        upside = (target / price - 1) * 100
        if upside > 30 and (v.get("score") is not None and v["score"] < 60):
            flags.append(f"机构目标价较现价高 {upside:.1f}%，"
                         f"但规则估值分仅 {v['score']:.0f}，两者分歧较大。")
    if nxt and nxt["net_profit_yoy"] < 0:
        pe = ((data.get("valuation") or {}).get("metrics") or {}).get("pe") or {}
        if pe.get("percentile") is not None and pe["percentile"] < 30:
            flags.append("机构预测净利下滑，而当前 PE 分位很低，低估值可能已反映盈利下修。")
    return flags


def _tracking(data: dict[str, Any], v: dict[str, Any]) -> list[dict[str, str]]:
    """估值模块自己的跟踪清单：只看估值/机构预期，不重复质量工具的 Q 指标。"""
    val = data.get("valuation") or {}
    metrics = val.get("metrics") or {}
    fc = data.get("forecast") or {}
    items: list[dict[str, str]] = []

    def _pct(metric: dict[str, Any]) -> str:
        p = metric.get("percentile")
        return f"{p}%" if p is not None else "—"

    for key, label in (("pe", "PE 分位"), ("pb", "PB 分位"), ("ps", "PS 分位")):
        m = metrics.get(key) or {}
        items.append({"metric": label, "current": _pct(m),
                      "threshold": "< 80%", "frequency": "每月"})
    target = fc.get("target_price")
    price = (data.get("meta") or {}).get("price")
    upside = ((target / price - 1) * 100) if (target and price) else None
    items.append({"metric": "机构目标价",
                  "current": (f"{_n(target)} 元（{upside:+.1f}%）"
                              if target is not None and upside is not None
                              else (f"{_n(target)} 元" if target is not None else "无覆盖")),
                  "threshold": "目标价空间 > 0", "frequency": "每季"})
    items.append({"metric": "盈利预测年度",
                  "current": f"{len(fc.get('forecasts') or [])} 个年度",
                  "threshold": "不下修、不空覆盖", "frequency": "每季"})
    items.append({"metric": "覆盖机构",
                  "current": f"{int(fc.get('coverage') or 0)} 家",
                  "threshold": f"≥ {config.BUY_MIN_INSTITUTION_COVERAGE} 家",
                  "frequency": "每季"})
    hist = v.get("historical") or {}
    used = (v.get("method") == "historical_percentile")
    if hist.get("available"):
        hist_current = (f"{_n(hist.get('score'))} 分（{hist.get('grade') or '—'}）"
                        + ("，已用于 V" if used else ""))
    elif used:
        hist_current = f"按可用分位兜底 {_n(v.get('score'), 1)} 分，已用于 V"
    else:
        hist_current = "不适用"
    items.append({"metric": "历史分位参考",
                  "current": hist_current,
                  "threshold": ("已用于计算 V" if used else "只展示，不参与结论"),
                  "frequency": "每月"})
    return items


# ---------------------------------------------------------------- 入口
def compute_valuation(data: dict[str, Any],
                      quality_ctx: dict[str, Any]) -> dict[str, Any]:
    """把 V、历史分位、决策写回 `data`（与质量工具的 `compute_scores` 同层）。"""
    if any(k in str((data.get("meta") or {}).get("industry") or "")
           for k in config.FINANCIAL_INDUSTRY_KEYWORDS):
        v = {"score": None, "grade": "金融股不适用", "parts": [], "coverage": 0.0,
             "not_applicable": True,
             "historical": {"available": False, "method": "historical_percentile",
                            "score": None, "grade": "", "verdict": "",
                            "median_percentile": None, "sample_weeks": 0,
                            "metrics": [], "reason": "金融股不适用"},
             "turnover": _turnover_valuation(data)}
    else:
        v = _valuation_score(data)
    # 机构覆盖：V 的输入，也是「可买」的前置条件
    fc = data.get("forecast") or {}
    quality_ctx = dict(quality_ctx or {})
    quality_ctx["institution_coverage"] = int(fc.get("coverage") or 0)
    decision = _decision(quality_ctx.get("q"), v, quality_ctx)
    data["valuation_score"] = v
    data["decision"] = decision
    data["flags"] = _expectation_flags(data, v)
    # 报告第一节第 4 小节「企业的基本面底」：纯展示，放在最后算；不进 V/决策。
    data["fundamental_bottom"] = build_fundamental_bottom(data)
    data["tracking"] = _tracking(data, v)
    return data
