# -*- coding: utf-8 -*-
"""股本股东：把三组不同报告期的原始数据对齐成季度序列，并给一句结论。

数据来自东财 datacenter，取数在 `stock_data_fetch.sources.eastmoney._shareholder`：

| 图 | 原始报表 | 口径 |
|---|---|---|
| 机构持仓比例 | `RPT_F10_MAIN_ORGHOLD` | `TOTAL_SHARES_RATIO`，机构合计 / 总股本 |
| 股东户数 | `RPT_HOLDERNUM_DET` | 披露的股东户数，图上换成万户 |
| 北向持股比例 | `RPT_MUTUAL_HOLDSTOCKNDATE_STA` + 最新季度快照 | 北向合计 / 总股本 |

2026-12-09 按需求方要求：**不再只画最近 12 个季度**，库里有多少季度就画多少；
「境外大型基金（QFII）持仓比例」那张图已删除（抓数仍在数据层保留，这里不再消费）。

2026-12-14 需求方要求补「前十名股东名称及持股比例、持有有限售条件股份、
质押情况」。能取到的都画：

| 块 | 原始报表 | 口径 |
|---|---|---|
| 前十名股东 | `RPT_F10_EH_HOLDERS` | 最新报告期，按名次；比例按总股本 |
| 限售股合计 | `RPT_F10_EH_EQUITY` | 最新股本变动日 `LIMITED_SHARES` / `LIMITED_SHARES_RATIO` |
| 股权质押 | `RPT_CSDC_LIST_NEWEST` | 中登周频快照，`PLEDGE_RATIO` / 股数（万股）/ 笔数 |

**单个股东持多少限售股取不到**：东财十大股东表只给「股份类型」，试过的
`LIMITED_SHARES` 等列全部 `9501 字段不存在`。所以表里只标「含限售」，
合计放下面。**股权冻结也不取**：东财没有这个报表，冻结只写在公告正文里。

**北向有断档**：2024-08-16 后不再逐日披露，之后只有最新季度快照。本模块不插值、
不把断档前的值复制到后面，图上直接留空；结论里也明说，避免把“没披露”看成“清零”。
"""
from __future__ import annotations

from typing import Any

REVISION = 3
"""股本股东结果的口径版本；入 `report_src`，续跑靠它判断能不能复用旧行。

1 → 2（2026-12-09）：季度不再截到 12 个（用库里全部历史），删掉 QFII 那张图。
2 → 3（2026-12-14）：新增 `top10` / `equity` / `pledge` 三块（十名股东、限售、
质押）。旧行的 `shareholder` 里 version 不等于它，`stock_report._reusable()` 就按
没算过处理，重算一次把新块带出来。
"""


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


def _chart(title: str, key: str, unit: str, color: str, series: list[dict],
           conclusion: str) -> dict[str, Any]:
    points = [{"date": p["date"], "label": p["label"], "value": p.get(key),
               "kind": p.get("north_kind") or ""}
              for p in series]
    available = [p for p in points if p["value"] is not None]
    latest = available[-1] if available else None
    return {"title": title, "key": key, "unit": unit, "color": color,
            "points": points, "latest": latest, "conclusion": conclusion}


def _build_top10(raw: dict[str, Any]) -> dict[str, Any] | None:
    """十大股东（最新报告期）→ 报告表格。取不到返回 None，不画空表。"""
    block = raw.get("top10") or {}
    rows: list[dict[str, Any]] = []
    for item in block.get("rows") or []:
        name = str(item.get("name") or "").strip()
        ratio = _f(item.get("ratio"))
        if not name or ratio is None:
            continue
        hold = _f(item.get("hold_num"))
        rank = _f(item.get("rank"))
        rows.append({
            "rank": int(rank) if rank is not None else len(rows) + 1,
            "name": name,
            "ratio": ratio,
            "hold_wan": (hold / 10000.0) if hold is not None else None,
            "change": str(item.get("change") or "").strip(),
            "shares_type": str(item.get("shares_type") or "").strip(),
            # 单个股东的限售数量上游不给，只能给「股份类型里有没有限售」这一个标记。
            "limited": bool(item.get("limited")),
        })
    if not rows:
        return None
    return {
        "date": str(block.get("date") or ""),
        "rows": rows,
        "total_ratio": sum(r["ratio"] for r in rows),
        "limited_count": sum(1 for r in rows if r["limited"]),
    }


def _build_equity(raw: dict[str, Any]) -> dict[str, Any] | None:
    """股本结构（限售股合计）→ 报告摘要。数量换成亿股。"""
    block = raw.get("equity") or {}
    limited = _f(block.get("limited_shares"))
    ratio = _f(block.get("limited_ratio"))
    if limited is None and ratio is None:
        return None
    return {
        "date": str(block.get("date") or ""),
        "limited_yi": (limited / 1e8) if limited is not None else None,
        "limited_ratio": ratio,
    }


def _build_pledge(raw: dict[str, Any]) -> dict[str, Any] | None:
    """股权质押周频快照。`ratio=0` 是“查过、没质押”，与取不到（None）分开。"""
    block = raw.get("pledge") or {}
    ratio = _f(block.get("ratio"))
    if not block.get("date") and ratio is None:
        return None
    deal = _f(block.get("deal_num"))
    return {
        "date": str(block.get("date") or ""),
        "ratio": ratio,
        "shares_wan": _f(block.get("shares_wan")),
        "deal_num": int(deal) if deal is not None else None,
    }


def _extras(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"top10": None, "equity": None, "pledge": None}
    return {"top10": _build_top10(raw), "equity": _build_equity(raw),
            "pledge": _build_pledge(raw)}


def build_shareholder(raw: dict[str, Any] | None) -> dict[str, Any]:
    """原始 payload → 报告用的季度序列 + 三句结论 + 十名股东/限售/质押。

    返回 `available=False` 时报告只写一句“暂无数据”，不画空图。
    """
    extras = _extras(raw)
    if not isinstance(raw, dict):
        return {"available": False, "charts": {}, "series": [], "notes": [],
                "revision": REVISION, **extras}
    holder_rows = raw.get("holder_num") or []
    inst_rows = raw.get("institution") or []
    north_rows = raw.get("north") or []

    holder_by_q = _last_by_quarter(holder_rows)
    inst_by_q = _last_by_quarter(inst_rows)
    north_by_q = _last_by_quarter(north_rows)

    # 按**季度**合并，不能按日期：股东户数会有季度内临时披露（2024-05-31 之类），
    # 和财报的 06-30 混在一起会出现两个「24Q2」柱子。
    #
    # 季度锚点仍是机构持仓的报告期（03/06/09/12），但**不截断**：库里有多少季度
    # 就画多少（2026-12-09 需求方要求，之前只留最近 12 季）。三个来源的历史长短
    # 不一，取并集，各图缺的地方自然留空。
    #
    # 两个例外：
    #   1. 机构持仓是主锚，晚于它最后一季的季度不收——股东户数还会在 11-05
    #      这类日子披露，放进来会造出只有户数、没有机构/财报的「26Q4」空季度；
    #   2. 北向若推出一条更新的季度快照（2024-08-16 断档后只有快照），单独补上。
    if inst_by_q:
        last_inst = max(inst_by_q)
        quarters = sorted(
            q for q in (set(inst_by_q) | set(holder_by_q) | set(north_by_q))
            if q <= last_inst)
        last_north = max(north_by_q) if north_by_q else None
        if (last_north and last_north > last_inst
                and (north_by_q[last_north].get("kind") == "quarterly")):
            quarters.append(last_north)
    else:
        quarters = sorted(set(holder_by_q) | set(north_by_q))
    if not quarters:
        return {"available": any(extras.values()), "charts": {}, "series": [],
                "notes": [], "revision": REVISION, **extras}

    series: list[dict[str, Any]] = []
    inst_prev = None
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
        })
        if holder_num is not None:
            holder_prev = holder_num
        if inst_ratio is not None:
            inst_prev = inst_ratio
        if north_ratio is not None:
            north_prev = north_ratio

    # 把每张图的点单独抽出来（缺值不画），结论只看各自可用点。
    def points(key: str) -> list[dict]:
        return [{"date": p["date"], "label": p["label"], "value": p[key]}
                for p in series if p.get(key) is not None]

    inst_points = points("institution_ratio")
    holder_points = points("holder_num")
    north_points = points("north_ratio")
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

    # 三张图是固定版式：某项没有数据也留一个空面板，读者不会以为少画了一张。
    charts.setdefault("institution", _chart(
        "机构持仓比例", "institution_ratio", "%", "#1f5f8b", series,
        _conclusion_institution(inst_points, None)))
    charts.setdefault("holder", _chart(
        "股东户数", "holder_num", "万户", "#b45309", series,
        _conclusion_holder(holder_points, None)))
    charts.setdefault("north", _chart(
        "北向资金持股比例", "north_ratio", "%", "#0f766e", series,
        _conclusion_north(north_points, None)))

    notes = [raw.get("north_note") or ""]
    notes = [x for x in notes if x]
    return {
        "available": any([inst_points, holder_points, north_points,
                          *extras.values()]),
        "revision": REVISION,
        "as_of": series[-1]["date"] if series else (raw.get("as_of") or ""),
        "series": series,
        "charts": charts,
        "latest": {
            "institution_ratio": latest.get("institution_ratio"),
            "holder_num": latest.get("holder_num"),
            "north_ratio": latest.get("north_ratio"),
        },
        "notes": notes,
        **extras,
    }
