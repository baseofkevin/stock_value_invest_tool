"""涨因拆解图：八条泳道、共用时间轴的连续曲线（Chart.js 4 + canvas）。

## 为什么是八条、为什么每条独立取刻度

要看的不是"股价涨了多少"，而是"涨的时候，生意、利润、现金、倍数各自在干什么"。
于是把三个基本面量、三个倍数、一个基准排成八条泳道，共用一条时间轴：

    沪深300 / 股价                     —— 市场与价格
    营业收入 / 扣非净利润 / 经营现金流净额（TTM，亿元）
    PE / PB / PS                       —— 同一件事的三个角度

八条里既有金额（千差万别）又有倍数（跨数量级），**共用一根纵轴是不可能的**，
所以每条泳道各自一个 canvas、各自一套刻度、都不标纵轴数字：读的是"形状与拐点"，
不是绝对值；绝对值看右端标签与下面的表。脚注写明这一点，避免被当定量图引用。

倍数取对数轴：2018 年 12 倍到 2026 年 300 倍，线性轴会把前六年压成一条直线。
金额取线性并**强制包含 0**：扣非会转负，对数轴画不出来，而"业绩掉到 0 以下"
恰恰是最该看见的一段。

缺值与失效段（PE≤0、扣非缺失）传 `null` 并关掉 `spanGaps`：**断开、不插值**。
连起来会凭空造出"业绩平滑下滑"的假象。

## Chart.js 从哪来

**用看板里已有的那一份**（`web/static/chart.umd.min.js`，看板 `base.html` 已在加载），
不引 CDN、不加版本：同一份库只有一个来源，升级时不会出现"看板是新版、报告是旧版"。

报告是独立文档（`/stock/<code>/report/cycle` 原样返回，不套 `base.html`），所以这里
自己带一个 `<script src="/static/chart.umd.min.js">`。两种打不开的情况各有退路：

* 报告被存成文件、直接双击打开（`file://`，`/static` 不存在）→ 自动换 CDN；
* 完全离线 → 原位显示"图需联网，数据见下表"，表格与结论照常可读。

## 分层的边界

本模块只做"把 payload 画成字符串"：输入 `rise.build()` 的返回，输出 HTML 片段。
不取数、不算指标（`ARCHITECTURE.md` 判断树：画 → 模块的报告层）。
"""

from __future__ import annotations

import json

from html import escape as _escape

#: 泳道定义：(字段, 名称, 单位, 颜色, 刻度 0=线性 1=线性含零 2=对数)
LANES = (
    ("idx", "沪深300", "点", "#8792a2", 0),
    ("px", "股价", "元", "#1f2933", 0),
    ("rev", "营业收入", "亿元", "#2f6152", 1),
    ("ded", "扣非净利润", "亿元", "#b3261e", 1),
    ("cf", "经营现金流净额", "亿元", "#2c6fbb", 1),
    ("pe", "PE", "倍", "#9a6700", 2),
    ("pb", "PB", "倍", "#6b4fa0", 2),
    ("ps", "PS", "倍", "#0f7b8a", 2),
)

#: 看板里已有的那一份（Flask 的 static 目录），同源、断网可用
LOCAL_JS = "/static/chart.umd.min.js"
#: 报告被另存为文件时的退路
CDN_JS = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"


def esc(value):
    """HTML 转义；None → 空串。"""
    return "" if value is None else _escape(str(value), quote=True)


#: 基本面三列的稀疏化：这些量两个披露日之间是常数，逐周铺成数组会画成"阶梯"，
#: 只在换期那一周落点、由 spanGaps 连直线，才是读者要的"连续曲线"。
SPARSE = ("rev", "ded", "cf")


def _lane_values(series, key, kind):
    """取一列数值；亿元在这里换算一次，对数轴上的非正值变 None（断开）。

    基本面三列**只在换期落点**（稀疏），其余为 None 交给 `spanGaps` 连直线；
    头尾各补一个点，曲线才不会在两端凭空断掉。
    """
    out = []
    previous = object()
    for i, row in enumerate(series):
        value = row.get(key)
        if value is None:
            out.append(None)
            continue
        if key in ("rev", "ded", "cf"):
            value = value / 1e8
        if kind == 2 and value <= 0:
            out.append(None)
            continue
        value = round(value, 4)
        if key in SPARSE and value == previous and i != len(series) - 1:
            out.append(None)
        else:
            out.append(value)
        previous = value
    return out


def _bounds(values, kind):
    clean = [v for v in values if v is not None]
    if not clean:
        return None, None
    if kind == 2:
        low, high = min(clean), max(clean)
        if high <= 0:
            return None, None
        return round(low * 0.82, 4), round(high * 1.18, 4)
    low, high = min(clean), max(clean)
    if kind == 1 and low < 0:
        high = max(high, 0.0)      # 只有真的转负了才把 0 拉进来；一直为正就别浪费高度
    span = high - low or (abs(high) or 1.0)
    return round(low - span * 0.10, 4), round(high + span * 0.10, 4)


def _last(series, key, kind):
    """右端标签用**最后一期的真实值**：对数轴上末期≤0（亏损）时给 None → "—"。

    原来取"最后一个非空点"，会让 PE 在亏损期显示成几年前的旧值（曲线停在
    2021 年、标签却写 145.0），是最容易被误读的一处。
    """
    if not series:
        return None
    raw = series[-1].get(key)
    if raw is None:
        return None
    if kind == 2 and raw <= 0:
        return None
    if key in SPARSE:
        return round(raw / 1e8, 4)
    return round(raw, 4)


def _fmt(value, unit):
    if value is None:
        return "—"
    if unit == "点":
        return f"{value:,.0f}"
    if unit == "亿元":
        return f"{value:.1f}"
    return f"{value:.1f}" if abs(value) >= 10 else f"{value:.2f}"


def _data(payload):
    """payload → 前端扁平数据（labels / lanes / peaks / years）。"""
    series = payload.get("series") or []
    meta = payload.get("meta") or {}
    labels = [row["d"] for row in series]
    index_of = {row["d"]: i for i, row in enumerate(series)}

    lanes = []
    for key, label, unit, color, kind in LANES:
        values = _lane_values(series, key, kind)
        low, high = _bounds(values, kind)
        lanes.append({
            "key": key, "label": label, "unit": unit, "color": color,
            "log": kind == 2, "min": low, "max": high,
            "last": _last(series, key, kind), "data": values,
        })

    peaks = []
    for item in payload.get("peaks") or []:
        at = index_of.get(item["peak"])
        if at is None:
            continue
        peaks.append({"i": at, "d": item["peak"], "px": series[at].get("px")})

    # 灰点：局部最高但没进归因表（边界 / 门槛 / 合并 / 超上限）。
    # 只画点、不画竖线——竖线是"做过拆解的段"，两者不能混。
    unmarked = []
    for item in payload.get("unmarked") or []:
        at = index_of.get(item.get("d"))
        if at is None or not item.get("px"):
            continue
        unmarked.append({"i": at, "d": item["d"], "px": item["px"],
                         "why": item.get("why") or ""})

    years = [""] * len(labels)
    seen = set()
    for i, day in enumerate(labels):
        year = day[:4]
        if year not in seen:
            seen.add(year)
            years[i] = year

    start = (meta.get("start") or (labels[0] if labels else ""))[:7]
    end = (meta.get("end") or (labels[-1] if labels else ""))[:7]
    return {"labels": labels, "lanes": lanes, "peaks": peaks, "unmarked": unmarked,
            "years": years, "weeks": meta.get("weeks") or len(labels),
            "start": start, "end": end}


def build_html(payload, name, code):
    """返回「八泳道 canvas + 右端数值」的 HTML 片段。数据不足时返回空串。"""
    if len(payload.get("series") or []) < 12:
        return ""

    data = _data(payload)
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")

    rows = []
    total = len(data["lanes"])
    for pos, lane in enumerate(data["lanes"]):
        empty = not any(v is not None for v in lane["data"])
        plot = ('<div class="rl-plot rl-none">库内无此序列</div>' if empty
                else '<div class="rl-plot"><canvas></canvas></div>')
        rows.append(
            '<div class="rl%s">' % (" last" if pos == total - 1 else "") +
            f'<div class="rl-name" style="color:{lane["color"]}">{esc(lane["label"])}'
            f'<em>{esc(lane["unit"])}</em></div>'
            + plot +
            f'<div class="rl-last" style="color:{lane["color"]}">'
            f'{esc(_fmt(lane["last"], lane["unit"]))}</div>'
            "</div>"
        )

    note = (f'{esc(data["start"])} 至 {esc(data["end"])}　|　周频 {data["weeks"]} 周　|　'
            "竖虚线 = 已拆解的历史大顶　|　灰点 = 局部最高但未拆解（悬停看原因）"
            "　|　空白 = 净利为负或未披露　|　PE/PB/PS 对数轴")

    return (
        '<div class="rise8">'
        f'<div class="rise8-head"><b>{esc(name)} {esc(code)}</b>'
        "<span>每条泳道独立刻度 · 纵轴不标刻度</span></div>"
        f'{"".join(rows)}'
        f'<div class="rise8-foot">{note}</div>'
        '<div class="rise8-fail" hidden>图需联网加载 Chart.js；本节表格与结论不受影响。</div>'
        "</div>"
        f'<script type="application/json" class="rise8-data">{blob}</script>'
        f'<script src="{LOCAL_JS}"></script>'
        f"<script>{_BOOT}</script>"
        "<script>if(!window.Chart){(function(){var s=document.createElement('script');"
        f"s.src='{CDN_JS}';s.onload=function(){{window.__rise8boot();}};"
        "s.onerror=function(){document.querySelectorAll('.rise8-fail')"
        ".forEach(function(n){n.hidden=false;});};document.head.appendChild(s);})();}"
        "else{window.__rise8boot();}</script>"
    )


#: 前端初始化。写法约束：报告可能被 iframe 内嵌或打印，所以不用 ES module、
#: 不污染全局（只挂一个 `__rise8boot`）、可重入（一页多图时按 `.rise8` 逐个初始化）。
_BOOT = r"""
window.__rise8boot = function(){
  if (!window.Chart) return;
  var CH = window.Chart;
  CH.defaults.font.family = '-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC","Microsoft YaHei",sans-serif';
  CH.defaults.font.size = 10;
  CH.defaults.color = '#66727f';

  function fmt(v, unit){
    if (v === null || v === undefined) return '—';
    if (unit === '点') return Math.round(v).toLocaleString('en-US');
    if (unit === '亿元') return v.toFixed(1);
    return Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2);
  }

  var axis = {
    id: 'riseAxis',
    beforeDatasetsDraw: function(c){
      var D = c.canvas.__rise, cfg = c.canvas.__cfg;
      if (!D || !cfg) return;
      var x = c.scales.x, y = c.scales.y, a = c.chartArea, ctx = c.ctx;
      ctx.save();
      ctx.strokeStyle = 'rgba(120,135,150,.20)'; ctx.lineWidth = 1;
      D.years.forEach(function(v, i){
        if (!v) return;
        var px = x.getPixelForValue(i);
        if (!isFinite(px) || px < a.left - 1 || px > a.right + 1) return;
        ctx.beginPath(); ctx.moveTo(px, a.top); ctx.lineTo(px, a.bottom); ctx.stroke();
      });
      if (cfg.zero !== null) {
        var zy = y.getPixelForValue(0);
        if (isFinite(zy) && zy > a.top && zy < a.bottom) {
          ctx.strokeStyle = 'rgba(102,114,127,.45)'; ctx.setLineDash([2,3]);
          ctx.beginPath(); ctx.moveTo(a.left, zy); ctx.lineTo(a.right, zy); ctx.stroke();
        }
      }
      ctx.strokeStyle = 'rgba(107,79,160,.45)'; ctx.setLineDash([3,4]);
      D.peaks.forEach(function(p){
        var px = x.getPixelForValue(p.i);
        if (!isFinite(px)) return;
        ctx.beginPath(); ctx.moveTo(px, a.top); ctx.lineTo(px, a.bottom); ctx.stroke();
      });
      if (cfg.top) {
        ctx.setLineDash([]);
        ctx.fillStyle = 'rgba(107,79,160,.9)';
        ctx.font = '9.5px ' + CH.defaults.font.family;
        ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
        D.peaks.forEach(function(p){
          var px = x.getPixelForValue(p.i);
          if (!isFinite(px)) return;
          ctx.fillText(p.d.slice(2, 7).replace('-', '/'), px, a.top - 3);
        });
      }
      ctx.restore();
    }
  };

  function laneChart(canvas, lane, D, cfg){
    var markers = D.labels.map(function(){ return null; });
    if (lane.key === 'px') {
      D.peaks.forEach(function(p){ if (p.px) markers[p.i] = p.px; });
    }
    var datasets = [{
      data: lane.data, borderColor: lane.color, backgroundColor: lane.color,
      borderWidth: 1.7, pointRadius: 0, pointHoverRadius: 3.5,
      tension: 0, fill: false, borderJoinStyle: 'round', borderCapStyle: 'round',
      spanGaps: lane.key === 'rev' || lane.key === 'ded' || lane.key === 'cf'
    }];
    if (lane.key === 'px') {
      datasets.push({
        data: markers, showLine: false, pointRadius: 4, pointHoverRadius: 5,
        pointBackgroundColor: '#fff', pointBorderColor: '#1f2933', pointBorderWidth: 1.6
      });
      var grays = D.labels.map(function(){ return null; });
      D.unmarked.forEach(function(p){ if (p.px) grays[p.i] = p.px; });
      datasets.push({
        data: grays, showLine: false, pointRadius: 3.4, pointHoverRadius: 5,
        pointBackgroundColor: '#b4b2a9', pointBorderColor: '#888780',
        pointBorderWidth: 1, unmarked: true
      });
    }
    canvas.__rise = D;
    canvas.__cfg = cfg;
    return new CH(canvas, {
      type: 'line', data: { labels: D.labels, datasets: datasets },
      options: {
        animation: false, responsive: true, maintainAspectRatio: false,
        layout: { padding: { top: cfg.top ? 16 : 4, bottom: 0, left: 0, right: 0 } },
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            displayColors: false, padding: 8, cornerRadius: 6,
            filter: function(item){
              return item.parsed.y !== null && item.parsed.y !== undefined;
            },
            callbacks: {
              title: function(items){ return items.length ? D.labels[items[0].dataIndex] : ''; },
              label: function(item){
                if (item.dataset && item.dataset.unmarked) {
                  var hit = null;
                  for (var k = 0; k < D.unmarked.length; k++) {
                    if (D.unmarked[k].i === item.dataIndex) { hit = D.unmarked[k]; break; }
                  }
                  return hit ? ('局部最高，未拆解：' + hit.why) : '局部最高，未拆解';
                }
                var unit = lane.unit === '倍' ? ' 倍' : lane.unit === '亿元' ? ' 亿元' : ' ' + lane.unit;
                return lane.label + ' ' + fmt(item.parsed.y, lane.unit) + unit;
              }
            }
          }
        },
        scales: {
          x: {
            type: 'category', grid: { display: false }, border: { display: false },
            ticks: cfg.showX ? { autoSkip: false, maxRotation: 0, font: { size: 10 },
                                callback: function(v, i){ return D.years[i] || ''; } }
                             : { display: false }
          },
          y: {
            type: lane.log ? 'logarithmic' : 'linear',
            display: false,
            min: lane.min === null ? undefined : lane.min,
            max: lane.max === null ? undefined : lane.max,
            grace: 0
          }
        }
      },
      plugins: [axis]
    });
  }

  document.querySelectorAll('.rise8').forEach(function(root){
    if (root.__done) return;
    var block = root.nextElementSibling;
    while (block && !(block.classList && block.classList.contains('rise8-data'))) {
      block = block.nextElementSibling;
    }
    if (!block) return;
    var D;
    try { D = JSON.parse(block.textContent); } catch (e) { return; }
    var lanes = root.querySelectorAll('.rl');
    function has(i){
      return D.lanes[i] && D.lanes[i].data.some(function(v){ return v !== null; });
    }
    var first = -1, last = -1;
    D.lanes.forEach(function(_, i){ if (has(i)) { if (first < 0) first = i; last = i; } });
    lanes.forEach(function(host, i){
      if (!has(i)) return;
      laneChart(host.querySelector('canvas'), D.lanes[i], D, {
        top: i === first, showX: i === last,
        zero: (D.lanes[i].min !== null && D.lanes[i].min < 0 && D.lanes[i].max > 0) ? true : null
      });
    });
    root.__done = true;
  });
};
"""
