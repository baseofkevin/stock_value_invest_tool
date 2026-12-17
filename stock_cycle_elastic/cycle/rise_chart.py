"""涨因拆解图：十条泳道、共用时间轴的连续曲线（Chart.js 4 + canvas）。

## 为什么是十条、为什么每条独立取刻度

要看的不是"股价涨了多少"，而是"涨的时候，生意、利润、现金、倍数各自在干什么"。
于是把三个基本面量、三个倍数、一个基准排成八条泳道，共用一条时间轴；
图上再加两条只做解释、不进归因的泳道：毛利率TTM 与 基本每股收益TTM：

    沪深300 / 股价                     —— 市场与价格
    营业收入 / 毛利率 / 扣非净利润 / 经营现金流净额 / 基本每股收益（TTM）
    PE / PB / PS                       —— 同一件事的三个角度

十条里既有金额、比率（毛利率）又有倍数（跨数量级），**共用一根纵轴是不可能的**，
所以每条泳道各自一个 canvas、各自一套刻度。每条泳道标 **最多 3 个参考刻度**，
但读图仍以"形状与拐点"为主；精确绝对值看右端标签与下面的表。脚注写明这一点，
避免被当定量图引用。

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
    ("gm", "毛利率", "%", "#6a8f2f", 1),
    ("ded", "扣非净利润", "亿元", "#b3261e", 1),
    ("cf", "经营现金流净额", "亿元", "#2c6fbb", 1),
    ("eps", "基本每股收益", "元", "#c05a2a", 1),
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


def _rgba(color, alpha):
    """`#1f2933` → `rgba(31,41,51,.08)`；泳道底色用，颜色是模块内常量。"""
    h = str(color).lstrip("#")
    if len(h) == 3:
        h = "".join(c + c for c in h)
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


#: 基本面列的稀疏化：这些量两个披露日之间是常数，逐周铺成数组会画成"阶梯"，
#: 只在换期那一周落点、由 spanGaps 连直线，才是读者要的"连续曲线"。
SPARSE = ("rev", "ded", "cf", "gm", "eps")
#: 金额列：payload 里是元，画图时换算成亿元。
FLOWS = ("rev", "ded", "cf")


def _scaled(key, value):
    """把 payload 原始值换成本泳道显示单位（亿元 / % / 元）。"""
    if key in FLOWS:
        return value / 1e8
    if key == "gm":
        return value * 100.0
    return value


def _lane_values(series, key, kind):
    """取一列数值；显示单位在这里换算一次，对数轴上的非正值变 None（断开）。

    基本面各列**只在换期落点**（稀疏），其余为 None 交给 `spanGaps` 连直线；
    头尾各补一个点，曲线才不会在两端凭空断掉。
    """
    out = []
    previous = object()
    for i, row in enumerate(series):
        value = row.get(key)
        if value is None:
            out.append(None)
            continue
        value = _scaled(key, value)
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


#: 稳健分位：线性取 p1~p99，对数取 p2~p98。样本太少时退回 min/max。
#: 极值不丢——超出这个范围的周末会在泳道边缘标一个小菱形，悬停给真值。
#: 不用 p5/p95：对数泳道会标出近 10% 的点，菱形太密，反而看不清主线。
ROBUST_Q = {1: (0.01, 0.99), 2: (0.02, 0.98)}
#: 少于这么多**非空点**时，分位没有统计意义，直接用 min/max。
ROBUST_MIN_N = 20


def _quantile(clean, q):
    """已排序列表的线性插值分位（numpy 默认口径，不引 numpy）。"""
    pos = (len(clean) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(clean) - 1)
    return clean[lo] + (clean[hi] - clean[lo]) * (pos - lo)


def _bounds(values, kind):
    """返回 `(显示下限, 显示上限, 极值列表)`。

    原始 min/max 会让一个 385 倍的 PE、一笔 -16 亿的现金流把其余几年的波动
    压成一条直线。这里先按稳健分位裁出"主体区间"，再留 8%~12% 边距；
    超出主体区间的点不静默丢掉，放进 `outliers` 由前端画边缘标记。
    """
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None, None, []
    if kind == 2 and clean[-1] <= 0:
        return None, None, []

    if len(clean) < ROBUST_MIN_N:
        cut_low, cut_high = clean[0], clean[-1]
    else:
        q_low, q_high = ROBUST_Q[2 if kind == 2 else 1]
        cut_low, cut_high = _quantile(clean, q_low), _quantile(clean, q_high)

    # 含零轴：只有真的转负了才把 0 拉进来，一直为正就别浪费高度。
    if kind == 1 and clean[0] < 0:
        cut_low = min(cut_low, 0.0)
        cut_high = max(cut_high, 0.0)

    span = cut_high - cut_low
    if span <= 0:
        span = abs(cut_high) or 1.0

    if kind == 2:
        low = max(1e-9, cut_low * 0.88)
        high = cut_high * 1.12
    else:
        low = cut_low - span * 0.08
        high = cut_high + span * 0.08

    # 连续超出范围的周只标**这一段最极端的那个点**：否则 PB 早期一连十几周
    # 都在上边缘，会排出一串菱形，把主线遮住。分开的几段各标一个。
    outliers = []
    i = 0
    while i < len(values):
        value = values[i]
        if value is None:
            i += 1
            continue
        if value > cut_high:
            j = i
            best = i
            while j < len(values) and values[j] is not None and values[j] > cut_high:
                if values[j] > values[best]:
                    best = j
                j += 1
            outliers.append({"i": best, "v": values[best], "edge": "high"})
            i = j
        elif value < cut_low:
            j = i
            best = i
            while j < len(values) and values[j] is not None and values[j] < cut_low:
                if values[j] < values[best]:
                    best = j
                j += 1
            outliers.append({"i": best, "v": values[best], "edge": "low"})
            i = j
        else:
            i += 1
    return round(low, 4), round(high, 4), outliers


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
        return round(_scaled(key, raw), 4)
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
        low, high, outliers = _bounds(values, kind)
        lanes.append({
            "key": key, "label": label, "unit": unit, "color": color,
            "log": kind == 2, "min": low, "max": high,
            "last": _last(series, key, kind), "data": values,
            "outliers": outliers, "sparse": key in SPARSE,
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
    """返回「十泳道 canvas + 右端数值」的 HTML 片段。数据不足时返回空串。"""
    if len(payload.get("series") or []) < 12:
        return ""

    data = _data(payload)
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")

    rows = []
    total = len(data["lanes"])
    for pos, lane in enumerate(data["lanes"]):
        empty = not any(v is not None for v in lane["data"])
        missing = ("无营业成本，毛利率不适用" if lane["key"] == "gm"
                   else "库内无此序列")
        plot = (f'<div class="rl-plot rl-none">{missing}</div>' if empty
                else '<div class="rl-plot"><canvas></canvas></div>')
        tint = _rgba(lane["color"], 0.08)
        rows.append(
            '<div class="rl%s" style="background:%s;box-shadow:inset 3px 0 0 %s">'
            % (" last" if pos == total - 1 else "", tint, lane["color"]) +
            f'<div class="rl-name" style="color:{lane["color"]}">{esc(lane["label"])}'
            f'<em>{esc(lane["unit"])}</em></div>'
            + plot +
            f'<div class="rl-last" style="color:{lane["color"]}">'
            f'{esc(_fmt(lane["last"], lane["unit"]))}</div>'
            "</div>"
        )

    note = (f'{esc(data["start"])} 至 {esc(data["end"])}　|　周频 {data["weeks"]} 周　|　'
            "竖虚线 = 已拆解的历史大顶　|　灰点 = 局部最高但未拆解（悬停看原因）"
            "　|　菱形 = 超出稳健显示范围的极值（悬停看真值）"
            "　|　空白 = 净利为负、未披露或口径不适用　|　PE/PB/PS 对数轴")

    return (
        '<div class="rise8">'
        f'<div class="rise8-head"><b>{esc(name)} {esc(code)}</b>'
        "<span>每条泳道独立刻度 · 纵轴标最多 3 个参考刻度</span></div>"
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

  function rgba(hex, alpha){
    var h = String(hex || '').replace('#', '');
    if (h.length === 3) h = h.split('').map(function(c){ return c + c; }).join('');
    var n = parseInt(h, 16);
    if (!isFinite(n)) return 'rgba(120,135,150,' + alpha + ')';
    return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + alpha + ')';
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
      data: lane.data, borderColor: lane.color,
      backgroundColor: function(ctx){
        var chart = ctx.chart, area = chart.chartArea;
        if (!area) return rgba(lane.color, .06);
        var grad = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
        grad.addColorStop(0, rgba(lane.color, .16));
        grad.addColorStop(1, rgba(lane.color, .015));
        return grad;
      },
      borderWidth: 2.0, pointRadius: 0, pointHoverRadius: 4,
      tension: 0, fill: lane.log ? 'start' : 'origin',
      borderJoinStyle: 'round', borderCapStyle: 'round',
      // 稀疏列（营收/扣非/现金流/毛利率/EPS）只在换期落点；参数在 Python 侧
      // SPARSE 里一份，这里按 lane.sparse 跨过中间的 null，连成连续线。
      spanGaps: lane.sparse
    }];
    // 末点圆点：曲线结束的位置要一眼能找到
    if (lane.last !== null) {
      var endData = D.labels.map(function(){ return null; });
      for (var e = lane.data.length - 1; e >= 0; e--) {
        if (lane.data[e] !== null) { endData[e] = lane.data[e]; break; }
      }
      datasets.push({
        data: endData, showLine: false, pointRadius: 3.2, pointHoverRadius: 4.5,
        pointBackgroundColor: lane.color, pointBorderColor: '#fff',
        pointBorderWidth: 1.2, endDot: true
      });
    }
    // 稳健区间外的极值：不静默裁掉，贴在泳道边缘画菱形，悬停给真值。
    if (lane.outliers && lane.outliers.length) {
      var outlierData = D.labels.map(function(){ return null; });
      lane.outliers.forEach(function(p){
        // 真值仍在显示区间内就画在真值上；只有真的越界才贴边，别把 10.6 亿
        // 的营收低点画到 -1 亿的底边。
        outlierData[p.i] = p.edge === 'low'
          ? Math.max(p.v, lane.min) : Math.min(p.v, lane.max);
      });
      datasets.push({
        data: outlierData, showLine: false, pointRadius: 4, pointHoverRadius: 5,
        pointStyle: 'rectRot', pointBackgroundColor: lane.color,
        pointBorderColor: '#fff', pointBorderWidth: 1.2, outlier: true, clip: false
      });
    }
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
                if (item.dataset && item.dataset.outlier) {
                  var hit = null;
                  for (var k = 0; k < lane.outliers.length; k++) {
                    if (lane.outliers[k].i === item.dataIndex) { hit = lane.outliers[k]; break; }
                  }
                  var ou = lane.unit === '倍' ? ' 倍' : lane.unit === '亿元' ? ' 亿元' : ' ' + lane.unit;
                  return lane.label + ' ' + fmt(hit ? hit.v : item.parsed.y, lane.unit)
                    + ou + '（极值，超出显示范围）';
                }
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
            display: true,
            position: 'left',
            min: lane.min === null ? undefined : lane.min,
            max: lane.max === null ? undefined : lane.max,
            grace: 0,
            border: { display: false },
            grid: { display: true, color: 'rgba(120,135,150,.10)', drawTicks: false },
            ticks: {
              display: true, maxTicksLimit: 3, autoSkip: true,
              color: '#8a96a3', padding: 2,
              font: { size: 9 },
              callback: function(v){ return fmt(v, lane.unit); }
            }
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
