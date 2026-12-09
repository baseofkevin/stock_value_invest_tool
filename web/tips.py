"""悬停提示：把每个胶囊背后「为什么是这个结论」拼成多行文本。

为什么单独一个模块
------------------
四个页面（周期 / 质量 / 顶部 / 评估）的胶囊都要"悬停看原因"，而原因来自**同一个
payload 的不同片段**（`cycle.detail.judge`、`quality.detail.q.groups`、
`top.views_full`、评估页的加减分项）。拼文本要处理十几个可空字段和一串缩进，
写在 Jinja 里会变成一片 `{{ x or '—' }}`；写成函数还能单独测。

三条规矩
--------
1. **只读不重算**：所有数字都取自工具写进 payload 的明细，展示层不再判一次
   （ARCHITECTURE.md 原则二：判定只存在工具里）。阈值文案同理，全部读
   `detail.thresholds` 或本页 config，不在这里另立一套数。
2. **缺字段就降级**：老行（2026-12 之前）没有明细，给一句"重跑一次就有"，
   不猜、不留空白。
3. **返回空串表示"没有提示"**：模板据此连 `data-tip` 都不加，免得出现
   "悬停了但什么都没弹"的空气泡。
"""
from __future__ import annotations

from .db import inner


# ---------------------------------------------------------------- 小工具

def _num(value, digits: int = 1) -> str:
    """数字 → 千分位字符串；不能吃的一律 `—`（payload 里老记录有字符串）。"""
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def _signed(value, digits: int = 0, suffix: str = "") -> str:
    try:
        return f"{float(value):+.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return "—"


def _txt(value, dash: str = "—") -> str:
    text = str(value or "").strip()
    return text or dash


def _join(lines) -> str:
    """只丢掉空行——`0` 和 `—` 都要留着，它们是结论不是空白。"""
    return "\n".join(str(x) for x in lines if str(x).strip())


def _pairs(items) -> list:
    """`[[k, v], …]` → 只留成对的；payload 里被手改坏的行不该让页面 500。"""
    return [p for p in (items or []) if isinstance(p, (list, tuple)) and len(p) == 2]


_MISSING = "这一行没有分项明细（{0}），重跑一次 {1} 就有"


# ---------------------------------------------------------------- 周期弹性

#: 判断① 走的是哪条通道。阈值在 `stock_cycle_elastic/config.py`，这里只翻译。
_CHANNEL_CN = {
    "std": "标准差通道（σ 到阈值就认周期股）",
    "cv": "相对波动通道（σ 不到阈值，但 CV 够大）",
}

#: 判断② 「为什么算不出来」的原因码（`stock_cycle_elastic` 写进 payload 的）。
_ELASTIC_WHY = {
    "ok": "比值稳定，可以按阈值判断强弱",
    "near_breakeven": "营业利润反复跨零、贴近盈亏平衡点，分母趋零，比值没有意义",
    "flat_revenue": "营收长期走平，分母趋零，比值没有意义",
    "insufficient": "季度样本不足，算不出可信的比值",
}
_ELASTIC_CN = {"strong": "强", "weak": "弱", "unstable": "不稳定"}
_POS_CN = {"low": "低位", "high": "高位", "neutral": "中位", "na": "不适用"}
_CAP_CN = {"expand": "扩产中", "shrink": "产能在退", "flat": "产能持平"}


def _judge_head(j: dict) -> str:
    """`判断① 是不是周期股` + `是` → 一行标题；名字缺了只摆结果。"""
    name = _txt(j.get("name"))
    result = _txt(j.get("result"))
    return result if name == "—" else f"{name}：{result}"


def cycle(row: dict) -> dict:
    """周期行 → `{cycle, elastic, position}` 三段提示文本。"""
    payload = inner(row) or {}
    detail = payload.get("detail") or {}
    judge = [j for j in (detail.get("judge") or []) if isinstance(j, dict)]
    notes = [str(n) for n in (detail.get("notes") or []) if str(n or "").strip()]
    th = detail.get("thresholds") or {}
    meta = detail.get("meta") or payload.get("meta") or {}
    cyc = payload.get("cycle") or {}
    ela = payload.get("elastic") or {}
    pos = payload.get("position") or {}

    def pick(*words):
        """按关键词把 notes 分给三个判断——工具那边的备注就是这么写的。"""
        return [n for n in notes if any(w in n for w in words)]

    if len(judge) < 3:                            # 老行：只有列上那三个结论
        plain = _join([
            f"判断① 是不是周期股：{'周期股' if row.get('is_cycle') else '非周期'}",
            f"毛利率 σ {_num(row.get('gm_std_pp'), 2)}pp · CV {_num(row.get('gm_cv_pct'))}%"
            f" · 中位 {_num(row.get('gm_median_pct'))}%",
            f"判断② 弹性：{_ELASTIC_CN.get(str(row.get('elastic_label') or ''), '—')}"
            f"（比值 {_num(row.get('elasticity'), 2)}）",
            f"判断③ 周期位置：{_POS_CN.get(str(row.get('position_label') or ''), '—')}"
            f"（产能周转率分位 {_num(row.get('position_pct'))}%）",
            "",
            _MISSING.format("payload 里没有 detail", "cycle"),
        ])
        return {"cycle": plain, "elastic": plain, "position": plain}

    j1, j2, j3 = judge[0], judge[1], judge[2]

    head = [_judge_head(j1),
            f"{_txt(j1.get('metric'), '指标')} {_txt(j1.get('value'))}"]
    if j1.get("detail"):
        head.append(f"  {j1['detail']}")
    if th:
        head.append(f"阈值：σ ≥ {_num(th.get('gm_std'), 1)}pp 算周期股；"
                    f"σ 不到时看 CV ≥ {_num(th.get('gm_cv'), 0)}%")
    if cyc.get("channel"):
        head.append("通道：" + _CHANNEL_CN.get(str(cyc["channel"]), str(cyc["channel"])))
    span = meta.get("quarters")
    if span:
        head.append(f"样本 {span} 个季度"
                    + (f" · 最新 {_txt(meta.get('latest'))}" if meta.get("latest") else ""))
    head += pick("判断①", "周期股")

    elastic = [_judge_head(j2),
               f"{_txt(j2.get('metric'), '指标')} {_txt(j2.get('value'))}"]
    if j2.get("detail"):
        elastic.append(f"  {j2['detail']}")
    if th:
        elastic.append(f"阈值：比值 ≥ {_num(th.get('elastic'), 0)}× 算强、"
                       f"< {_num(th.get('elastic'), 0)}× 算弱；"
                       "分母趋零（利润反复跨零 / 营收走平）判「不稳定」")
    why = _ELASTIC_WHY.get(str(ela.get("reason") or ""))
    if why:
        elastic.append("为什么是这个档：" + why)
    elastic += pick("弹性")

    position = [_judge_head(j3),
                f"{_txt(j3.get('metric'), '指标')} {_txt(j3.get('value'))}"]
    if j3.get("detail"):
        position.append(f"  {j3['detail']}")
    if th:
        position.append(f"阈值：< {_num(th.get('low'), 0)}% 低位 · "
                        f"> {_num(th.get('high'), 0)}% 高位（中间为中位）")
    direction = _CAP_CN.get(str(pos.get("capacity_direction") or ""))
    if direction:
        extra = []
        if pos.get("asset_growth") is not None:
            extra.append(f"近 8 季资产 {_signed(pos['asset_growth'], 0, '%')}")
        if pos.get("revenue_growth") is not None:
            extra.append(f"营收 {_signed(pos['revenue_growth'], 0, '%')}")
        position.append(f"产能方向：{direction}"
                        + (f"（{'、'.join(extra)}）" if extra else ""))
    # 工具那句备注和上面这行说的是同一件事（「产能方向：扩产中，近 8 季资产…」），
    # 两行并排会读成两个结论，所以结构化那行在时就不再重复备注。
    position += [n for n in pick("产能", "位置") if not n.startswith("产能方向")]

    return {"cycle": _join(head), "elastic": _join(elastic),
            "position": _join(position)}


# ---------------------------------------------------------------- 质量初筛

#: 档位 → 色调。库里是中文档位（优秀/良好/中等/…），页面上一律按它上色。
_Q_TONE = {"优秀": "good", "良好": "good", "中等偏上": "info", "中等": "info",
           "合格": "info", "偏弱": "warn", "差": "warn"}
_V_TONE = {"明显低估": "good", "低估": "good", "合理": "info",
           "偏高": "warn", "很贵": "warn", "贵": "warn"}


def _reason_tone(conclusion) -> str:
    """结论 → 胶囊色调。用前缀判断：库里的结论带后缀（「观察，第二节有信号」）。"""
    text = str(conclusion or "")
    if text.startswith("回避"):
        return "warn"
    if text.startswith("数据不足"):
        return "muted"
    if text.startswith("好公司"):
        return "ok"
    if text.startswith("观察"):
        return "info"
    return "info"


def quality(row: dict) -> dict:
    """质量行 → `{q, reason}` 两段提示文本 + 两枚胶囊的色调。

    2026-12-07 拆出估值工具后，质量行不再有 V；这里只拼 Q 分项与风险检查。
    """
    payload = inner(row) or {}
    detail = payload.get("detail") or {}
    qd = detail.get("q") or {}
    groups = [g for g in (qd.get("groups") or []) if isinstance(g, dict)]

    q = [f"质量分 Q {_num(row.get('q'))} · 档位「{_txt(row.get('q_grade'))}」"]
    try:
        if row.get("q") is not None and float(row["q"]) < 45:
            q.append("低于 45 硬地板：质量差（是否买入由估值工具结合 V 判断）")
    except (TypeError, ValueError):
        pass
    if qd.get("coverage") is not None:
        q.append(f"数据覆盖 {_num(qd['coverage'], 0)}%")
    for g in groups:
        q.append(f"{_txt(g.get('label'))} {_num(g.get('score'))}/{_num(g.get('max'), 0)}")
        for sub in g.get("subs") or []:
            if not isinstance(sub, dict):
                continue
            q.append(f"  · {_txt(sub.get('label'))} {_num(sub.get('score'))}"
                     f"/{_num(sub.get('max'), 0)}（{_txt(sub.get('raw'))}）")
    if not groups:
        q += ["", _MISSING.format("payload 里没有 detail.q.groups", "quality")]

    reason = [f"结论：{_txt(row.get('conclusion'))}",
              f"理由：{_txt(row.get('reason'))}"]
    fatal = payload.get("fatal") or []
    if isinstance(fatal, str):
        fatal = [fatal]
    fatal = [str(x) for x in fatal if x]
    if fatal:
        reason.append("致命项：" + "；".join(fatal))
    risks = [r for r in (detail.get("risks") or []) if isinstance(r, dict)]
    hits = [r for r in risks if r.get("status") == "hit"]
    watches = [r for r in risks if r.get("status") == "watch"]
    counts = []
    for key, label in (("risks_hit", "命中"), ("risks_watch", "提示"),
                       ("risks_known", "已核")):
        if row.get(key) is not None:
            counts.append(f"{label} {row[key]}")
    if counts:
        reason.append("风险检查：" + " · ".join(counts))
    for item in hits[:5]:
        reason.append(f"  命中｜{_txt(item.get('name'))}：{_txt(item.get('detail'))}")
    if len(hits) > 5:
        reason.append(f"  （另有 {len(hits) - 5} 条命中，明细见个股页）")
    if watches:
        reason.append("  提示｜" + "、".join(_txt(w.get("name")) for w in watches[:6])
                      + ("…" if len(watches) > 6 else ""))
    if not risks:
        reason.append("（这一行没有风险明细，重跑一次 quality 就有）")

    return {"q": _join(q), "reason": _join(reason),
            "q_tone": _Q_TONE.get(str(row.get("q_grade") or ""), "muted"),
            "reason_tone": _reason_tone(row.get("conclusion"))}


def valuation_reason(row: dict) -> str:
    """估值页「理由」列：只说估值本身，不夹质量结论。

    旧行的 `reason` 是 Q×V 决策理由（“质量偏弱且估值不便宜”）。列表已不展示
    Q / 质量档，理由再写质量就是重复；这里优先取原句里的估值半句，没有就退回
    一个估值分项（目标价 / 预测 PE）做简短说明。
    """
    if row.get("v") is None:
        return "估值分无法计算：机构预期不足，且历史分位/现金底线也不可用"

    reason = str(row.get("reason") or "").strip()
    if "质量与估值" not in reason and "估值" in reason:
        text = reason[reason.index("估值"):].strip("；;，,。 ")
        if text and "质量" not in text and not text.startswith("可"):
            return text

    data = inner(row) or {}
    vd = ((data.get("detail") or {}).get("v") or {})
    parts = [p for p in (vd.get("parts") or []) if isinstance(p, dict)]
    for part in parts:
        raw = str(part.get("raw") or "").strip()
        if "目标价" in raw and "0.00" not in raw and "缺失" not in raw:
            return raw
    for part in parts:
        raw = str(part.get("raw") or "").strip()
        if "PE" in raw and "不参与" not in raw:
            return raw
    return f"估值分 {_num(row.get('v'))}（{_txt(row.get('v_grade'))}）"


def valuation(row: dict) -> dict:
    """估值行 → `{v, q, reason}` 三段提示文本 + 三枚胶囊的色调。"""
    payload = inner(row) or {}
    detail = payload.get("detail") or {}
    vd = detail.get("v") or {}
    qref = detail.get("quality_ref") or {}
    fc = detail.get("forecast") or {}

    v = [f"估值分 V {_num(row.get('v'))} · 档位「{_txt(row.get('v_grade'))}」"]
    method = vd.get("method") or "institution"
    if vd.get("fallback"):
        v.append(f"口径：{_txt(vd.get('method_label'))}（机构预期不足）")
    parts = [p for p in (vd.get("parts") or []) if isinstance(p, dict)]
    for p in parts:
        weight = p.get("weight") if p.get("weight") is not None else p.get("max")
        score = "—" if p.get("score") is None else _num(p.get("score"))
        v.append(f"{_txt(p.get('label'))} {score}/{_num(weight, 0)}"
                 f"（{_txt(p.get('raw'))}）")
    hist = vd.get("historical") or {}
    if hist.get("available"):
        mets = [m for m in (hist.get("metrics") or []) if isinstance(m, dict)]
        if mets:
            v.append("历史分位：" + " · ".join(
                f"{_txt(m.get('label'))} P{_num(m.get('percentile'), 0)}" for m in mets))
        used = "已用于计算 V" if method == "historical_percentile" else "只展示"
        v.append(f"历史分位参考 {_num(hist.get('score'))}/100（{_txt(hist.get('grade'))}，"
                 f"{_txt(hist.get('verdict'))}；样本 {_num(hist.get('sample_weeks'), 0)} 周）· {used}")
    elif method == "historical_percentile" and vd.get("fallback"):
        mets = [m for m in (hist.get("metrics") or []) if isinstance(m, dict)]
        if mets:
            v.append("历史分位（兜底）：" + " · ".join(
                f"{_txt(m.get('label'))} P{_num(m.get('percentile'), 0)}" for m in mets))
        v.append(f"V 用可用分位中位数 {_num(vd.get('score'))}/100 兜底"
                 + (f"；严格参考分未采用：{_txt(hist.get('reason'))}"
                    if hist.get("reason") else ""))
    elif hist.get("reason"):
        v.append(f"历史分位参考不可用：{_txt(hist.get('reason'))}")
    if not parts and not hist.get("available"):
        v += ["", _MISSING.format("payload 里没有 detail.v", "valuation")]

    q = [f"质量分 Q {_num(qref.get('q'))} · 档位「{_txt(qref.get('q_grade'))}」"]
    if qref.get("not_applicable"):
        q.append("金融股不适用：FCF / 速动比率 / 有息负债口径不可比")
    elif not qref.get("available"):
        q.append("这一批没有这只票的质量结果：结论只能是「数据不足」")
    elif qref.get("q") is not None and float(qref["q"]) < 45:
        q.append("低于 45 硬地板：一律回避，估值再便宜也不看")

    reason_text = valuation_reason(row)
    reason = [f"估值理由：{reason_text}"]
    if fc.get("coverage") is not None:
        reason.append(f"机构覆盖 {_num(fc.get('coverage'), 0)} 家"
                      + (f" · 目标价 {_num(fc.get('target_price'), 2)} 元"
                         if fc.get("target_price") is not None else ""))
    rating = fc.get("rating") or {}
    if rating:
        reason.append(f"评级：买入 {_num(rating.get('buy'), 0)} · 增持 "
                      f"{_num(rating.get('increase'), 0)} · 记录 {_num(rating.get('records'), 0)} 条")

    return {"v": _join(v), "q": _join(q), "reason": _join(reason),
            "reason_text": reason_text,
            "v_tone": _V_TONE.get(str(row.get("v_grade") or ""), "muted"),
            "q_tone": _Q_TONE.get(str(row.get("q_grade") or ""), "muted"),
            "reason_tone": _reason_tone(row.get("conclusion"))}


# ---------------------------------------------------------------- 顶部四因子

#: 四因子的 key → 列名。顺序就是页面上那四列的顺序。
_TOP_FACTORS = (("momentum", "动量"), ("turnover", "换手"),
                ("earnings", "业绩"), ("volume", "量价"))


def _state_tail(text: str) -> str:
    """`周期·高位` → `高位`。列头已经写着「周期位置」，不必再重复前缀。"""
    for sep in ("·", "・", "|"):
        if sep in text:
            return text.split(sep, 1)[1]
    return text


def _view_text(view: dict | None, label: str, state_value) -> str:
    """`views_full` 的一片 → 悬停文本：状态 + 一句话结论 + 指标 + 判定说明。"""
    state = _txt(state_value)
    if not view:
        return _join([f"{label} · {state}", "",
                      _MISSING.format("payload 里没有 views_full", "top")])
    lines = [f"{_txt(view.get('title'), label)} · {_txt(view.get('state'), state)}"]
    if view.get("subtitle"):
        lines.append(_txt(view["subtitle"]))
    if view.get("headline"):
        lines.append(_txt(view["headline"]))
    for key, value in _pairs(view.get("metrics")):
        lines.append(f"· {key} {value}")
    for block in view.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        head = _txt(block.get("title"))
        sub = _txt(block.get("subtitle"), "")
        results = "｜".join(f"{k} {val}" for k, val in _pairs(block.get("results")))
        if results:
            # 副标题自己常带括号（「单季营业收入（不是累计）」），用「·」分隔，
            # 免得套成两层括号（营收（单季营业收入（不是累计）））。
            lines.append(f"{head} · {sub}：{results}" if sub else f"{head}：{results}")
    if view.get("note"):
        lines.append("说明：" + _txt(view["note"]))
    return _join(lines)


def _top_cycle(row: dict, payload: dict) -> str:
    """顶部页的「周期位置」格：位置 + 产能分位 + 毛利率波动 + 弹性。"""
    state = _txt(row.get("cycle_state"), "")
    info = (payload.get("extras") or {}).get("cycle") or {}
    label = _state_tail(state)
    if not info:
        if not state:
            return ""
        return _join([f"周期位置：{label}", "",
                      "这一行的 payload 里没有周期明细（extras.cycle 为空）"])
    lines = [f"周期位置：{label or '—'}"]
    if info.get("position_pct") is not None:
        lines.append(f"产能周转率分位 {_num(info['position_pct'])}%"
                     "（< 40% 低位 · > 60% 高位）")
    wave = []
    if info.get("gm_std") is not None:
        wave.append(f"σ {_num(info['gm_std'], 2)}pp")
    if info.get("gm_cv") is not None:
        wave.append(f"CV {_num(info['gm_cv'])}%")
    if info.get("gm_median") is not None:
        wave.append(f"中位 {_num(info['gm_median'])}%")
    if wave:
        lines.append("毛利率波动：" + " · ".join(wave)
                     + (f"（{info['quarters']} 个季度）" if info.get("quarters") else ""))
    if info.get("elastic_label"):
        lines.append(f"盈利弹性：{_txt(info.get('elastic_label'))}"
                     + (f"（比值 {_num(info['elastic'], 2)}×）"
                        if info.get("elastic") is not None else ""))
    lines.append("这一格只是位置背景，不参与四因子结论，也不合并成一个总分")
    return _join(lines)


def top(row: dict) -> dict:
    """顶部行 → `{momentum, turnover, earnings, volume, cycle}`。"""
    payload = inner(row) or {}
    views = [v for v in (payload.get("views_full") or []) if isinstance(v, dict)]
    by_key = {str(v.get("key") or ""): v for v in views}
    states = {"momentum": row.get("momentum_state"),
              "turnover": row.get("turnover_state"),
              "earnings": row.get("earnings_state"),
              "volume": row.get("volume_state")}
    out = {key: _view_text(by_key.get(key), label, states.get(key))
           for key, label in _TOP_FACTORS}
    out["cycle"] = _top_cycle(row, payload)
    return out


# ---------------------------------------------------------------- 综合评估


def _cell_q(item: dict) -> str:
    """评估页 Q 那一格的悬停：质量工具自己的结论 + 分项。

    只读 `item` 里已带过来的字段（`review._quality()` 从质量 payload 抄的），
    这里不重新判一次档——「优秀/差」是质量工具的，不是这一层的。
    """
    q = item.get("q")
    if q is None:
        return _join(["质量分 Q：—",
                      "这一批没有这只票的质量结果（或 Q 算不出来）",
                      "重跑一次 quality 就有，质量与风险检查不受影响"])
    lines = [f"质量分 Q {_num(q)} · 档位「{_txt(item.get('q_grade'))}」"]
    if item.get("q_conclusion"):
        lines.append("结论：" + _txt(item["q_conclusion"]))
    if item.get("q_reason"):
        lines.append("理由：" + _txt(item["q_reason"]))
    groups = [g for g in (item.get("q_groups") or []) if isinstance(g, dict)]
    if groups:
        lines.append("分项：" + " · ".join(
            f"{_txt(g.get('label'))} {_num(g.get('score'))}/{_num(g.get('max'), 0)}"
            for g in groups))
    if not item.get("q_reason") and item.get("q_coverage") is not None:
        lines.append(f"数据覆盖 {_num(item['q_coverage'], 0)}%")
    lines.append("这一格只看企业质量；低于 45 是这一页的排除地板")
    return _join(lines)


def _cell_v(item: dict) -> str:
    """评估页 V 那一格的悬停：纯估值结论（分档 + 历史分位 + 分项）。

    与个股估值页同一个口径：**不带 Q、不带买卖动作**。`item['conclusion']`
    是 Q×V 决策（回避 / 观察…），这里刻意不用它，否则等于把质量塞进估值格。
    """
    v = item.get("v")
    if v is None:
        if item.get("v_not_applicable"):
            return _join(["估值分 V：— · 金融股不适用",
                          "银行/保险/券商不套 FCF 与扣现金 PE，估值分不给"])
        return _join(["估值分 V：—",
                      "机构覆盖不足，历史分位与现金底线也不可用，估值分算不出来",
                      "个股估值页会写明缺的是哪一块，缺 V 不扣这一页的分"])
    head = f"估值分 V {_num(v)} · 档位「{_txt(item.get('v_grade'))}」"
    if item.get("v_method"):
        head += f"（{_txt(item['v_method'])}）"
    lines = [head]
    hist = item.get("v_hist") or {}
    mets = [m for m in (hist.get("metrics") or []) if isinstance(m, dict)]
    if mets:
        line = "历史分位：" + " · ".join(
            f"{_txt(m.get('label'))} P{_num(m.get('percentile'), 0)}" for m in mets)
        tail = []
        if hist.get("median_percentile") is not None:
            tail.append(f"中位 P{_num(hist['median_percentile'], 0)}")
        for key in ("grade", "verdict"):
            if hist.get(key):
                tail.append(_txt(hist[key]))
        if tail:
            line += "（" + " · ".join(tail) + "）"
        lines.append(line)
    parts = [p for p in (item.get("v_parts") or []) if isinstance(p, dict)]
    if parts:
        # 一项一行：得分/权重 + 原始值。挤成一行会读不动（六项 raw 都带括号）。
        lines.append("分项（得分/权重）：")
        for part in parts:
            raw = _txt(part.get("raw"), "")
            lines.append(
                f"  · {_txt(part.get('label'))} "
                f"{_num(part.get('score'))}/{_num(part.get('weight'), 0)}"
                + (f"（{raw}）" if raw else ""))
    if item.get("v_coverage") is not None:
        lines.append(f"机构覆盖 {_num(item['v_coverage'], 0)} 家"
                     "（少于 3 家时机构预期只当参考）")
    lines.append("只看估值分，不含企业质量——买卖判断看评级档，不是这一格")
    return _join(lines)


def _cell_fb(item: dict) -> tuple[str, str, str]:
    """「基本面底」那一格 → `(显示字, 色调, 悬停全文)`。

    判据是估值工具「4、企业的基本面底」的 `verdict_tone`，这里只翻译成
    **确认 / 恶化 / 未确认 / —**：

    * `clear`（至少两项确认，且没有继续恶化）→ 确认；
    * `hit`（仍在恶化/异常）→ 恶化；
    * `watch`（方向不明）/ `unknown`（确认项不足）→ 未确认；
    * 不适用、季度不足、老行没有这块明细 → —（灰），悬停说清是哪一种。

    「未确认」不等于「确认不是底」：这一列问的是"基本面底确认了吗"，没确认
    就单列「未确认」，不再把它和「恶化」压成同一个「否」。
    """
    fb = item.get("fb") or {}
    if not fb.get("available"):
        if fb.get("not_applicable"):
            return ("—", "muted", _join([
                "基本面底：不适用",
                "金融股不套这套口径（单季经营现金流、应收与存货不可比）"]))
        lines = ["基本面底：没有明细"]
        if fb.get("reason"):
            lines.append("原因：" + _txt(fb["reason"]))
        lines.append("老行（2026-12 以前）里没有这块，重跑一次 valuation 就有")
        return ("—", "muted", _join(lines))

    tone = str(fb.get("tone") or "")
    label = {"clear": "确认", "hit": "恶化",
             "watch": "未确认", "unknown": "未确认"}.get(tone, "—")
    chip = {"clear": "good", "hit": "bad",
            "watch": "warn", "unknown": "muted"}.get(tone, "muted")
    head = {"clear": "确认止跌", "hit": "仍在恶化 / 有异常",
            "watch": "方向不明，未确认", "unknown": "数据不足，未确认"}.get(tone, "—")
    lines = [f"基本面底：{head}"
             + (f"　截至 {_txt(fb['as_of'])}" if fb.get("as_of") else "")]
    if fb.get("verdict"):
        lines.append("结论：" + _txt(fb["verdict"]))
    for group in fb.get("groups") or []:
        if not isinstance(group, dict):
            continue
        lines.append(f"{_txt(group.get('label'))} · {_txt(group.get('status'))}")
        for check in (group.get("checks") or [])[:3]:
            if not isinstance(check, dict):
                continue
            value = _txt(check.get("value"))
            bit = f"  · {_txt(check.get('label'))} {value}"
            # 「数据不足（数据不足）」这种重复没意义，状态和读数一样就不再加括号
            status = _txt(check.get("status"), "")
            if status and status not in value:
                bit += f"（{status}）"
            if check.get("detail"):
                bit += "　" + _txt(check["detail"])
            lines.append(bit)
    lines.append("判据来自估值页「4、企业的基本面底」，只看边际方向，"
                 "不参与赔率分，也不进 Q / V")
    return (label, chip, _join(lines))


def review(item: dict, cut=None, score_max=None) -> dict:
    """评估页一只票 → `{tier, cycle, elastic, moat, q, v, fb_*}`。

    `item` 就是 `review.build()` 里那一项（纯 dict，已经算好），这里只拼文字：
    分档规则和加减分**在 `stock_review_assess` 里**，这一层一个字都不重新判。
    `q` / `v` 是表里 Q、V 两个数字格的悬停文本；`fb_label / fb_tone / fb_tip`
    是「基本面底」那一格的字、色调与悬停全文（都按 2026-12-09 的需求加）。
    """
    tier = _txt(item.get("tier_label"))
    lines = [f"评级：{tier}"]
    if item.get("tier_hint"):
        lines.append("含义：" + _txt(item["tier_hint"]))

    parts = []
    if item.get("score") is not None:
        parts.append(f"赔率分 {item['score']}"
                     + (f"/{score_max}" if score_max else "")
                     + (f"（切点 {cut}）" if cut else ""))
    if item.get("q") is not None:
        parts.append(f"Q {_num(item['q'])}")
    if item.get("v") is not None:
        parts.append(f"V {_num(item['v'])}")
    if item.get("mcap") is not None:
        parts.append(f"市值 {_num(item['mcap'], 0)} 亿")
    if parts:
        lines.append(" ｜ ".join(parts))

    terms = [t for t in (item.get("terms") or []) if isinstance(t, dict) and t.get("points")]
    if terms:
        terms.sort(key=lambda t: -t["points"])
        lines.append("五项加分：" + " ｜ ".join(
            f"{_txt(t.get('label'))} {t['points']:+d}（{_txt(t.get('note'), '—')}）"
            for t in terms))
    else:
        lines.append("五项加分：这一只一项都没占")
    lines.append("Q / 目标价 / 趋势 / V 只做提示，不参与赔率分。")

    notes = [n for n in (item.get("notes") or []) if n.get("label")]
    if notes:
        lines.append("提示（不影响档位）：")
        for note in notes[:6]:
            lines.append(f"  · {note['label']}：{_txt(note.get('text'))}")
        if len(notes) > 6:
            lines.append(f"  （另有 {len(notes) - 6} 条，见全表「提示」列）")
    tier_text = _join(lines)

    cyc = item.get("cycle") or {}
    if not cyc.get("has_cycle"):
        cycle_text = "这一批没跑周期弹性，判断不了它是不是周期股、在周期哪个位置"
    elif not cyc.get("is_cycle"):
        bits = ["非周期股：判断① 不成立（毛利率波动不到周期股阈值）"]
        if cyc.get("gm_cv") is not None:
            bits.append(f"毛利率 CV {_num(cyc['gm_cv'])}%")
        cycle_text = _join(bits)
    else:
        bits = [f"周期位置：{_txt(item.get('position_cn'))}"]
        if cyc.get("position_pct") is not None:
            bits.append(f"产能周转率分位 {_num(cyc['position_pct'])}%"
                        "（< 40% 低位 · > 60% 高位）")
        if cyc.get("gm_cv") is not None:
            bits.append(f"毛利率 CV {_num(cyc['gm_cv'])}%")
        cycle_text = _join(bits)

    label = str(cyc.get("elastic") or "")
    if not label:
        elastic_text = ("这一批算不出营业利润/营收的增速比值（营收走平或利润跨零），"
                        "弹性不给分——「算不出来」不等于「差」")
    else:
        bits = [f"盈利弹性：{_txt(cyc.get('text') or _ELASTIC_CN.get(label, label))}"]
        bits.append("比值 = 营业利润增速 ÷ 营收增速 的中位数（DOL），≥ 2× 才算强")
        if not cyc.get("is_cycle") and label == "strong":
            bits.append("非周期股的强弹性只说明固定成本占比高（经营杠杆），"
                        "工具自己标「·存疑」，别当成周期弹性来理解")
        elif not cyc.get("is_cycle"):
            bits.append("非周期股：这一格灰色是「与本页无关」，不是差评，也不倒扣分")
        elastic_text = _join(bits)

    moat = _txt(item.get("moat"), "未标注")
    if item.get("has_moat"):
        moat_text = _join([
            f"垄断性：{moat}",
            "来源：shared.db 的 annotation 表（人工维护的垄断性标注），有标注 +2 分",
        ])
    elif moat == "待核实":
        moat_text = _join([
            "垄断性：待核实",
            "已有记录、还没核实——全市场铺开后的默认状态，0 分，不参与打分也不扣分",
        ])
    elif moat == "无标注":
        moat_text = _join([
            "垄断性：无标注",
            "查过、没发现垄断性：这是结论，不是数据缺口，0 分",
        ])
    else:
        moat_text = _join([
            f"垄断性：{moat}",
            "annotation 表里没有这只票，还没核实过，0 分",
        ])

    fb_label, fb_tone, fb_tip = _cell_fb(item)
    return {"tier": tier_text, "cycle": cycle_text,
            "elastic": elastic_text, "moat": moat_text,
            "q": _cell_q(item), "v": _cell_v(item),
            "fb_label": fb_label, "fb_tone": fb_tone, "fb_tip": fb_tip}


#: 「为什么值得看」那一列的胶囊。key 与 `review._highlights()` 里的一致，
#: 这里只补"凭什么给它"——分值档位在 `stock_review_assess/config.py`。
_HIGHLIGHT_HEAD = {
    "moat": "垄断性标注",
    "mcap": "市值小",
    "value": "估值分位低",
    "cycle": "周期低位",
    "elastic": "盈利弹性",
    "upside": "目标价空间",
    "earnings": "业绩因子",
    "volume": "量价因子",
    "sec2": "第二节有信号",
    "stars": "选股星级",
}


def highlight(key: str, item: dict) -> str:
    """「为什么值得看」里的一枚胶囊 → 悬停文本（它凭什么出现在这里）。

    胶囊本身只有几个字（「市值 45 亿」「估值分位 23%」），这里补：这个数怎么读、
    落在哪一档、加了几分——分值口径取自 `stock_review_assess`，不另立一套。
    """
    key = str(key or "")
    head = _HIGHLIGHT_HEAD.get(key, "加分项")
    cyc = item.get("cycle") or {}
    top = item.get("top") or {}
    sel = item.get("select") or {}

    if key == "moat":
        return _join([f"{head}：{_txt(item.get('moat'))}",
                      "来源：shared.db 的 annotation 表（人工维护的垄断性标注）",
                      "有标注 +2 分；「无标注」是查过没有，不扣分"])
    if key == "mcap":
        return _join([f"{head}：{_num(item.get('mcap'), 0)} 亿（选股工具算的启动日快照）",
                      "赔率分：<200 亿 +2 · 更大或没有市值 0（五项等权）",
                      "小市值是「赔率高」的一面，同时也是风险——盘子小、流动性差"])
    if key == "value":
        bits = [f"{head}：PE / PB / PS 三项历史分位的均值 {_num(item.get('pct_avg'), 0)}%"]
        parts = []
        for key_, label in (("pct_pe", "PE"), ("pct_pb", "PB"), ("pct_ps", "PS")):
            if item.get(key_) is not None:
                parts.append(f"{label} P{_num(item[key_], 0)}")
        if parts:
            bits.append("分项：" + " · ".join(parts))
        bits.append("赔率分：均值 <50% +2；≥50% 0（五项等权，越低越便宜）")
        return _join(bits)
    if key == "cycle":
        bits = [f"{head}：产能周转率分位 {_num(cyc.get('position_pct'))}%"]
        bits.append("周期股且分位 < 40% 才算低位，+2 分（五项等权）")
        bits.append("低位的含义是「产能利用在自身历史的底部」，不是股价便宜")
        return _join(bits)
    if key == "elastic":
        text = _txt(cyc.get("text") or "")
        bits = [f"{head}：{text or '—'}"]
        bits.append("比值 = 营业利润增速 ÷ 营收增速 的中位数（DOL），≥ 2× 算强，+2 分；不稳定/弱 0 分")
        if not cyc.get("is_cycle"):
            bits.append("非周期股的强弹性只说明固定成本占比高（经营杠杆），"
                        "不是「周期反转时利润弹得快」——所以标「·存疑」")
        return _join(bits)
    if key == "upside":
        upside = None if top.get("upside") is None else float(top["upside"]) * 100
        bits = [f"{head}：{_signed(upside, 0, '%')}"
                "（机构目标价 ÷ 现价 − 1）"]
        bits.append("只做提示，不参与赔率分；因为机构覆盖不全，放进总分会让没覆盖的票吃亏")
        return _join(bits)
    if key == "earnings":
        return _join([f"{head}：{_txt(top.get('earnings'))}",
                      "顶部判断的业绩因子是按单季归母净利润的同比 / 环比加速度判的，"
                      "和成长股门槛里的「扣非」不是同一个数"])
    if key == "volume":
        return _join([f"{head}：{_txt(top.get('volume'))}",
                      "看 5 日 / 20 日均量比与 5 日振幅，"
                      "同样放量在「高位」与「非高位」含义相反"])
    if key == "sec2":
        return _join([f"{head}",
                      "质量工具第二节（风险检查）里有命中项，结论因此降了一档",
                      "它是研究入口不是判决：去个股页看命中项原文，再决定"])
    if key == "stars":
        stars = str(sel.get("stars") or "")
        bits = [f"{head}：{stars or '—'}",
                "池内换手分位排序的档位：前 20% 三星、前 40% 两星、前 60% 一星",
                "只做排序，不剔除任何票"]
        if sel.get("turn_rank") is not None:
            bits.append(f"本池换手分位 {_num(sel['turn_rank'], 1)}")
        return _join(bits)
    return _join([head, _txt(item.get("name"))])
