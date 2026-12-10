"""综合评估：把四个工具对同一只票的结论并排，算一个**赔率分**再排序。

这一页是什么、不是什么
----------------------
它是**候选池排序器**，不是买入清单。排序靠前的票仍然要自己深入研究才决定。

为什么是「五项等权计数」
------------------------
赔率分只回答一个问题：**小市值、估值低位、周期底部、弹性强、有垄断性，
这只票占了几项**。五项每项 2 分，加一项就 +2；Q、目标价、趋势、V 都
不进总分——Q 是硬门槛和同分参考，其余只做提示。这样不会出现"五项占 4 项
反而排在占 3 项后面"的倒挂。

阈值刻意"模糊"
--------------
`BUY_CUT = 6` 是唯一的切点旋钮：6 分 = 五项里至少占 3 项。每一项是
"是/否"而不是精确分数——这一页给的是**优先级**，不是"合格 / 不合格"的判决。

五项数据的来源（都由工具算好了，这里只读）
------------------------------------------
    市值        `select_result.market_cap_yi`（选股工具），<200 亿算小
    估值低位    `valuation.detail.v.historical` 的 PE/PB/PS 历史分位均值，<50%
    周期底部    `cycle_result.position_label`（产能周转率分位 < 40）
    弹性强      `cycle_result.elastic_label == strong`
    垄断性      `shared.db` 的 `annotation` 表（人工维护）

档位
----
    优先研究   赔率分 ≥ BUY_CUT（≥3 项），且工具没有判回避 / 数据不足
    观察       过了质量硬门槛，但分数不够或工具自己没下结论
    排除       质量已否决（Q < 45 / 命中致命风险）
    待补数据   这一批没有质量结果（工具没跑或这只票失败）
"""
from __future__ import annotations

from . import config
from .config import (
    BUY_CUT, BUY_MCAP_MAX, ELASTIC_CN, ELASTIC_POINTS, ELASTIC_RANK, ELASTIC_TONE,
    MCAP_STEPS, MOAT_NONE, MOAT_UNVERIFIED, NEAR_HIGH, PCT_STEPS,
    PE_PCT_HIGH, Q_HARD, SCORE_MAX, TIERS, V_WEAK,
)
from . import gates as _gates
from .gates import summary as _gate_summary
from . import demand as _demand


def _inner(row: dict) -> dict:
    """工具自己那份原始 payload（原来在 `web/db.py`，同名逻辑）。

    搬过来的原因：`stock_review_assess` 要和 `stock_kline_screen` 平级，就不能反向
    依赖 `web`——`web/__init__.py` 会 import `app`，`app` 又 import 本模块，
    一依赖就成环。逻辑只有五行，复制一份比拉循环导入划算。
    """
    data = row.get("data") or {}
    seen = 0
    while isinstance(data.get("payload"), dict) and seen < 3:
        data = data["payload"]
        seen += 1
    return data


def _has_moat(moat: str) -> bool:
    return bool(moat) and moat not in (MOAT_NONE, MOAT_UNVERIFIED, "未标注")




# ---------------------------------------------------------------- 取字段

def _num(value):
    """payload 里的数可能被写成字符串（老记录），读不出来就算没有。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fundamental_bottom(vdetail: dict, live: dict | None = None) -> dict:
    """估值 payload 里的「4、企业的基本面底」→ 列表那一列要的几行。

    2026-12-09 起 `/review` 多一列「基本面底」：判据直接用估值工具算好的
    `verdict_tone`（`clear` 才算确认），这里只搬字段、不重判一次——
    阈值和三条观察的合成规则都在 `stock_valuation_screen/screen/fundamental_bottom.py`。

    `live` 是 `web.report.fundamental_bottoms()` 用当前代码从 `report_src`
    重算的结果：优先用它，避免页面读入库时那份旧口径（删掉的观察项、旧的组状态）。
    没有 `live` 才退回 `vdetail` 里的快照。

    返回 `available=False` 时页面显示「—」：老行没有这块明细、季度不足 6 期、
    金融股口径不适用，都落在这里，`reason` 说清是哪一种。
    """
    fb = live if isinstance(live, dict) and live else \
        ((vdetail or {}).get("fundamental_bottom") or {})
    if not fb or not fb.get("available"):
        return {"available": False,
                "not_applicable": bool(fb.get("not_applicable")),
                "reason": fb.get("reason") or "",
                "verdict": "", "tone": "", "as_of": "", "groups": []}
    return {
        "available": True,
        "not_applicable": bool(fb.get("not_applicable")),
        "reason": fb.get("reason") or "",
        "verdict": fb.get("verdict") or "",
        "tone": fb.get("verdict_tone") or "",
        "as_of": fb.get("as_of") or "",
        "groups": [{"label": g.get("label") or "",
                    "status": g.get("status_label") or "",
                    "tone": g.get("tone") or "",
                    "headline": g.get("headline") or "",
                    "checks": [{"label": c.get("label") or "",
                                "status": c.get("status_label") or "",
                                "tone": c.get("tone") or "",
                                "value": c.get("value_text") or "",
                                "threshold": c.get("threshold_text") or "",
                                "detail": c.get("detail") or ""}
                               for c in (g.get("checks") or [])
                               if isinstance(c, dict)]}
                   for g in (fb.get("groups") or []) if isinstance(g, dict)],
    }


def _quality(row) -> dict:
    """合并质量行与估值行：Q/风险来自质量，V/结论/历史分位来自估值。

    `fatal` 只在质量内层 payload 里（页面上那一列是 `risks_hit`，含义是"命中几条"，
    分不清哪条是致命的）。买入判断必须看到"哪条"，所以这里往下剥一层。

    质量 `detail`（`stock_quality_screen/screen/detail.py`）：
        risks[]  —— [{group, name, status: hit/watch/unknown/clear}]
        fatal[]  —— 致命项原文
        q.groups[] —— [{label, score, max}]（Q 的分子项）

    估值 `detail`（`stock_valuation_screen/screen/detail.py`）：
        v.historical.metrics[] —— [{key: pe/pb/ps, label, percentile}]
        v.parts[]              —— [{label: 机构目标价空间, raw}]
        decision               —— {label, reason}

    `conclusion` / `reason` 取的是**估值行**的（那是 Q×V 决策），但 Q 那一列
    悬停要的是质量工具自己的结论，所以另存 `q_conclusion` / `q_reason`。
    """
    q = row.get("quality") or {}
    vrow = row.get("valuation") or {}
    if not q:
        return {"q": None, "v": None, "q_grade": "", "v_grade": "",
                "conclusion": "", "reason": "", "risks_hit": None,
                "risks_known": None, "fatal": [], "pct_pe": None,
                "pct_pb": None, "pct_ps": None, "pct_avg": None,
                "trend_bad": [], "has_quality": False,
                "has_valuation": bool(vrow),
                "q_conclusion": "", "q_reason": "", "q_groups": [],
                "q_coverage": None, "v_parts": [], "v_hist": {},
                "v_method": "", "v_coverage": None,
                "v_not_applicable": False, "fb": {}}
    payload = _inner(q)
    fatal = payload.get("fatal") or []
    if isinstance(fatal, str):
        fatal = [fatal]
    detail = payload.get("detail") or {}
    # 2026-12-07 起 V 与历史分位在估值工具的 payload 里；质量行只留 Q/风险。
    vpayload = _inner(vrow) if vrow else {}
    vdetail = vpayload.get("detail") or {}
    hist = (vdetail.get("v") or {}).get("historical") or {}
    pct = {m.get("key"): _num(m.get("percentile"))
           for m in hist.get("metrics") or []}
    have = [x for x in (pct.get("pe"), pct.get("pb"), pct.get("ps")) if x is not None]
    # 趋势：只认"命中"，`watch` 不算坏（工具自己也只是提示）。
    # 这两项是用户观点里"财务要有走好的趋势"的直接对应物。
    trend_bad = [str(x.get("name") or "") for x in detail.get("risks") or []
                 if x.get("status") == "hit"
                 and ("毛利" in str(x.get("name") or "")
                      or "合同负债" in str(x.get("name") or ""))]
    qd = detail.get("q") or {}
    vd = vdetail.get("v") or {}
    return {
        "q": _num(q.get("q")),
        "v": _num(vrow.get("v")),
        "q_grade": q.get("q_grade") or "",
        "v_grade": vrow.get("v_grade") or "",
        "conclusion": vrow.get("conclusion") or "",
        "reason": vrow.get("reason") or "",
        "risks_hit": q.get("risks_hit"),
        "risks_known": q.get("risks_known"),
        "fatal": [str(x) for x in fatal if x],
        "pct_pe": pct.get("pe"), "pct_pb": pct.get("pb"), "pct_ps": pct.get("ps"),
        "pct_avg": (sum(have) / len(have)) if have else None,
        "trend_bad": trend_bad,
        "has_quality": True,
        "has_valuation": bool(vrow),
        # ---- Q / V 两列悬停用：工具自己的结论与分项，展示层只拼文字
        "q_conclusion": q.get("conclusion") or "",
        "q_reason": q.get("reason") or "",
        "q_groups": [{"label": g.get("label"), "score": g.get("score"),
                      "max": g.get("max")}
                     for g in (qd.get("groups") or []) if isinstance(g, dict)],
        "q_coverage": qd.get("coverage"),
        "v_parts": [{"label": p.get("label"), "score": p.get("score"),
                     "weight": p.get("weight", p.get("max")), "raw": p.get("raw")}
                    for p in (vd.get("parts") or []) if isinstance(p, dict)],
        "v_hist": {"median_percentile": hist.get("median_percentile"),
                   "grade": hist.get("grade") or "",
                   "verdict": hist.get("verdict") or "",
                   "available": bool(hist.get("available")),
                   "metrics": [{"label": m.get("label"),
                                "percentile": m.get("percentile")}
                               for m in hist.get("metrics") or []
                               if isinstance(m, dict)]},
        "v_method": vd.get("method_label") or "",
        "v_coverage": vrow.get("coverage"),
        "v_not_applicable": bool(vd.get("not_applicable")),
        "fb": _fundamental_bottom(vdetail, row.get("fb_live")),
    }


def _cycle(row) -> dict:
    """周期行的字段。

    `elastic_label` 的 `na` 归一成空串：`na` 是"工具跑了但算不出来"，
    与"这一批没跑周期"（整行缺失）是两回事，靠 `has_cycle` 区分。
    """
    c = row.get("cycle") or {}
    label = (c.get("elastic_label") or "").lower()
    if label in ("", "na"):
        label = ""
    ratio = _num(c.get("elasticity"))
    # 表格里那一格：「强 5.3×」。弱/不稳定也照样显示原值
    # （弱的 0.68× 比一个"弱"字有信息量）。
    text = ""
    if label:
        text = ELASTIC_CN.get(label, label)
        if ratio is not None:
            text = f"{text} {ratio:.1f}×"
    # 色调跟着"这一关管不管它"走：非周期股的弱/不稳定与本页无关，
    # 涂成橙色会让人以为它拖了后腿（橙色在这页一直是"有问题"的意思）。
    tone = ELASTIC_TONE.get(label, "muted")
    if label and not c.get("is_cycle") and label != "strong":
        tone = "muted"
    return {
        "is_cycle": bool(c.get("is_cycle")),
        "position": (c.get("position_label") or "").lower(),
        "position_pct": _num(c.get("position_pct")),
        "elastic": label,
        "ratio": ratio,
        "text": text,
        "tone": tone,
        "gm_cv": _num(c.get("gm_cv_pct")),
        "has_cycle": bool(c),
    }


def _top(row) -> dict:
    t = row.get("top") or {}
    return {
        "pos250": _num(t.get("pos250")),
        "momentum": t.get("momentum_state") or "",
        "turnover": t.get("turnover_state") or "",
        "earnings": t.get("earnings_state") or "",
        "volume": t.get("volume_state") or "",
        "cycle_state": t.get("cycle_state") or "",
        "pe_pct": _num(t.get("pe_pct")),
        "upside": _num(t.get("target_upside")),
        "has_top": bool(t),
    }


def _select(row) -> dict:
    s = row.get("select") or {}
    return {
        "in_select": bool(s),
        "mcap": _num(s.get("market_cap_yi")),
        "turn_rank": _num(s.get("pool_turnover_rank")),
        "stars": s.get("stars") or "",
        "industry": s.get("industry") or "",
        "vol_multiple": _num(s.get("vol_multiple")),
    }


POSITION_CN = {"low": "低位", "high": "高位", "neutral": "中位", "na": "不适用"}


# ---------------------------------------------------------------- 赔率分

def _steps(value, steps) -> int:
    """分档给分：`value` 落在哪一档就给那一档的分。`None` → 0（不知道不加分）。"""
    if value is None:
        return 0
    for limit, points in steps:
        if value < limit:
            return points
    return 0


def _score(qua: dict, cyc: dict, sel: dict, moat: str) -> dict:
    """赔率分：五项 × 2 分，满分 `SCORE_MAX`（10）。

    只回答"五项里占了几项"：五项同权，加一项就多 2 分，不加就 0 分。
    Q、目标价、趋势、V 都**不进总分**——Q 是硬门槛/同分参考，其余只做提示；
    这样不会出现"4 项反而排在 3 项后面"。

    返回 {'total', 'terms', 'penalties'}；`penalties` 保留为空列表，
    兼容旧的展示层（现在没有扣分项）。
    """
    terms = [
        {"key": "mcap", "label": "市值小",
         "points": _steps(sel["mcap"], MCAP_STEPS),
         "note": "—" if sel["mcap"] is None else f"{sel['mcap']:.0f} 亿"},
        {"key": "value", "label": "估值低位",
         "points": _steps(qua["pct_avg"], PCT_STEPS),
         "note": ("—" if qua["pct_avg"] is None
                  else f"PE/PB/PS 分位均值 {qua['pct_avg']:.0f}%")},
        {"key": "cycle", "label": "周期低位",
         "points": 2 if cyc["is_cycle"] and cyc["position"] == "low" else 0,
         "note": (POSITION_CN.get(cyc["position"], "—") if cyc["is_cycle"]
                  else "非周期股" if cyc["has_cycle"] else "缺周期数据")},
        {"key": "elastic", "label": "盈利弹性",
         "points": ELASTIC_POINTS.get(cyc["elastic"], 0),
         "note": cyc["text"] or "—"},
        {"key": "moat", "label": "垄断性",
         "points": 2 if _has_moat(moat) else 0,
         "note": moat or "未标注"},
    ]

    total = sum(t["points"] for t in terms)
    return {"total": total, "terms": terms, "penalties": []}


# ---------------------------------------------------------------- 提示

def _with_reason(reason: dict, extras: list[dict]) -> list[dict]:
    """「为什么在这一档」那条放最前，后面接这只票**其余全部**提示。

    2026-12-10 之前，灰色行（排除 / 待补数据）的提示列只有一条：
    「Q 不足」或「致命风险」。结果是 Q < 45 的票，趋势走弱、订单还在掉、
    离高点太近这些**照样成立**的证据全被那一格吞掉了——档位是结论，
    提示是证据，结论不该把证据顶掉。现在两样都给，只是排好顺序：
    先讲"为什么在这档"，再讲"还有哪些值得看的地方"。

    同 key 的只留前面那条：「缺估值结论」与「缺 V 分」说的是同一件事。
    另外，**已经因为质量被排除**的票（`out` / `q`）不再挂「工具判回避」：
    那句说的就是刚说过的那件事，两条并排只是把格子挤长。
    """
    out = [reason]
    for n in extras:
        if n["key"] == reason["key"]:
            continue
        if n["key"] == "verdict" and reason["key"] in ("out", "q"):
            continue
        out.append(n)
    return out


def _notes(qua: dict, cyc: dict, top: dict, sel: dict,
           no_v_count: int | None = None,
           order: dict | None = None) -> list[dict]:
    """研究时的提示（**不影响分档**）。每条 {key,label,text,tone}。

    label 是表里那个短胶囊，text 是完整一句话（悬停看）。全部可解释——
    这里出的每一句，用户在个股页都能找到对应的原始结论。

    `order` 是 `demand.judge()` 判好的合同负债方向（订单回升 / 走弱…）。
    它只占「提示」列的一条，和 `/cycle` 页那句限定语同源，
    **不参与赔率分、不改变分档**——这页的排序仍然只看五项。
    """
    out: list[dict] = []
    concl = qua["conclusion"]

    if concl.startswith("回避"):
        out.append({"key": "verdict", "label": "工具判回避", "tone": "warn",
                    "text": qua["reason"] or "质量结论是「回避」，只降档不排除——"
                                             "自己确认它回避的理由是否已经过去"})
    elif concl.startswith("数据不足"):
        out.append({"key": "verdict", "label": "数据不足", "tone": "muted",
                    "text": qua["reason"] or "质量分或估值分算不出来，工具没下结论"})

    if qua["trend_bad"]:
        out.append({"key": "trend", "label": "趋势走弱", "tone": "warn",
                    "text": "命中：" + "；".join(qua["trend_bad"])
                            + "。只做提示，不参与赔率分；下单前自己确认是否已经过去"})

    if qua["v"] is None:
        n_txt = f"本批 {no_v_count} 只如此" if no_v_count else "本批多只如此"
        out.append({"key": "v", "label": "缺 V 分", "tone": "muted",
                    "text": "机构覆盖不到 3 家，估值分算不出来；"
                            f"{n_txt}，多为小市值——所以不扣分，看 PB/PS 分位代替"})
    elif qua["v"] < V_WEAK:
        out.append({"key": "v_low", "label": "V 偏低", "tone": "muted",
                    "text": f"V {qua['v']:.1f} < {V_WEAK:.0f}：只做提示，不参与赔率分；"
                            "低估值分要结合分位和风险项一起看"})

    if cyc["is_cycle"] and cyc["position"] == "high":
        out.append({"key": "cycle", "label": "周期高位", "tone": "warn",
                    "text": "产能周转率已在 60 分位以上：周期的钱主要在低位→高位那一段赚"})
    if not cyc["has_cycle"]:
        out.append({"key": "cycle", "label": "缺周期数据", "tone": "muted",
                    "text": "这一批没跑周期弹性，判断不了它是不是周期股、在周期哪个位置"})
    elif cyc["is_cycle"] and cyc["elastic"] in ("weak", "unstable"):
        if cyc["elastic"] == "unstable":
            out.append({"key": "elastic", "label": "弹性不可信", "tone": "warn",
                        "text": "营收长期走平或季度利润频繁跨零，比值没有意义"
                                "——不是弹性差，是算不出来"})
        else:
            ratio = cyc["ratio"]
            out.append({"key": "elastic", "label": "弹性偏弱", "tone": "muted",
                        "text": f"营业利润对营收的敏感度 "
                                f"{f'{ratio:.1f}×' if ratio is not None else '不到 2×'}"
                                "：营收起来了利润跟不上"})

    # 订单方向（合同负债同比）：放在周期/弹性后面，因为它讲的也是"需求这端
    # 有没有动"。措辞和 `/cycle` 页同一套（`demand.py`），只是这里没位置可并，
    # 单独占一条胶囊，明细放悬停。
    if order:
        out.append({"key": "order", "label": order["label"], "tone": order["tone"],
                    "text": f"{order['detail']}。\n"
                            "这是需求端的方向（预收款先于收入确认），只做提示："
                            "不参与赔率分、不改变分档——订单厚了不等于当期收入已经兑现"})

    if not top["has_top"]:
        out.append({"key": "top", "label": "缺顶部判断", "tone": "muted",
                    "text": "这一批没跑顶部判断，离一年高点还有多少空间不知道"})
    else:
        if top["pos250"] is not None and top["pos250"] > NEAR_HIGH:
            out.append({"key": "pos", "label": "离高点太近", "tone": "muted",
                        "text": f"距 250 日高点 {top['pos250'] * 100:+.1f}%："
                                "不到 -10% 就不算「提前」了"})
        if "高位" in top["momentum"]:
            out.append({"key": "momentum", "label": "动量高位", "tone": "muted",
                        "text": f"动量 {top['momentum']}：已经涨在前头，追高风险"})
        if top["earnings"] == "盈利为负":
            out.append({"key": "earnings", "label": "业绩亏损", "tone": "warn",
                        "text": "业绩因子是「盈利为负」，亏损期不谈估值便宜"})
        if top["pe_pct"] is not None and top["pe_pct"] >= PE_PCT_HIGH:
            out.append({"key": "pe", "label": "PE 历史偏贵", "tone": "muted",
                        "text": f"历史 PE 分位 {top['pe_pct']:.0f}%"
                                f"（高于 {PE_PCT_HIGH:.0f}% 就算贵）"})

    if not sel["in_select"]:
        out.append({"key": "select", "label": "不在选股名单", "tone": "muted",
                    "text": "这只票不是这一批选股选出来的，只是别的工具算过它"})
    return out


def _highlights(qua: dict, cyc: dict, top: dict, sel: dict, moat: str) -> list[dict]:
    """加分项（只做展示，让「为什么值得看」一眼可见）。"""
    out: list[dict] = []
    if moat and _has_moat(moat):
        out.append({"key": "moat", "tone": "good", "text": moat})
    if sel["mcap"] is not None and sel["mcap"] < 200:
        out.append({"key": "mcap", "tone": "good", "text": f"市值 {sel['mcap']:.0f} 亿"})
    if qua["pct_avg"] is not None and qua["pct_avg"] < 50:
        out.append({"key": "value", "tone": "good",
                    "text": f"估值分位 {qua['pct_avg']:.0f}%（低于历史中位）"})
    if cyc["is_cycle"] and cyc["position"] == "low":
        out.append({"key": "cycle", "tone": "good", "text": "周期低位"})
    if cyc["elastic"] == "strong":
        # 非周期股的强 DOL 工具自己就标「①否②强·存疑」（成本与售价联动），
        # 这里照抄它的态度：是好事，但别当成周期弹性来理解。
        out.append({"key": "elastic",
                    "tone": "good" if cyc["is_cycle"] else "info",
                    "text": (f"盈利弹性 {cyc['ratio']:.1f}×" if cyc["ratio"] is not None
                             else "盈利弹性强")
                            + ("" if cyc["is_cycle"] else "·存疑")})
    if top.get("upside") is not None and top["upside"] >= 0.20:
        out.append({"key": "upside", "tone": "good",
                    "text": f"目标价空间 {top['upside'] * 100:+.0f}%"})
    if top.get("earnings") == "加速":
        out.append({"key": "earnings", "tone": "good", "text": "业绩加速"})
    if top.get("volume") == "放量（非高位）":
        out.append({"key": "volume", "tone": "info", "text": "放量（非高位）"})
    if "第二节" in qua["conclusion"]:
        out.append({"key": "sec2", "tone": "info", "text": "第二节有信号"})
    if sel.get("stars"):
        out.append({"key": "stars", "tone": "muted", "text": f"选股 {sel['stars']}"})
    return out[:6]


def evaluate(row: dict, moat: str = "", gates: list[dict] | None = None,
             no_v_count: int | None = None,
             fin: dict | None = None) -> dict:
    """一只票的综合评估结果（纯函数：只吃数据，不碰数据库）。

    `moat` 是这只票的垄断性标注（`shared.db` 的 `annotation`），由 `build()`
    查好传进来——这一层不自己去连库，保持可单测。

    `gates` 是 `gates.check()` 算好的两条硬门槛。它**只做标识**：
    写进 `gates` / `gate_state` 供页面显示，**不改变分档，也不改变排序**。
    这一页原来的名次一动都不动——门槛是给人看的，不是替人下结论的。

    `fin` 是这只票的财务字典（`load.financials()` 的每一项）。这里只用它的
    `cl / cl_prev / rev_q` 算合同负债同比，给「提示」列出一条订单方向——
    和门槛共用一个字典，**不额外查库**。不传就退回原来的行为（没有订单那条）。
    """
    qua, cyc, top, sel = (_quality(row), _cycle(row), _top(row), _select(row))
    scored = _score(qua, cyc, sel, moat)
    gates = list(gates or [])
    gsum = _gate_summary(gates) if gates else None
    # 合同负债 → 订单方向。非周期股没有位置，按 neutral 措辞（订单回升/走弱）。
    order = _demand.judge(
        _demand.metrics(fin.get("cl"), fin.get("cl_prev"), fin.get("rev_q")),
        cyc["position"] or "neutral") if fin else None

    item = {
        "symbol": row["symbol"], "name": row.get("name") or "",
        "q": qua["q"], "v": qua["v"],
        "q_grade": qua["q_grade"], "v_grade": qua["v_grade"],
        "conclusion": qua["conclusion"], "reason": qua["reason"],
        # Q / V 两列悬停看结论：字段原样带过去，拼字在 `web/tips.py`
        "q_conclusion": qua["q_conclusion"], "q_reason": qua["q_reason"],
        "q_groups": qua["q_groups"], "q_coverage": qua["q_coverage"],
        "v_parts": qua["v_parts"], "v_hist": qua["v_hist"],
        "v_method": qua["v_method"], "v_coverage": qua["v_coverage"],
        "v_not_applicable": qua["v_not_applicable"],
        # 「基本面底」那一列：判据直接用估值工具算好的 verdict_tone
        "fb": qua["fb"],
        "fatal": qua["fatal"],
        "moat": moat or "未标注",
        "has_moat": _has_moat(moat),
        "mcap": sel["mcap"],
        "pct_avg": qua["pct_avg"],
        "pct_pe": qua["pct_pe"], "pct_pb": qua["pct_pb"], "pct_ps": qua["pct_ps"],
        "cycle": cyc, "top": top, "select": sel,
        "position_cn": "" if not cyc["is_cycle"]
                       else POSITION_CN.get(cyc["position"], "—"),
        "score": scored["total"], "terms": scored["terms"],
        "penalties": scored["penalties"],
        "gates": gates,
        "gate_state": gsum["overall"] if gsum else "",
        "gate_summary": gsum,
        "notes": [], "highlights": [],
    }
    # 悬停看「这几分是怎么来的」：五项按分数降序（同分保持定义顺序）。
    parts = [f"{t['label']} {t['points']:+d}（{t['note']}）"
             for t in sorted(scored["terms"], key=lambda x: -x["points"]) if t["points"]]
    item["score_text"] = " ｜ ".join(parts) or "五项都没有加分"

    if not qua["has_quality"]:
        tier = "nodata"
        item["notes"] = _with_reason(
            {"key": "q", "label": "缺质量结论", "tone": "muted",
             "text": "这一批没有质量结果（工具没跑或这只票失败）"},
            _notes(qua, cyc, top, sel, no_v_count, order))
    elif not qua["has_valuation"]:
        tier = "watch"
        item["notes"] = _with_reason(
            {"key": "v", "label": "缺估值结论", "tone": "muted",
             "text": "这一批没有估值结果（工具没跑或这只票失败）；"
                     "先跑 ./run.py valuation 再评估"},
            _notes(qua, cyc, top, sel, no_v_count, order))
    elif qua["fatal"]:
        tier = "out"
        names = "；".join(qua["fatal"][:3])
        item["notes"] = _with_reason(
            {"key": "out", "label": "致命风险", "tone": "warn",
             "detail": names, "text": f"命中致命风险：{names}"},
            _notes(qua, cyc, top, sel, no_v_count, order))
    elif qua["q"] is not None and qua["q"] < Q_HARD:
        tier = "out"
        item["notes"] = _with_reason(
            {"key": "out", "label": "Q 不足", "tone": "warn",
             "detail": f"{qua['q']:.1f} < {Q_HARD:.0f}",
             "text": f"质量分 {qua['q']:.1f} 低于 {Q_HARD:.0f}，禁止买入"},
            _notes(qua, cyc, top, sel, no_v_count, order))
    elif qua["conclusion"].startswith("回避"):
        # 工具判回避但 Q 没有低于硬线、也没有致命项：降为观察而不是排除。
        # 用户会在个股页看到回避的理由，自己判断它是否已经过去。
        tier = "watch"
        item["notes"] = _notes(qua, cyc, top, sel, no_v_count, order)
    elif qua["conclusion"].startswith("数据不足"):
        tier = "watch"
        item["notes"] = _notes(qua, cyc, top, sel, no_v_count, order)
    else:
        item["notes"] = _notes(qua, cyc, top, sel, no_v_count, order)
        # 未核实**不挡**买入：工具查不到的事不该替人否决（否则第 3 条
        # 永远是 unknown，整页一只都进不来）。核实过、并明确不过的才挡。
        if (item["score"] >= BUY_CUT
                and sel["mcap"] is not None and sel["mcap"] > BUY_MCAP_MAX):
            # 赔率分够，但市值超过优先研究上限：降为观察，票仍留在全表。
            tier = "watch"
            item["notes"].append({
                "key": "mcap_cap", "label": "市值超上限", "tone": "muted",
                "detail": f"{sel['mcap']:.0f} 亿 > {BUY_MCAP_MAX:.0f} 亿",
                "text": f"市值 {sel['mcap']:.0f} 亿，超过优先研究上限 "
                        f"{BUY_MCAP_MAX:.0f} 亿；赔率分够也不进优先研究，只留在观察档",
            })
        else:
            tier = "buy" if item["score"] >= BUY_CUT else "watch"

    item["tier"] = tier
    item["tier_label"] = TIERS[tier]["label"]
    item["tier_tone"] = TIERS[tier]["tone"]
    item["tier_hint"] = TIERS[tier]["hint"]
    item["highlights"] = _highlights(qua, cyc, top, sel, moat)
    return item


def build(rows: list[dict], moats: dict[str, str] | None = None,
          financials: dict[str, dict] | None = None) -> dict:
    """整批评估：门槛 + 分档 + 排序 + 统计。

    `moats` 是 `{symbol: moat_type}`（`load.moats()` 读 `shared.db` 的 `annotation`）。
    `financials` 是 `{symbol: fin}`（`load.financials()` 读 `finance` 表）。
    两个都可以不传：不传就退回原来的行为（只有质量硬门槛），单测据此稳定。
    """
    known = {str(k).lower(): v for k, v in (moats or {}).items()}
    fins = {str(k).lower(): v for k, v in (financials or {}).items()} \
        if financials is not None else None

    items = []
    # “缺 V 分”的数量是按**本批**算的，不是写死的 63。先扫一遍再生成 notes，
    # 单只 evaluate() 不传时退回“本批多只如此”。
    no_v_count = sum(1 for r in rows if _quality(r)["v"] is None)
    for r in rows:
        sym = str(r.get("symbol") or "").lower()
        gs = _gates.check(fins.get(sym)) if fins is not None else None
        items.append(evaluate(r, known.get(sym, ""), gs, no_v_count,
                              fins.get(sym) if fins is not None else None))

    def key(it):
        tier = TIERS[it["tier"]]["order"]
        if it["tier"] in ("buy", "watch"):
            # 档内按赔率分从高到低；同分看弹性（强的靠前），然后 Q，最后代码。
            # 门槛**不参与排序**：它只是标识，不改变这一页原来的名次。
            return (tier, -it["score"],
                    ELASTIC_RANK.get(it["cycle"]["elastic"], 3),
                    -(it["q"] or 0.0), it["symbol"])
        return (tier, 0, 0, 0.0, it["symbol"])

    items.sort(key=key)
    counts = {k: 0 for k in TIERS}
    for it in items:
        counts[it["tier"]] += 1
    for i, it in enumerate(items, 1):
        it["rank"] = i

    return {
        "rows": items,
        "counts": counts,
        "cut": BUY_CUT,
        "score_max": SCORE_MAX,
        "tiers": [{"key": k, **v, "count": counts[k]} for k, v in
                  sorted(TIERS.items(), key=lambda kv: kv[1]["order"])],
        "buy": [it for it in items if it["tier"] == "buy"],
        "buy_mcap_max": BUY_MCAP_MAX,
        "gate_stats": _gate_stats(items) if fins is not None else [],
        "has_gates": fins is not None,
        "gate_all_pass": sum(1 for it in items if it["gate_state"] == "pass"),
        # 门槛全过的是哪几只——页面上要把名字写出来，光有一个数字没法用。
        "gate_pass_rows": [{"symbol": it["symbol"], "name": it.get("name") or
                            it["symbol"]}
                           for it in items if it["gate_state"] == "pass"],
        "gate_blocked": sum(1 for it in items if it["gate_state"] == "fail"),
        # 没有明确不过、但还有门槛没核实的票，也就是"值得先去看财报的那批"。
        "gate_pending": [it for it in items if it["gate_state"] == "unknown"],
    }


def _gate_stats(items: list[dict]) -> list[dict]:
    """每条门槛各自的通过/不过/未核实只数（页面顶部那几张卡）。"""
    out = []
    for key in config.GATE_KEYS:
        cell = {"pass": 0, "fail": 0, "unknown": 0}
        for it in items:
            for g in it["gates"]:
                if g["key"] == key:
                    cell[g["state"]] += 1
        total = cell["pass"] + cell["fail"] + cell["unknown"]

        def share(n: int) -> int:
            # 整数百分比，给页面上的分段条用；三项四舍五入后可能不正好 100，
            # 但条子按 flex 宽度显示，差 1% 看不出来，也不必替它凑整。
            return round(n / total * 100) if total else 0

        out.append({
            "key": key,
            "label": config.GATE_LABELS[key],
            "short": config.GATE_SHORT[key],
            "rule": config.GATE_RULES[key],
            "pass": cell["pass"], "fail": cell["fail"],
            "unknown": cell["unknown"],
            "total": total,
            "pass_pct": share(cell["pass"]),
            "fail_pct": share(cell["fail"]),
            "unknown_pct": share(cell["unknown"]),
        })
    return out
