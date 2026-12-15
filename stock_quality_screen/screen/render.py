# -*- coding: utf-8 -*-
"""单文件 HTML 渲染：五节，无外部资源，不生成 JSON/Markdown。"""
from __future__ import annotations

import html
import statistics
from functools import lru_cache
from pathlib import Path
from typing import Any

import config
from screen.diagnose import build_diagnosis
from screen.fmt import num_sep as n, pct, signed_pct, yi
from screen.leading import build_leading

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "report.html"


@lru_cache(maxsize=1)
def _template_text() -> str:
    """模板只读一次：批量 155 只股票以前要读 155 次盘，纯属白花。

    缓存的是文件内容，改了 templates/report.html 需要重开进程（开发时方便：
    tests/test_render.py 用 cache_clear() 复位）。
    """
    return TEMPLATE.read_text(encoding="utf-8")


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)



def _status(status: str) -> str:
    label = {"hit": "命中", "watch": "提示", "clear": "通过",
             "unknown": "数据不足", "na": "不适用"}.get(status, status)
    return f'<span class="status {esc(status)}">{esc(label)}</span>'


def _bargain_verdict(bargain: float | None, cl_ratio: float | None) -> str:
    if bargain is None:
        return ""
    if bargain >= config.PAYABLE_SLIP_STRONG:
        return "两头通吃"
    if bargain >= config.PAYABLE_SLIP_WEAK:
        return "正常占款"
    if cl_ratio is not None and cl_ratio >= config.CL_RATIO_STRONG:
        return "预收型强势"
    return "几乎不占供应商款"


def _structure_line(structure: dict[str, Any], financial: bool = False) -> str:
    """五年轨迹下方一行：货款占用（议价权）+ 合同负债/营收。"""
    bargain = structure.get("bargain_latest")
    trend = structure.get("bargain_trend")
    cl_ratio = structure.get("contract_latest")
    cl_yoy = structure.get("contract_yoy")
    if financial:
        return '<p class="small">货款占用（议价权）：金融股无应付账款/存货口径，不适用。</p>'
    if bargain is None and cl_ratio is None:
        return '<p class="small">货款占用（议价权）/ 合同负债：数据不足。</p>'
    parts = []
    if bargain is None:
        parts.append("货款占用 应付/（应收+票据+存货）= —")
    else:
        # 年数取实际跨度，不写死「三年」：窗口是 5 年时那样写会把 5 年的变化说成 3 年
        years = structure.get("bargain_trend_years")
        span = f"近 {years} 年" if years else "期间"
        trend_txt = "—" if trend is None else f"{span} {trend:+.3f}"
        parts.append(f"货款占用 应付/（应收+票据+存货）= {bargain:.2f}（{trend_txt}）")
    if cl_ratio is not None:
        yoy_txt = "—" if cl_yoy is None else f"{cl_yoy:+.1f}%"
        parts.append(f"销售端 合同负债/营收 {cl_ratio:.2f}%（同比 {yoy_txt}）")
    verdict = _bargain_verdict(bargain, cl_ratio)
    tail = f" → {verdict}" if verdict else ""
    return ('<p class="small">' + "｜".join(parts) + esc(tail) + "</p>"
            '<p class="small">占款比 = 应付账款 ÷（应收账款 + 应收款项融资 + 存货）：'
            "&gt;1 两头通吃，&lt;0.3 几乎不占供应商款；"
            "要和合同负债一起读，只报占款比会漏掉「先款后货」型公司。</p>")


def _score_class(value: float | None) -> str:
    """分数条配色：门槛在 config.SCORE_BAR_GOOD / SCORE_BAR_BAD，别在这里写死 65/45。"""
    if value is None:
        return ""
    if value >= config.SCORE_BAR_GOOD:
        return "good"
    return "bad" if value < config.SCORE_BAR_BAD else ""


def _bar(value: float | None, cls: str = "") -> str:
    v = 0 if value is None else max(0, min(100, float(value)))
    return f'<div class="scorebar {cls}"><i style="width:{v:.1f}%"></i></div>'


def _line_chart(points: list[dict[str, Any]], series: list[dict[str, Any]], *,
                height: int = 220, y_min: float | None = None, y_max: float | None = None,
                y_fmt=None, value_fmt=None, x_labels: int = 7, dots: bool = False,
                bands: list[tuple[int, int]] | None = None, mark_latest: bool = True,
                aria_label: str = "", legend: bool = True,
                right_y_min: float | None = None, right_y_max: float | None = None,
                right_y_fmt=None, right_value_fmt=None) -> str:
    """轻量 SVG 折线图：无 JS、无外部资源，缺失值断线。

    系列可标 `axis="right"`，用右侧独立坐标轴。毛利率（%）和营收/现金流（亿元）
    量纲差两个数量级，不能塞进同一条轴，否则利润率会被压成一条贴地的平线。
    """
    if not points:
        return '<p class="small">暂无图表数据。</p>'
    left_series = [s for s in series if s.get("axis") != "right"]
    right_series = [s for s in series if s.get("axis") == "right"]

    def values_of(items: list[dict[str, Any]]) -> list[float]:
        return [p.get(x["key"]) for p in points for x in items
                if p.get(x["key"]) is not None]

    left_values = values_of(left_series)
    right_values = values_of(right_series)
    # 只有右轴系列时把右轴当主轴画，避免整张图空白。
    if not left_values and right_values:
        left_series = [dict(s, axis=None) for s in right_series]
        right_series = []
        left_values, right_values = right_values, []
    if not left_values and not right_values:
        return '<p class="small">暂无可绘制的数值。</p>'
    if right_series and not right_values:
        right_series = []
    draw_series = left_series + right_series

    y_fmt = y_fmt or (lambda v: n(v, 2))
    value_fmt = value_fmt or (lambda v: n(v, 2))
    right_y_fmt = right_y_fmt or (lambda v: n(v, 0))
    right_value_fmt = right_value_fmt or (lambda v: yi(v))

    def bounds(vals: list[float], floor: float | None, ceil: float | None) -> tuple[float, float]:
        lo, hi = min(vals), max(vals)
        if floor is not None:
            lo = min(lo, floor)
        if ceil is not None:
            hi = max(hi, ceil)
        if hi <= lo:
            hi = lo + 1.0
        span = hi - lo
        if floor is None:
            lo -= span * 0.05
        if ceil is None:
            hi += span * 0.05
        if hi <= lo:
            hi = lo + 1.0
        return lo, hi

    lo, hi = bounds(left_values, y_min, y_max)
    if right_series:
        rlo, rhi = bounds(right_values, right_y_min, right_y_max)

    width, left, right, top, bottom = 720, 52, (64 if right_series else 48), 14, 30
    plot_w, plot_h = width - left - right, height - top - bottom
    last = len(points) - 1

    def x(i: int) -> float:
        return left + (plot_w * i / last if last else plot_w / 2)

    def y(v: float) -> float:
        return top + (hi - v) / (hi - lo) * plot_h

    def y_right(v: float) -> float:
        return top + (rhi - v) / (rhi - rlo) * plot_h

    def y_for(s: dict[str, Any], v: float) -> float:
        return y_right(v) if s.get("axis") == "right" else y(v)

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(aria_label)}">',
             f"<title>{esc(aria_label)}</title>"]
    for start, end in bands or []:
        start, end = max(0, start), min(last, end)
        if end < start:
            continue
        x1, x2 = x(start), x(end)
        parts.append(f'<rect class="band" x="{x1:.1f}" y="{top}" width="{max(3.0, x2 - x1):.1f}" '
                     f'height="{plot_h}" />')
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        yy = y(v)
        parts.append(f'<line class="grid" x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" />')
        parts.append(f'<text class="tick" x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end">{esc(y_fmt(v))}</text>')
        if right_series:
            rv = rlo + (rhi - rlo) * i / 4
            parts.append(f'<text class="tick" x="{width - right + 8}" y="{yy + 4:.1f}" '
                         f'text-anchor="start">{esc(right_y_fmt(rv))}</text>')
    parts.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{width - right}" y2="{top + plot_h}" />')

    for s in draw_series:
        path: list[str] = []
        started = False
        for i, point in enumerate(points):
            v = point.get(s["key"])
            if v is None:
                started = False
                continue
            path.append(f'{"M" if not started else "L"}{x(i):.1f},{y_for(s, v):.1f}')
            started = True
        if path:
            dash = ' stroke-dasharray="5 4"' if s.get("dash") else ""
            parts.append(f'<path d="{" ".join(path)}" fill="none" stroke="{s["color"]}" '
                         f'stroke-width="{s.get("width", 1.8)}"{dash} />')
        if dots:
            for i, point in enumerate(points):
                v = point.get(s["key"])
                if v is not None:
                    parts.append(f'<circle cx="{x(i):.1f}" cy="{y_for(s, v):.1f}" r="2.6" '
                                 f'fill="{s["color"]}" />')

    if mark_latest and points:
        for s in draw_series:
            v = points[-1].get(s["key"])
            if v is None:
                continue
            x_last, y_last = x(last), y_for(s, v)
            parts.append(f'<line class="latest-line" x1="{x_last:.1f}" y1="{top}" '
                         f'x2="{x_last:.1f}" y2="{top + plot_h}" />')
            parts.append(f'<circle cx="{x_last:.1f}" cy="{y_last:.1f}" r="4" fill="{s["color"]}" '
                         f'stroke="#fff" stroke-width="1.5" />')
            anchor = "end" if x_last > left + plot_w * 0.72 else "start"
            tx = x_last - 7 if anchor == "end" else x_last + 7
            ty = max(top + 10, min(top + plot_h - 2, y_last - 8))
            fmt = right_value_fmt if s.get("axis") == "right" else value_fmt
            parts.append(f'<text class="latest" x="{tx:.1f}" y="{ty:.1f}" '
                         f'text-anchor="{anchor}" fill="{s["color"]}">{esc(fmt(v))}</text>')

    label_count = min(x_labels, len(points))
    if label_count <= 1:
        indices = [0]
    else:
        indices = sorted({round(i * last / (label_count - 1)) for i in range(label_count)})
    for i in indices:
        label = str(points[i].get("label") or points[i].get("date") or "")[:7]
        parts.append(f'<text class="tick" x="{x(i):.1f}" y="{height - 8}" text-anchor="middle">'
                     f'{esc(label)}</text>')
    parts.append("</svg>")

    legend_html = ""
    if legend:
        items = "".join(
            f'<span><i style="background:{s["color"]}"></i>{esc(s["label"])}</span>' for s in series
        )
        legend_html = f'<div class="chart-legend">{items}</div>'
    return f'<div class="chart">{legend_html}{"".join(parts)}</div>'

def _bar_chart(points: list[dict[str, Any]], *, color: str, unit: str,
               value_fmt, aria_label: str, height: int = 190) -> str:
    """轻量 SVG 柱状图：无 JS、无外部资源；缺值直接留空，不跨断档连线。"""
    values = [p.get("value") for p in points if p.get("value") is not None]
    if not values:
        return '<p class="small">暂无图表数据。</p>'
    width, left, right, top, bottom = 720, 54, 18, 18, 30
    plot_w, plot_h = width - left - right, height - top - bottom
    hi = max(values)
    if hi <= 0:
        hi = 1.0
    hi *= 1.18
    n = max(1, len(points))
    slot = plot_w / n
    # 季度一多（20 年 = 80 根）柱子会挤在一起：柱宽跟着槽位收，最少 1.5px 保证可见
    bar_w = max(1.5, min(slot * 0.7, 22.0))
    last_i = n - 1

    def x(i: int) -> float:
        return left + slot * i + slot / 2

    def y(v: float) -> float:
        return top + (hi - v) / hi * plot_h

    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(aria_label)}">',
             f"<title>{esc(aria_label)}</title>"]
    for i in range(5):
        v = hi * i / 4
        yy = y(v)
        parts.append(f'<line class="grid" x1="{left}" y1="{yy:.1f}" x2="{width - right}" y2="{yy:.1f}" />')
        parts.append(f'<text class="tick" x="{left - 8}" y="{yy + 4:.1f}" text-anchor="end">'
                     f'{esc(value_fmt(v))}</text>')
    parts.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{width - right}" y2="{top + plot_h}" />')

    latest_i = max((i for i, p in enumerate(points) if p.get("value") is not None), default=-1)
    # 角标抽稀：从左往右贪心取，任意两根的横向间距 ≥ LABEL_GAP（viewBox 单位）。
    # 为什么不用「每隔 k 根画一个」：k 取整会让实际间距小于目标值，100 根柱子时
    # 最左边那两根直接叠成「00Q202Q3」。贪心＋末尾强制补一根才不会撞。
    label_gap, show_label_at = 30.0, set()
    for i in range(n):
        if not show_label_at or x(i) - x(max(show_label_at)) >= label_gap:
            show_label_at.add(i)
    if latest_i >= 0 and latest_i not in show_label_at:
        show_label_at = {i for i in show_label_at
                         if x(latest_i) - x(i) >= label_gap}
        show_label_at.add(latest_i)
    for i, point in enumerate(points):
        value = point.get("value")
        label = point.get("label") or point.get("date") or ""
        show_label = i in show_label_at
        if value is None:
            if show_label:
                parts.append(f'<text class="tick" x="{x(i):.1f}" y="{height - 8}" '
                             f'text-anchor="middle" opacity=".55">{esc(label)}</text>')
            continue
        yy = y(value)
        bh = max(1.0, top + plot_h - yy)
        parts.append(f'<rect class="bar" x="{x(i) - bar_w / 2:.1f}" y="{yy:.1f}" '
                     f'width="{bar_w:.1f}" height="{bh:.1f}" rx="{min(2.0, bar_w / 3):.1f}" '
                     f'fill="{color}">'
                     f'<title>{esc(label)}：{esc(value_fmt(value))}{esc(unit)}</title></rect>')
        if show_label:
            parts.append(f'<text class="tick" x="{x(i):.1f}" y="{height - 8}" '
                         f'text-anchor="middle">{esc(label)}</text>')
        if i == latest_i:
            parts.append(f'<text class="latest" x="{x(i):.1f}" y="{max(top + 11, yy - 5):.1f}" '
                         f'text-anchor="middle" fill="{color}">{esc(value_fmt(value))}</text>')
    parts.append("</svg>")
    return f'<div class="chart">{"".join(parts)}</div>'


def _margin_chart(trend: dict[str, Any], improve: dict[str, Any] | None = None,
                  quarter_series: dict[str, Any] | None = None) -> str:
    title = (f"近 {config.TREND_YEARS} 年季度毛利率/净利率/"
             f"营业收入/经营现金流净额趋势")
    badge = ""
    if improve:
        status = improve.get("status") or "unknown"
        cmp = improve.get("compare") or {}
        # badge 要回答「哪个指标、同比还是环比 没改善」，不再用一个笼统的「未改善」
        label = cmp.get("badge") or {"clear": "毛利率环比改善", "watch": "未改善", "hit": "环比走弱",
                                     "unknown": "数据不足", "na": "不适用"}.get(status, status)
        badge = f' <span class="status {esc(status)}">［{esc(label)}］</span>'
    points = trend.get("points") or []
    if not points:
        return (f'<h3>{esc(title)}{badge}</h3>'
                '<p class="small">暂无季度利润表数据。</p>')
    latest = points[-1]
    # 右轴单位是亿元；原始 revenue/ocf 是元。测试或旧 payload 可能只给 yi 字段，
    # 两种都接住，避免图上突然少两条线。
    # 旧 report_src 的 margin_trend 没有 ocf 字段，但 financials.quarter_series
    # 早就带了 ocf_q。按日期回填，老结果不必重跑也能看到现金流线。
    ocf_by_date = {str(p.get("date") or ""): p.get("ocf_q")
                   for p in (quarter_series or {}).get("points") or []}
    chart_points = []
    for p in points:
        q = dict(p)
        if q.get("revenue_yi") is None and p.get("revenue") is not None:
            q["revenue_yi"] = p["revenue"] / 1e8
        if q.get("ocf") is None:
            q["ocf"] = ocf_by_date.get(str(p.get("date") or ""))
        if q.get("ocf_yi") is None and q.get("ocf") is not None:
            q["ocf_yi"] = q["ocf"] / 1e8
        chart_points.append(q)
    latest = chart_points[-1] if chart_points else points[-1]
    series = [
        # 四色拉开：蓝 / 绿 / 橙 / 深紫；经营现金流另用虚线，色觉差异之外再加一层形状区分。
        {"key": "gross", "label": "毛利率（左轴）", "color": "#0072B2"},
        {"key": "net", "label": "净利率（归母，左轴）", "color": "#009E73"},
        {"key": "revenue_yi", "label": "营业收入（右轴，亿元）", "color": "#E69F00",
         "axis": "right"},
        {"key": "ocf_yi", "label": "经营现金流净额（右轴，亿元）", "color": "#7B1FA2",
         "axis": "right", "dash": True, "width": 2.2},
    ]
    right_values = [q.get("revenue_yi") for q in chart_points
                    if q.get("revenue_yi") is not None]
    right_values += [q.get("ocf_yi") for q in chart_points
                     if q.get("ocf_yi") is not None]
    right_min = 0.0 if right_values and min(right_values) >= 0 else None
    first_label = esc(points[0].get("label"))
    last_label = esc(latest.get("label"))
    rev_txt = (yi(latest.get("revenue")) if latest.get("revenue") is not None
               else n(latest.get("revenue_yi"), 2))
    ocf_txt = (yi(latest.get("ocf")) if latest.get("ocf") is not None
               else n(latest.get("ocf_yi"), 2))
    note = (f"覆盖 {first_label}–{last_label}，共 {len(points)} 个季度；"
            f"最新 {last_label}：毛利率 {pct(latest.get('gross'))} / "
            f"净利率（归母） {pct(latest.get('net'))}；"
            f"营业收入 {rev_txt} 亿 / 经营现金流净额 {ocf_txt} 亿")
    if len(points) < config.TREND_QUARTERS:
        note += (f"；不足 {config.TREND_YEARS} 年"
                 f"（需 {config.TREND_QUARTERS} 个季度，已展示全部可用季度）")
    chart = _line_chart(
        chart_points, series, height=260, y_min=0.0, y_max=100.0,
        y_fmt=lambda v: pct(v, 0), value_fmt=lambda v: pct(v, 1),
        right_y_min=right_min, right_y_fmt=lambda v: n(v, 0),
        right_value_fmt=lambda v: yi(v),
        x_labels=config.TREND_QUARTERS, dots=True, mark_latest=False,
        aria_label=f"近 {config.TREND_YEARS} 年季度毛利率、净利率、营业收入和经营现金流趋势",
    )
    judge = ""
    if improve:
        cmp = improve.get("compare") or {}
        # 判定结论已经写在标题右侧的 badge 上（［未改善（C3 不成立）］之类），
        # 这里不再重复一句“① 毛利率环比改善判定：…”，直接从同比 / 环比两个对照讲数字。
        lines = []
        if cmp.get("yoy_line"):
            lines.append(f'<p class="small">{esc(cmp["yoy_line"])}</p>')
        if cmp.get("qoq_line"):
            lines.append(f'<p class="small">{esc(cmp["qoq_line"])}</p>')
        if cmp.get("verdict"):
            lines.append(f'<p class="small">{esc(cmp["verdict"])}</p>')
        judge = "".join(lines)
    return (
        f"<h3>{esc(title)}{badge}</h3>"
        '<p class="small">单季口径；净利率为归母口径；营业收入与经营现金流净额为右轴（亿元）；季度数据未经审计。</p>'
        f"{chart}<p class=\"small\">{note}</p>{judge}"
    )


def _section_business(data: dict[str, Any]) -> str:
    meta = data["meta"]
    business = meta.get("business") or "暂无披露"
    if len(business) > 700:
        business = business[:700] + "…"
    annual = sorted(data["financials"].get("annual") or [], key=lambda x: x.get("year") or 0)[-5:]
    structure = data["financials"].get("structure") or {}
    srows = {r.get("year"): r for r in structure.get("rows") or []}
    financial = bool((data.get("quality") or {}).get("not_applicable"))
    rows = []
    for y in annual:
        s = srows.get(y.get("year")) or {}
        debt_cell = "—" if financial else yi(s.get("debt"))
        cip_cell = "—" if financial else pct(s.get("construction_ratio"))
        rows.append(
            "<tr>"
            f"<td>{esc(y.get('year'))}</td>"
            f"<td>{yi(y.get('revenue'))}</td>"
            f"<td>{yi(y.get('net_profit'))}</td>"
            f"<td>{pct(y.get('roe'))}</td>"
            f"<td>{pct(y.get('roic'))}</td>"
            f"<td>{yi(y.get('fcf'))}</td>"
            f"<td>{pct((y.get('fcf_margin') or 0) * 100 if y.get('fcf_margin') is not None else None)}</td>"
            f"<td>{pct(y.get('gross_margin'))}</td>"
            f"<td>{debt_cell}</td>"
            f"<td>{cip_cell}</td>"
            "</tr>"
        )
    mainop = data.get("mainop") or {}
    product_rows = []
    for p in mainop.get("products") or []:
        product_rows.append(
            "<tr>"
            f"<td>{esc(p.get('name'))}</td>"
            f"<td>{yi(p.get('revenue'))}</td>"
            f"<td>{pct(p.get('ratio_pct'))}</td>"
            f"<td>{pct(p.get('gross_margin'))}</td>"
            "</tr>"
        )
    product_table = ""
    if product_rows:
        product_table = f"""
  <h3>产品/业务结构（{esc(mainop.get('period') or '最新年报')}）</h3>
  <table>
    <thead><tr><th>产品/业务</th><th>营业收入（亿）</th><th>收入占比</th><th>毛利率</th></tr></thead>
    <tbody>{''.join(product_rows)}</tbody>
  </table>
  <p class="small">收入占比来自 F10 主营构成；毛利率 =（收入 − 成本）/ 收入。分类口径以公司年报为准。</p>
"""
    else:
        product_table = '<p class="small">产品/业务分部：暂无披露。</p>'
    moat = data.get("profit_structure") or data.get("moat") or {}
    evidence = moat.get("evidence") or []
    if evidence:
        reasons = "".join(
            f"<li>{'✅' if e.get('ok') else '❌'} <b>{esc(e.get('name'))}</b>：{esc(e.get('detail'))}</li>"
            for e in evidence)
        moat_note = f"三条证据 {moat.get('met')}/{moat.get('total')}"
    else:
        reasons = "".join(f"<li>{esc(x)}</li>" for x in moat.get("reasons") or [])
        moat_note = "三条证据口径不适用" if moat.get("not_applicable") else "年报不足 3 年"
    # 2.13.0 生意属性三段：垄断性标注（人工维护，宁缺勿错）→ 存续安全 → 盈利结构
    rm = data.get("resource_moat") or {}
    sol = data.get("solvency") or {}
    if rm.get("annotated"):
        src_links = "".join(
            f' <a href="{esc(s)}" target="_blank" rel="noopener">来源{idx + 1}</a>'
            for idx, s in enumerate(rm.get("sources") or []))
        stale_badge = ' <span class="badge warn">待复核</span>' if rm.get("stale") else ""
        moat_lines = (f'<div class="kv">'
                      f'<div class="k">垄断性标注</div><div><b>{esc(rm.get("moat_type"))}</b>{stale_badge}</div>'
                      f'<div class="k">依据</div><div>{esc(rm.get("evidence") or "—")}</div>'
                      f'<div class="k">控股股东</div><div>{esc(rm.get("controller") or "—")}</div>'
                      f'<div class="k">来源</div><div>{src_links or "—"}（核实 {esc(rm.get("verified") or "—")}）</div>'
                      f'</div>')
    else:
        moat_lines = ('<p class="small">垄断性标注：无标注。本工具不从财务数据反推垄断性；'
                      '如需标注请用 <code>python -m stock_data_fetch.annotation set '
                      f'{esc(data.get("meta", {}).get("code") or "&lt;代码&gt;")} '
                      '--moat-type &lt;类型&gt; --evidence &lt;依据&gt; --source &lt;URL&gt;</code> '
                      '录入（须带可核实来源）。</p>')
    if sol.get("level") and sol.get("level") != "数据不足":
        if sol.get("not_applicable"):
            sol_note = "金融股口径不适用"
        elif sol.get("fatal"):
            sol_note = "；".join(sol["fatal"])
        else:
            sol_note = "；".join(sol.get("reasons") or [])
        sol_html = (f'<div class="kv"><div class="k">存续安全</div>'
                    f'<div><b>{esc(sol["level"])}</b>'
                    + (f'（{esc(sol_note)}）' if sol_note else '')
                    + '</div></div>')
    else:
        sol_html = ('<div class="kv"><div class="k">存续安全</div>'
                    '<div>数据不足（年报不足 3 年）</div></div>')
    checks = (data.get("risks") or {}).get("checks") or []
    improve = next((c for c in checks if c.get("key") == "margin_improve"), None)
    structure_line = _structure_line(structure, financial)
    margin_chart = _margin_chart(data["financials"].get("margin_trend") or {}, improve,
                                 data["financials"].get("quarter_series") or {})
    return f"""
<section>
  <h2>一、生意本身</h2>
  <div class="kv">
    <div class="k">行业</div><div>{esc(meta.get('industry'))}</div>
    <div class="k">主营</div><div>{esc(business)}</div>
    <div class="k">最新报告期</div><div>{esc(meta.get('latest_date') or '—')}</div>
  </div>
  {product_table}
  {moat_lines}
  {sol_html}
  <h3>盈利结构（三条证据）</h3>
  <div class="grid">
    <div class="metric"><div class="k">结构判定</div><div class="v">{esc(moat.get('level') or '数据不足')}</div>
      <div class="note">{esc(moat_note)}</div></div>
  </div>
  <ul>{reasons or '<li>数据不足，暂不判断。</li>'}</ul>
  <p class="small">盈利结构弱 ≠ 没有垄断。资源/牌照型公司的毛利率随商品价格波动，σ 天然大；
  判断垄断性请看上方「垄断性标注」及其来源。本项只度量盈利稳定性，不参与 Q。</p>
  <h3>五年经营轨迹</h3>
  <table>
    <thead><tr><th>年度</th><th>营收（亿）</th><th>归母净利（亿）</th><th>ROE</th><th>ROIC</th><th>FCF（亿）</th><th>FCF/营收</th><th>毛利率</th><th>有息负债（亿）</th><th>在建工程/固资</th></tr></thead>
    <tbody>{''.join(rows) or '<tr><td colspan="10">数据不足</td></tr>'}</tbody>
  </table>
  {structure_line}
  {margin_chart}
  {_leading_block(data)}
  <p class="small">只写主营、行业、垄断性标注、存续安全、盈利结构、五年量化轨迹与按企业类型的领先信号财报代理；不含上下游、政策、管理层评价。</p>
</section>"""


def _leading_block(data: dict[str, Any]) -> str:
    """第一节末尾的「领先信号（按企业类型）」。

    计算/分类全在 `screen.leading.build_leading()`；这里只排 HTML。缺的指标
    保留为「缺失」，不补 0，也不因为缺数据把整块删掉——读者至少要知道
    这个类型应该看什么、库里缺什么。
    """
    lead = build_leading(data)
    title = '<h3>领先信号（按企业类型）</h3>'
    head = (f'<p class="muted">企业类型初判：<b>{esc(lead.get("type_label"))}</b>'
            f' <span class="small">依据：{esc(lead.get("evidence"))}</span></p>')
    summary_html = ""
    if lead.get("summary"):
        summary_html = f'<h4>小结</h4><p class="small">{esc(lead.get("summary"))}</p>'
    if not lead.get("available"):
        return f"""
  {title}
  {head}
  {summary_html}
  <p class="small">{esc(lead.get("note"))}</p>
"""
    basis = lead.get("basis_label") or ""
    basis_html = (f'代理读数口径：{esc(basis)}（当年年报已出用年报对年报，未出用当年半年报对上年半年报）。'
                  if basis else "")
    data_note = ""
    if not lead.get("data_available"):
        reason = lead.get("data_reason") or "财报数据不足"
        data_note = f' <span class="status unknown">数据不足</span> {esc(reason)}。'
    rows = []
    for s in lead.get("signals") or []:
        proxy = s.get("proxy") or "无对应经营字段"
        status = (f'<span class="status {esc(s.get("status_css") or "unknown")}">'
                  f'{esc(s.get("status_label") or "缺失")}</span>')
        note = f'<div class="small">{esc(s.get("note"))}</div>' if s.get("note") else ""
        rows.append(
            "<tr>"
            f"<td>{esc(s.get('name'))}</td>"
            f"<td>{esc(proxy)}</td>"
            f"<td>{esc(s.get('value'))}</td>"
            f"<td>{status}{note}</td>"
            "</tr>"
        )
    supplements = lead.get("supplements") or []
    supplement_html = ""
    if supplements:
        text = "；".join(f"{esc(x.get('label'))} {esc(x.get('value'))}"
                         for x in supplements)
        supplement_html = f'<p class="small"><b>补充财报代理</b>：{text}</p>'
    profit_source = lead.get("profit_source") or ""
    profit_html = (f'<p class="small"><b>后续利润来源（图片口径）</b>：{esc(profit_source)}</p>'
                   if profit_source else "")
    return f"""
  {title}
  {head}
  <p class="small">图片里的信号 → 现有库中的代理。{basis_html}{data_note}</p>
  <table class="leading">
    <thead><tr><th>图片里的信号</th><th>现有数据代理</th><th>读数</th><th>判定</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  {supplement_html}
  {profit_html}
  {summary_html}
  <p class="small">{esc(lead.get("note"))}</p>
"""


def _fatal_rule_text() -> str:
    """第二节末段的「致命项只有这四条」：数字全部来自 config，与 score._fatal() 同源。

    以前这段话是手写的，改 FATAL 阈值（比如商誉 50% → 60%）报告里也不会跟着变。
    新增第五条致命项时记得同步这句的「四条」。
    """
    return (f"致命项仍只有净资产为负、利息保障 &lt;{config.INTEREST_COVER_FATAL:g}、"
            f"商誉 &gt;{config.GOODWILL_EQUITY_FATAL * 100:.0f}%、"
            f"连续 {config.FCF_NEGATIVE_YEARS} 年经营现金流为负且净负债/EBIT "
            f"&gt;{config.FATAL_NET_DEBT_EBIT:g} 四条。")


def _diag_cell(row: dict[str, Any], field: str) -> str:
    value = row.get(field)
    if value is None:
        return "—"
    return f"{yi(value)} 亿" if row.get("kind") == "money" else f"{n(value, 1)} 天"


def _diagnosis_block(data: dict[str, Any]) -> str:
    """第二节第 2 块「4象限企业发展趋势解读」：科目走向 × 营收方向 × 毛利率方向。

    计算全在 `screen.diagnose.build_diagnosis()`（纯函数、可单测），这里只排 HTML。
    比较期由 diagnose 决定：**当年年报已出就年报对年报，没出就用当年半年报对
    上年半年报**（即使三季报已出也不用三季报）——8 月以后还拿去年年报出来比，
    等于扔掉最新的半年。
    金融股 / 数据不足时降级成一句说明，不让整份报告因为这一块报错。
    """
    financial = bool((data.get("quality") or {}).get("not_applicable"))
    financials = data["financials"] or {}
    diag = build_diagnosis(financials.get("annual") or [], financial=financial,
                           periods=financials.get("periods"))
    if not diag.get("available"):
        return (f'<h3>2、4象限企业发展趋势解读</h3>'
                f'<p class="small">{esc(diag.get("reason") or "数据不足，跳过本块。")}</p>')
    basis = diag.get("basis") or {}
    span_days = basis.get("span_days") or 365
    m = diag["metrics"]
    rev_yoy, gm_delta = m.get("rev_yoy"), m.get("gm_delta")
    near_flat = []
    if diag.get("rev_near_flat"):
        near_flat.append("营收")
    if diag.get("gm_near_flat"):
        near_flat.append("毛利率")
    near_flat_txt = (f'（{"、".join(near_flat)}的变动在阈值内，象限按方向归类）'
                     if near_flat else "")
    label_txt = diag.get("label") or ""
    if near_flat and diag.get("quadrant") != "flat":
        # 带内的那一侧按方向归类了，标签上必须写明，否则「量价齐升」会被读成两边都在涨
        label_txt = f'{label_txt}（{"、".join(near_flat)}基本持平）'
    gm_txt = "—" if gm_delta is None else f"{gm_delta:+.2f}pct"
    head = (f'<p class="muted">{esc(basis.get("label") or "本期 vs 上期")}：'
            f'营收 {signed_pct(rev_yoy)}、毛利率 {pct(m.get("gm_prev"))}→{pct(m.get("gm_now"))}'
            f'（{gm_txt}）→ 象限 '
            f'<b>{esc(label_txt)}</b>。'
            f'{esc(diag.get("verdict"))}{esc(near_flat_txt)}</p>')

    conflicts = diag.get("conflicts") or []
    if conflicts:
        items = "".join(
            f'<li><span class="status {"hit" if c.get("level") == "red" else "watch"}">'
            f'{"追问" if c.get("level") == "red" else "记一笔"}</span> {esc(c.get("text"))}</li>'
            for c in conflicts)
        conflict_html = f'<div class="flags"><b>矛盾与印证</b><ul>{items}</ul></div>'
    else:
        conflict_html = ('<div class="flags"><b>矛盾与印证</b>'
                         '　本期没有触发跨科目的矛盾组合（见文末判定条件）。</div>')

    rows = []
    for row in diag.get("rows") or []:
        rows.append(
            "<tr>"
            f"<td>{esc(row.get('name'))}</td>"
            f"<td>{_diag_cell(row, 'prev')}</td>"
            f"<td>{_diag_cell(row, 'now')}</td>"
            f"<td>{esc(row.get('chg_text'))}</td>"
            f"<td>{esc(row.get('move_label'))}</td>"
            f"<td class=\"read\">{esc(row.get('read'))}</td>"
            "</tr>"
        )
    footnote = ("读法 = 科目走向 × 营收方向 × 毛利率方向：同一个「应收账期拉长」，"
                "在量价齐升时是用账期换业绩，在量价齐跌时是客户付不出钱。口径："
                f"比较期为 {esc(basis.get('label') or '本期 vs 上期')}"
                + ("（年报已出，用年报对年报）" if basis.get("kind") == "annual"
                   else f"（年报未出，用当年半年报对上年半年报，周转天数按 {span_days:g} 天折算）")
                + ("；本条为旧结果，未存半年报/季报，暂按年报对比，重跑一次即改用半年报口径"
                   if basis.get("fallback") else "")
                + "。周转天数分母为营业收入（应收）与 营业收入×(1−毛利率)（存货/应付）；"
                  "长期有息负债 = 有息负债 − 短期借款 − 一年内到期，属派生值，"
                  "为负视为口径不一致而不解读；折旧费用无独立字段，已并入"
                  "「固定资产＋在建工程」。持平阈值：金额 "
                  f"±{config.DIAG_MOVE_PCT:g}%、天数 ±{config.DIAG_DAYS_DELTA:g} 天、"
                  f"营收 ±{config.DIAG_REV_PCT:g}%、毛利率 ±{config.DIAG_GM_DELTA:g}pct。"
                  "本块只给读法，不进 Q 分。")
    return f"""
  <h3>2、4象限企业发展趋势解读（{esc(basis.get("label") or "本期 vs 上期")}）</h3>
  {head}
  {conflict_html}
  <table class="diag">
    <thead><tr><th>科目</th><th>上期</th><th>本期</th><th>变动</th><th>走向</th><th>解读</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <p class="small">{footnote}</p>"""


def _section_risks(data: dict[str, Any]) -> str:
    risks = data.get("risks") or {}
    checks = risks.get("checks") or []
    hits = sum(1 for c in checks if c.get("status") == "hit")
    watches = sum(1 for c in checks if c.get("status") == "watch")
    unknown = sum(1 for c in checks if c.get("status") == "unknown")
    na = sum(1 for c in checks if c.get("status") == "na")
    known = len(checks) - unknown - na
    # 按组渲染：命中/提示/数据不足/不适用正常显示，全部通过的折成一行
    rows: list[str] = []
    for group in config.RISK_GROUPS:
        items = [c for c in checks if c.get("group") == group]
        if not items:
            continue
        rows.append(f'<tr class="group-row"><td colspan="4">{esc(group)}（{len(items)} 项）</td></tr>')
        clears = []
        for c in items:
            if c.get("status") == "clear":
                clears.append(c)
                continue
            rows.append(
                "<tr>"
                f"<td>{esc(c.get('name'))}</td>"
                f"<td>{_status(c.get('status', 'unknown'))}</td>"
                f"<td>{esc(c.get('detail'))}</td>"
                f"<td>{esc(c.get('severity'))}</td>"
                "</tr>"
            )
        if clears:
            names = "、".join(str(c.get("name")) for c in clears)
            rows.append(
                f'<tr class="fold-row"><td>其余 {len(clears)} 项未见异常</td>'
                f'<td>{_status("clear")}</td><td colspan="2">{esc(names)}</td></tr>'
            )
    fatal = risks.get("fatal") or []
    fatal_html = ""
    if fatal:
        fatal_html = ('<div class="flags"><b>致命项</b><ul>'
                      + "".join(f"<li>{esc(x)}</li>" for x in fatal) + "</ul></div>")
    summary = risks.get("summary") or ""
    summary_html = ""
    if summary:
        summary_html = f'<div class="flags"><b>组合定性</b>　{esc(summary)}</div>'
    # 14 项检查与第 2 块用同一个比较期：年报已出用年报，没出用当年半年报对上年半年报。
    # 页面必须把口径写在检查表上方，否则「同比」两个字会被读成年报同比。
    check_basis = ((data.get("financials") or {}).get("check") or {}).get("label") or "最近年报"
    return f"""
<section>
  <h2>二、经营质量与风险</h2>
  <h3>1、14 项企业质量信号检查</h3>
  <p class="muted">分真伪 / 趋势 / 质量 / 安全四组，按 <b>{esc(check_basis)}</b> 口径计算
     （当年年报已出用年报，未出用当年半年报对上年半年报）；未判定不当作通过，
     通过项折叠在每组末尾。</p>
  <div class="grid">
    <div class="metric"><div class="k">风险检查</div><div class="v">{known} / {len(checks) - na}</div>
      <div class="note">已知 {known} 项；命中 {hits} 项；提示 {watches} 项；数据不足 {unknown} 项；不适用 {na} 项</div></div>
    <div class="metric"><div class="k">风险状态</div><div class="v">{'有命中' if hits else ('有提示' if watches else '无异常')}</div>
      <div class="note">命中不等于造假，只表示需要追问</div></div>
  </div>
  {summary_html}
  {fatal_html}
  <table>
    <thead><tr><th>检查</th><th>状态</th><th>计算/证据</th><th>严重度</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <p class="small">一票否决位（现金流质量、现金短债比）命中时会在上方「组合定性」点名，
     但不直接改变结论；{_fatal_rule_text()}</p>
  {_diagnosis_block(data)}
</section>"""


def _weight_text(weights: dict[str, float], labels: dict[str, str]) -> str:
    return "、".join(f"{labels[k]} {w:g}" for k, w in weights.items())


def _grade_text() -> str:
    """「优秀 ≥85 / 良好 75~85 / ...」由 config.QUALITY_GRADES 生成。"""
    grades = config.QUALITY_GRADES
    parts = []
    for i, (cut, label) in enumerate(grades):
        if i == 0:
            parts.append(f"{label} ≥{cut:g}")
        elif i == len(grades) - 1:
            parts.append(f"{label} &lt;{grades[i - 1][0]:g}")
        else:
            parts.append(f"{label} {cut:g}~{grades[i - 1][0]:g}")
    return " / ".join(parts)


def _pure_decision(data: dict[str, Any]) -> dict[str, Any]:
    """只返回质量结论；旧行里存的估值结论就地翻成质量版。

    2026-12-05 之前的 `report_src` 里 `decision` 还是 Q×V 结论（“好公司，等价格”
    “回避”）。实时渲染拿旧入参重画时若原样显示，质量页就又出现买卖建议。
    新版结论一律以“质量…”开头（或金融股/数据不足两种特例），直接放行；
    其余按当前 Q、致命项与风险检查重新给一句纯质量结论。
    """
    d = data.get("decision") or {}
    label = str(d.get("label") or "")
    reason = str(d.get("reason") or "")
    if label.startswith("质量") or label == "金融股不适用":
        return d
    if label == "数据不足，不下结论" and "估值" not in reason:
        return d

    q = data.get("quality") or {}
    qs = q.get("score")
    risks = data.get("risks") or {}
    checks = risks.get("checks") or []
    hits = sum(1 for c in checks if c.get("status") == "hit")
    watches = sum(1 for c in checks if c.get("status") == "watch")
    fatal = risks.get("fatal") or []
    if q.get("not_applicable"):
        return {"key": "unknown", "label": "金融股不适用",
                "reason": "金融股不进入质量打分；请看第二节风险检查原文"}
    if fatal:
        return {"key": "avoid", "label": "质量存疑：存在致命风险",
                "reason": "出现致命风险：" + "；".join(str(x) for x in fatal)}
    if qs is None:
        return {"key": "unknown", "label": "数据不足，不下结论",
                "reason": "质量分无法计算"}
    if qs < config.QUALITY_HARD_FLOOR:
        return {"key": "avoid",
                "label": f"质量差（{q.get('grade') or '—'}）",
                "reason": f"质量分 {qs:.1f} 低于 {config.QUALITY_HARD_FLOOR:.0f}；"
                          f"风险检查命中 {hits} 项、提示 {watches} 项"}
    return {"key": "quality",
            "label": f"质量{q.get('grade')}" if q.get("grade") else "质量数据不足",
            "reason": f"质量分 {qs:.1f}（{q.get('grade') or '—'}）；"
                      f"风险检查命中 {hits} 项、提示 {watches} 项"}


def _section_score(data: dict[str, Any]) -> str:
    """三、综合评分：只给质量分 Q 与纯质量结论，不再有估值分 V。"""
    q = data.get("quality") or {}
    decision = _pure_decision(data)
    dq = data.get("data_quality") or {}
    checks = ((data.get("risks") or {}).get("checks") or [])
    risk_total = len(checks)
    risk_na = sum(1 for c in checks if c.get("status") == "na")
    risk_applicable = risk_total - risk_na
    risk_hits = sum(1 for c in checks if c.get("status") == "hit")
    risk_watches = sum(1 for c in checks if c.get("status") == "watch")
    risk_unknown = sum(1 for c in checks if c.get("status") == "unknown")
    risk_known = risk_applicable - risk_unknown
    qs = q.get("score")
    not_applicable = bool(q.get("not_applicable"))

    # Q 的年度区间：新结果由 _quality() 给；旧 payload 没有 period 时从年报序列补，
    # 不能让它退回一个含糊的“最近 5 年”。
    q_period = q.get("period") or ""
    if not q_period:
        q_years = sorted(y.get("year") for y in ((data.get("financials") or {}).get("annual") or [])
                         if y.get("year"))
        if q_years:
            q_period = (f"{q_years[0]} 年报" if q_years[0] == q_years[-1]
                        else f"{q_years[0]}–{q_years[-1]} 年报")
    q_period = q_period or "最近 5 个年报"
    check_basis = ((data.get("financials") or {}).get("check") or {}).get("label") or "最近年报"

    qrows = []
    for g in q.get("groups") or []:
        qrows.append(
            "<tr>"
            f"<td>{esc(g.get('label'))}</td>"
            f"<td>{n(g.get('score'), 1)} / {n(g.get('max'), 0)}</td>"
            f"<td>{pct(g.get('coverage'))}</td>"
            "</tr>"
        )
    if not qrows and not_applicable:
        qrows.append(
            '<tr><td colspan="3">金融股不适用：银行/保险/证券没有毛利率、FCF、'
            '应收/存货、净有息负债这些科目，不套用五维口径</td></tr>'
        )
    if not_applicable:
        tail_html = (
            f'  <p class="small">数据完整度：风险检查 {risk_known}/{risk_applicable} 已知。</p>\n'
            '  <div class="small">金融股不进入质量打分：本工具不给“可买/回避”，'
            '请看第二节风险检查原文；买卖结论由估值工具结合 Q×V 给出。</div>'
        )
    else:
        tail_html = (
            f'  <p class="small">数据完整度：风险检查 {risk_known}/{risk_applicable} 已知'
            f'（{esc(check_basis)} 口径）；Q 数据覆盖 {pct(dq.get("q_coverage"))}。</p>\n'
            '  <div class="small">质量分只回答“生意好不好”，不回答“现在能不能买”。'
            '第二节的风险命中不直接扣 Q（一票否决只认致命项），只写进结论理由；'
            '估值分 V、机构预期与买卖结论见「估值」工具。</div>'
        )
    qcard = ""
    if qs is not None:
        qcard = (f'<div class="metric"><div class="k">质量分 Q</div>'
                 f'<div class="v" data-metric="q">{n(qs, 1)}</div>'
                 f'<div class="note">{esc(q.get("grade"))}</div>'
                 f'{_bar(qs, _score_class(qs))}</div>')
    return f"""
<section>
  <h2>三、综合评分</h2>
  <div class="grid">
    {qcard}
    <div class="metric"><div class="k">质量结论</div>
      <div class="v" data-metric="conclusion" style="font-size:19px">{esc(decision.get('label'))}</div>
      <div class="note">{esc(decision.get('reason'))}</div></div>
  </div>
  <h3>质量分构成</h3>
  <p class="small">Q 分 = 资本回报 + 现金创造力 + 资产负债表 + 成长与稳定 + 会计质量（权重见 config），
     按 <b>{esc(q_period)}</b> 计算；它是 5 年年度序列，不随第二节检查期别切换。
     评分档：{_grade_text()}。V 分、历史分位与机构预期已拆到「估值」工具，本报告不再计算。</p>
  <table><thead><tr><th>维度</th><th>得分 / 满分</th><th>数据覆盖</th></tr></thead>
  <tbody>{''.join(qrows)}</tbody></table>
{tail_html}
</section>"""


def _holder_change(change: Any) -> str:
    """「较上期」：上游给的是股数（字符串）就直接换成万股，给的是文字就原样。"""
    text = str(change or "").strip()
    if not text:
        return "—"
    try:
        value = float(text)
    except ValueError:
        return esc(text)                     # 不变 / 新进 / 加仓 / 减仓 …
    return f"{value / 10000.0:+,.1f} 万股"


def _holder_top10_block(top: dict[str, Any]) -> str:
    """前十名股东表（2026-12-14 新增）。

    只给「含限售」标记、不给单个股东的限售数量：上游十大股东表没有那一列，
    试过的 `LIMITED_SHARES` 等全部 `9501 字段不存在`。限售**合计**在下面的
    「限售与质押」块里，两者不混成一个数。
    """
    rows = []
    for r in top.get("rows") or []:
        ratio = (f"{r['ratio']:.2f}%" if r.get("ratio") is not None else "—")
        hold = (f"{r['hold_wan']:,.0f}" if r.get("hold_wan") is not None else "—")
        tag = (' <span class="status watch">含限售</span>'
               if r.get("limited") else "")
        shares_type = str(r.get("shares_type") or "—").replace(",", "、")
        rows.append(
            "<tr>"
            f"<td>{esc(r.get('rank'))}</td>"
            f"<td>{esc(r.get('name'))}{tag}</td>"
            f"<td>{ratio}</td>"
            f"<td>{hold}</td>"
            f"<td>{_holder_change(r.get('change'))}</td>"
            f"<td>{esc(shares_type)}</td>"
            "</tr>")
    limited_n = top.get("limited_count") or 0
    if limited_n:
        hint = (f"其中 {limited_n} 家股东持有的股份含有限售条件股份（标「含限售」）。"
                "东财只披露限售股合计，不披露单个股东持有的限售数量。")
    else:
        hint = "前十名股东持有的均为流通股。"
    total = top.get("total_ratio")
    total_text = f"{total:.2f}%" if isinstance(total, (int, float)) else "—"
    return f"""
  <h3>前十名股东（{esc(top.get('date') or '—')}）</h3>
  <p class="small">前十名合计持股 {total_text}。{esc(hint)}</p>
  <table class="holders">
    <thead><tr><th>名次</th><th>股东名称</th><th>持股比例</th>
      <th>持股数量（万股）</th><th>较上期</th><th>股份类型</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>"""


def _holder_structure_block(equity: dict[str, Any],
                            pledge: dict[str, Any]) -> str:
    """限售股合计 + 股权质押（2026-12-14 新增）。

    `ratio == 0` 是“中登快照查过、确实没有质押”，与“没取到”（块不存在）
    必须分开写：前者能当结论用，后者只能标数据缺口。
    """
    rows: list[tuple[str, str, str]] = []
    if equity:
        value = (f"{equity['limited_yi']:,.2f} 亿股"
                 if equity.get("limited_yi") is not None else "—")
        ratio = equity.get("limited_ratio")
        note = (f"占总股本 {ratio:.2f}%" if ratio is not None else "占比未披露")
        note += f"（股本变动日 {equity.get('date') or '—'}）"
        rows.append(("限售股合计", value, note))
    else:
        rows.append(("限售股合计", "—", "东财本次未返回股本结构"))
    if pledge:
        ratio = pledge.get("ratio")
        if ratio is None:
            value, note = "—", "东财本次未返回质押比例"
        elif ratio == 0:
            value, note = "无质押", "中登快照显示质押比例为 0"
        else:
            value = f"{ratio:.2f}%"
            bits = []
            if pledge.get("shares_wan") is not None:
                bits.append(f"{pledge['shares_wan']:,.0f} 万股")
            if pledge.get("deal_num") is not None:
                bits.append(f"{pledge['deal_num']} 笔")
            note = " · ".join(bits) or "—"
        if pledge.get("date"):
            note += f"（{pledge['date']}）"
        rows.append(("股权质押", value, note))
    else:
        rows.append(("股权质押", "—", "东财本次未返回质押快照"))
    body = "".join(
        f"<tr><td>{esc(k)}</td><td>{esc(v)}</td><td>{esc(note)}</td></tr>"
        for k, v, note in rows)
    return f"""
  <h3>限售与质押</h3>
  <table class="holdstruct">
    <thead><tr><th>项目</th><th>数值</th><th>口径</th></tr></thead>
    <tbody>{body}</tbody>
  </table>"""


def _section_shareholder(data: dict[str, Any]) -> str:
    """四、股本股东：三张柱状图 + 每张一句结论 + 十名股东 / 限售 / 质押。

    只展示，不进 Q 分。股东户数与机构持仓回答“筹码在谁手里”，北向回答
    “外资在不在”；它们可能互相矛盾（机构增持但北向减持），报告不合成一个总分。

    2026-12-09 按需求方要求：图用库里已有的**全部季度**（不再只画最近 12 季），
    「境外大型基金（QFII）持仓比例」那张图已删除。
    2026-12-14 按需求方要求新增：前十名股东名称/比例、限售（合计 + 单个标记）、
    质押（比例/股数/笔数）。**股权冻结不画**——东财没有可直接读的报表。
    """
    sh = data.get("shareholder") or {}
    charts = sh.get("charts") or {}
    top10 = sh.get("top10") or {}
    equity = sh.get("equity") or {}
    pledge = sh.get("pledge") or {}
    order = [
        ("institution", "机构持仓比例", "%", lambda v: f"{v:.1f}%", ""),
        ("holder", "股东户数", "万户", lambda v: f"{v:.1f}", "万户"),
        ("north", "北向资金持股比例", "%", lambda v: f"{v:.1f}%", ""),
    ]
    panels = []
    for key, fallback_title, _unit, fmt, unit in order:
        c = charts.get(key)
        if not c:
            continue
        pts = c.get("points") or []
        title = c.get("title") or fallback_title
        chart = _bar_chart(pts, color=c.get("color") or "#1f5f8b",
                           unit=unit, value_fmt=fmt,
                           aria_label=f"{title}全部 {len(pts)} 个季度")
        panels.append(
            f'<div class="chart-panel">'
            f'<h4>{esc(title)}</h4>'
            f'{chart}'
            f'<p class="small"><b>结论</b>：{esc(c.get("conclusion") or "—")}</p>'
            f'</div>')
    blocks = []
    if panels:
        # 三张图上下各占一整行（2026-12-09 需求）：季度动辄几十上百根，两列并排
        # 会把柱子压成一条线，宽度让给横轴更值得。
        blocks.append(f'<div class="chart-grid one">{"".join(panels)}</div>')
    if top10.get("rows"):
        blocks.append(_holder_top10_block(top10))
    if equity or pledge:
        blocks.append(_holder_structure_block(equity, pledge))
    if not blocks:
        body = ('<p class="small">暂无股东数据：东财接口本次未返回股东户数/机构持仓/'
                '十大股东，或该股为次新股。质量分与风险检查不受影响。</p>')
    else:
        body = "".join(blocks)
    notes = "".join(f'<li>{esc(x)}</li>' for x in sh.get("notes") or [])
    series = sh.get("series") or []
    asof = sh.get("as_of") or "—"
    if series:
        intro = (f"库里已有的全部季度（共 {len(series)} 季）；数据截至 {esc(asof)}。"
                 "三张图各看各的，不合成总分：机构持仓看筹码集中度，"
                 "股东户数看分散/集中，北向看外资行为。")
    elif blocks:
        intro = "本次没有可画成季度序列的股东户数/机构/北向数据，只列最新一期快照。"
    else:
        intro = "本次未取到股东数据。"
    return f"""
<section>
  <h2>四、股本股东</h2>
  <p class="muted">{intro}</p>
  {body}
  <p class="small"><b>口径</b>：机构持仓 = 东财 F10 机构合计 / 总股本；股东户数为披露口径，
     图中换成万户；北向 = 陆股通合计 / 总股本。各来源历史长短不同，缺的季度留空，
     不插值。前十名股东取最新报告期（RPT_F10_EH_HOLDERS），持股比例按总股本；
     限售股合计取东财股本结构（RPT_F10_EH_EQUITY）；质押取中登周频快照
     （RPT_CSDC_LIST_NEWEST，质押股数为万股）。<b>股权冻结</b>东财没有可直接读取的
     报表，本报告不收录、也不猜。</p>
  {('<ul class="small">' + notes + '</ul>') if notes else ''}
</section>"""


def _section_tracking(data: dict[str, Any]) -> str:
    rows = []
    for item in data.get("tracking") or []:
        rows.append(
            "<tr>"
            f"<td>{esc(item.get('metric'))}</td>"
            f"<td>{esc(item.get('current'))}</td>"
            f"<td>{esc(item.get('threshold'))}</td>"
            f"<td>{esc(item.get('frequency'))}</td>"
            "</tr>"
        )
    return f"""
<section>
  <h2>五、后续跟踪</h2>
  <p class="muted">由本次检查结果生成；后续只需核对是否越线。</p>
  <table><thead><tr><th>指标</th><th>当前值</th><th>阈值</th><th>频率</th></tr></thead>
  <tbody>{''.join(rows)}</tbody></table>
</section>"""


def render_html(data: dict[str, Any]) -> str:
    meta = data["meta"]
    decision = _pure_decision(data)
    key = decision.get("key", "unknown")
    price = meta.get("price")
    price_text = f"¥ {n(price)}" if price is not None else "价格未取得"
    title = f"{meta.get('name')}（{meta.get('code')}）企业质量初筛"
    price_date = meta.get("price_date")
    asof_text = (f"价格口径 {price_date} 收盘" if price_date
                 else "无行情")
    content = f"""
<div class="hero">
  <h1>{esc(meta.get('name'))} <span style="font-size:15px;opacity:.75">{esc(meta.get('code'))}</span>
    <span class="badge {esc(key)}">{esc(decision.get('label'))}</span></h1>
  <div class="sub">{esc(meta.get('industry'))} · 企业质量初筛 · 只做定量判断</div>
  <div class="price">{price_text}<span style="font-size:13px;font-weight:400;opacity:.8;margin-left:10px">市值 {n(meta.get('market_cap_yi'))} 亿元 · {esc(meta.get('price_basis') or '实时价')}</span></div>
  <div class="meta">{esc(asof_text)} · 数据快照 {esc(meta.get('quote_date') or '—')} · 最新报告期 {esc(meta.get('latest_date') or '—')}</div>
</div>
{_section_business(data)}
{_section_risks(data)}
{_section_score(data)}
{_section_shareholder(data)}
{_section_tracking(data)}
"""
    template = _template_text()
    sources = ("腾讯自选股 WeStock：data_profile / data_quote / data_finance；"
               "东方财富：RPT_F10_FN_MAINOP 主营构成、RPT_F10_FINANCE_GCASHFLOW 资本支出、"
               "RPT_HOLDERNUM_DET 股东户数、RPT_F10_MAIN_ORGHOLD 机构持仓、"
               "RPT_MUTUAL_HOLDSTOCKNDATE_STA 北向持股、"
               "RPT_F10_EH_HOLDERS 前十名股东、RPT_F10_EH_EQUITY 股本结构、"
               "RPT_CSDC_LIST_NEWEST 股权质押。")
    method = (f"质量分 Q：{_weight_text(config.QUALITY_WEIGHTS, config.QUALITY_WEIGHT_TEXT)}；"
              "另 14 条风险检查（含一票否决位）；股本股东只展示，不参与 Q。估值分 V、机构预期与买卖结论"
              "由「估值」工具读取本工具写入结果库的 Q，再结合 V 给出。权重与阈值见 config.py。")
    limits = ("需要至少 3 个年报；Q 数据覆盖低于 80% 或关键风险检查缺失时，"
              "结果只作参考。金融股与强周期股不适合直接套用 FCF。"
              "本工具只做质量判断，不构成投资建议。")
    disclaimer = ("本报告由规则程序生成，仅供初筛和后续研究参考，不构成投资建议。"
                  f"程序版本 {config.VERSION}。")
    html_text = template
    for token, value in {
        "{{TITLE}}": esc(title),
        "{{CONTENT}}": content,
        "{{METHOD}}": esc(method),
        "{{SOURCES}}": esc(sources),
        "{{LIMITS}}": esc(limits),
        "{{DISCLAIMER}}": esc(disclaimer),
    }.items():
        html_text = html_text.replace(token, value)
    return html_text
