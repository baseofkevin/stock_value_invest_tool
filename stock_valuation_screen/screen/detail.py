"""估值结论之外的「明细」：看板个股页要摆的那一块，纯 JSON。

2026-12-07 从 `stock_quality_screen/screen/detail.py` 拆出，只保留估值/机构预期
相关字段：

* `v`：V 分、档位、三个分项、历史分位参考；
* `valuation`：PE/PB/PS 当前值 + 自身历史分位；
* `price_range`：当前价在历史最高—最低区间中的位置（只展示，不进入 V / 结论）；
* `forecast`：机构目标价、三个预测年度、评级分布、覆盖家数；
* `cash_valuation`：现金扣除与底线估值；
* `fundamental_bottom`：企业的基本面底（季度证据表 + 三条观察）；
* `quality_ref`：本工具决策时引用的 Q 分（来自质量结果，不由本工具重算）。

只放**展示用的字符串与数**，不放原始序列（那是几百个周点的数组，页面不画它）。
旧行没有这个键，页面降级成一句话（"这条结果没有明细，重跑一次就有了"）。
"""
from __future__ import annotations

from typing import Any

STATUS_LABEL = {"hit": "命中", "watch": "提示", "clear": "通过",
                "unknown": "数据不足", "na": "不适用"}


def _num(value, digits: int = 1):
    """四舍五入到 digits 位；None/NaN 原样给 None（页面上显示 —）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if value != value:                     # NaN
        return None
    return round(float(value), digits)


def _v_parts(parts: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """V 的 `score` 是 0–100 的百分制，`max` 是权重（V 总分 = Σ score×权重÷可计分权重）。

    拆成 score/weight 两个键，别让页面拿 score 去比 max（会画出 84.8/40 这种
    超过满分的条）。
    """
    return [{
        "label": p.get("label") or "",
        "score": _num(p.get("score")),
        "weight": _num(p.get("max"), 2),
        "raw": p.get("raw") or "",
    } for p in parts or []]


def _valuation(val: dict[str, Any] | None) -> dict[str, Any]:
    val = val or {}
    metrics = val.get("metrics") or {}
    rows = []
    for key in ("pe", "pb", "ps"):
        m = metrics.get(key) or {}
        if m.get("current") is None:
            continue
        rows.append({
            "key": key,
            "label": m.get("label") or key.upper(),
            "current": _num(m.get("current"), 2),
            "percentile": _num(m.get("percentile"), 0),
            "min": _num(m.get("min"), 2),
            "max": _num(m.get("max"), 2),
        })
    sample = val.get("sample") or {}
    return {
        "rows": rows,
        "sample": f"{sample.get('start') or '—'} 至 {sample.get('end') or '—'}"
                  f" · {sample.get('points') or 0} 个周点",
    }


def _turnover(t: dict[str, Any] | None) -> dict[str, Any]:
    """历史换手率：当前 20 日均、自身历史分位与样本；看板只展示摘要。"""
    t = t or {}
    return {
        "available": bool(t.get("available")),
        "current": _num(t.get("current"), 3),
        "percentile": _num(t.get("percentile"), 1),
        "score": _num(t.get("score"), 1),
        "min": _num(t.get("min"), 3),
        "max": _num(t.get("max"), 3),
        "points": int(t.get("points") or 0),
        "sample_weeks": int(t.get("sample_weeks") or 0),
        "start": t.get("start") or "",
        "end": t.get("end") or "",
        "reason": t.get("reason") or "",
        "basis": t.get("basis") or "",
    }


def _price_range(pr: dict[str, Any] | None) -> dict[str, Any]:
    """当前价在历史区间中的位置（只展示，不进入 V / 结论）。"""
    pr = pr or {}
    return {
        "available": bool(pr.get("available")),
        "reason": pr.get("reason") or "",
        "current": _num(pr.get("current"), 2),
        "high": _num(pr.get("high"), 2),
        "high_date": pr.get("high_date") or "",
        "low": _num(pr.get("low"), 2),
        "low_date": pr.get("low_date") or "",
        "span": _num(pr.get("span"), 2),
        "threshold": _num(pr.get("threshold"), 2),
        "below": bool(pr.get("below")),
        "position_pct": _num(pr.get("position_pct"), 1),
        "bars": pr.get("bars") or 0,
        "start": pr.get("start") or "",
        "end": pr.get("end") or "",
        "years": _num(pr.get("years"), 1),
        "covers_10y": bool(pr.get("covers_10y")),
        "basis": pr.get("basis") or "raw",
    }


def _forecast(fc: dict[str, Any] | None) -> dict[str, Any]:
    fc = fc or {}
    rows = []
    for f in (fc.get("forecasts") or [])[:3]:
        rows.append({
            "year": f.get("year"),
            "revenue_yi": _num(f.get("revenue_yi"), 1),
            "eps": _num(f.get("eps"), 2),
            "pe": _num(f.get("pe"), 2),
            "pb": _num(f.get("pb"), 2),
            "profit_yi": _num(f.get("net_profit_yi"), 1),
            "profit_yoy": _num(f.get("net_profit_yoy"), 1),
        })
    rating = fc.get("rating") or {}
    return {
        "available": bool(fc.get("available")),
        "target_price": _num(fc.get("target_price"), 2),
        "coverage": fc.get("coverage") or 0,
        "rating_coverage": fc.get("rating_coverage") or 0,
        "rating": {
            "buy": rating.get("buy") or 0,
            "increase": rating.get("increase") or 0,
            "records": rating.get("records") or 0,
            "forecast_institutions": rating.get("forecast_institutions") or 0,
        } if rating else {},
        "rows": rows,
    }


def _historical(h: dict[str, Any] | None) -> dict[str, Any]:
    """历史分位：严格可用时按 30% 权重进入 V，不足两项时作为兜底口径。"""
    h = h or {}
    return {
        "available": bool(h.get("available")),
        "score": _num(h.get("score")),
        "grade": h.get("grade") or "",
        "verdict": h.get("verdict") or "",
        "median_percentile": _num(h.get("median_percentile")),
        "sample_weeks": h.get("sample_weeks") or 0,
        "spread": _num(h.get("spread")),
        "metrics": [{
            "key": m.get("key") or "",
            "label": m.get("label") or "",
            "percentile": _num(m.get("percentile")),
        } for m in (h.get("metrics") or [])],
        "reason": h.get("reason") or "",
    }


def _cash(cv: dict[str, Any] | None) -> dict[str, Any]:
    cv = cv or {}
    return {
        "available": any(cv.get(k) is not None for k in
                         ("market_cap_yi", "cash_yi", "net_profit_yi")),
        "reason": cv.get("reason") or "",
        "market_cap_yi": _num(cv.get("market_cap_yi"), 1),
        "cash_yi": _num(cv.get("cash_yi"), 1),
        "cash_period": cv.get("cash_period") or "",
        "cash_ratio_pct": _num(cv.get("cash_ratio_pct"), 1),
        "debt_yi": _num(cv.get("debt_yi"), 1),
        "ex_cash_cap_yi": _num(cv.get("ex_cash_cap_yi"), 1),
        "net_profit_yi": _num(cv.get("net_profit_yi"), 1),
        "profit_period": cv.get("profit_period") or "",
        "ex_cash_pe": _num(cv.get("ex_cash_pe"), 1),
        "negative_ex_cash": bool(cv.get("negative_ex_cash")),
        "earnings_yield_pct": _num(cv.get("earnings_yield_pct"), 2),
        "anchors": [{
            "years": a.get("years"),
            "value_yi": _num(a.get("value_yi"), 1),
            "per_share": _num(a.get("per_share"), 2),
            "margin_pct": _num(a.get("margin_pct"), 1),
            "cap_times": _num(a.get("cap_times"), 2),
        } for a in (cv.get("anchors") or [])],
    }


def _fundamental_bottom(fb: dict[str, Any] | None) -> dict[str, Any]:
    fb = fb or {}
    if not fb.get("available"):
        return {}
    return {
        "available": True,
        "not_applicable": bool(fb.get("not_applicable")),
        "reason": fb.get("reason") or "",
        "as_of": fb.get("as_of") or "",
        "rows": [{
            "label": r.get("label") or "",
            "deducted_q": r.get("deducted_q") or "",
            "deducted_yoy": r.get("deducted_yoy") or "",
            "ocf_ttm": r.get("ocf_ttm") or "",
            "ocf_ttm_yoy": r.get("ocf_ttm_yoy") or "",
            "roe_ttm": r.get("roe_ttm") or "",
            "gross_q": r.get("gross_q") or "",
            "net_q": r.get("net_q") or "",
        } for r in (fb.get("rows") or [])],
        "groups": [{
            "label": g.get("label") or "",
            "threshold": g.get("threshold") or "",
            "status_label": g.get("status_label") or "",
            "tone": g.get("tone") or "unknown",
            "headline": g.get("headline") or "",
            "checks": [{
                "label": c.get("label") or "",
                "status_label": c.get("status_label") or "",
                "tone": c.get("tone") or "unknown",
                "value_text": c.get("value_text") or "",
                "threshold_text": c.get("threshold_text") or "",
                "detail": c.get("detail") or "",
            } for c in (g.get("checks") or [])],
        } for g in (fb.get("groups") or [])],
        "verdict": fb.get("verdict") or "",
        "verdict_tone": fb.get("verdict_tone") or "unknown",
    }


def build_detail(data: dict[str, Any] | None,
                 quality_ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """`data`（compute_valuation 的输出）→ 页面用的明细 dict。"""
    if not data:
        return {}
    meta = data.get("meta") or {}
    v = data.get("valuation_score") or {}
    dec = data.get("decision") or {}
    quality_ctx = quality_ctx or {}
    return {
        "meta": {
            "industry": meta.get("industry") or "",
            "price": _num(meta.get("price"), 2),
            "price_basis": meta.get("price_basis") or "",
            "price_date": meta.get("price_date") or "",
            "mcap_yi": _num(meta.get("market_cap_yi"), 0),
            "pe": _num(meta.get("pe"), 2),
            "pb": _num(meta.get("pb"), 2),
            "ps": _num(meta.get("ps"), 2),
        },
        "quality_ref": {
            "q": _num(quality_ctx.get("q")),
            "q_grade": quality_ctx.get("q_grade") or "",
            "available": bool(quality_ctx.get("available")),
            "not_applicable": bool(quality_ctx.get("not_applicable")),
        },
        "v": {
            "score": _num(v.get("score")),
            "grade": v.get("grade") or "",
            "coverage": _num(v.get("coverage"), 0),
            "method": v.get("method") or "institution",
            "method_label": v.get("method_label") or "机构预期",
            "fallback": bool(v.get("fallback")),
            "fallback_reason": v.get("fallback_reason") or "",
            "parts": _v_parts(v.get("display_parts") or v.get("parts")),
            "historical": _historical(v.get("historical")),
        },
        "valuation": _valuation(data.get("valuation")),
        "turnover": _turnover(data.get("turnover")),
        "price_range": _price_range(data.get("price_range")),
        "forecast": _forecast(data.get("forecast")),
        "cash_valuation": _cash(data.get("cash_valuation")),
        "fundamental_bottom": _fundamental_bottom(data.get("fundamental_bottom")),
        "decision": {"label": dec.get("label") or "",
                     "reason": dec.get("reason") or ""},
        "tracking": [{
            "metric": t.get("metric") or "",
            "current": t.get("current") or "",
            "threshold": t.get("threshold") or "",
            "frequency": t.get("frequency") or "",
        } for t in (data.get("tracking") or [])],
    }
