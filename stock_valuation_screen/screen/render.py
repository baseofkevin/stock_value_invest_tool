# -*- coding: utf-8 -*-
"""估值单文件 HTML 渲染：估值与机构预期 + 估值结论。

2026-12-07 从 `stock_quality_screen/screen/render.py` 拆出。报告只画估值/机构预期
两块（2026-12-09 按需求方要求删掉「三、后续跟踪」），不再画生意本身、风险检查与
质量分构成。
"""
from __future__ import annotations

import html
import statistics
from functools import lru_cache
from pathlib import Path
from typing import Any

import config
from screen.fmt import num_sep as n, pct, yi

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
                aria_label: str = "", legend: bool = True) -> str:
    """轻量 SVG 折线图：无 JS、无外部资源，缺失值断线。"""
    if not points:
        return '<p class="small">暂无图表数据。</p>'
    keys = [s["key"] for s in series]
    values = [p.get(k) for p in points for k in keys if p.get(k) is not None]
    if not values:
        return '<p class="small">暂无可绘制的数值。</p>'

    y_fmt = y_fmt or (lambda v: n(v, 2))
    value_fmt = value_fmt or (lambda v: n(v, 2))
    lo, hi = min(values), max(values)
    if y_min is not None:
        lo = min(lo, y_min)
    if y_max is not None:
        hi = max(hi, y_max)
    if hi <= lo:
        hi = lo + 1.0
    span = hi - lo
    if y_min is None:
        lo -= span * 0.05
    if y_max is None:
        hi += span * 0.05
    if hi <= lo:
        hi = lo + 1.0

    width, left, right, top, bottom = 720, 52, 48, 14, 30
    plot_w, plot_h = width - left - right, height - top - bottom
    last = len(points) - 1

    def x(i: int) -> float:
        return left + (plot_w * i / last if last else plot_w / 2)

    def y(v: float) -> float:
        return top + (hi - v) / (hi - lo) * plot_h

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
    parts.append(f'<line class="axis" x1="{left}" y1="{top + plot_h}" x2="{width - right}" y2="{top + plot_h}" />')

    for s in series:
        path: list[str] = []
        started = False
        for i, point in enumerate(points):
            v = point.get(s["key"])
            if v is None:
                started = False
                continue
            path.append(f'{"M" if not started else "L"}{x(i):.1f},{y(v):.1f}')
            started = True
        if path:
            dash = ' stroke-dasharray="5 4"' if s.get("dash") else ""
            parts.append(f'<path d="{" ".join(path)}" fill="none" stroke="{s["color"]}" '
                         f'stroke-width="1.8"{dash} />')
        if dots:
            for i, point in enumerate(points):
                v = point.get(s["key"])
                if v is not None:
                    parts.append(f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="2.6" fill="{s["color"]}" />')

    if mark_latest and points:
        for s in series:
            v = points[-1].get(s["key"])
            if v is None:
                continue
            x_last, y_last = x(last), y(v)
            parts.append(f'<line class="latest-line" x1="{x_last:.1f}" y1="{top}" '
                         f'x2="{x_last:.1f}" y2="{top + plot_h}" />')
            parts.append(f'<circle cx="{x_last:.1f}" cy="{y_last:.1f}" r="4" fill="{s["color"]}" '
                         f'stroke="#fff" stroke-width="1.5" />')
            anchor = "end" if x_last > left + plot_w * 0.72 else "start"
            tx = x_last - 7 if anchor == "end" else x_last + 7
            ty = max(top + 10, min(top + plot_h - 2, y_last - 8))
            parts.append(f'<text class="latest" x="{tx:.1f}" y="{ty:.1f}" '
                         f'text-anchor="{anchor}" fill="{s["color"]}">{esc(value_fmt(v))}</text>')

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


def _negative_bands(points: list[dict[str, Any]]) -> list[tuple[int, int]]:
    bands: list[tuple[int, int]] = []
    start: int | None = None
    for i, point in enumerate(points):
        if point.get("pe_negative"):
            if start is None:
                start = i
        elif start is not None:
            bands.append((start, i - 1))
            start = None
    if start is not None:
        bands.append((start, len(points) - 1))
    return bands




def _val_band(value: float) -> tuple[str, str]:
    """分位数值 → (档名, 结论词)。越界按最近的一端处理（-1 → 底部，101 → 顶部）。"""
    value = min(max(float(value), 0.0), 100.0)
    for low, high, name, verdict in config.VAL_BANDS:
        if low <= value < high:
            return name, verdict
    return config.VAL_BANDS[-1][2], config.VAL_BANDS[-1][3]


# PE/PB/PS 在日常语言里对应「哪一端便宜」，分歧句只在这三个词里挑，不枚举组合。
VAL_SIDE = {"PE": "利润端", "PB": "净资产端", "PS": "收入端"}
VAL_KEYS = (("pe", "PE"), ("pb", "PB"), ("ps", "PS"))


def _val_items(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    """把 metrics 里的分位整理成列表（保持 PE/PB/PS 表格顺序）；缺分位的跳过。"""
    items = []
    for key, name in VAL_KEYS:
        raw = ((metrics or {}).get(key) or {}).get("percentile")
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        # 分位只可能是 0~100；NaN 与越界都当缺失处理，不猜也不夹取——
        # 夹取会把 -5% 读成「历史底部」，比直接跳过更误导。
        if not 0.0 <= value <= 100.0:
            continue
        band, verdict = _val_band(value)
        items.append({"name": name, "value": value, "band": band, "verdict": verdict})
    return items


def _sample_points(sample: dict[str, Any] | None) -> int:
    """分位样本的周数；拿不到就当 0。"""
    try:
        return int((sample or {}).get("points") or 0)
    except (TypeError, ValueError):
        return 0


def _sample_short(sample: dict[str, Any] | None) -> bool:
    """样本不足 1 年 → 不给档位结论（10 周的序列也能凑出「历史顶部」）。"""
    points = _sample_points(sample)
    return 0 < points < config.VAL_MIN_SAMPLE_WEEKS


def _valuation_position(metrics: dict[str, Any],
                        sample: dict[str, Any] | None = None) -> str:
    """那一段话的前半句：每个指标的分位 + 档名（一眼看出谁贴着历史上下沿）。

    样本不足 1 年时只报分位、不带档名——历史太短，"历史底部/顶部"没有意义。
    """
    items = _val_items(metrics)
    if _sample_short(sample):
        return "、".join(f"{x['name']} <b>{x['value']:.0f}%</b>" for x in items)
    return "、".join(
        f"{x['name']} <b>{x['value']:.0f}%</b>（{x['band']}）" for x in items
    )


def _valuation_verdict(metrics: dict[str, Any],
                       sample: dict[str, Any] | None = None) -> str:
    """把分位表读成一句结论。

    规则（METHODOLOGY.md §5「历史估值位置」；严格可用时按 30% 权重进入 V）：
    - 样本不足 `config.VAL_MIN_SAMPLE_WEEKS`（约 1 年）时只提示样本量、不上档位；
    - 档位取三个分位的**中位数**，不用平均——平均会被单个极端值拽走；
    - 跨度（最高 − 最低）≤ VAL_SPREAD_TOL 时只说一句结论；
    - 跨度更大时点名最低/最高的两个指标，并说明「哪一端更便宜」。
    不足两个指标时返回空串（一个数谈不上位置，也谈不上分歧）。
    """
    items = sorted(_val_items(metrics), key=lambda x: x["value"])
    if len(items) < 2:
        return ""
    if _sample_short(sample):
        return (f"分位样本仅 {_sample_points(sample)} 周（不足 "
                f"{config.VAL_MIN_SAMPLE_WEEKS} 周），历史太短，分位仅供参考，"
                f"不给档位结论。")
    low, high = items[0], items[-1]
    # 奇数个取正中间；两个指标时取较高的一侧定性（偏保守）
    med = items[len(items) // 2] if len(items) % 2 else items[-1]
    mid = statistics.median([x["value"] for x in items])
    spread = high["value"] - low["value"]
    count = "三个口径" if len(items) == 3 else "两个口径"
    points = _sample_points(sample)
    sample_note = f"（样本 {points} 周）" if points else ""

    if spread <= config.VAL_SPREAD_TOL:
        return (f"{count}位置接近（跨度 {spread:.0f}pp），中位落在{med['band']}："
                f"<b>估值{med['verdict']}</b>{sample_note}。")
    relation = "明显比" if spread >= config.VAL_SPREAD_STRONG else "比"
    return (f"{count}拉得比较开（{low['name']} {low['value']:.0f}% 在{low['band']}、"
            f"{high['name']} {high['value']:.0f}% 在{high['band']}，"
            f"跨度 {spread:.0f}pp）：按中位 {mid:.0f}% 算"
            f"<b>估值{med['verdict']}</b>，但{VAL_SIDE[low['name']]}{relation}"
            f"{VAL_SIDE[high['name']]}便宜，位置本身给不出统一结论{sample_note}。")


def _price_range_html(data: dict[str, Any]) -> str:
    """第一节末尾的「股价区间位置」：只复述 compute 已算好的数，不再判定。

    口径（2026-12-08 需求方确认）：不复权日 K 的最高价/最低价，窗口最多 10 年，
    库里不足 10 年就按全部可用历史；判定式是
    `当前价 ≤ 最低价 + (最高价 − 最低价) × 1/3`。只展示，不进 V / 结论。
    """
    pr = data.get("price_range")
    if not isinstance(pr, dict) or not pr:
        return ""                          # 旧 report_src 没这个键：整段不出现
    head = ('<h3 style="font-size:18px;margin:26px 0 10px">'
            '5、股价在过去几年区间位置</h3>')
    if not pr.get("available"):
        return (head + f'<p class="small"><b>股价区间位置</b>：不适用（'
                f'{esc(pr.get("reason") or "历史日 K 不足")}）。</p>')

    years = float(pr.get("years") or 0)
    if pr.get("covers_10y"):
        window = "近 10 年"
    elif years >= 1:
        window = f"可用历史约 {years:.1f} 年"
    else:
        window = "可用历史不足 1 年"
    below = bool(pr.get("below"))
    relation = "≤" if below else ">"
    verdict = "满足" if below else "不满足"
    scope = ("窗口为近 10 年" if pr.get("covers_10y")
             else "库内历史不足 10 年，按全部可用数据计算")
    return (
        head +
        f'<p class="small"><b>股价区间位置</b>：当前价 ¥ {n(pr.get("current"))}；'
        f'{window}（{esc(pr.get("start"))} 至 {esc(pr.get("end"))}，'
        f'{n(pr.get("bars"), 0)} 根日 K，不复权）最高 ¥ {n(pr.get("high"))}'
        f'（{esc(pr.get("high_date"))}）、最低 ¥ {n(pr.get("low"))}'
        f'（{esc(pr.get("low_date"))}）；最高最低差 ¥ {n(pr.get("span"))}，'
        f'下三分之一上沿 = 最低价 + 差 × 1/3 = ¥ {n(pr.get("threshold"))}。'
        f'当前价 {relation} 上沿，<b>{verdict}</b>「当前价位于区间下三分之一」。'
        f'<span class="muted">本项只展示，不进入 V 与结论；{scope}。</span></p>'
    )


def _valuation_charts(chart: dict[str, Any]) -> str:
    points = chart.get("points") or []
    if not points:
        return '<p class="small">暂无估值序列数据。</p>'
    years = chart.get("years") or config.VALUATION_YEARS
    specs = [
        ("pe", "PE(TTM)", "#1f5f8b"),
        ("pb", "PB(MRQ)", "#1f7a4d"),
        ("ps", "PS(TTM)", "#9a6700"),
    ]
    latest_map = chart.get("latest") or {}
    panels = []
    for key, label, color in specs:
        latest = latest_map.get(key)
        if latest:
            note = f"最新 {latest.get('date')}：{n(latest.get('value'))}"
        elif key == "pe" and chart.get("pe_negative_latest"):
            note = f"最新 {points[-1].get('date')}：PE 为负，不适用"
        else:
            note = f"最新 {points[-1].get('date')}：数据缺失"
        bands = _negative_bands(points) if key == "pe" else []
        panel = _line_chart(
            points, [{"key": key, "label": label, "color": color}],
            height=200, y_fmt=lambda v: n(v, 2), value_fmt=lambda v: n(v, 2),
            x_labels=6, mark_latest=True, bands=bands,
            aria_label=f"近 {years} 年 {label} 周频走势", legend=False,
        )
        panels.append(
            f'<div class="chart-panel"><h4>{esc(label)}</h4>{panel}'
            f'<p class="small">{esc(note)}</p></div>'
        )
    start, end = chart.get("start") or "—", chart.get("end") or "—"
    span = chart.get("span_years") or 0
    if chart.get("limited"):
        span_text = f"可用历史约 {span:.1f} 年" if span >= 1 else "可用历史不足 1 年"
        window_note = f"{span_text}，已全部展示"
    else:
        window_note = f"近 {years} 年周频"
    return (
        '<div class="chart-grid">' + "".join(panels) + "</div>"
        f'<p class="small">数据范围：{esc(start)} 至 {esc(end)}（{window_note}，'
        f"共 {n(chart.get('count'), 0)} 个周度点）。"
        "灰色区间为 PE 为负（亏损），该区间不连线；分位表按全部可用历史计算。</p>"
    )




def _turnover_chart_html(turnover: dict[str, Any]) -> str:
    """第一节第 1 小节里的历史换手率：周均曲线 + 当前 20 日均分位。

    曲线只展示；换手率历史分位按 config 的权重进入 V。缺失时给一句降级，
    不摆空图。
    """
    chart = turnover.get("chart") or {}
    points = chart.get("points") or []
    if not points:
        reason = turnover.get("reason") or "库里没有可用的日 K 或流通股本"
        return (f'<h4 style="font-size:14px;margin:16px 0 2px">历史换手率（周均）</h4>'
                f'<p class="small">不适用：{esc(reason)}。</p>')
    panel = _line_chart(
        points,
        [{"key": "turnover", "label": "换手率（周均）", "color": "#b45309"}],
        height=200, y_fmt=lambda v: f"{n(v, 2)}%",
        value_fmt=lambda v: f"{n(v, 2)}%", x_labels=6,
        aria_label="历史换手率周频走势", legend=False,
    )
    current = turnover.get("current")
    percentile = turnover.get("percentile")
    bits = []
    if current is not None:
        bits.append(f"当前 20 日均换手 {n(current, 3)}%")
    if percentile is not None:
        bits.append(f"历史分位 P{percentile:.0f}")
    status = (f"已按 {config.VALUATION_WEIGHTS['turnover_percentile']} 分权重进入 V"
              if turnover.get("available") else
              (turnover.get("reason") or "样本不足，不参与 V"))
    span = chart.get("span_years") or 0
    window = f"可用历史约 {span:.1f} 年" if span >= 1 else "可用历史不足 1 年"
    note = (f"曲线为自然周日均换手率（成交量 ÷ 当前流通股本，"
            f"不含历史股本变动），{window}；" + "，".join(bits) +
            f"；{status}。换手率越低分越高。")
    return (
        f'<h4 style="font-size:14px;margin:16px 0 2px">历史换手率（周均）</h4>'
        f'{panel}'
        f'<p class="small">{esc(note)}</p>'
    )


def refresh_derived(data: dict[str, Any]) -> dict[str, Any]:
    """按**当前代码**重算报告里的派生块，返回一份浅拷贝。

    个股页是实时渲染，但 `report_src` 里的 `fundamental_bottom` 是入库时算好的。
    只重画模板的话，删观察项/改判据要等下一批跑完才生效，和"实时"不一致。
    这里用入参里的季度序列重算这一块；旧入参没有季度序列时原样返回，交给
    渲染器降级。CLI 入库时已经算过，不需要调用这个函数。
    """
    points = (((data.get("financials") or {}).get("quarter_series") or {})
              .get("points") or [])
    if not points:
        return data
    from screen import fundamental_bottom as fb
    old = data.get("fundamental_bottom") or {}
    qref = data.get("quality_ref") or {}
    out = dict(data)
    if not isinstance(out.get("quality"), dict):
        out["quality"] = {"not_applicable": bool(
            old.get("not_applicable") or qref.get("not_applicable"))}
    out["fundamental_bottom"] = fb.build(out)
    return out


def _fundamental_bottom_html(fb: dict[str, Any]) -> str:
    """第一节第 4 小节的「企业的基本面底」：季度证据表 + 三条观察的判定。

    `fb` 由 `screen/fundamental_bottom.py` 生成，里面已经是格式化好的展示文本，
    这里只做转义与拼表，不再算数（页面和看板用的是同一份文本）。
    旧 data 没有这个键时返回空串：宁可整块不显示，也不要摆一张空表让人
    误以为「查过了、没数据」。
    """
    if not fb or not fb.get("available"):
        return ""
    head = ('<h3 style="font-size:18px;margin:26px 0 10px">4、企业的基本面底：盈利和现金流是否不再恶化</h3>'
            '<p class="small">只用财报里的单季（_Q）与 TTM 口径，并且一律与'
            '<b>上年同季</b>比较：累计值（如累计扣非、累计 ROE）年内自然递增，'
            "跨季直比会读出假的改善。单季经营现金流季节性强，只展示，方向以 TTM 为准。"
            "本节只覆盖盈利/现金流、回报率与利润率、应收存货与现金含量三组观察，"
            "<b>只展示，不进入 Q / V 与结论</b>。</p>")
    rows = list(fb.get("rows") or [])
    if not rows:
        return (head + f'<p class="small">不判定：{esc(fb.get("reason") or "季度序列不足")}。'
                "重跑一次即可生成季度证据。</p>")

    qrows = "".join(
        "<tr>"
        f"<td>{esc(r.get('label'))}</td>"
        f"<td>{esc(r.get('deducted_q'))}</td>"
        f"<td>{esc(r.get('deducted_yoy'))}</td>"
        f"<td>{esc(r.get('ocf_ttm'))}</td>"
        f"<td>{esc(r.get('ocf_ttm_yoy'))}</td>"
        f"<td>{esc(r.get('roe_ttm'))}</td>"
        f"<td>{esc(r.get('gross_q'))}</td>"
        f"<td>{esc(r.get('net_q'))}</td>"
        "</tr>" for r in rows)
    qtable = (
        '<table><thead><tr><th>报告期</th><th>单季扣非</th><th>同比</th>'
        '<th>OCF(TTM)</th><th>同比</th><th>ROE(TTM)</th>'
        '<th>单季毛利率</th><th>单季净利率</th></tr></thead>'
        f"<tbody>{qrows}</tbody></table>"
        f'<p class="small">截至 {esc(fb.get("as_of") or "—")}，最近 '
        f'{len(rows)} 个报告期；金额单位亿元。「—」表示该期缺字段，不参与判定。'
        "同比 =（本期 − 上年同季）÷ |上年同季|，亏损基数下减亏为正。</p>"
    )

    grows = []
    for g in fb.get("groups") or []:
        grows.append(
            f'<tr class="group-row"><td colspan="5">{esc(g.get("label"))}'
            f' <span class="status {esc(g.get("tone"))}">{esc(g.get("status_label"))}</span>'
            f'　{esc(g.get("threshold") or "")} · {esc(g.get("headline") or "")}</td></tr>')
        for c in g.get("checks") or []:
            grows.append(
                "<tr>"
                f'<td style="padding-left:18px">{esc(c.get("label"))}</td>'
                f'<td><span class="status {esc(c.get("tone"))}">{esc(c.get("status_label"))}</span></td>'
                f'<td>{esc(c.get("value_text"))}</td>'
                f'<td>{esc(c.get("threshold_text"))}</td>'
                f'<td>{esc(c.get("detail"))}</td>'
                "</tr>")
    gtable = (
        '<table><thead><tr><th>观察项</th><th>判定</th><th>当前值</th>'
        f'<th>阈值</th><th>证据</th></tr></thead><tbody>{"".join(grows)}</tbody></table>'
        '<p class="small">「应收+存货/营收(TTM)」看近 3 季至少 2 季的同比点差，'
        "单季尖峰不算膨胀；应收只含应收账款/票据，不含应收款项融资。"
        "「长期」取近 5 年盈利年份的净现比中位数（亏损年剔除），"
        "「OCF ≥ 净利润」的目标线为 1.0；OCF 是合并口径、净利润是归母口径。</p>"
    )
    return (head + qtable + gtable +
            f'<p class="small"><b>小结</b>：{esc(fb.get("verdict") or "")}</p>')


def _price_state_html(data: dict[str, Any]) -> str:
    """3、末尾的股价状态小结：复述已算好的现金底线数值，不新增判定。

    只做「现价 / 总市值」与「每股底线 / 底线价值」的客观比较，状态词由
    安全边际的正负直接给出，不引入新阈值；机构目标价沿用第二节现成的数。
    数据不足时给一句降级，不摆空段。
    """
    meta = data.get("meta") or {}
    cv = data.get("cash_valuation") or {}
    price = meta.get("price")
    cap = cv.get("market_cap_yi")
    anchors = [a for a in (cv.get("anchors") or [])
               if isinstance(a.get("value_yi"), (int, float))
               and isinstance(a.get("per_share"), (int, float))]
    if not (isinstance(price, (int, float)) and isinstance(cap, (int, float))
            and anchors):
        return ('<p class="small"><b>股价状态小结</b>：'
                "不适用（股价、市值或现金底线数据不足）。</p>")

    ps = [a["per_share"] for a in anchors]
    vals = [a["value_yi"] for a in anchors]
    margins = [a["margin_pct"] for a in anchors
               if isinstance(a.get("margin_pct"), (int, float))]
    times = [a["cap_times"] for a in anchors
             if isinstance(a.get("cap_times"), (int, float))]
    years = [a["years"] for a in anchors
             if isinstance(a.get("years"), (int, float))]
    lo_ps, hi_ps = min(ps), max(ps)

    # 安全边际 =（底线 − 市值）÷ 底线：正数才是市值低于底线
    if margins and all(m > 0 for m in margins):
        state = "当前市值低于底线价值，安全边际为正，股价落在现金底线之下"
    elif margins and all(m < 0 for m in margins):
        state = "当前市值高于底线价值，安全边际为负，股价尚未进入现金底线区间"
    else:
        state = "不同年限档的安全边际正负不一，需分别看上表"

    if price > hi_ps:
        relation = f"现价 {n(price)} 元高于每股底线上沿 {n(hi_ps)} 元"
    elif price < lo_ps:
        relation = f"现价 {n(price)} 元低于每股底线下沿 {n(lo_ps)} 元"
    else:
        relation = f"现价 {n(price)} 元落在每股底线 {n(lo_ps)}~{n(hi_ps)} 元区间内"

    span = f"N={n(min(years), 0)}~{n(max(years), 0)} 年" if years else "各档"
    ratio = (f"，市值为底线的 {n(min(times), 1)}~{n(max(times), 1)} 倍"
             if times else "")
    margin = (f"，安全边际 {pct(min(margins))}~{pct(max(margins))}"
              if margins else "")
    as_of = meta.get("price_date") or meta.get("price_basis") or "无口径日"
    head = f"估值口径 {esc(as_of)} 收盘 ¥ {n(price)}，总市值 {n(cap)} 亿元"
    cash = cv.get("cash_yi")
    cash_txt = ""
    if isinstance(cash, (int, float)):
        cash_txt = f"；货币资金 {n(cash)} 亿元"
        if isinstance(cv.get("cash_ratio_pct"), (int, float)):
            cash_txt += f"（占市值 {pct(cv['cash_ratio_pct'])}）"
    target = (data.get("forecast") or {}).get("target_price")
    target_txt = ""
    if isinstance(target, (int, float)):
        upside = (target / price - 1) * 100 if price else None
        target_txt = (f"机构目标价 {n(target)} 元"
                      + (f"（较现价 {upside:+.1f}%）" if upside is not None else "")
                      + "。")
    return (
        f'<p class="small"><b>股价状态小结</b>：{head}{cash_txt}。'
        f'{span}对应底线价值 {n(min(vals))}~{n(max(vals))} 亿元、'
        f'每股底线 {n(lo_ps)}~{n(hi_ps)} 元{ratio}{margin}；'
        f'{relation} —— {state}。{target_txt}'
        "现金底线是静态情景假设（N 为情景、净利润按营业收入 × 净利率近似）；"
        "现金底线与扣现金 PE 已按合计 20% 权重进入 V，本小结只描述状态，"
        "不额外改分，也不是买卖建议。</p>"
    )


def _section_valuation(data: dict[str, Any]) -> str:
    val = data.get("valuation") or {}
    metrics = val.get("metrics") or {}
    sample = val.get("sample") or {}
    as_of = ((data.get("meta") or {}).get("price_date") or sample.get("end") or "")
    # 没有估值序列时不能印「全篇估值口径统一为 — 收盘」，整段说明也改用短版（P2-1）
    has_series = bool(as_of)
    mrows = []
    for key in ("pe", "pb", "ps"):
        m = metrics.get(key)
        if not m:
            continue
        mrows.append(
            "<tr>"
            f"<td>{esc(m.get('label'))}</td>"
            f"<td>{n(m.get('current'))}</td>"
            f"<td>{pct(m.get('percentile'))}</td>"
            f"<td>{n(m.get('min'))} ~ {n(m.get('max'))}</td>"
            f"<td>{esc(m.get('points'))}</td>"
            "</tr>"
        )
    sample_note = "暂无历史估值样本"
    if sample:
        sample_note = f"{esc(sample.get('start'))} 至 {esc(sample.get('end'))}，{esc(sample.get('points'))} 个周样本"
    # 分位覆盖的区间用实际起始年份表述（东财序列老股通常从 2018 年起），
    # 不写死年份：新股可能只有两三年，写“2018 年以来”会误导。
    since_note = "全部可用历史（周频）"
    start_year = str((sample or {}).get("start") or "")[:4]
    if start_year.isdigit():
        since_note = f"{start_year} 年以来周频"
    valuation_charts = _valuation_charts(val.get("chart") or {})
    turnover_chart = _turnover_chart_html(data.get("turnover") or {})
    if has_series:
        intro_html = (
            f'<p class="small">样本：{sample_note}。<b>全篇估值口径统一为 {esc(as_of)} 收盘</b>'
            "：下表“最新收盘”、下图最后一个点、机构目标价空间、现金底线里的市值，"
            f"用的是同一个收盘价。上表为 {since_note}分位；下图为近 "
            f"{config.VALUATION_YEARS} 年周频走势"
            f"（可用历史不足 {config.VALUATION_YEARS} 年时按全部可用历史），PE 为负时断线。"
            + ("本次可计分子项不足，历史分位已作为兜底口径计算 V。</p>"
               if (data.get("valuation_score") or {}).get("method") == "historical_percentile"
               else ("本次可计分子项不足，下方现金底线已作为兜底口径计算 V；历史分位只作参考。</p>"
                     if (data.get("valuation_score") or {}).get("method") == "cash_anchor"
                     else "历史分位内部按 PE/PB/PS 40 + 换手率 10 计分（样本不足的那项不计分）；走势图与下方位置判断只展示，不额外计分。</p>"))
        )
    else:
        reason = "东财历史估值接口没有返回数据"
        gaps = data.get("data_gaps") or []
        if any(x.get("tool") == "RPT_VALUEANALYSIS_DET" for x in gaps):
            reason = "东财历史估值接口取数失败（见上方取数缺口）"
        intro_html = (
            f'<p class="small"><b>无估值序列（无口径日）</b>：{esc(reason)}。'
            "本节的分位表、走势图、估值位置都不显示；"
            "价格按上一交易日收盘或实时价计算，机构目标价空间与现金底线里的市值同源。</p>"
        )
    # 分位表只给数字，读者仍要自己判断「18% 算便宜吗」——这里把它读成一句话。
    # 位置来自表里同一列（同一个 percentile 字段），不再重算，避免出现两套数字。
    position = _valuation_position(metrics, sample)
    verdict = _valuation_verdict(metrics, sample)
    verdict_html = ""
    if position and verdict:
        verdict_html = (f'<p class="small"><b>估值位置</b>：{position}　——　{verdict}</p>')

    price_range_html = _price_range_html(data)

    fc = data.get("forecast") or {}
    frows = []
    for f in fc.get("forecasts") or []:
        frows.append(
            "<tr>"
            f"<td>{esc(f.get('year'))}E</td>"
            f"<td>{n(f.get('revenue_yi'))}</td>"
            f"<td>{n(f.get('net_profit_yi'))}</td>"
            f"<td>{n(f.get('eps'))}</td>"
            f"<td>{pct(f.get('net_profit_yoy'))}</td>"
            f"<td>{n(f.get('pe'))}</td>"
            "</tr>"
        )
    rating = fc.get("rating") or {}
    coverage = fc.get("coverage") or 0
    rating_coverage = fc.get("rating_coverage") or 0
    if frows:
        coverage_note = f"覆盖机构 {coverage} 家" if coverage else "覆盖机构数未披露"
        if coverage and coverage < 3:
            coverage_note += "；低于 3 家，预测参考价值有限"
    elif rating:
        coverage_note = (f"暂无盈利预测；评级记录 {rating.get('records', 0)} 条、"
                         f"覆盖机构 {rating_coverage} 家")
    else:
        coverage_note = "暂无机构覆盖"
    target = fc.get("target_price")
    price = data["meta"].get("price")
    target_note = "无目标价"
    if target:
        upside = ((target / price - 1) * 100) if price else None
        target_note = f"{n(target)} 元" + (f"（较现价 {upside:+.1f}%）" if upside is not None else "")
    rating_note = "暂无评级数据"
    if rating:
        rating_note = (f"买入 {rating.get('buy', 0)} 条、增持 {rating.get('increase', 0)} 条；"
                       f"评级记录 {rating.get('records', 0)} 条（不是机构数）")
    cv = data.get("cash_valuation") or {}

    def _money(value: Any) -> str:
        return "—" if value is None else f"{n(value)} 亿"

    cv_rows = []
    if cv and any(cv.get(k) is not None for k in
                  ("market_cap_yi", "cash_yi", "net_profit_yi")):
        cash_note = f"最新报告期 {cv.get('cash_period')}" if cv.get("cash_period") else ""
        profit_note = f"最近年报 {cv.get('profit_period')}；营业收入 × 净利率近似" if cv.get("profit_period") else "营业收入 × 净利率近似"
        ex_cash_note = "总市值 − 货币资金"
        if cv.get("negative_ex_cash"):
            ex_cash_note += "；市值低于货币资金"
        pe = cv.get("ex_cash_pe")
        if pe is not None:
            pe_text = f"{n(pe)}x"
        elif cv.get("negative_ex_cash"):
            pe_text = "不适用（市值低于货币资金）"
        else:
            pe_text = "不适用"
        cv_rows = [
            ("总市值", _money(cv.get("market_cap_yi")), ""),
            ("货币资金", _money(cv.get("cash_yi")), cash_note),
            ("货币资金/市值", pct(cv.get("cash_ratio_pct")), "现金底仓比例"),
            ("有息负债", _money(cv.get("debt_yi")), "仅展示，不参与计算"),
            ("扣现金市值", _money(cv.get("ex_cash_cap_yi")), ex_cash_note),
            ("最近年报净利润总额", _money(cv.get("net_profit_yi")), profit_note),
            ("扣现金 PE", pe_text, "扣现金市值 ÷ 净利润总额"),
            ("盈利收益率", pct(cv.get("earnings_yield_pct")), "净利润总额 ÷ 总市值"),
        ]
    cv_html = ""
    if cv_rows:
        body = "".join(
            f"<tr><td>{esc(k)}</td><td>{esc(v)}</td><td>{esc(note)}</td></tr>"
            for k, v, note in cv_rows)
        cv_html = (
            "<table><thead><tr><th>指标</th><th>数值</th><th>说明</th></tr></thead>"
            f"<tbody>{body}</tbody></table>"
        )
    else:
        cv_html = f'<p class="small">不适用：{esc(cv.get("reason") or "数据不足")}</p>'

    anchor_rows = []
    for anchor in cv.get("anchors") or []:
        times = anchor.get("cap_times")
        margin_cell = pct(anchor.get("margin_pct"))
        if times is not None and times > 1:
            # 市值高于底线时，百分比会到 −488% 这种量级；同格补几倍更直观
            margin_cell += f'<span class="small">（市值 {times:.1f} 倍）</span>'
        anchor_rows.append(
            "<tr>"
            f"<td>{esc(anchor.get('years'))} 年</td>"
            f"<td>{_money(anchor.get('value_yi'))}</td>"
            f"<td>{n(anchor.get('per_share')) + ' 元' if anchor.get('per_share') is not None else '—'}</td>"
            f"<td>{margin_cell}</td>"
            "</tr>"
        )
    anchor_body = "".join(anchor_rows) or (
        f'<tr><td colspan="4">不适用：{esc(cv.get("reason") or "数据不足")}</td></tr>')
    anchor_html = (
        "<table><thead><tr><th>年限 N</th><th>底线价值</th><th>每股底线</th>"
        f"<th>安全边际</th></tr></thead><tbody>{anchor_body}</tbody></table>"
        '<p class="small">安全边际 =（底线价值 − 总市值）÷ 底线价值：市值高于底线时为负，'
        "分母是底线，所以会小于 −100%；右侧括号是「市值 ÷ 底线」，看差几倍更直观。</p>"
    )

    fb_html = _fundamental_bottom_html(data.get("fundamental_bottom") or {})
    price_state_html = _price_state_html(data)
    flags = data.get("flags") or []
    flags_html = ""
    if flags:
        flags_html = '<div class="flags"><b>预期差提示</b><ul>' + "".join(f"<li>{esc(x)}</li>" for x in flags) + "</ul></div>"
    gaps = data.get("data_gaps") or []
    gaps_html = ""
    if gaps:
        gaps_html = ('<div class="flags"><b>取数缺口</b><ul>' +
                     "".join(f"<li>{esc(x.get('tool'))}：{esc(x.get('error'))}</li>" for x in gaps) +
                     "</ul></div>")

    return f"""
<section>
  <h2>一、估值与机构预期</h2>
  <p class="small">第 1~3 小节进入估值分 V；第 4 节基本面底、第 5 节股价区间
     只展示，不进入 V / 结论。</p>
  {gaps_html}
  <h3 style="font-size:18px;margin:26px 0 10px">1、{esc(config.HISTORY_GROUP_LABEL)}及走势图</h3>
  {intro_html}
  <table>
    <thead><tr><th>指标</th><th>最新收盘</th><th>历史分位</th><th>区间</th><th>样本点数</th></tr></thead>
    <tbody>{''.join(mrows) or '<tr><td colspan="5">暂无历史估值数据</td></tr>'}</tbody>
  </table>
  <p class="small">「最新收盘」显示 — 表示口径日该指标为负或缺失（亏损或无数值）：
     此时不计分位、不进 V 分，也不退回历史最后一个正值。</p>

  {valuation_charts}
  {verdict_html}
  {turnover_chart}

  <h3 style="font-size:18px;margin:26px 0 10px">2、机构对企业未来盈利的预期</h3>
  <p class="small">{esc(coverage_note)}。预测净利与营收单位为亿元；预测不是事实。</p>
  <table>
    <thead><tr><th>年度</th><th>预测营收（亿）</th><th>预测归母（亿）</th><th>预测 EPS</th><th>净利同比</th><th>对应 PE</th></tr></thead>
    <tbody>{''.join(frows) or '<tr><td colspan="6">暂无机构覆盖</td></tr>'}</tbody>
  </table>
  <div class="grid">
    <div class="metric"><div class="k">机构目标价</div><div class="v">{target_note}</div><div class="note">目标价 ≠ 本报告合理价</div></div>
    <div class="metric"><div class="k">评级分布</div><div class="v" style="font-size:14px">{esc(rating_note)}</div><div class="note">评级记录条数不等于覆盖机构数</div></div>
  </div>
  {flags_html}

  <h3 style="font-size:18px;margin:26px 0 10px">3、用现金扣除与底线估值方式对企业进行估值</h3>
  <p class="small">现金底仓直接用货币资金，不扣有息负债；净利润总额取最近年报，
     按“营业收入 × 净利率”近似；年限 N 是情景假设，不是目标价。</p>
  {cv_html}
  <p class="small" style="margin-top:10px">底线价值 = 货币资金 + N × 最近年报净利润总额。
     安全边际 =（底线价值 − 总市值）÷ 底线价值；正数表示市值低于底线。</p>
  {anchor_html}
  {price_state_html}

  {fb_html}
  {price_range_html}
</section>"""


def _weight_text(weights: dict[str, float], labels: dict[str, str]) -> str:
    return "、".join(f"{labels[k]} {w:g}" for k, w in weights.items())


def _v_formula_text() -> str:
    """「PE/PB/PS/换手率 历史分位 50%（PE/PB/PS 40 + 换手率 10） + ...」"""
    weights = config.VALUATION_WEIGHTS
    history_total = (weights.get("historical_percentile", 0)
                     + weights.get("turnover_percentile", 0))
    parts = [f"{config.HISTORY_GROUP_LABEL} {history_total:g}%"
             f"（PE/PB/PS {weights.get('historical_percentile', 0):g} + "
             f"换手率 {weights.get('turnover_percentile', 0):g}）"]
    for k, w in weights.items():
        if k in ("historical_percentile", "turnover_percentile"):
            continue
        parts.append(f"{config.VALUATION_WEIGHT_TEXT[k]} {w:g}%")
    return " + ".join(parts)


def _v_method_text(v: dict[str, Any]) -> str:
    """V 分构成说明：综合口径 / 历史分位 / 现金底线。"""
    method = v.get("method") or "combined"
    if method == "historical_percentile":
        return ("V 分 = 100 − PE/PB/PS 历史分位中位数。可计分项不足两项，"
                "退回公司自身历史估值位置；分位越低，V 越高。")
    if method == "cash_anchor":
        return ("V 分 = 现金底线安全边际的线性映射（−50% → 0 分，+50% → 100 分）。"
                "可计分项不足两项，退回「货币资金 + N × 最近年报净利润」的底线价值；"
                "市值低于底线越多，V 越高。")
    return (f"V 分 = {_v_formula_text()}；缺失项按可用权重归一。"
            "历史分位、机构预期、现金底线三块各按上表权重合成，"
            "可计分项不足两项时才退回单一口径。")


# V 分档 → 徽章配色。措辞跟着 score.py::_grade 的分档走，这里不改阈值。
_V_GRADE_TONE = {
    "明显低估": "cheap", "低估": "cheap",
    "合理": "fair",
    "偏高": "pricey", "明显高估": "pricey",
}


def _part_ratio(part: dict[str, Any]) -> float | None:
    """分项得分 ÷ 权重：找「最便宜/最贵」的那一项，不受权重大小干扰。"""
    try:
        score = float(part.get("score"))
        cap = float(part.get("max") or 0)
    except (TypeError, ValueError):
        return None
    return score / cap if cap > 0 else None


def _valuation_driver(v: dict[str, Any], score: float) -> str:
    """把 V 的分项读成半句依据：只谈便宜/贵在哪一项，不谈企业好坏。"""
    parts = [p for p in (v.get("display_parts") or v.get("parts") or [])
             if isinstance(p, dict) and _part_ratio(p) is not None]
    if not parts:
        return "由历史估值位置、机构预期与现金底线合成"

    def _one(p: dict[str, Any]) -> str:
        label = str(p.get("label") or "—")
        raw = str(p.get("raw") or "").strip()
        return f"{label}，{raw}" if raw else label

    if len(parts) == 1:
        # 兜底口径只有一项（历史分位或现金底线），没有可比的两端
        label = str(parts[0].get("label") or "—")
        raw = str(parts[0].get("raw") or "").strip()
        return f"只有「{label}」参与计分" + (f"（{raw}）" if raw else "")

    cheap = max(parts, key=_part_ratio)
    dear = min(parts, key=_part_ratio)
    if score >= 65:
        return f"最便宜的一项是{_one(cheap)}"
    if score < 50:
        return f"最贵的一项是{_one(dear)}"
    return (f"{cheap.get('label')}偏便宜、{dear.get('label')}偏贵，"
            f"综合落在中段")


def _valuation_conclusion(data: dict[str, Any]) -> dict[str, Any]:
    """第二节的结论：只由估值口径得出，不掺质量分与风险检查。

    2026-12-09 需求方确认：个股页的结论只回答「现在贵不贵」；
    「买不买」由质量 × 估值的决策矩阵另外算（`data["decision"]` 照旧写进
    results.db，供批量列表与看板用，本页不展示）。
    """
    v = data.get("valuation_score") or {}
    vs = v.get("score")
    if v.get("not_applicable"):
        return {"key": "unknown", "label": "金融股不适用估值分",
                "reason": "银行/保险/证券的 FCF、有息负债口径与工商企业不可比，"
                          "本工具不输出 V 分，只展示历史估值位置与机构预期"}
    if vs is None:
        return {"key": "unknown", "label": "数据不足，不下结论",
                "reason": "估值分无法计算：历史分位、机构预期、现金底线均不可用"}
    try:
        score = float(vs)
    except (TypeError, ValueError):
        return {"key": "unknown", "label": "数据不足，不下结论",
                "reason": "估值分取值异常，不下结论"}
    grade = str(v.get("grade") or "").strip()
    if grade in _V_GRADE_TONE:
        label = f"估值{grade}"
    else:
        label = f"估值 {n(score, 1)} 分"
    return {"key": _V_GRADE_TONE.get(grade, "fair"), "label": label,
            "reason": f"V {n(score, 1)} 分（{grade or '未分档'}）："
                      f"{_valuation_driver(v, score)}；只看估值分，不含企业质量"}


def _section_score(data: dict[str, Any]) -> str:
    """V 分 + 估值结论。结论只由估值口径得出，质量分 Q 不在本页出现。"""
    v = data.get("valuation_score") or {}
    conclusion = _valuation_conclusion(data)
    fc = data.get("forecast") or {}
    vs = v.get("score")
    method = v.get("method") or "institution"
    method_label = v.get("method_label") or "机构预期"
    fallback = bool(v.get("fallback"))
    hist = v.get("historical") or {}
    # 旧 report_src（V 为空、历史分位只展示）仍按原样兜底；新结果走 fallback。
    hist_score = (hist.get("score")
                  if vs is None and hist.get("available") else None)
    hist_note = ""
    if hist_score is not None:
        metric_text = "、".join(
            f"{esc(m.get('label'))} {pct(m.get('percentile'))}"
            for m in (hist.get("metrics") or [])
        )
        hist_note = (
            f'  <p class="small"><b>历史分位参考</b>：{metric_text}，'
            f'中位 {pct(hist.get("median_percentile"))} → '
            f'<b>{n(hist_score, 1)} / 100</b>'
            f'（{esc(hist.get("grade"))}，{esc(hist.get("verdict"))}；'
            f'样本 {esc(hist.get("sample_weeks"))} 周）。'
            '只展示，不进入 V 与结论。</p>\n'
        )
    elif fallback and method == "historical_percentile":
        hist_note = ('  <p class="small"><b>口径说明</b>：可计分子项不足两项，'
                     '历史分位已直接用于计算 V。</p>\n')
    vrows = []
    for part in v.get("display_parts") or v.get("parts") or []:
        vrows.append(
            "<tr>"
            f"<td>{esc(part.get('label'))}</td>"
            f"<td>{n(part.get('score'), 1)}</td>"
            f"<td>{n(part.get('max'), 0)}</td>"
            f"<td>{esc(part.get('raw'))}</td>"
            "</tr>"
        )
    if not vrows:
        vrows.append(
            '<tr><td colspan="4">不适用：本工具不对银行/保险/证券输出 V 分</td></tr>'
        )
    coverage = int(fc.get("coverage") or 0)
    card_title = f"估值分 V（{method_label}）" if fallback else "估值分 V"
    extra_note = (f'<div class="note">口径：{esc(method_label)}</div>'
                  if fallback else '')
    formula_note = _v_method_text(v)
    composition_note = ("" if fallback else (
        '  <p class="small"><b>计分构成</b>：历史估值位置 50%'
        '（PE/PB/PS 40 + 换手率 10）；机构预期 30%'
        '（目标价空间 10 / 预测 PE 10 / 未来净利增速 10）；现金底线 20%'
        '（扣现金 PE 10 / 3 年现金底线 10：市值/底线 1x→100、10x→0）。'
        '历史分位要求至少 2 个口径、跨度 ≤45pp、样本 ≥52 周；'
        '换手率要求自身周频样本 ≥52 周、当前取 20 日均值；'
        '机构预期要求「增速可算 + 目标价或预测 PE 至少一个」。'
        '任一项缺失时按剩余可计分权重归一，不把缺失项当 0 分。</p>\n'))
    return f"""
<section>
  <h2>二、估值分与结论</h2>
  <div class="grid">
    <div class="metric"><div class="k">{card_title}</div><div class="v" data-metric="v">{n(vs, 1)}</div><div class="note">{esc(v.get('grade'))}</div>
      {extra_note}
      {_bar(vs, _score_class(vs))}</div>
    <div class="metric"><div class="k">估值结论</div><div class="v" data-metric="conclusion" style="font-size:19px">{esc(conclusion.get('label'))}</div>
      <div class="note">{esc(conclusion.get('reason'))}</div></div>
  </div>
  <h3>估值分构成（{esc(method_label)}）</h3>
  <p class="small">{formula_note}</p>
  {f'<p class="small">{esc(v.get("fallback_reason"))}</p>' if fallback else ''}
{composition_note}  <table><thead><tr><th>维度</th><th>得分 / 100</th><th>权重</th><th>原始值</th></tr></thead><tbody>{''.join(vrows)}</tbody></table>
{hist_note}
  <p class="small">数据完整度：机构覆盖 {coverage} 家；机构预期占 V 的 30%，
     覆盖不足时按剩余可计分权重归一。</p>
</section>"""


def render_html(data: dict[str, Any]) -> str:
    meta = data["meta"]
    conclusion = _valuation_conclusion(data)
    key = conclusion.get("key", "unknown")
    price = meta.get("price")
    price_text = f"¥ {n(price)}" if price is not None else "价格未取得"
    title = f"{meta.get('name')}（{meta.get('code')}）估值与机构预期"
    price_date = meta.get("price_date")
    asof_text = (f"估值口径 {price_date} 收盘" if price_date
                 else "无估值序列（无口径日）")
    content = f"""
<div class="hero">
  <h1>{esc(meta.get('name'))} <span style="font-size:15px;opacity:.75">{esc(meta.get('code'))}</span>
    <span class="badge {esc(key)}" title="只按估值口径判定，不含企业质量">{esc(conclusion.get('label'))}</span></h1>
  <div class="sub">{esc(meta.get('industry'))} · 估值与机构预期 · 只做定量判断</div>
  <div class="price">{price_text}<span style="font-size:13px;font-weight:400;opacity:.8;margin-left:10px">市值 {n(meta.get('market_cap_yi'))} 亿元 · {esc(meta.get('price_basis') or '实时价')}</span></div>
  <div class="meta">{esc(asof_text)} · 数据快照 {esc(meta.get('quote_date') or '—')} · 最新报告期 {esc(meta.get('latest_date') or '—')}</div>
</div>
{_section_valuation(data)}
{_section_score(data)}
"""
    template = _template_text()
    sources = ("腾讯自选股 WeStock：data_profile / data_quote / data_finance / data_consensus / data_rating；"
               "东方财富：RPT_VALUEANALYSIS_DET 历史估值、RPT_F10_FINANCE_GCASHFLOW 资本支出。")
    method = (f"估值分 V：{_weight_text(config.VALUATION_WEIGHTS, config.VALUATION_WEIGHT_TEXT)}；"
              "报告结论只回答「现在贵不贵」，全部由估值口径得出——"
              "历史分位、机构预期、现金底线三块按上表权重合成，不掺企业质量与风险检查；"
              "可计分子项不足两项时，历史分位优先、现金底线兜底计算 V。"
              "权重与阈值见 config.py。")
    limits = ("机构覆盖不足时，机构预期部分按剩余可计分权重归一，不把缺失项当 0 分；"
              "金融股与强周期股不适合直接套用 FCF。现金扣除不扣有息负债，"
              "净利润总额为营业收入×净利率的近似值；扣现金 PE 与 3 年现金底线合计占 V 的 20%。")
    if (data.get("fundamental_bottom") or {}).get("available"):
        method += "「4、企业的基本面底」为纯展示观察，不进入 V/结论。"
        limits += (" 基本面底只用单季 _Q / TTM 口径并与上年同季比较，累计 ROE 不跨季直比；"
                   f"季度序列不足 {config.FB_MIN_QUARTERS} 期、单季扣非缺失的期标数据不足，"
                   "金融股口径不适用；它只是边际证据，不等于「基本面见底」。")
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
