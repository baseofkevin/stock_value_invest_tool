"""结论之外的「明细」：看板个股页要摆的那一块，纯 JSON。

工具算完一只票手里有一份 70KB 的 `data`（财报、经营序列、风险检查…），
而 results.db 原来只留了几个汇总字段（Q / 结论 / 风险命中数）。看板的个股页
因此只能摆一张 4 行的表，看不出"为什么是 54.4 分"。

这里把页面真正要画的那一小块抽出来（约 5KB），跟结论一起写进 payload：

* `q`：质量分、等级、覆盖度、分项（含每项原始值，如「ROE 中位数 6.2%」）
* `risks`：14 条风险检查逐条（分组、名称、状态、严重度、说明）——这是页面最有
  信息量的部分，"命中 1 项"到底是哪一项必须能点开看
* `tracking`：跟踪清单（指标 / 当前值 / 阈值 / 频率）

估值分 V、历史分位、机构预期与「企业的基本面底」在 2026-12-07 拆到
`stock_valuation_screen/screen/detail.py`，这里只留质量相关字段。

只放**展示用的字符串与数**，不放原始序列（那是 454 个周点的数组，页面不画它）。
旧行没有这个键，页面降级成一句话（"这条结果没有明细，重跑一次就有了"）。
"""
from __future__ import annotations

from typing import Any

STATUS_ORDER = {"hit": 0, "watch": 1, "unknown": 2, "clear": 3, "na": 4}
STATUS_LABEL = {"hit": "命中", "watch": "提示", "clear": "通过",
                "unknown": "数据不足", "na": "不适用"}


def _num(value, digits: int = 1):
    """四舍五入到 digits 位；None/NaN 原样给 None（页面上显示 —）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if value != value:                     # NaN
        return None
    return round(float(value), digits)


def _items(parts: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out = []
    for p in parts or []:
        out.append({
            "label": p.get("label") or "",
            "score": _num(p.get("score")),
            "max": _num(p.get("max"), 2),
            "raw": p.get("raw") or "",
        })
    return out


def _groups(groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out = []
    for g in groups or []:
        out.append({
            "label": g.get("label") or "",
            "score": _num(g.get("score")),
            "max": _num(g.get("max"), 2),
            "coverage": _num(g.get("coverage"), 0),
            "subs": _items(g.get("items")),
        })
    return out


def _risks(risks: dict[str, Any] | None) -> list[dict[str, Any]]:
    checks = list((risks or {}).get("checks") or [])
    # 命中>提示>数据不足>通过：页面上要人先看到坏的
    checks.sort(key=lambda c: STATUS_ORDER.get(c.get("status") or "", 9))
    return [{
        "key": c.get("key") or "",
        "group": c.get("group") or "",
        "name": c.get("name") or "",
        "status": c.get("status") or "",
        "status_label": STATUS_LABEL.get(c.get("status") or "", c.get("status") or ""),
        "severity": c.get("severity") or "",
        "detail": c.get("detail") or "",
    } for c in checks]


def build_detail(data: dict[str, Any] | None) -> dict[str, Any]:
    """`data`（compute_scores 的输出）→ 页面用的明细 dict。"""
    if not data:
        return {}
    meta = data.get("meta") or {}
    q = data.get("quality") or {}
    risks = data.get("risks") or {}
    dq = data.get("data_quality") or {}
    dec = data.get("decision") or {}
    counts: dict[str, int] = {}
    for c in risks.get("checks") or []:
        key = c.get("status") or "unknown"
        counts[key] = counts.get(key, 0) + 1
    return {
        "meta": {
            "industry": meta.get("industry") or "",
            "business": meta.get("business") or "",
            "price": _num(meta.get("price"), 2),
            "price_basis": meta.get("price_basis") or "",
            "mcap_yi": _num(meta.get("market_cap_yi"), 0),
        },
        "q": {
            "score": _num(q.get("score")),
            "grade": q.get("grade") or "",
            "coverage": _num(q.get("coverage"), 0),
            "groups": _groups(q.get("groups")),
        },
        "risks": _risks(risks),
        "risk_counts": counts,
        "fatal": list(risks.get("fatal") or data.get("fatal") or []),
        "tracking": [{
            "metric": t.get("metric") or "",
            "current": t.get("current") or "",
            "threshold": t.get("threshold") or "",
            "frequency": t.get("frequency") or "",
        } for t in (data.get("tracking") or [])],
        "data_quality": {
            "risks_known": dq.get("risk_known"),
            "risks_total": dq.get("risk_total"),
            "coverage": _num(dq.get("q_coverage"), 0),
            "blockers": list(dq.get("buy_blockers") or []),
        },
        "decision": {"label": dec.get("label") or "",
                     "reason": dec.get("reason") or ""},
    }
