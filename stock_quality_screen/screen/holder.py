# -*- coding: utf-8 -*-
"""股本股东：把四组不同报告期的原始数据对齐成季度序列，并给一句结论。

数据来自东财 datacenter，取数在 `stock_data_fetch.sources.eastmoney._shareholder`：

| 图 | 原始报表 | 口径 |
|---|---|---|
| 机构持仓比例 | `RPT_F10_MAIN_ORGHOLD` | `TOTAL_SHARES_RATIO`，机构合计 / 总股本 |
| 股东户数 | `RPT_HOLDERNUM_DET` | 披露的股东户数，图上换成万户 |
| 北向持股比例 | `RPT_MUTUAL_HOLDSTOCKNDATE_STA` + 最新季度快照 | 北向合计 / 总股本 |
| 境外大型基金 | `RPT_MAIN_ORGHOLDDETAIL` 的 `ORG_TYPE=02` | QFII 合计 / 总股本 |

**北向有断档**：2024-08-16 后不再逐日披露，之后只有最新季度快照。本模块不插值、
不把断档前的值复制到后面，图上直接留空；结论里也明说，避免把“没披露”看成“清零”。

**机构持仓与 QFII 不是互斥口径**：QFII 是机构持仓的一个子集，两张图不要相加。
"""
from __future__ import annotations

from typing import Any

import config

QUARTERS = config.SHAREHOLDER_QUARTERS
"""图上最多 12 个季度（3 年）；太多季度柱子会挤在一起。"""


def _f(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _quarter_label(day: str) -> str:
    """`2026-09-30` → `26Q3`；异常日期原样返回。"""
    try:
        return f"{day[2:4]}Q{(int(day[5:7]) - 1) // 3 + 1}"
    except (ValueError, TypeError, IndexError):
        return day


def _quarter_key(day: str) -> str:
    try:
        return f"{day[:4]}Q{(int(day[5:7]) - 1) // 3 + 1}"
    except (ValueError, TypeError):
        return day


def _last_by_quarter(rows: list[dict]) -> dict[str, dict]:
    """同一季度内可能有多条披露（如股东户数临时披露），只留日期最晚的一条。"""
    out: dict[str, dict] = {}
    ordered = sorted(rows or [], key=lambda r: str(r.get("date") or ""), reverse=True)
    for row in ordered:
        q = _quarter_key(str(row.get("date") or "")[:10])
        if q and q not in out:
            out[q] = row
    return out


def _delta(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None:
        return None
    return cur - prev


def _pp(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f}pp"


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:+.1f}%"


def _conclusion_institution(points: list[dict], latest: dict | None) -> str:
    if latest is None:
        return "机构持仓数据不足，暂不判断。"
    value = latest["value"]
    prev = points[-2]["value"] if len(points) >= 2 else None
    change = _delta(value, prev)
    if change is None:
        return f"最新机构持仓 {value:.2f}%，缺少上期对照。"
    if change >= 2:
        return (f"机构持仓 {value:.2f}%，较上期 {_pp(change)}，"
                "筹码向机构集中。")
    if change <= -2:
        return (f"机构持仓 {value:.2f}%，较上期 {_pp(change)}，"
                "机构在减仓。")
    return f"机构持仓 {value:.2f}%，较上期 {_pp(change)}，基本稳定。"


def _conclusion_holder(points: list[dict], latest: dict | None) -> str:
    if latest is None:
        return "股东户数数据不足，暂不判断。"
    value = latest["value"]                       # 万户
    prev = points[-2]["value"] if len(points) >= 2 else None
    if prev in (None, 0):
        return f"最新股东户数 {value:.2f} 万户，缺少上期对照。"
    change = (value - prev) / prev * 100.0
    if change <= -5:
        return (f"股东户数 {value:.2f} 万户，较上期 {_pct(change)}，"
                "户数明显减少，筹码集中。")
    if change >= 5:
        return (f"股东户数 {value:.2f} 万户，较上期 {_pct(change)}，"
                "户数明显增加，筹码分散。")
    return f"股东户数 {value:.2f} 万户，较上期 {_pct(change)}，变化不大。"


def _conclusion_north(points: list[dict], latest: dict | None) -> str:
    if latest is None:
        return "北向持股数据不足（该股可能不是陆股通标的），暂不判断。"
    value = latest["value"]
    prev = points[-2]["value"] if len(points) >= 2 else None
    change = _delta(value, prev)
    # 最新点是季度快照、且上一根柱子隔了不止一个季度：说明中间断档，
    # 不能把“和一年半前比”说成“较上期”。
    stale = latest.get("kind") == "quarterly" and len(points) >= 2 and (
        _quarter_key(points[-2]["date"]) != _quarter_key(points[-1]["date"])
        and _quarter_gap(points[-2]["date"], latest["date"]) > 1)
    if stale:
        return (f"最新季度北向持股 {value:.2f}%；2024-08-16 后不再逐日披露，"
                f"图中 {_quarter_label(points[-2]['date'])} 至 "
                f"{_quarter_label(latest['date'])} 之间留空，"
                "不与断档前直接比较。")
    if change is None:
        return f"最新北向持股 {value:.2f}%，缺少上期对照。"
    return (f"北向持股 {value:.2f}%，较上期 {_pp(change)}，"
            + ("外资在增持。" if change >= 0.5 else
               ("外资在减持。" if change <= -0.5 else "变化不大。")))


def _quarter_gap(a: str, b: str) -> int:
    """两个日期相差几个季度；解析失败返回 0。"""
    try:
        qa = (int(a[:4]), (int(a[5:7]) - 1) // 3)
        qb = (int(b[:4]), (int(b[5:7]) - 1) // 3)
        return abs((qb[0] - qa[0]) * 4 + qb[1] - qa[1])
    except (ValueError, TypeError):
        return 0


def _conclusion_qfii(points: list[dict], latest: dict | None,
                     has_qfii: bool) -> str:
    if not has_qfii:
        return "机构明细中没有 QFII/境外机构记录，按无持仓处理。"
    if latest is None:
        return "QFII 持仓数据不足，暂不判断。"
    value = latest["value"]
    prev = points[-2]["value"] if len(points) >= 2 else None
    if value == 0 and (prev in (None, 0)):
        return "最新报告期无 QFII 进入机构持仓明细。"
    change = _delta(value, prev)
    if change is None:
        return f"QFII 合计持股 {value:.2f}%，缺少上期对照。"
    if change >= 0.5:
        return f"QFII 合计 {value:.2f}%，较上期 {_pp(change)}，境外机构增持。"
    if change <= -0.5:
        return f"QFII 合计 {value:.2f}%，较上期 {_pp(change)}，境外机构减持。"
    return f"QFII 合计 {value:.2f}%，较上期 {_pp(change)}，变化不大。"


def _chart(title: str, key: str, unit: str, color: str, series: list[dict],
           conclusion: str) -> dict[str, Any]:
    points = [{"date": p["date"], "label": p["label"], "value": p.get(key),
               "kind": p.get("north_kind") or ""}
              for p in series]
    available = [p for p in points if p["value"] is not None]
    latest = available[-1] if available else None
    return {"title": title, "key": key, "unit": unit, "color": color,
            "points": points, "latest": latest, "conclusion": conclusion}


def build_shareholder(raw: dict[str, Any] | None) -> dict[str, Any]:
    """原始 payload → 报告/看板用的季度序列 + 四句结论。

    返回 `available=False` 时报告只写一句“暂无数据”，不画空图。
    """
    if not isinstance(raw, dict):
        return {"available": False, "charts": {}, "series": [], "notes": []}
    holder_rows = raw.get("holder_num") or []
    inst_rows = raw.get("institution") or []
    qfii_rows = raw.get("qfii") or []
    north_rows = raw.get("north") or []

    holder_by_q = _last_by_quarter(holder_rows)
    inst_by_q = _last_by_quarter(inst_rows)
    north_by_q = _last_by_quarter(north_rows)
    qfii_by_q: dict[str, float] = {}
    for row in qfii_rows:
        q = _quarter_key(str(row.get("date") or "")[:10])
        value = _f(row.get("ratio"))
        if q and value is not None:
            qfii_by_q[q] = qfii_by_q.get(q, 0.0) + value

    # 按**季度**合并，不能按日期：股东户数会有季度内临时披露（2024-05-31 之类），
    # 和财报的 06-30 混在一起会出现两个「24Q2」柱子。
    #
    # 季度锚点优先用机构持仓的报告期（03/06/09/12）：股东户数还会在 11-05
    # 这类日子披露，若让它单独造出「26Q4」，图上会出现只有户数、没有机构/
    # 财报的空季度。只有完全没有机构数据时，才退回户数日期。
    if inst_by_q:
        quarters = sorted(inst_by_q)
        if north_by_q:
            last_north = max(north_by_q)
            if (last_north > quarters[-1]
                    and (north_by_q[last_north].get("kind") == "quarterly")):
                quarters.append(last_north)
    else:
        quarters = sorted(set(holder_by_q) | set(qfii_by_q) | set(north_by_q))
    if not quarters:
        return {"available": False, "charts": {}, "series": [], "notes": []}
    quarters = quarters[-QUARTERS:]

    series: list[dict[str, Any]] = []
    inst_prev = None
    qfii_prev = None
    north_prev = None
    holder_prev = None
    for q in quarters:
        h = holder_by_q.get(q) or {}
        i = inst_by_q.get(q) or {}
        north = north_by_q.get(q) or {}
        # 代表日期优先用财报报告期；没有机构数据时退回户数/北向日期。
        day = str(i.get("date") or h.get("date") or north.get("date") or "")[:10]
        holder_num = _f(h.get("holder_num"))
        inst_ratio = _f(i.get("ratio"))
        qfii_ratio = qfii_by_q.get(q)
        # 有 QFII 数据源但这一季没有记录 → 0；完全没有 QFII 记录 → None，
        # 两种情况在结论里分开说，不能把“没记录”一律当 0。
        if qfii_rows and qfii_ratio is None:
            qfii_ratio = 0.0
        north_ratio = _f(north.get("ratio"))
        series.append({
            "date": day,
            "label": _quarter_label(day),
            "holder_num": (holder_num / 10000.0) if holder_num is not None else None,
            "holder_change_pct": (None if holder_num is None or not holder_prev
                                  else (holder_num - holder_prev) / holder_prev * 100.0),
            "institution_ratio": inst_ratio,
            "institution_change_pp": _delta(inst_ratio, inst_prev),
            "north_ratio": north_ratio,
            "north_change_pp": _delta(north_ratio, north_prev),
            "north_kind": north.get("kind") or "",
            "qfii_ratio": qfii_ratio,
            "qfii_change_pp": _delta(qfii_ratio, qfii_prev),
        })
        if holder_num is not None:
            holder_prev = holder_num
        if inst_ratio is not None:
            inst_prev = inst_ratio
        if qfii_ratio is not None:
            qfii_prev = qfii_ratio
        if north_ratio is not None:
            north_prev = north_ratio

    # 把每张图的点单独抽出来（缺值不画），结论只看各自可用点。
    def points(key: str) -> list[dict]:
        return [{"date": p["date"], "label": p["label"], "value": p[key]}
                for p in series if p.get(key) is not None]

    inst_points = points("institution_ratio")
    holder_points = points("holder_num")
    north_points = points("north_ratio")
    qfii_points = points("qfii_ratio")
    # 给北向点标上 kind，结论才能识别“季度快照跨断档”。
    north_kind = {p["date"]: p.get("north_kind") for p in series}
    for p in north_points:
        p["kind"] = north_kind.get(p["date"]) or ""

    latest = series[-1] if series else {}
    charts = {}
    if inst_points:
        charts["institution"] = _chart(
            "机构持仓比例", "institution_ratio", "%", "#1f5f8b", series,
            _conclusion_institution(inst_points, inst_points[-1]))
    if holder_points:
        charts["holder"] = _chart(
            "股东户数", "holder_num", "万户", "#b45309", series,
            _conclusion_holder(holder_points, holder_points[-1]))
    if north_points:
        charts["north"] = _chart(
            "北向资金持股比例", "north_ratio", "%", "#0f766e", series,
            _conclusion_north(north_points, north_points[-1]))
    if qfii_points:
        charts["qfii"] = _chart(
            "境外大型基金（QFII）持仓比例", "qfii_ratio", "%", "#6d4c9f", series,
            _conclusion_qfii(qfii_points, qfii_points[-1], bool(qfii_rows)))

    # 四张图是固定版式：某项没有数据也留一个空面板，读者不会以为少画了一张。
    charts.setdefault("institution", _chart(
        "机构持仓比例", "institution_ratio", "%", "#1f5f8b", series,
        _conclusion_institution(inst_points, None)))
    charts.setdefault("holder", _chart(
        "股东户数", "holder_num", "万户", "#b45309", series,
        _conclusion_holder(holder_points, None)))
    charts.setdefault("north", _chart(
        "北向资金持股比例", "north_ratio", "%", "#0f766e", series,
        _conclusion_north(north_points, None)))
    charts.setdefault("qfii", _chart(
        "境外大型基金（QFII）持仓比例", "qfii_ratio", "%", "#6d4c9f", series,
        _conclusion_qfii(qfii_points, None, bool(qfii_rows))))

    notes = [raw.get("north_note") or ""]
    notes = [x for x in notes if x]
    return {
        "available": any([inst_points, holder_points, north_points, qfii_points]),
        "as_of": series[-1]["date"] if series else (raw.get("as_of") or ""),
        "series": series,
        "charts": charts,
        "latest": {
            "institution_ratio": latest.get("institution_ratio"),
            "holder_num": latest.get("holder_num"),
            "north_ratio": latest.get("north_ratio"),
            "qfii_ratio": latest.get("qfii_ratio"),
        },
        "notes": notes,
    }
