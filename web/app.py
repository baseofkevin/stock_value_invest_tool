"""Flask 应用：把 results.db 渲染成看板。

为什么是服务端渲染（不是前后端分离）
------------------------------------
数据量是"几十只票"，一次查询 2ms。为了这点数据引一个前端框架、
再写一套 fetch/loading/empty 状态，除了把 `db.py` 的 SQL 搬到浏览器端，
什么也没换来。Jinja 直接吐 HTML，Chart.js 只负责画那几张图。

页面分工
--------
    /            首页：批次表 + A股大势（原来的「概览」页已删）
    /batches     旧首页地址，302 到 `/`（兼容旧书签）
    /select      选股：名单 + 行业分布 + 市值分布（名称可点进个股页）
    /exclude     排除 / 恢复一只票（选股页名称后的勾选框走这里；**唯一写库的入口**）
    /cycle       周期：三个判断的分布 + 毛利率波动 × 弹性散点
    /quality     质量：Q × V 散点（结论用颜色区分）+ 结论分布
    /review      评估：硬门槛（只做标识）+ 赔率分（排序），标出「可以开始研究」的票
    /extreme       冷热极点：**results.db** 的全市场价格/估值（按日横截面 + 每日摘要）
    /dataflow    本项目代码执行流程：仓库根目录的 dataflow.html（数据流转与筛选条件
                 全景图，自包含 HTML）原样吐出，同样只补一个返回浮标
    /stock/<code> 个股：三个工具结论并排 + 报告标签（**只摆最近一份**，取 `run.id` 最大的那条）
                 `?focus=quality|valuation|cycle` 决定打开时停在哪一份报告（从哪个工具页点进来的）
    /stock/<code>/report/<tool>
                 单股报告：**每次请求用当前代码重画**（`payload.report_src` → 工具自己的
                 渲染器，子进程隔离同名 config）；旧行退回 `payload.report_html` 快照

两种"时间"要分开看
------------------
* **批次**（`run.target_date`）= 那个周五。各工具同一天的结果是一批，
  页面上永远整批看，不把周三单跑的一只票掺进周五的统计。
* **运行**（`run.started_at`）= 实际跑的时刻。同一只票可能被跑过很多次，
  个股页**只取 `run.id` 最大的那一次**（周三单只重算过，就不该再显示周五那批的旧数）。
  早期有一版把历次记录按时间排成一张表，2026-11-15 去掉了：一只票几十条，
  看完仍然不知道该信哪条，不如只摆最新那份。

工具页都接受两个参数：`?date=YYYY-MM-DD` 看指定批次，`?run=<id>` 看那一次运行；
不给就停在最新批次。页面之间靠股票代码串联，没有登录；**写操作只有人工内容**
——`/exclude`（排除名单）、`/growth/note`（读财报笔记）、`/growth/note/image`
（笔记里的截图）、`/batch/note`（每批的行业重点）、`/researched`（已研究标记），
都写进 `results.db` 自己的表，随时能改、能清空。
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from flask import (Flask, Response, abort, current_app, g, jsonify,
                   redirect, render_template, request, url_for)

from . import db, report as report_lib, review, tips
from stock_review_assess import config as review_config
# 评估页的外部输入（财务派生 / 垄断性标注）由评估包自己的取数层负责，
# `web` 只把 symbols 递过去——取数逻辑不能住在展示层（见 ARCHITECTURE.md §2）。
from stock_review_assess import load as review_load
# 合同负债 → 订单方向：判定与措辞只有一份，`/cycle` 的位置限定语和 `/review`
# 的「提示」列共用，免得同一只票在两页各说一套（见 stock_review_assess/demand.py）
from stock_review_assess import demand as review_demand
# 周期页三张指标图的解读同理：阈值取 cycle 工具的 config（该文件只依赖 os，
# 可以在 web 进程里直接加载），算式用 cycle.readings 的纯函数
from stock_cycle_elastic.config import (GM_STD_CYCLE, POSITION_MIN_SAMPLES,
                                        POSITION_WINDOW_QUARTERS)
from stock_cycle_elastic.cycle import readings as _cycle_readings
# 量能曲线（周/日两条序列 + 三条档位线）是 trend 的派生结果，看板只负责画：
# 口径必须与 rules 判定一致，所以算法只存在 `series.py` 一处（见 ARCHITECTURE.md §2）。
from stock_market_trend import series as trend_series
# 超级成长的市值阈值属于那个包：看板不重写一遍判定口径。
from stock_super_growth import config as growth_config
# 笔记附图的上限（单张大小 / 每条张数）也只有一处口径，在模块的 store.py 里；
# 路由、抽屉模板（data-max）和 JS 都读同一组常量，不各写一个数字。
from stock_super_growth.store import (NOTE_IMAGE_BYTES_MAX, NOTE_IMAGES_MAX,
                                      image_ext)


def _cycle_reads(detail):
    """周期明细（payload.detail）→ 三张图各自的解读文字 {gm, ratio, turn}。

    数据就是图上那三条序列，算出来的话和图形永远一致；缺序列时给 None，
    模板不渲染该段。
    """
    series = (detail or {}).get("series") or {}

    def vals(key):
        pts = series.get(key) or []
        return [p.get("value") for p in pts if isinstance(p, dict)]

    try:
        return {
            "gm": _cycle_readings.gm_read(vals("gross_margin"),
                                          gm_threshold=GM_STD_CYCLE),
            "ratio": _cycle_readings.ratio_read(vals("ratio")),
            "turn": _cycle_readings.turnover_read(
                vals("turnover"),
                pos_window=POSITION_WINDOW_QUARTERS,
                pos_min_samples=POSITION_MIN_SAMPLES),
        }
    except Exception:                            # noqa: BLE001 - 解读失败不拦页面
        return {"gm": None, "ratio": None, "turn": None}

#: 状态词 → 色调（与四工具报告的 CSS 变量同一套语言）
TONE_MAP = (
    ("天量", "hot"), ("放量", "warn"),
    ("缩量", "ok"), ("地量", "good"), ("平稳", "muted"),
    ("高位", "warn"), ("偏高", "warn"), ("过热", "warn"), ("偏热", "warn"),
    ("加速", "warn"), ("命中", "warn"), ("回避", "warn"), ("贵", "warn"),
    ("低位", "muted"), ("偏低", "muted"), ("偏弱", "muted"), ("走平", "muted"),
    ("减速", "muted"), ("未触发", "muted"),
    ("中位", "info"), ("中性", "info"), ("观察", "info"), ("加速", "info"),
    ("低估", "good"), ("强", "good"), ("通过", "good"),
)


def tone(state: str | None) -> str:
    """把一个状态词映射成色调。认不出来的一律 info（不用 warn，免得虚报风险）。"""
    text = str(state or "")
    for word, tone_name in TONE_MAP:
        if word in text:
            return tone_name
    return "info"


def _fmt_pct(value, digits=1):
    if value is None:
        return "—"
    return f"{value * 100:+.{digits}f}%"


def _fmt_num(value, digits=1):
    if value is None or value == "":
        return "—"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_ratio(value, digits=2):
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_yi(value, digits=0):
    """元 → 亿元。市值动辄 1.1e14，用"元"写在表里没人读得出来。"""
    if value is None:
        return "—"
    try:
        return f"{float(value) / 1e8:,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _demand_suffix(label: str | None, info: dict | None) -> dict | None:
    """把合同负债（预收款）并进「位置」这个结论，做成一句限定语。

    为什么不单独占一列：合同负债是**需求端**的量，单独摆一列既没人看、
    也读不出结论；只有和「位置」放在一起才有意义——「低位 + 订单回升」
    和「低位 + 订单还在掉」是两回事。

    为什么不改分位本身：判断③ 的分位是产能周转率（供给端）的历史位置，
    算法是干净的，塞一个资产负债表项进去这个数就没法复算了。所以做法和
    工具里已有的 `capacity_direction`（扩产中 / 产能在退）完全一样：
    **只加限定语，不改标签**。

    **判定不在这里**：门限（同比 ≥ +20% / ≤ −10%、占营收 ≥ 2%）和措辞都
    在 `stock_review_assess.demand.judge()`，`/review` 的「提示」列用的是
    同一个函数——这里只负责拼 `cycle.html` 要的 {text, tone, tip} 三个键。

    没有位置标签（非周期股）就不加这句：`/cycle` 页的位置列本来就只有
    周期股有，凭空给一句"订单回升"会让人以为它也是周期股。
    """
    if not label:
        return None
    d = review_demand.judge(info, label)
    if not d:
        return None
    tip = (f"{d['detail']}。\n"
           f"这是需求端的方向，只给「位置」加一句限定语，"
           f"不改变分位和标签（位置仍由产能周转率分位决定）。")
    return {"text": d["label"], "tone": d["tone"], "tip": tip}


def _quote_url(symbol):
    """`sh600519` / `sz002286` / `bj920992` → 东方财富行情页。

    东财的路径并不统一：沪深是 `quote.eastmoney.com/sh600519.html`，
    北交所是 `quote.eastmoney.com/bj/920992.html`（少了斜杠会 404）。
    末尾 `#fullScreenChart` 是"打开就是全屏 K 线"，与用户手点进去的页面一致。

    认不出的代码返回空串：模板据此不渲染链接，而不是给一个必然 404 的地址。
    """
    s = str(symbol or "").strip().lower()
    if len(s) < 3:
        return ""
    code = s[2:]
    if not code.isdigit():
        return ""
    if s.startswith("bj"):
        return f"https://quote.eastmoney.com/bj/{code}.html#fullScreenChart"
    if s.startswith(("sh", "sz")):
        return f"https://quote.eastmoney.com/{s}.html#fullScreenChart"
    return ""


def _fmt_pe(value, digits=2):
    """PE(TTM)：负值是亏损，写「亏损」而不是一个看不懂的负号数字。

    `-70,160.44` 这种数只会让人以为"便宜到极致"——分子是负的，比值本身
    没有意义。缺数据仍然是 `—`：亏损和没数据是两回事。
    """
    if value is None:
        return "—"
    try:
        return "亏损" if float(value) <= 0 else f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_pos(value, digits=2):
    """只对正值有意义的比率（PB / PS）：负值给 `—`，不摆一个负数上去。

    与 `price_stat` 算中位数只取正值、`db.price_rows` 把 `<= 0` 排到最后
    是同一套口径：这三处对"什么算有效估值"必须一致。
    """
    if value is None:
        return "—"
    try:
        return f"{float(value):,.{digits}f}" if float(value) > 0 else "—"
    except (TypeError, ValueError):
        return str(value)


def _fmt_spct(value, digits=2):
    """带符号的百分数：`+2.31%` / `-1.07%`。冷热页要看方向，符号不能省。

    恰好为 0 时不带符号（`0.00%`）——"+0.00%" 看着像涨了一点点。
    """
    if value is None:
        return "—"
    try:
        num = float(value)
        return f"{num:+.{digits}f}%" if abs(num) >= 0.005 else f"{0.0:.{digits}f}%"
    except (TypeError, ValueError):
        return str(value)


#: 周期三态的中文名。库里存的是英文枚举（low/high/neutral/na），
#: 页面上一律显示中文，别把两个词表混着摆。
POSITION_LABEL = {"low": "低位", "high": "高位", "neutral": "中位", "na": "不适用"}


def _poslabel(value):
    """位置枚举 → 中文；认不出来的原样返回（新枚举不该在页面上变成空白）。"""
    text = str(value or "").strip()
    if not text:
        return "—"
    return POSITION_LABEL.get(text.lower(), text)


def _detail(row):
    """结果行 → 工具写进 payload 的那块「明细」（Q/V 分项、风险 14 条、指标序列…）。

    旧行没有这个键，返回 None：模板据此降级成薄表 + 一句"重跑一次就有"。
    """
    if not row:
        return None
    return (db.inner(row) or {}).get("detail") or None


def _has_report(row):
    """这一行能不能出一份报告：有渲染入参（可实时画）或有入库快照。"""
    return bool(db.report_src(row) or db.report_html(row))


def _report(tool, row, symbol):
    """→ `(html, live)`：`live=True` 表示这份是**现在**用当前代码画的。

    优先走实时渲染（`payload.report_src` + 工具自己的渲染器，见 `web/report.py`）；
    旧行没有入参、或子进程渲染失败时，退回入库时那份 HTML 快照。
    两边都没有才返回空串——路由据此出 404，不是一张白页。
    """
    src = db.report_src(row)
    if src:
        html = report_lib.render(tool, src, db.inner(row),
                                 cache_key=f"{tool}:{row.get('run_id')}:{symbol}")
        if html:
            return html, True
    return db.report_html(row), False


def _date(value):
    return str(value or "")[:10]


#: 星期几。批次基本都在周五跑，把"周五"写出来比让人自己数日子直观。
_WEEK = "一二三四五六日"


def _weekday(value):
    """`2026-11-13` → `周五`；解析不了就给空串（不猜）。"""
    try:
        return "周" + _WEEK[dt.date.fromisoformat(str(value)[:10]).weekday()]
    except (TypeError, ValueError):
        return ""


def _clock(value):
    """ISO 时间戳 → 顺手看的 `11-15 15:23`。"""
    text = str(value or "")
    if len(text) < 16:
        return text or "—"
    return text[5:10].replace("-", "-") + " " + text[11:16]


def _listing_years(list_date, today=None):
    """上市日期 → 到今天为止的上市年限（年，保留小数）；算不出来给 None。

    用 365.2425 天/年（格里高利历平均年长），和"今天 − 上市日"的天数折算；
    页面上只显示一位小数。日期缺失、格式不对或晚于今天都按"不知道"处理，
    不编一个年龄出来。
    """
    text = str(list_date or "")[:10]
    if not text:
        return None
    try:
        day = dt.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    today = today or dt.date.today()
    days = (today - day).days
    if days < 0:
        return None
    return days / 365.2425


def _note_badge(note) -> str:
    """笔记按钮上的字，`/growth` 与 `/review` 两页共用一套说法。

    `写笔记` / `已写 1200 字` / `3 张图` / `已写 1200 字 · 3 图`。
    JS 那边的 `badgeText()` 是同一句话（保存/传图后不刷页面也得跟着变），
    改这里时记得一起改 `static/growth-note.js`。
    """
    n = int((note or {}).get("chars") or 0)
    m = int((note or {}).get("images") or 0)
    if not n and not m:
        return "写笔记"
    if n and m:
        return f"已写 {n} 字 · {m} 图"
    return f"已写 {n} 字" if n else f"{m} 张图"


def _iso_or_none(value):
    """查询参数里的日期：合法就归一成 `YYYY-MM-DD`，非法/空就返回 None。

    历史筛选是只读查询，参数脏了不该 500；忽略它、按“不限”处理，
    页面上再让用户重选即可。
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text[:10]).isoformat()
    except (TypeError, ValueError):
        return None


#: 市值过滤开关：首页 `/` 上那条「只看市值区间」。
#:
#: 为什么存在 cookie 里而不是 URL 参数：这是一个**跨模块**的开关——在首页
#: 打开后，点「选股」「质量」「周期」「综合评估」也得照样过滤。
#: URL 参数带不过去，cookie 能。关掉开关就删 cookie，页面恢复全量。
#:
#: 开关管的是**区间**（下限可空 = 不限），所以不做成单个"上限"：
#: "只看 100–200 亿"和"不看 >300 亿"是同一个控件的两种用法，没必要两套。
MV_CAP_COOKIE = "mv_cap"
MV_CAP_DEFAULT = 300.0                          # 默认上限：300 亿

#: 上次在批次下拉里挑的那一批，也是 cookie。
#:
#: **只有用户真的点了"切换批次"（`?date=`）或打开某一次运行（`?run=`）才写**，
#: 单纯看"最新"不写——否则新一批跑出来以后，cookie 还钉在上一个周五上，
#: 首页看不到新数据，比"不记住"更难发现。
#:
#: 同样只记日期、不记 `?run=`：换个模块时那张表里未必有同一次运行，
#: 钉住 run 只会得到一张空名单；日期至少能落到同一批的其它工具上。
BATCH_COOKIE = "batch_date"


def _parse_num(raw) -> float | None:
    """`"100"` / `"100.5"` → 100.0；空串、乱码、负数 → None（= 不限）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _mv_label(lo: float, hi: float | None) -> str:
    """区间 → 页面上的那句话：`100–200 亿` / `≤ 300 亿` / `≥ 100 亿`。"""
    if hi is None:
        return f"≥ {lo:,.0f} 亿"
    if not lo:
        return f"≤ {hi:,.0f} 亿"
    return f"{lo:,.0f}–{hi:,.0f} 亿"


def _parse_range(raw) -> dict | None:
    """cookie / 参数里的区间串 → `{"lo":…, "hi":…, "label":…}`；关着就是 None。

    认三种写法：`"300"`（只有上限）、`"100-300"`、`"100-"`
    （只要下限）。`~` / `～` / `－` / `—` 都当分隔符，手输时不用挑符号。
    """
    text = str(raw or "").strip()
    if not text or text.lower() in ("off", "no", "none"):
        return None
    for sep in ("~", "～", "－", "—", "–", "至"):
        text = text.replace(sep, "-")
    parts = [p.strip() for p in text.split("-")]
    if len(parts) == 1:
        hi = _parse_num(parts[0])
        return {"lo": 0.0, "hi": hi, "label": _mv_label(0.0, hi)} if hi else None
    lo = _parse_num(parts[0]) or 0.0
    hi = _parse_num(parts[1]) if len(parts) > 1 else None
    if lo and hi is not None and lo > hi:        # 起止颠倒不算错，对调即可
        lo, hi = hi, lo
    if not lo and hi is None:
        return None
    return {"lo": lo, "hi": hi, "label": _mv_label(lo, hi)}


def _mv_range() -> dict | None:
    """当前生效的市值区间。`?min_mv=&max_mv=` 覆盖 cookie，方便临时看别的档位。"""
    lo = _parse_num(request.args.get("min_mv"))
    hi = _parse_num(request.args.get("max_mv"))
    if lo is not None or hi is not None:
        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo
        lo = lo or 0.0
        if not lo and hi is None:
            return None
        return {"lo": lo, "hi": hi, "label": _mv_label(lo, hi)}
    return _parse_range(request.cookies.get(MV_CAP_COOKIE))


def _mcap_of(row, caps=None):
    """这一行的总市值（亿元）：优先用行自带 `market_cap_yi`，否则查 `caps`。

    拿不到 / 不是数字 → None。调用方一律把 None 当成"不知道"而不是 0。
    """
    value = row.get("market_cap_yi")
    if value is None:
        value = (caps or {}).get(row.get("symbol"))
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _mv_split(rows, rng, caps=None) -> tuple[list[dict], int]:
    """按市值区间把结果行分成「留下」和「藏起来」，返回 `(keep, hidden)`。

    市值来源两处：选股结果自带 `market_cap_yi`（工具算的启动日快照）；
    其余三张表没有这个字段，靠 `caps`（`db.market_caps()`，price 表最新一行）补。

    查不到市值的行怎么处理，取决于这次是不是**有下限**：
      * 只设上限（不看大市值）→ **留下**。缺行情不是大市值的证据，
        凭"没数据"把票藏起来，比多显示一只危险得多。
      * 设了下限（只看 100–200 亿）→ **剔掉**。这时用户是在**主动挑**一个区间，
        一只查不到市值的票没资格占这个名额；留着它等于把"没准"当成"符合"。
    """
    if not rng:
        return list(rows or []), 0
    lo = rng.get("lo") or 0.0
    hi = rng.get("hi")
    caps = caps or {}
    keep: list[dict] = []
    hidden = 0
    for row in rows or []:
        mv = _mcap_of(row, caps)
        if mv is None:
            if lo:
                hidden += 1
                continue
            keep.append(row)
            continue
        if mv < lo or (hi is not None and mv > hi):
            hidden += 1
            continue
        keep.append(row)
    return keep, hidden


#: 笔记正文的字数上限。**不是存储上限，是"一次 POST 别拖垮页面"的上限**：
#: 一篇手写财报笔记通常是几千字，20 万字只有粘贴整份年报时才可能到。
NOTE_MAX = 200_000

#: 首页每批「行业重点」的字数上限。一行里写几个行业/主题，5000 够宽了；
#: 它不是存储上限，是"一次 POST 别把页面拖垮"的上限。
BATCH_NOTE_MAX = 5_000

_GROWTH_ENDS = ("03-31", "06-30", "09-30", "12-31")
_SYMBOL_RE = re.compile(r"^(sh|sz|bj)\d{6}$")


def _growth_period(raw: str) -> str:
    """校验报告期。脏参数一律 404——这一页的参数只可能来自自己的链接，
    走到这里的错误值说明是手敲或者被改过，没有"容错后继续"的意义。"""
    s = str(raw or "").strip()
    if len(s) != 10 or s[4] != "-" or s[7] != "-" or s[5:] not in _GROWTH_ENDS:
        abort(404, description=f"报告期写法不对：{raw!r}（要 2026-09-30 这种）")
    return s


def _growth_symbol(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if not _SYMBOL_RE.match(s):
        abort(404, description=f"股票代码写法不对：{raw!r}")
    return s


def _note_target_exists(period: str, symbol: str) -> bool:
    """这个 `(报告期, 股票)` 能不能写笔记。

    两个入口共用 `/growth/note`：

    * `/growth` 的名单行——这一季 `growth_result` 里有它就够；
    * `/review` 全表的新列——那一页一只票一行、报告期按**每只票各自的最新一期**
      现算，名单外（没命中超级成长）的票也会有这一列。所以还要认"这就是它
      当前最新的报告期"，判定与页面取数走同一个 `load.financials()`，
      不在路由里另拼一套。

    名单外的旧报告期仍然 404：不留永远没人再打开的孤儿笔记，也不让接口
    变成任意 KV 存储。
    """
    if db.growth_has_row(period, symbol, current_app.config["DB_PATH"]):
        return True
    fin = review_load.financials([symbol], db=db.SHARED_DB).get(symbol) or {}
    return fin.get("period") == period


#: 法定披露截止日：一季报 4/30、半年报 8/31、三季报 10/31、年报次年 4/30
#: （《上市公司信息披露管理办法》口径；年报与一季报同一天，实际常错峰）。
_SEASON_DEADLINE = {"03-31": (4, 30), "06-30": (8, 31),
                    "09-30": (10, 31), "12-31": (4, 30)}


def _season_deadline(period):
    """`2026-09-30` → `2026-10-31`（这一季财报的法定披露截止日）。

    年报跨年：`2026-12-31` 的截止日是 **2027-04-30**，所以年份要单独加。
    页面上写它，是为了让人知道"这一季到现在还没披露完，是正常的"——
    每年 10 月下旬跑三季报，总有一半公司还没交表。
    """
    s = str(period or "")
    try:
        year = int(s[:4])
        month, day = _SEASON_DEADLINE[s[5:]]
    except (ValueError, KeyError):
        return "—"
    if s[5:] == "12-31":
        year += 1
    return f"{year:04d}-{month:02d}-{day:02d}"


#: 每个财报季最早可执行 `./run.py getfinancial` 的日期：报告期末的次日。
#: 与 `_season_deadline()` 配对：开始日 = 这个季度的报告期刚走完，可以开始
#: 按当期扫市场；截止日 = 法定披露截止。年报跨年，开始日在次年 1 月 1 日。
_SEASON_START = {"03-31": (4, 1), "06-30": (7, 1),
                 "09-30": (10, 1), "12-31": (1, 1)}


def _season_start(period):
    """`2026-09-30` → `2026-10-01`（这一季最早可以跑 getfinancial 的日期）。

    这是“当期财报季”的起点，不是披露截止日：超级成长在披露期内按轮增量补票，
    不需要等其他公司都交完。年报要跨年：`2026-12-31` → `2027-01-01`。
    """
    s = str(period or "")
    try:
        year = int(s[:4])
        month, day = _SEASON_START[s[5:]]
    except (ValueError, KeyError):
        return "—"
    if s[5:] == "12-31":
        year += 1
    return f"{year:04d}-{month:02d}-{day:02d}"


_SEASON_KIND = {"03-31": "一季报", "06-30": "半年报",
                "09-30": "三季报", "12-31": "年报"}


def _season_label(period):
    """`2026-09-30` → `2026年三季报`。**与命令行同一句**（`cli._label_of`），
    页面自己再拼一遍就会出现"这季叫三季报、那季叫第三季度"这种小事。"""
    s = str(period or "")
    try:
        return f"{s[:4]}年{_SEASON_KIND[s[5:10]]}"
    except KeyError:
        return s


def _with_back_home(html: str, snippet: str) -> str:
    """在整页 HTML 收尾前插一段浮标；找不到 `</body>` 就原样返回（宁可不加，也不弄坏页面）。"""
    at = html.rfind("</body>")
    if at < 0:
        return html
    return html[:at] + snippet + html[at:]


#: 代码执行流程（dataflow.html）在仓库根目录，不在 web/ 下——它是给人看的一页图，
#: 由生成脚本直接写到根目录，看板只负责原样端出去。这里读根目录那一份，
#: 不再往 static/ 复制副本：图是会重画的，副本最容易忘记更新。
FLOW_HTML = "dataflow.html"

#: 流程图那一页没有看板顶栏（它有自己的吸顶条），所以同样补一个浮标。
#: 它没有一套现成的 CSS 变量可借（dataflow.html 全是硬编码色值），
#: 所以这里把颜色写死：墨绿 #2f6152 是那张图自己的强调色，底白、浅绿描边。
FLOW_BACK = """
<style>
.flow-back { position: fixed; left: 20px; bottom: 20px; z-index: 99;
  display: inline-flex; align-items: center; gap: 6px; padding: 9px 15px;
  border: 1px solid #b7cfc5; border-radius: 999px;
  background: #ffffff; color: #24503f;
  font: 700 13px/1 "Noto Sans CJK SC", "Microsoft YaHei", sans-serif;
  text-decoration: none; box-shadow: 0 6px 18px rgba(31, 35, 40, .18);
  transition: transform .18s ease, border-color .18s ease, box-shadow .18s ease; }
.flow-back:hover { transform: translateY(-1px); border-color: #2f6152;
  box-shadow: 0 9px 22px rgba(31, 35, 40, .22); }
.flow-back:focus-visible { outline: 2px solid #2f6152; outline-offset: 3px; }
@media print { .flow-back { display: none; } }
</style>
<a class="flow-back" href="/" title="返回 SVI 看板">&larr; 返回看板</a>
"""


def create_app(db_path: str | Path | None = None) -> Flask:
    here = Path(__file__).resolve().parent
    app = Flask(__name__, template_folder=str(here / "templates"),
                static_folder=str(here / "static"))
    app.json.ensure_ascii = False
    app.config["DB_PATH"] = db_path or os.environ.get("STOCK_RESULTS_DB") or db.DEFAULT_DB
    # 一次请求的请求体上限：主要是给笔记附图留的（单张 6 MB + multipart 余量）。
    # 其它路由最大的请求体是 20 万字的笔记正文（约 600 KB），离它很远；
    # 超过这个数的上传在解析前就被 Flask 挡掉，不会先落成一个临时大文件。
    app.config["MAX_CONTENT_LENGTH"] = NOTE_IMAGE_BYTES_MAX + 1024 * 1024

    # Jinja 里要用的格式化/配色工具，一次性注入，模板里不用 import
    app.jinja_env.filters.update(pct=_fmt_pct, num=_fmt_num, ratio=_fmt_ratio,
                                 date=_date, clock=_clock, tone=tone,
                                 weekday=_weekday, yi=_fmt_yi, spct=_fmt_spct,
                                 pe=_fmt_pe, pos=_fmt_pos, quoteurl=_quote_url,
                                 poslabel=_poslabel,
                                 detail=_detail, hasreport=_has_report,
                                 cyclereads=_cycle_reads, season=_season_label,
                                 deadline=_season_deadline, start=_season_start)
    app.jinja_env.globals.update(TOOLS=db.TOOLS, ORDER=db.ORDER, TODAY=dt.date.today,
                                 KIND_LABEL=db.KIND_LABEL, tips=tips,
                                 note_badge=_note_badge,
                                 NOTE_IMAGES_MAX=NOTE_IMAGES_MAX,
                                 NOTE_IMAGE_BYTES_MAX=NOTE_IMAGE_BYTES_MAX)

    @contextmanager
    def conn():
        """请求级连接：`with sqlite3.Connection` 只提交事务、**不关闭**，
        拿它当上下文管理器会让每个请求漏一个连接（跑久了报
        `ResourceWarning: unclosed database`）。这里显式关。"""
        c = db.connect(app.config["DB_PATH"])
        try:
            yield c
        finally:
            c.close()

    @app.before_request
    def load_exclusions():
        """每个请求读一次排除名单（`results.db` 的 `excluded` 表），放进 `g`。

        放在这里而不是各路由里各读一遍：`_bar.html` 顶部那枚「已排除 N 只」
        在六个页面上都有，`/extreme` 那条路又压根不建连接——统一在入口读一次，
        模板里直接用 `excluded`，路由里用 `g.excluded` 决定滤不滤行。

        `excluded_keep` 也一起读：市值 > 300 亿的票默认按排除处理，取消勾选
        后会把票记进那张表，这里得知道哪些票被明确"保留"了。

        库不存在 / 表不存在 / 打不开一律当"没有排除"：排除是附加功能，
        不能因为它把整个看板拦在 500 上。
        """
        if request.endpoint == "static":           # 静态文件不渲染模板，别白读一次
            return
        try:
            g.excluded = db.excluded_map(app.config["DB_PATH"])
            g.kept = db.kept_set(app.config["DB_PATH"])
        except Exception:                          # noqa: BLE001 - 读不到就当没排除
            g.excluded = {}
            g.kept = set()

    @app.after_request
    def remember_batch(resp):
        """把这次挑的批次写进 cookie（或按 `?latest=1` 清掉）。

        放在 `after_request` 而不是各路由里：`_pick()` 在四个视图里都调，
        返回值要不要记、记哪个，只有它自己知道（它往 `g` 上放标记）；
        在这里统一落到响应头上，路由那边一行都不用改。
        """
        if getattr(g, "batch_reset", False):
            resp.delete_cookie(BATCH_COOKIE, samesite="Lax")
        chosen = getattr(g, "batch_save", "")
        if chosen:
            resp.set_cookie(BATCH_COOKIE, chosen,
                            max_age=365 * 24 * 3600, samesite="Lax")
        return resp

    @app.context_processor
    def inject_globals():
        # 顺序就是看板的取用顺序：先挑批次，再看四个工具，最后看汇总排序。
        # 「概览」和「运行记录」删掉了——概览那张合并表就是综合评估的全表，
        # 运行台账原打算挂在个股页的「历次结果」里，2026-11-15 也一起去掉了；
        # 现在查"某一次运行"从首页点进那只票，或直接用 `?run=<id>` 定位。
        return {"nav": [
            ("/", "首页"), ("/select", "选股"),
            ("/cycle", "弹性"), ("/quality", "质量"), ("/valuation", "估值"),
            ("/review", "评估"), ("/trend", "A股大势"), ("/growth", "超级成长"),
            ("/extreme", "冷热极点"),
        ], "excluded": getattr(g, "excluded", {}) or {}}

    def _remembered_date(conn) -> str | None:
        """cookie 里记着的那个基准日——**还在这张批次表里才认**。

        看板每次启停都会清掉试跑批次，手工 `--date` 敲进去的日期也可能已经
        被删；cookie 是浏览器那头的，库是这头的，两边会对不上。这时当"没记过"，
        退回最新批次——拿一个查不到数据的日期去渲染，页面会空得像坏了。
        """
        raw = (request.cookies.get(BATCH_COOKIE) or "").strip()
        if not raw or not db.batch_exists(conn, raw):
            return None
        return raw

    def _pick(conn):
        """页面当前的批次与运行：`?date=` > cookie（上次挑的那批）> 最新。

        跟随是这样做到的：在选股页切到 11-20，`?date=2026-11-20` 会被记进
        cookie；点导航去「周期」「质量」「综合评估」时那些链接本身不带
        参数，`_pick()` 就在 cookie 里把它捞回来，四个模块停在同一批上。

        `?latest=1` 是"回到最新批次"：清掉 cookie，回到"永远跟最新"的状态。

        `?run=<id>` 精确到某一次运行（单只 / CSV 也走这条）。批次下拉条里那组
        选项没有基准日可填，值写成 `?date=run:<id>`——这里把 `run:` 前缀拆回
        `run_id`，所以不加 JS、`noscript` 的提交按钮也能用。
        """
        if (request.args.get("latest") or "").lower() in ("1", "true", "on", "yes"):
            g.batch_reset = True                       # after_request 里删 cookie
            return None, None
        date = (request.args.get("date") or "").strip() or None
        try:
            run_id = int(request.args.get("run") or 0) or None
        except ValueError:
            run_id = None
        # 批次下拉条里「单只 / CSV」那些选项没有基准日可填，值写成 `run:<id>`。
        # 这里当场拆回 run_id：`?date=run:129` 与 `?run=129` 等价，
        # 所以不加 JS、`noscript` 那个提交按钮也能用。
        if date and date.startswith("run:"):
            try:
                run_id = int(date[4:]) or run_id
            except ValueError:
                pass
            date = None
        if run_id:
            meta = db.run_row(conn, run_id)
            if meta:
                date = date or meta["target_date"]
        explicit = date is not None
        if not date:
            date = _remembered_date(conn)
        if explicit or run_id:
            # 只记库里真有的周五批次：手敲的乱码日期、已经被清掉的试跑批次
            # 记下来也读不回来，反而让"跟随"看起来时灵时不灵。
            g.batch_save = date if db.batch_exists(conn, date) else ""
        return date, run_id

    def _caps_for(rows) -> dict:
        """补市值映射：只查那些**自己没带** `market_cap_yi` 的票。

        `price` 在原件库，函数自己开连接——这里没有 `conn` 可传（`c` 是结果库的）。
        市值过滤和「>300 亿默认排除」都要用市值，所以不管过滤开关开没开都得补；
        行自己带了市值（选股结果）就不查库。
        """
        need = [r.get("symbol") for r in rows if r.get("market_cap_yi") is None]
        return db.market_caps(need) if need else {}

    def _auto_excluded(rows, caps=None) -> set[str]:
        """市值 > 300 亿、且用户没有明确保留的票（默认排除）。

        阈值复用评估包的 `BUY_MCAP_MAX`——这就是评估页「优先研究只收 ≤300 亿」
        那条线，不在这里另写一个 300。`excluded_keep` 里的票跳过（用户取消过
        勾选）；查不到市值的票不算大市值，不自动排除。
        """
        kept = getattr(g, "kept", None) or set()
        out: set[str] = set()
        for r in rows or []:
            sym = r.get("symbol")
            if not sym or sym in kept:
                continue
            mv = _mcap_of(r, caps)
            if mv is not None and mv > review_config.BUY_MCAP_MAX:
                out.add(sym)
        return out

    def _effective_excluded(rows, caps=None) -> dict:
        """本页真正按排除处理的票：人工名单 + 市值默认，去掉明确保留的。

        只保留**当前 rows 里真有**的人工排除。顶栏的「已排除 N 只」说的是
        "本页少了几只"，不是 `excluded` 表的总数——历史批次里勾过、但不在
        当前名单的票不能算进来（它们属于别的批次，不在这页显示），否则
        顶栏显示 1 只、下面列表里却没有一行可取消。

        返回 dict（与 `g.excluded` 同形），因为模板里 `excluded|length`
        和成员判断都要用；自动加入的票没有名字就补行上的 name。
        """
        rows = list(rows or [])
        present = {r.get("symbol") for r in rows if r.get("symbol")}
        manual = {sym: info for sym, info in
                  (getattr(g, "excluded", None) or {}).items()
                  if sym in present}
        auto = _auto_excluded(rows, caps)
        out = dict(manual)
        for r in rows:
            sym = r.get("symbol")
            if sym in auto and sym not in out:
                out[sym] = {"name": r.get("name"),
                            "created_at": None, "auto": True}
        return out

    def _drop_excluded(rows, caps=None) -> tuple[list[dict], int]:
        """滤掉已读的票，返回 `(留下的行, 滤掉几只)`。

        现在没有页面走这里了：选股页和周期 / 质量 / 估值 / 评估都把已读的票
        留在列表里（灰显 + 白线），不再整行藏掉。保留函数是为了别处（或将来）
        仍需"完全不显示"时有个现成的口径，别再各写一遍。
        """
        rows = list(rows or [])
        excl = _effective_excluded(rows, caps)
        keep = [r for r in rows if r.get("symbol") not in excl]
        return keep, len(rows) - len(keep)

    def _page(template: str, tool: str | None = None):
        """工具页的公共壳：批次选择器 + 运行信息 + 结果行。"""
        with conn() as c:
            date, run_id = _pick(c)
            meta, rows = (db.scope(c, tool, date=date, run_id=run_id)
                          if tool else (None, []))
            watch_rows = (db.select_watch_rows(c, meta["id"])
                          if tool == "select" and meta else [])
            if meta:
                date = meta["target_date"]
            date = date or db.batch_date(c)
            caps = _caps_for(rows)
            mv = _mv_range()
            rows, hidden = _mv_split(rows, mv, caps)
            # 已读的票留在列表里（灰显、一道白线），选股页的图表/计数仍不算它们。
            # 先算一份"本名单里已读几只"交给模板——让 JS 加载完再改数字，
            # 会先闪一下 35 再变 32。
            excluded = _effective_excluded(rows, caps)
            excl_hidden = sum(1 for r in rows
                              if r.get("symbol") in excluded)
            return render_template(
                template, rows=rows, meta=meta, watch_rows=watch_rows,
                batches=db.batches(c), cur_date=date,
                summary=db.summary(c, date), counts=db.counts(c, date),
                # 单只 / CSV 的结论不在批次表里（kind 不同），页面得给个入口，
                # 否则跑完了也"看不见"（见 `db.recent_singles()` 的注释）。
                recent=db.recent_singles(c, tool) if tool else [],
                excluded=excluded,
                mv=mv, mv_hidden=hidden, excl_hidden=excl_hidden)

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("error.html", code=404,
                               msg="这个页面不存在。上面的导航能回去。"), 404

    @app.errorhandler(FileNotFoundError)
    def no_db(_e):
        return render_template(
            "error.html", code=500,
            msg="还找不到 results.db：先把四个工具跑一遍（./run.py all），"
                "结果会自动写进库。"), 500

    def _batches_page():
        with conn() as c:
            return render_template("batches.html", batches=db.batches(c),
                                   cur_date=db.batch_date(c), meta=None,
                                   regime=db.regime(c),
                                   temperature=trend_series.latest_temperature(),
                                   temp_map=trend_series.temperature_map(),
                                   summary=db.summary(c), counts=db.counts(c),
                                   mv=_mv_range(), batch_note_max=BATCH_NOTE_MAX)

    @app.route("/")
    def home():
        """首页（2026-12-15 用户指定根路径就是首页）。

        顺序是「先挑批次，再看四个工具，最后看汇总」——首页就是这条链的
        第一格，所以它当门面：四步齐不齐、缺哪一步、要不要补跑，一眼看完。
        """
        return _batches_page()

    @app.route("/review")
    def review_page():
        """综合评估：不查库里的新表，全在 `stock_review_assess.build()` 里现算。

        四个工具的结论本来就各存一份（`merged()` 已经把它们并到一只票一行），
        这一页要的是**规则**，不是新数据——规则在 `stock_review_assess/`（与
        `stock_kline_screen` 平级的顶层包），这里只负责挑批次、把三类外部
        数据读好交过去：

            垄断性    `shared.db` 的 `annotation`（`load.moats()`）
            财务      `shared.db` 的 `finance`（`load.financials()`，门槛用）

        两个都由 `stock_review_assess.load` 取好（它走 `stock_data_fetch` 的读接口，
        只读不联网）；这一层只挑批次、合并四工具结论、再把字典交过去。

        `stock_review_assess` 自己不连库：它只吃字典，所以能单测、也能换数据源。

        从批次下拉条选了单只 / CSV（`?date=run:<id>`）时，取数换成
        `merged_symbols()`：按那次运行的代码，四个工具各取这只票最近一次结果
        补齐（与 `/stock/<代码>` 同一份数），批次统计不受影响。
        """
        with conn() as c:
            date, run_id = _pick(c)
            picked = db.run_row(c, run_id) if run_id else None
            if picked and picked.get("kind") != db.KIND_BATCH:
                # 单只 / CSV：那次运行可能只跑了一个工具（甚至一只票），
                # 四格按"各工具最近一次"补齐——就是 `/stock/<代码>` 看到的那几份。
                symbols = [r["symbol"] for r in
                           db.rows_of(c, picked["tool"], picked["id"])]
                rows = db.merged_symbols(c, symbols)
                date = picked["target_date"]
            else:
                date = date or db.batch_date(c)
                rows = db.merged(c, date)
            # 合并表的市值挂在 `select` 那一格里（工具算的启动日快照）；没进选股
            # 名单的票那一格是空的，交给 `_mv_split` 用 price 表补。
            for r in rows:
                r["market_cap_yi"] = (r.get("select") or {}).get("market_cap_yi")
            caps = _caps_for(rows)
            mv = _mv_range()
            rows, hidden = _mv_split(rows, mv, caps)
            # 已读的票仍留在全表里（灰显 + 白线），`review.build()` 照常算它们，
            # 不再提前滤掉。
            excluded = _effective_excluded(rows, caps)
            # 「基本面底」不能读估值入库时那份 detail：删观察项、改组状态后它会过期，
            # 悬停里还会出现已经删掉的旧行。这里用 report_src 按当前代码批量重算；
            # 没有 report_src 的老行才退回 detail 里的快照。
            srcs, where = [], {}
            for r in rows:
                src = db.report_src(r.get("valuation"))
                if src:
                    where[r["symbol"]] = len(srcs)
                    srcs.append(src)
            if srcs:
                fbs = report_lib.fundamental_bottoms(srcs)
                for r in rows:
                    i = where.get(r["symbol"])
                    if i is not None and i < len(fbs) and fbs[i]:
                        r["fb_live"] = fbs[i]
            fins = review_load.financials([r["symbol"] for r in rows],
                                          db=db.SHARED_DB)
            marks = db.researched(c)
            report = review.build(
                rows, review_load.moats(db=db.SHARED_DB), fins)
            # 「读财报的笔记」这一列与 /growth 共用 growth_note（股票 × 报告期）。
            # /review 没有"当前财报季"这个坐标，所以挂到**每只票各自的最新一期**：
            # 就是门槛已经用过的那个 fin["period"]，不再单独查一次库。
            pairs = []
            for it in report["rows"]:
                fin = fins.get(str(it["symbol"]).lower()) or {}
                it["note_period"] = fin.get("period")
                if it["note_period"]:
                    pairs.append((it["note_period"], it["symbol"]))
            meta = db.growth_note_meta(pairs, app.config["DB_PATH"]) if pairs else {}
            for it in report["rows"]:
                n = meta.get((it["note_period"], it["symbol"])) or {}
                it["note"] = {"chars": n.get("chars") or 0,
                              "images": n.get("images") or 0,
                              "updated_at": n.get("updated_at")}
                # 研究标记按股票存（不按报告期）：两页看到的是同一个状态
                it["researched"] = it["symbol"] in marks
            # `/growth` 的名字点过来时带 `?symbol=`：只在这一批的全表里真有
            # 这只票时才定位，避免市值过滤/排除/旧链接把它藏了还硬滚。
            focus = str(request.args.get("symbol") or "").strip().lower()
            if not _SYMBOL_RE.match(focus):
                focus = ""
            if focus and not any(it["symbol"] == focus for it in report["rows"]):
                focus = ""
            return render_template("review.html", meta=picked, cur_date=date,
                                   batches=db.batches(c), review=report,
                                   summary=db.summary(c, date),
                                   counts=db.counts(c, date),
                                   recent=db.recent_runs(c),
                                   excluded=excluded,
                                   mv=mv, mv_hidden=hidden,
                                   focus_symbol=focus or None)

    # ------------------------------------------------------------ 超级成长

    def _growth_page(period: str, seasons: list):
        stat = db.growth_season(period, app.config["DB_PATH"])
        if stat is None:
            abort(404, description=f"没有 {period} 这一季的扫描结果（先跑 "
                                   f"./run.py getfinancial --period {period}）")
        rows = db.growth_rows(period, app.config["DB_PATH"])
        list_dates = db.stock_list_dates([r["symbol"] for r in rows],
                                         db=db.SHARED_DB)
        today = dt.date.today()
        for r in rows:
            r["listing_years"] = _listing_years(list_dates.get(r["symbol"]),
                                                today)
        industry_counts = db.growth_industry_counts(period,
                                                   app.config["DB_PATH"])
        note_industry_counts = db.growth_note_industry_counts(
            period, app.config["DB_PATH"])
        marks = db.researched_map(app.config["DB_PATH"])
        # 名字能不能点：同一只票在评估全表（含历史批次）里出现过才给链接。
        # 已读的票仍显示在评估全表里，所以不用再按排除名单藏链接。
        try:
            review_dates = db.latest_review_dates(
                [r["symbol"] for r in rows], app.config["DB_PATH"])
        except Exception:                          # noqa: BLE001 - 链接是附加功能
            review_dates = {}
        for r in rows:
            r["researched"] = r["symbol"] in marks
            r["review_date"] = review_dates.get(r["symbol"])
        researched_count = sum(1 for r in rows if r["researched"])
        return render_template("growth.html", seasons=seasons, period=period,
                               stat=stat, rows=rows,
                               industry_counts=industry_counts,
                               note_industry_counts=note_industry_counts,
                               researched_count=researched_count,
                               note_max=NOTE_MAX,
                               mv_max=growth_config.MV_YI_MAX,
                               listing_years_min=growth_config.MIN_LISTED_YEARS)

    @app.route("/growth")
    def growth_index():
        """**直接在 /growth 上渲染最新一季**，不再 302 到 /growth/<报告期末>。

        为什么要改（2026-12-12）：那个日期 URL 只是内部指针，用户收藏、
        转发、在地址栏里敲的都是 `/growth`；302 一次会让"我 bookmark 的
        到底是哪一季"变得含糊，刷新后看到的季也可能悄悄换掉。
        现在 `/growth` 自己就是最新一季的页面，旧日期路径继续可用
        （季胶囊和历史链接还指着它），只是不再是唯一入口。
        """
        seasons = db.growth_seasons(app.config["DB_PATH"])
        if not seasons:
            return render_template("growth.html", seasons=[], period=None,
                                   stat=None, rows=[], industry_counts=[],
                                   note_industry_counts=[],
                                   note_max=NOTE_MAX,
                                   mv_max=growth_config.MV_YI_MAX,
                                   listing_years_min=growth_config.MIN_LISTED_YEARS)
        return _growth_page(seasons[0]["period"], seasons)

    @app.route("/growth/<period>")
    def growth_season(period: str):
        """指定一季的名单（历史入口）：命中行 + 笔记入口。

        `period` 只认报告期末；其它路径落到这里一律 404。
        """
        period = _growth_period(period)
        return _growth_page(period, db.growth_seasons(app.config["DB_PATH"]))

    @app.route("/growth/note", methods=["GET", "POST"])
    def growth_note():
        """读 / 实时保存笔记。**看板第二个写入口**（第一个是 `/exclude`）。

        `GET  ?period=&symbol=` → `{period, symbol, body, chars, updated_at, images}`
        `POST {period, symbol, body}` → `{period, symbol, body, chars, updated_at}`
        （存正文不返附图列表：图没变，前端本地那份就是对的）

        附图（2026-12-13 加）**不走这条路由**：传图是
        `POST /growth/note/image`，取图是 `GET /growth/note/image/<id>`，
        删图是 `POST /growth/note/image/<id>/delete`。正文和附图各自独立保存，
        写正文不会碰到图，反过来也一样。

        自动保存是前端每 1.5 秒最多发一次（`static/growth-note.js` 里 debounce），
        所以这里不做任何节流；`no-store` 让浏览器别缓存 GET 的结果，
        否则刚保存完再打开会读到上一次的正文。
        """
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            period = _growth_period(str(data.get("period") or ""))
            symbol = _growth_symbol(str(data.get("symbol") or ""))
            body = str(data.get("body") or "")
            if len(body) > NOTE_MAX:
                return jsonify({"ok": False, "error": f"正文太长（上限 {NOTE_MAX} 字）"}), 413
            if not _note_target_exists(period, symbol):
                return jsonify({"ok": False,
                                "error": "这不是这只票的最新报告期，也不在这一季的名单里"}), 404
            saved = db.growth_save_note(period, symbol, body, app.config["DB_PATH"])
            resp = jsonify({"ok": True, **saved})
            resp.headers["Cache-Control"] = "no-store"
            return resp

        period = _growth_period(request.args.get("period") or "")
        symbol = _growth_symbol(request.args.get("symbol") or "")
        resp = jsonify(db.growth_note(period, symbol, app.config["DB_PATH"]))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/growth/note/image", methods=["POST"])
    def growth_note_image_upload():
        """给一条笔记传一张附图（2026-12-13 加）。

        `multipart/form-data`：`period` / `symbol` / `image`（一个文件）。
        返回 `{ok, image, images}`——`images` 是这条笔记上传后的完整列表，
        前端拿它整体替换缩略图，不用自己拼"第几张"。

        三道闸与笔记正文共用：报告期 / 代码写法、`_note_target_exists()`
        （名单内或该票最新报告期）；图片本身的三条（文件头、单张 6 MB、
        一条笔记 12 张）在 `store.add_image()` 里，路由只负责翻译成 4xx。
        """
        period = _growth_period(str(request.form.get("period") or ""))
        symbol = _growth_symbol(str(request.form.get("symbol") or ""))
        if not _note_target_exists(period, symbol):
            return jsonify({"ok": False,
                            "error": "这不是这只票的最新报告期，也不在这一季的名单里"}), 404
        upload = request.files.get("image")
        if upload is None:
            return jsonify({"ok": False, "error": "没收到图片"}), 400
        data = upload.read(NOTE_IMAGE_BYTES_MAX + 1)
        if len(data) > NOTE_IMAGE_BYTES_MAX:
            return jsonify({"ok": False,
                            "error": f"图片太大（上限 "
                                     f"{NOTE_IMAGE_BYTES_MAX // (1024 * 1024)} MB）"}), 413
        try:
            saved = db.growth_add_note_image(period, symbol, upload.filename,
                                             data, app.config["DB_PATH"])
        except ValueError as err:
            return jsonify({"ok": False, "error": str(err)}), 400
        return jsonify({"ok": True, "image": saved,
                        "images": db.growth_note_images(period, symbol,
                                                        app.config["DB_PATH"]),
                        "max": NOTE_IMAGES_MAX})

    @app.route("/growth/note/image/<int:image_id>")
    def growth_note_image_file(image_id: int):
        """按 id 吐出附图二进制。

        `Content-Type` 用入库时**按文件头认出来**的 mime（不是上传时客户端说的），
        再加 `nosniff`：即使浏览器猜错也不会把文件当 HTML/JS 执行。
        图片 id 的内容不会变，所以给长缓存；删掉后 id 不会复用。
        """
        row = db.growth_note_image(image_id, app.config["DB_PATH"])
        if not row:
            abort(404, description="没有这张图片")
        resp = Response(row["data"], mimetype=row["mime"])
        resp.headers["Content-Disposition"] = (
            f'inline; filename="note-{image_id}.{image_ext(row["mime"])}"')
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return resp

    @app.route("/growth/note/image/<int:image_id>/delete", methods=["POST"])
    def growth_note_image_delete(image_id: int):
        """删一张附图。图片 id 只能来自上传接口，所以这里不再校验报告期。"""
        if not db.growth_delete_note_image(image_id, app.config["DB_PATH"]):
            return jsonify({"ok": False, "error": "没有这张图片"}), 404
        return jsonify({"ok": True})

    @app.route("/extreme")
    def extreme_page():
        """冷热极点：`results.db` 的 `price`（全市场价格/估值）+ `price_stat`（每日摘要）。

        与四个工具页**不共用** `_bar.html` 那个批次选择器：它的选项是"哪天跑过工具"，
        这里是"哪天有全市场价格"，两者天然不同步——`price` 每个交易日都能有，
        而四个工具一周才跑一批。混用一个下拉会让人误以为"没跑工具的日子没行情"。

        `?q=` 搜索把页面切成三种形态（唯一命中看历史 / 多命中给清单 / 没命中），
        判断全在 `db.extreme_page()` 里，这里只负责把参数交过去。
        """
        data = db.extreme_page(
            date=(request.args.get("date") or "").strip() or None,
            q=(request.args.get("q") or "").strip(),
            sort=(request.args.get("sort") or "pct").strip(),
            order=(request.args.get("order") or "desc").strip(),
            start=(request.args.get("start") or "").strip() or None,
            end=(request.args.get("end") or "").strip() or None,
            # 价格读原件库、摘要读结果库——两个库各一份，不能都塞 DB_PATH
            db=db.SHARED_DB, stat_db=app.config["DB_PATH"])
        return render_template("extreme.html", **data)

    @app.route("/batches")
    def batches():
        """旧首页地址：保留兼容旧书签，统一跳到 `/`。"""
        return redirect(url_for("home"))

    @app.route("/batch/<date>/stocks.csv")
    def batch_stocks_csv(date):
        """下载某批次的选股名单（代码 + 名称，CSV）。

        文件带 UTF-8 BOM，Excel 双击打开中文不乱码；文件名带基准日。
        只导该批「选股」主名单，不含扩展观察池；批次没有选股记录时 404。
        """
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            abort(404)
        with conn() as c:
            rows = db.batch_stocks(c, date)
        if not rows:
            abort(404)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(["代码", "名称"])
        for row in rows:
            writer.writerow([row["symbol"], row["name"]])
        resp = Response("\ufeff" + buf.getvalue(), mimetype="text/csv")
        resp.headers["Content-Disposition"] = (
            f'attachment; filename="stocks-{date}.csv"')
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/trend")
    def trend_page():
        """大势历史：按基准日查全部周记。

        首页只摆最近 8 周（`db.regime` 默认 limit），这里不截断；`start` /
        `end` 是闭区间，口径是**基准日**，不是 `data_asof`。所以筛选结果
        不会因为中证晚一天而改变——那一天的判断仍然属于跑它的那个周五。
        """
        start = _iso_or_none(request.args.get("start"))
        end = _iso_or_none(request.args.get("end"))
        if start and end and start > end:
            start, end = end, start
        with conn() as c:
            return render_template(
                "trend.html", regime=db.regime(c, limit=None,
                                                start=start, end=end),
                turnover=trend_series.week_payload(),
                # 日线视图是**另一套口径**（252 交易日 / 地量 0.2%），
                # 只给图用，不参与任何档位判定；拿不到时模板会把"日"置灰。
                turnover_day=trend_series.day_series(),
                temp_map=trend_series.temperature_map(),
                start=start or "", end=end or "",
                cur_date=db.batch_date(c), batches=db.batches(c), meta=None)

    @app.route("/trend/week.json")
    def trend_week_json():
        """`/trend` 周视图翻页 / 换跨度 / 跳日期时按需取的那一段。

        周线从 2015-03 起已经 600 多根，首屏只画最近 260 根（5 年）：想往回看
        2015–2021，光有"最近 N 根"够不着，所以跟日视图一样开一个按窗口取数的口子。
        翻页时不重刷整页——滚动位置、当前周/日视图、表格的日期筛选都得留着。

        口径与首屏那个 `trend_series.week_payload()` 是**同一个函数**，不存在两套算法。
        载荷里除了量能，还带着同窗口的全市场温度（`temperature` 键），
        所以翻页后温度和换手率不会错位。
        参数脏了（非日期、起止颠倒、n 离谱）一律退回默认窗口，不给 500。
        """
        n = request.args.get("n", type=int) or trend_series.TURNOVER_WEEKS
        start = _iso_or_none(request.args.get("start"))
        end = _iso_or_none(request.args.get("end"))
        if start and end and start > end:
            start, end = end, start
        return jsonify(trend_series.week_payload(n=n, start=start, end=end))

    @app.route("/trend/day.json")
    def trend_day_json():
        """`/trend` 日视图翻页 / 换跨度 / 跳日期时按需取的那一段。

        为什么这里破例给 JSON：日K 有 3000 根，全塞进首屏是 277KB，而一屏只画
        250 根（25KB）。翻页时就该只取那一段，不重刷整页——否则滚动位置、当前
        周/日视图、日期筛选全得跟着重建。

        口径与首屏那个 `trend_series.day_series()` 是**同一个函数**，不存在两套算法。
        参数脏了（非日期、起止颠倒、n 离谱）一律退回默认窗口，不给 500：
        这是只读观察工具，参数错不该白屏。
        """
        n = request.args.get("n", type=int) or trend_series.TURNOVER_DAYS
        start = _iso_or_none(request.args.get("start"))
        end = _iso_or_none(request.args.get("end"))
        if start and end and start > end:
            start, end = end, start
        return jsonify(trend_series.day_series(n=n, start=start, end=end))

    @app.route("/dataflow")
    def dataflow_page():
        """本项目代码执行流程：仓库根目录的 dataflow.html。

        整页原样端出，只在末尾补一个返回浮标（这页也没有顶栏）。
        按 mtime 缓存：图重画一次就失效，不用手工清缓存。
        """
        path = here.parent / FLOW_HTML
        try:
            mtime = path.stat().st_mtime
        except OSError:
            abort(404, description="代码执行流程图还没生成（缺仓库根目录的 dataflow.html）")
        cache = app.config.get("FLOW_CACHE")
        if not cache or cache[0] != mtime:
            cache = (mtime, _with_back_home(path.read_text(encoding="utf-8"), FLOW_BACK))
            app.config["FLOW_CACHE"] = cache
        return Response(cache[1], mimetype="text/html")

    @app.route("/mvcap")
    def mvcap():
        """市值过滤开关：设置/取消**区间**，写 cookie 后跳回来处。

        `?on=1&lo=100&hi=200` 只看 100–200 亿；`lo` 留空 = 只看上限；
        `hi` 留空 = 只看下限；两个都留空 = 走默认上限 `MV_CAP_DEFAULT`（300 亿）。
        不带 `on` 就是关闭（删 cookie，页面恢复全量）。

        `back` 只接受站内路径：`?back=//evil.com` 这种开放重定向在本地看板上
        没什么危害，但没理由留着。
        """
        back = str(request.args.get("back") or "")
        if not back.startswith("/") or back.startswith("//"):
            back = url_for("home")
        resp = redirect(back)
        if (request.args.get("on") or "").lower() in ("1", "true", "on", "yes"):
            lo = _parse_num(request.args.get("lo"))
            hi = _parse_num(request.args.get("hi"))
            if lo is None and hi is None:         # 勾了开关但没填数 → 用默认上限
                lo, hi = 0.0, MV_CAP_DEFAULT
            if lo is not None and hi is not None and lo > hi:
                lo, hi = hi, lo
            # 存成 `下限-上限`，`hi` 为空就留一个尾横杠表示"不限上限"
            value = f"{lo or 0:g}-" + (f"{hi:g}" if hi is not None else "")
            resp.set_cookie(MV_CAP_COOKIE, value,
                            max_age=365 * 24 * 3600, samesite="Lax")
        else:
            resp.delete_cookie(MV_CAP_COOKIE, samesite="Lax")
        return resp

    @app.route("/select")
    def select():
        return _page("select.html", "select")

    @app.route("/exclude", methods=["GET", "POST"])
    def exclude():
        """排除 / 恢复一只票：写 `results.db` 的 `excluded`（排除）或 `excluded_keep`
        （明确取消排除），然后回原页。

        市值 > 300 亿的票默认按排除处理（见 `_auto_excluded()`），所以
        `on=False` 不只是从 `excluded` 删一行，还会记进 `excluded_keep`——
        否则刷新一下就又被自动勾回来。

        两种调用方式，各有各的原因：
          * 选股页那个勾选框走 `fetch` POST + JSON——**不刷新页面**。刷一下
            当前的框选、行业/市值筛选和滚动位置全没了，勾一只票要从头再筛一遍。
          * `GET` + `back=` 302 留给没有 JS 的场景（`noscript`）：排除是个开关，
            不该只有能跑 JS 的浏览器才关得掉。

        参数：`symbol`（必填）、`on`（1/0，缺省按 1）、`name`（可选，记下当初
        排的是哪只票）、`back`（回跳，只接受站内路径——和 `/mvcap` 同一条规矩）。

        注意这里写的是**名单**，不是结果：`select_result` 那些表一行都没动，
        取消排除后票原样回来。
        """
        data = request.get_json(silent=True) or request.values
        symbol = str(data.get("symbol") or "").strip()
        on = str(data.get("on", "1")).strip().lower() not in (
            "0", "false", "off", "no")
        name = str(data.get("name") or "").strip() or None
        wants_json = (request.is_json
                      or request.headers.get("X-Requested-With") == "fetch"
                      or (request.args.get("fmt") or "") == "json")
        if not symbol:
            if wants_json:
                return jsonify({"ok": False, "error": "缺少 symbol"}), 400
            abort(400, description="缺少 symbol")
        try:
            rows = db.set_excluded(symbol, on=on, name=name,
                                   db=app.config["DB_PATH"])
        except (ValueError, sqlite3.Error, OSError) as exc:
            if wants_json:
                return jsonify({"ok": False,
                                "error": f"写已读名单失败：{exc}"}), 500
            abort(500, description=f"写已读名单失败：{exc}")
        if wants_json:
            return jsonify({"ok": True, "symbol": symbol, "on": on,
                            "n": len(rows)})
        back = str(data.get("back") or "/select")
        if not back.startswith("/") or back.startswith("//"):
            back = "/select"
        return redirect(back)

    @app.route("/batch/note", methods=["POST"])
    def batch_note():
        """保存首页批次表某一批的「这批显示的行业重点」。

        这是看板**第三张**人工表（`excluded` / `growth_note` 之后）：
        一句话总结这批名单集中在哪些行业，重跑工具算不出来，只能人写。
        按**基准日**存，同一批重跑几次不会把这句话冲掉。

        `POST {date, body}` → `{ok, date, body, updated_at}`。
        正文为空 = 清空这一批的重点（删行），页面给 placeholder。
        只认还查得到的正式周五批次（`db.batch_exists()`），其余 404——
        不让接口变成任意键值存储。
        """
        data = request.get_json(silent=True) or {}
        date = _iso_or_none(str(data.get("date") or ""))
        body = str(data.get("body") or "")
        if not date:
            return jsonify({"ok": False, "error": "日期写法不对"}), 404
        if len(body) > BATCH_NOTE_MAX:
            return jsonify({"ok": False,
                            "error": f"正文太长（上限 {BATCH_NOTE_MAX} 字）"}), 413
        with conn() as c:
            if not db.batch_exists(c, date):
                return jsonify({"ok": False,
                                "error": "没有这个周五正式批次"}), 404
        try:
            saved = db.set_batch_note(date, body, app.config["DB_PATH"])
        except (ValueError, sqlite3.Error, OSError) as exc:
            return jsonify({"ok": False, "error": f"保存失败：{exc}"}), 500
        resp = jsonify({"ok": True, **saved})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/researched", methods=["POST"])
    def researched():
        """标记 / 取消「这只票研究过了」：`/growth` 与 `/review` 全表共用。

        `POST {symbol, on}` → `{ok, symbol, researched}`。按**股票**存，
        不跟财报季/批次走；`on=0` 走 DELETE（反向标记），不是写个 false。
        只认 `shared.db.stock` 里存在的代码（原件库打不开时不拦），
        不让接口变成任意键值存储。
        """
        data = request.get_json(silent=True) or {}
        symbol = str(data.get("symbol") or "").strip().lower()
        if not _SYMBOL_RE.match(symbol):
            return jsonify({"ok": False,
                            "error": f"股票代码写法不对：{symbol!r}"}), 400
        on = str(data.get("on", "1")).strip().lower() not in (
            "0", "false", "off", "no")
        if not db.symbol_known(symbol, db.SHARED_DB):
            return jsonify({"ok": False,
                            "error": f"没有这个股票代码：{symbol}"}), 404
        name = str(data.get("name") or "").strip() or None
        try:
            saved = db.set_researched(symbol, on=on, name=name,
                                      db=app.config["DB_PATH"])
        except (ValueError, sqlite3.Error, OSError) as exc:
            return jsonify({"ok": False, "error": f"保存失败：{exc}"}), 500
        resp = jsonify({"ok": True, **saved})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/cycle")
    def cycle():
        """周期弹性。比 `_page()` 多一步：给每行挂上合同负债（预收款）。

        这一列**只做展示**：周期工具的判据只有三个（是不是周期股 / 弹性强弱 /
        位置），合同负债不参与其中任何一条——工具那边的阈值契约也不动。
        放这一列是因为产能分位只回答"供给端紧不紧"，预收款回答"需求端在不在
        回来"，周期底部两个方向一起看才有意义。
        """
        with conn() as c:
            date, run_id = _pick(c)
            meta, rows = db.scope(c, "cycle", date=date, run_id=run_id)
            if meta:
                date = meta["target_date"]
            date = date or db.batch_date(c)
            caps = _caps_for(rows)
            mv = _mv_range()
            rows, hidden = _mv_split(rows, mv, caps)
            excluded = _effective_excluded(rows, caps)
            cl = review_load.contract_liability([r["symbol"] for r in rows]) if rows else {}
            for r in rows:
                r["demand"] = _demand_suffix(r.get("position_label"),
                                             cl.get(r["symbol"]))
            return render_template(
                "cycle.html", rows=rows, meta=meta,
                batches=db.batches(c), cur_date=date,
                summary=db.summary(c, date), counts=db.counts(c, date),
                recent=db.recent_singles(c, "cycle"),
                excluded=excluded,
                mv=mv, mv_hidden=hidden)

    @app.route("/quality")
    def quality():
        return _page("quality.html", "quality")

    @app.route("/valuation")
    def valuation():
        return _page("valuation.html", "valuation")

    # 个股页一次只摆一份报告，用标签切换。标签顺序固定（跟导航一致），
    # `?focus=` 只决定"打开时停在哪一页"——从估值页点进来就停在估值。
    TAB_TOOLS = ["quality", "valuation", "cycle"]
    TAB_LABEL = {"quality": "企业质量初筛",
                 "valuation": "估值与机构预期", "cycle": "周期弹性初筛"}

    @app.route("/stock/<symbol>")
    def stock(symbol):
        focus = (request.args.get("focus") or "").strip()
        if focus not in TAB_TOOLS:
            focus = None
        active = focus or TAB_TOOLS[0]
        with conn() as c:
            rows = {t: db.symbol_row(c, t, symbol) for t in db.ORDER}
            if not any(rows.values()):
                abort(404)
            name = next((r.get("name") for r in rows.values() if r and r.get("name")), symbol)
            active_row = rows.get(active)
            return render_template(
                "stock.html", symbol=symbol, name=name, rows=rows,
                active=active, tabs=TAB_TOOLS, tab_label=TAB_LABEL,
                active_row=active_row,
                # 有渲染入参 = 报告由 iframe 请求时现画（页面上标「实时渲染」）；
                # 只有 report_html 的旧行是入库快照，标签栏里如实写明。
                active_live=bool(active_row and db.report_src(active_row)),
                active_label=TAB_LABEL.get(active, ""))


    @app.route("/stock/<symbol>/report/<tool>")
    def stock_report(symbol, tool):
        """单股报告：**每次请求用当前代码重画**（2026-12-05 起实时渲染）。

        入参是工具入库时存下的 `payload.report_src`，渲染器是工具自己的
        （子进程隔离同名 config，见 `web/report.py`）。改模板、加章节立刻生效，
        不用重跑批次。旧行没有入参、或渲染失败 → 退回入库那份 HTML 快照。

        `?run=` 指定哪一次运行：不给就取这只票最近一份，给了就回那一次当时的数据。
        """
        if tool not in db.TOOLS:
            abort(404)
        try:
            run_id = int(request.args.get("run") or 0) or None
        except ValueError:
            run_id = None
        with conn() as c:
            row = (db.row_of_run(c, tool, run_id, symbol) if run_id
                   else db.symbol_row(c, tool, symbol))
            html, live = _report(tool, row, symbol)
        if not html:
            return render_template(
                "error.html", code=404,
                msg="这只票的这条结果里没有渲染入参、也没有原版报告（2026-11-15 之前跑的行，"
                    "或那次渲染失败）。个股页上还能看四边结论和工具明细。"), 404
        resp = Response(html, mimetype="text/html")
        # 给「单独打开」和排障用：是现画的还是入库快照，响应头里能看出来
        resp.headers["X-Report-Rendered"] = "live" if live else "snapshot"
        return resp


    return app


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="python3 -m web", description="results.db 的本地看板（Flask + Chart.js）")
    ap.add_argument("--host", default="127.0.0.1",
                    help="监听地址，默认 127.0.0.1（只本机可访问）")
    ap.add_argument("--port", type=int, default=5000, help="端口，默认 5000")
    ap.add_argument("--db", default=None, help="结果库路径（默认 results.db）")
    ap.add_argument("--debug", action=argparse.BooleanOptionalAction, default=True,
                    help="Flask 调试模式（默认开，改模板/代码自动重载；--no-debug 关闭）")
    a = ap.parse_args(argv)

    app = create_app(a.db)
    print(f"看板：http://{a.host}:{a.port}   （结果库 {app.config['DB_PATH']}）")
    app.run(host=a.host, port=a.port, debug=a.debug)
    return 0


if __name__ == "__main__":                        # pragma: no cover
    raise SystemExit(main())
