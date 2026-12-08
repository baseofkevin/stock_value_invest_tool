# -*- coding: utf-8 -*-
"""第二节新增的「4象限企业发展趋势解读」：科目往哪走 × 营收方向 × 毛利率方向 → 一句读法。

## 为什么要这一块

第二节原有 14 项检查回答的是「哪条线被踩了」，第一节的五年轨迹表回答的是
「数字是多少」。中间缺一层：**同一个科目变动，在不同营收/毛利走势下含义完全
相反**——应收账期拉长，在营收毛利双升时是「用账期换业绩」（可接受），在量价
齐跌时就是「客户付不出钱」（要减值）。只看变动方向不看背景，等于把两种事说成
一句「应收增加」。

本模块把那个二维交叉做出来，并且再做一步横向校验（`_conflicts`）：单看科目
会漏掉「现金和短债同时增加」这类组合信号。

## 口径（报告里也要照这段写）

* 期别按“年报优先、半年报兜底”：当年年报已出 → 当年年报 vs 上一年年报；
  年报未出 → 当年半年报 vs 上年半年报（即使三季报已出也不用三季报）。跨期不做 TTM。
* 周转天数分母用 `营业收入 ×(1 − 毛利率)` 估营业成本（上游不单独给营业成本）；
  应收天数分母用营业收入。和第一节毛利率同源，不另立口径。
* **长期借款**上游 balance 没有 `LongTermLoan` 字段，用
  `有息负债 − 短期借款 − 一年内到期` 派生，标签写「长期有息负债」，派生值为负
  视为口径不一致、不给结论。
* 折旧费用没有独立字段，所以图片里「固定资产/折旧费用/销售费用」一行拆成
  「固定资产+在建工程」与「销售费用」两行。
* 小基数保护沿用 score.py 的门槛：应收占营收 < `AR_BASE_RATIO_MIN`、
  存货占营收 < `INV_MATERIAL_RATIO` 时天数不解读（否则几千万的科目也能造出
  几十天的变动）。
* 只展示、**不进 Q 分**，也不改动任何风险检查的阈值与结论。
"""
from __future__ import annotations

from typing import Any

import config

# 象限：(标签, 一句话结论)
QUADRANTS: dict[str, tuple[str, str]] = {
    "up_up": ("量价齐升",
              "营收与毛利率同向上升，是最干净的增长形态；科目变动多在为下一轮做准备。"),
    "up_down": ("增收不增利",
                "营收在涨但毛利率在掉，增长是拿价格或成本换来的；"
                "科目变动要区分「为收入让利」和「收不回来」。"),
    "down_up": ("收缩提毛利",
                "收入在退但毛利率在升，多是砍掉低毛利业务或提价，规模与利润率反向；"
                "科目变动要区分「主动收缩」和「被动失血」。"),
    "down_down": ("量价齐跌",
                  "营收与毛利率同时下行，经营在退坡；"
                  "科目变动要区分「主动收缩」和「被动积压」。"),
    "flat": ("横盘",
             "营收与毛利率的变动都在阈值内，本节只列数值，不做象限解读。"),
    "unknown": ("数据不足", "营收或毛利率缺失，无法定位象限，只列科目数值。"),
}

MOVE_LABEL = {"up": "增加", "down": "减少", "flat": "持平", None: "数据不足"}

#: 报告期月份日 → 中文期别 / 期间天数（周转天数要按**期间长度**年化）。
#: 半年报只有半年收入，若仍按 365 天折算，存货天数会凭空翻倍，看起来像积压。
PERIOD_DAYS = {"03-31": 90, "06-30": 181, "09-30": 273, "12-31": 365}

#: 科目 → (显示名, 口径类型)。money = 金额（亿），days = 天数。
SUBJECTS: tuple[tuple[str, str, str], ...] = (
    ("cash", "现金（货币资金）", "money"),
    ("ar_days", "应收账款周转天数", "days"),
    ("inv_days", "存货周转天数", "days"),
    ("ap_days", "应付账款周转天数", "days"),
    ("fixed", "固定资产＋在建工程", "money"),
    ("sell", "销售费用", "money"),
    ("short_debt", "短期有息负债（含一年内到期）", "money"),
    ("long_debt", "长期有息负债（派生）", "money"),
    ("contract", "合同负债＋预收款项", "money"),
)

#: 小基数保护：科目 → (门槛, 占比说明)。占比低于门槛时天数/金额变动不解读。
_THIN: dict[str, tuple[float, str]] = {
    "ar_days": (config.AR_BASE_RATIO_MIN, "应收占营收"),
    "inv_days": (config.INV_MATERIAL_RATIO, "存货占营收"),
    "ap_days": (config.INV_MATERIAL_RATIO, "应付占营收"),
}

#: 逐科目读法：subject → move(up/down) → 象限 → 一句解读（报告体，30–45 字/条）。
READS: dict[str, dict[str, dict[str, str]]] = {
    "cash": {
        "up": {
            "up_up": "留存现金增厚，配合双升，是内生造血；若同期还在扩产，属于有备而来。",
            "up_down": "收入在涨但毛利率在掉，现金却仍增厚：先看是占款撑起来的，还是把利润换成了现金。",
            "down_up": "收缩期现金反而变多，多是砍掉低毛利业务、压缩营运资金回笼的钱，不是新增长。",
            "down_down": "量价齐跌还攒下现金，通常靠降本、清库存、压费用，是过冬的钱，不是经营改善。",
        },
        "down": {
            "up_up": "增长期现金下降，钱被应收、存货和扩产吃掉了；看固定资产与在建工程是否同步扩大。",
            "up_down": "增收不增利、现金也在减少：增长既没换来利润，也没换来现金，最需要追问的组合。",
            "down_up": "规模在退、现金也在减，先看借款是否偿还（去杠杆），否则是纯粹的失血。",
            "down_down": "量价齐跌且现金消耗，先分清是还债（去杠杆）、扩产，还是经营失血，"
                         "配合借款与经营现金流一起看，别只看现余额。",
        },
    },
    "ar_days": {
        "up": {
            "up_up": "收入增长伴随账期拉长，增长里有赊销成分；增速差连年超 15pct 时要打折看。",
            "up_down": "为了冲量放宽账期，毛利率同时下滑，等于用价格和账期双重让利换收入。",
            "down_up": "收入在退、账期却在延长：要么为保订单放宽信用，要么回款能力变差，两者都要追问。",
            "down_down": "量价齐跌而账期拉长，是最差的组合：客户付不出钱、收入还在掉，减值风险上升。",
        },
        "down": {
            "up_up": "账期缩短，说明产品紧俏或客户结构改善，是增长质量最好的一种印证。",
            "up_down": "以价换量但账期在缩短，让利换来的是现款，现金流没被赊销拖住。",
            "down_up": "收缩提毛利、账期还缩短，说明在做客户筛选，主动放弃低质量的赊销订单。",
            "down_down": "收入下滑但钱收得更快，是清欠回笼；反过来说，未来可确认的收入也在减少。",
        },
    },
    "inv_days": {
        "up": {
            "up_up": "增长期备货加长，可能是接单备货，也可能是需求预判过乐观；对照合同负债看订单。",
            "up_down": "毛利率下滑而存货变慢，多为降价去库存没走通，库存减值压力要盯。",
            "down_up": "收入在退、存货变慢，高端化减 SKU 的解释是否成立，看下一期收入能否止跌。",
            "down_down": "量价齐跌且库存积压，是典型滞销形态，先看存货跌价准备与库龄结构。",
        },
        "down": {
            "up_up": "存货周转加快，配合双升，是供不应求或效率提升，最健康的组合。",
            "up_down": "以量补价、库存还在下降，说明走量是真的，代价是毛利率。",
            "down_up": "收缩期库存快速出清，配合毛利上升，是砍掉低毛利品类的直接结果。",
            "down_down": "量价齐跌但库存转快，注意是主动不进货（收缩）还是已无货可卖。",
        },
    },
    "ap_days": {
        "up": {
            "up_up": "增长期同时占用上游资金，产业链地位强；但要区分议价能力和被动拖欠。",
            "up_down": "毛利率下滑却在延长付款，利润里有一部分是占用供应商的钱，不是经营改善。",
            "down_up": "收入在退、毛利在升、付款却在拖长：提价与占款并存，利润质量看现金流验证。",
            "down_down": "量价齐跌还拖长付款，多是被动占款（自己没钱付），供应商关系风险上升。",
        },
        "down": {
            "up_up": "增长期反而缩短付款，说明现金充裕或上游更强势，注意毛利率是否被上游挤压。",
            "up_down": "以价换量还要现付上游，两头受挤，利润与现金同时承压。",
            "down_up": "收缩期缩短账期，是在维护供应链关系，也可能上游同步收缩、不给账期。",
            "down_down": "量价齐跌且付款加快，现金流出压力集中，最需要看现金短债比。",
        },
    },
    "fixed": {
        "up": {
            "up_up": "双升期扩产，是产能跟上需求；看在建工程转固节奏，2–3 年后折旧会压利润。",
            "up_down": "增收不增利还在扩产，等于用更低的毛利率摊更重的折旧，风险落在两年后。",
            "down_up": "收入在退仍扩产，投入与收入背离；要么赌下一轮需求，要么在建工程迟迟不转固。",
            "down_down": "量价齐跌还在扩产，是最需要警惕的资本开支，先看在建工程进度与资金来源。",
        },
        "down": {
            "up_up": "双升期固定资产反降，可能是轻资产化或资产处置，确认是否存在产能瓶颈。",
            "up_down": "以量补价、产能却在收缩，增长靠现有产能硬撑，持续性存疑。",
            "down_up": "收缩期剥离资产并提毛利，是主动瘦身，看收入是否会再下台阶。",
            "down_down": "量价齐跌并收缩资本开支，是保命式经营，短期护现金流、长期失去增长引擎。",
        },
    },
    "sell": {
        "up": {
            "up_up": "增长期加大销售投入，投产比看收入增速是否高于费用增速。",
            "up_down": "毛利率在掉、销售费用还在加，是靠费用买增长，利润被两头挤。",
            "down_up": "收入下滑还加销售费用，投入没换来收入，费用率上升要盯。",
            "down_down": "量价齐跌仍加费用，多为清库存或抢份额，短期利润会更难看。",
        },
        "down": {
            "up_up": "双升期费用反而下降，是效率提升或品牌拉动，最理想的费用杠杆。",
            "up_down": "增收不增利但在砍费用，说明利润是省出来的，不可持续。",
            "down_up": "收缩期砍销售费用，短期护利润，长期看是否让出份额。",
            "down_down": "量价齐跌并砍费用，是全面收缩，注意收入会否因投入不足再下台阶。",
        },
    },
    "short_debt": {
        "up": {
            "up_up": "增长期加短期借款，是营运资金或扩产备款；与现金同时增加时警惕存贷双高。",
            "up_down": "增收不增利还靠短债撑营运资金，一旦回款变慢就会紧张。",
            "down_up": "收入在退、短债在增，是拿借款补经营缺口，最需要看现金短债比。",
            "down_down": "量价齐跌还加短债，属于借新还旧或续命，风险最高的一格。",
        },
        "down": {
            "up_up": "增长期主动还短债，资产负债表在改善，配合现金增加更可信。",
            "up_down": "以价换量同时降短债，是用利润换安全，方向对但代价明确。",
            "down_up": "收缩期还债去杠杆，与现金充裕一致，是主动过冬。",
            "down_down": "量价齐跌还在还债，可能是被银行收贷，也可能是彻底收缩，看长期负债是否接续。",
        },
    },
    "long_debt": {
        "up": {
            "up_up": "双升期上长期项目贷，期限与项目匹配，属正常扩产融资。",
            "up_down": "增收不增利却上长期负债，未来利息与折旧双压，利润弹性向下。",
            "down_up": "收入在退仍增加长期负债，是赌下一轮周期，先看项目投产时间表。",
            "down_down": "量价齐跌还加长期负债，属于被动续命，利息负担会先于收入改善显现。",
        },
        "down": {
            "up_up": "双升期偿还长期负债，财务费用下降会反过来推高净利率。",
            "up_down": "以价换量同时降长期负债，去杠杆优先于扩张，稳健但增长受限。",
            "down_up": "收缩期还长期负债，与提毛利一致，是主动缩表。",
            "down_down": "量价齐跌并偿还长期负债，需确认是主动降杠杆还是债权人抽贷。",
        },
    },
    "contract": {
        "up": {
            "up_up": "预收随收入同步增长，订单能见度好，是双升的印证。",
            "up_down": "增收不增利但预收在增，说明量能还在，价格是主要问题。",
            "down_up": "收入在退、预收却大增，是先行指标，核实是订单还是预收政策/票据口径变化。",
            "down_down": "量价齐跌而预收增加，多为客户预付锁价或渠道压货，需确认可交付性。",
        },
        "down": {
            "up_up": "双升期预收下降，可能是交付加快（已转收入），也可能是新订单转弱。",
            "up_down": "以价换量、预收下降，靠现货成交，订单储备在变薄。",
            "down_up": "收缩期预收下降，与收入下滑同向，未来一两个季度收入仍将承压。",
            "down_down": "量价齐跌且预收萎缩，需求端在退，最差的一格。",
        },
    },
}


# ---------------------------------------------------------------------------
# 基础计算
# ---------------------------------------------------------------------------

def _num(value: Any) -> float | None:
    """只认有限数值；字符串数字也接住（旧 report_src 里偶有 "123.4"）。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _cost(row: dict[str, Any]) -> float | None:
    """营业成本估计 = 营业收入 ×(1 − 毛利率)。上游不单独给成本，与第一节同源。"""
    revenue, gross = _num(row.get("revenue")), _num(row.get("gross_margin"))
    if revenue is None or revenue <= 0 or gross is None:
        return None
    cost = revenue * (1.0 - gross / 100.0)
    return cost if cost > 0 else None


def _days(numerator: Any, denominator: Any, span_days: float = 365.0) -> float | None:
    n, d = _num(numerator), _num(denominator)
    if n is None or d is None or d <= 0:
        return None
    return n / d * span_days


def _sum(*values: Any) -> float | None:
    """有值就加总；全缺返回 None（不要用 0 冒充「查不到」）。"""
    nums = [v for v in (_num(x) for x in values) if v is not None]
    return sum(nums) if nums else None


def _get(key: str, row: dict[str, Any], span_days: float = 365.0) -> float | None:
    """按科目取本期/上期数值。缺字段一律 None，由调用方转成「数据不足」。"""
    if key == "cash":
        return _num(row.get("cash"))
    if key == "ar_days":
        return _days(_sum(row.get("ar"), row.get("receivable_fin")),
                     row.get("revenue"), span_days)
    if key == "inv_days":
        return _days(row.get("inventory"), _cost(row), span_days)
    if key == "ap_days":
        return _days(row.get("payable"), _cost(row), span_days)
    if key == "fixed":
        return _sum(row.get("fixed_asset"), row.get("construction"))
    if key == "sell":
        return _num(row.get("sell_expense"))
    if key == "short_debt":
        return _sum(row.get("short_loan"), row.get("ncl_1y"))
    if key == "long_debt":
        debt = _num(row.get("debt"))
        if debt is None:
            return None
        derived = debt - (_sum(row.get("short_loan"), row.get("ncl_1y")) or 0.0)
        # 派生值为负说明「有息负债」没覆盖短期科目，口径不一致，宁可空着
        return derived if derived >= 0 else None
    if key == "contract":
        return _sum(row.get("contract_liability"), row.get("advance_payment"))
    return None


def _thin_ratio(key: str, row: dict[str, Any]) -> float | None:
    """小基数保护用的占比（应收/存货/应付 ÷ 营收），键不在表里返回 None。"""
    if key not in _THIN:
        return None
    revenue = _num(row.get("revenue"))
    if not revenue or revenue <= 0:
        return None
    base = {"ar_days": _sum(row.get("ar"), row.get("receivable_fin")),
            "inv_days": _num(row.get("inventory")),
            "ap_days": _num(row.get("payable"))}[key]
    return (base / revenue) if base is not None else None


def _move(now: float | None, prev: float | None, kind: str) -> tuple[str | None, float | None]:
    """判定「增加 / 减少 / 持平 / 数据不足」。

    返回 (move, 变动量)：money 的变动量是小数（0.05 = +5%），days 的是天数。
    `flat` 的边界来自 config：±DIAG_MOVE_PCT / ±DIAG_DAYS_DELTA。
    """
    if now is None or prev is None:
        return None, None
    if kind == "days":
        delta = now - prev
        if abs(delta) < config.DIAG_DAYS_DELTA:
            return "flat", delta
        return ("up" if delta > 0 else "down"), delta
    if prev <= 0:
        # 上期为 0 或负：百分比没有意义，只按「有没有」判方向
        if now <= 0:
            return "flat", None
        return "up", None
    chg = now / prev - 1.0
    if abs(chg) < config.DIAG_MOVE_PCT / 100.0:
        return "flat", chg
    return ("up" if chg > 0 else "down"), chg


def _quadrant(now: dict[str, Any], prev: dict[str, Any]) -> tuple[str, dict[str, float | None]]:
    """定位象限。

    营收/毛利率变动在阈值内时，按符号就近归类（并让调用方在文案里注明「在阈值内」），
    两边都在阈值内才判「横盘」——否则一份营收 ±0.4% 的报告会因为阈值把象限判反。
    """
    rev_now, rev_prev = _num(now.get("revenue")), _num(prev.get("revenue"))
    gm_now, gm_prev = _num(now.get("gross_margin")), _num(prev.get("gross_margin"))
    rev_yoy = (rev_now / rev_prev - 1.0) if (rev_now and rev_prev and rev_prev > 0) else None
    gm_delta = (gm_now - gm_prev) if (gm_now is not None and gm_prev is not None) else None
    metrics = {"revenue_now": rev_now, "revenue_prev": rev_prev,
               "rev_yoy": rev_yoy, "gm_now": gm_now, "gm_prev": gm_prev,
               "gm_delta": gm_delta}
    if rev_yoy is None or gm_delta is None:
        return "unknown", metrics
    rev_flat = abs(rev_yoy) < config.DIAG_REV_PCT / 100.0
    gm_flat = abs(gm_delta) < config.DIAG_GM_DELTA
    if rev_flat and gm_flat:
        return "flat", metrics
    # 只有一侧在带内时按**方向**归类（恰为 0 算向上），并在文案里注明
    # 「基本持平、按方向归类」——不能因为差 0.01pct 就把一份营收 +18% 的报告
    # 判成「增收不增利」，也不能反过来把毛利率 0.0pct 说成「双升」而不加说明。
    rev_up = rev_yoy >= 0
    gm_up = gm_delta >= 0
    return ("up_up" if rev_up and gm_up else
            "up_down" if rev_up else
            "down_up" if gm_up else "down_down"), metrics


# ---------------------------------------------------------------------------
# 期别选择：年报优先；年报没出就用当年半年报与上年半年报
# ---------------------------------------------------------------------------

def _pick_pair(annual: list[dict[str, Any]],
               periods: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """选出「本期 / 上期」这一对**同期**数据。

    规则（2026-12-08 用户口径，两次确认）：

    * 当年年报已出 → 当年年报 vs 上一年年报；
    * 当年年报未出 → **当年半年报 vs 上年半年报**，即使三季报已经出来也仍用半年报；
    * 年报未出且当年半年报还没出（例如只有一季报）→ 退回年报对年报；
    * 旧 `report_src` 没有 `periods`（2026-12-08 之前入库）→ 退回年报对年报，
      并在页面注明口径。

    绝不能做「半年报 vs 年报」这种跨期比较：营收是累计口径，比出来的增长是假的。
    也绝不用三季报顶替半年报：用户要的是「年报 / 半年报」两档，三季报是累计
    三期数，不是同一张对照表里的期别。
    """
    annual_sorted = sorted([r for r in (annual or []) if isinstance(r, dict)],
                           key=lambda r: (r.get("year") or 0, str(r.get("date") or "")))
    periods_sorted = sorted([p for p in (periods or [])
                             if isinstance(p, dict) and p.get("date")],
                            key=lambda p: str(p["date"]))
    latest = periods_sorted[-1] if periods_sorted else None
    latest_md = str(latest.get("date"))[5:10] if latest else ""

    def annual_pair() -> dict[str, Any] | None:
        if len(annual_sorted) < 2:
            return None
        now, prev = annual_sorted[-1], annual_sorted[-2]
        return {"now": now, "prev": prev, "span_days": 365.0, "kind": "annual",
                "label": f"{now.get('year')} 年报 vs {prev.get('year')} 年报",
                "now_date": str(now.get("date") or ""),
                "prev_date": str(prev.get("date") or "")}

    if latest is None or latest_md == "12-31":
        # 年报已出（最新报告期就是年报），或旧数据只有年报
        return annual_pair()

    # 年报没出：只认当年半年报与上年半年报；三季报、一季报都不参与比较
    year = int(str(latest["date"])[:4])
    h1_now = next((p for p in periods_sorted
                   if str(p.get("date"))[:10] == f"{year}-06-30"), None)
    h1_prev = next((p for p in periods_sorted
                    if str(p.get("date"))[:10] == f"{year - 1}-06-30"), None)
    if h1_now is not None and h1_prev is not None:
        return {
            "now": h1_now, "prev": h1_prev,
            "span_days": float(PERIOD_DAYS["06-30"]),
            "kind": "interim",
            "label": f"{year} 半年报 vs {year - 1} 半年报",
            "now_date": f"{year}-06-30",
            "prev_date": f"{year - 1}-06-30",
        }
    return annual_pair()


# ---------------------------------------------------------------------------
# 横向校验：单看科目会漏掉的组合信号
# ---------------------------------------------------------------------------

def _fmt_chg(chg: float | None) -> str:
    if chg is None:
        return "—"
    # 四舍五入到 0.1% 后若是 -0.0%，写 "0.0%"——"-0.0%" 会让人以为在跌
    if abs(chg) < 0.0005:
        return "0.0%"
    return f"{chg * 100:+.1f}%"


def _fmt_days(row: dict[str, Any], with_levels: bool = True) -> str:
    prev, now = row.get("prev"), row.get("now")
    delta = row.get("delta")
    if delta is None:
        return "—"
    if not with_levels or prev is None or now is None:
        return f"{delta:+.1f} 天"
    return f"{prev:.1f}→{now:.1f} 天（{delta:+.1f} 天）"


def _conflicts(m: dict[str, Any], rows: dict[str, dict[str, Any]]) -> list[dict[str, str]]:
    """跨科目矛盾/印证。级别 red = 需要追问，watch = 值得记一笔。

    不做条数上限：条件成立就列（按 red→watch、按下面书写顺序），
    宁可多一点，也别让「现金和短债一起涨」这种信号被条数截掉。
    """
    out: list[dict[str, str]] = []

    def add(level: str, text: str) -> None:
        out.append({"level": level, "text": text})

    rev = m.get("rev_yoy")
    gm = m.get("gm_delta")
    quad = m.get("quadrant")
    cash_chg = m.get("cash_chg")
    short_chg = m.get("short_chg")
    fixed_chg = m.get("fixed_chg")
    sell_chg = m.get("sell_chg")
    cl_chg = m.get("contract_chg")
    ar = rows.get("ar_days", {})
    inv = rows.get("inv_days", {})
    ap = rows.get("ap_days", {})
    ar_d = ar.get("delta")
    inv_d = inv.get("delta")
    ap_d = ap.get("delta")
    cash_now, short_now = m.get("cash_now"), m.get("short_now")

    # 1 存贷双高：账上明明有钱还在大举借短债，先问借款成本与受限资金
    # 只看「短债大增 + 现金仍高于短债」：现金本身降不降不重要——现金也在降、
    # 短债同时在涨，那是「借款补缺口」，属于第 4 条，不是这一条。
    if (short_chg is not None and short_chg > config.DIAG_MOVE_PCT / 100.0
            and cash_now and short_now and cash_now >= short_now):
        cash_txt = (f"现金 {_fmt_chg(cash_chg)}" if cash_chg is not None
                    else "现金缺失")
        add("red", f"存贷双高：短期有息负债 {_fmt_chg(short_chg)}、{cash_txt}，"
                   f"且现金 {cash_now / 1e8:.2f} 亿高于短债 {short_now / 1e8:.2f} 亿。"
                   f"先问借款成本与受限资金（也可能是低息借款＋存款套利），"
                   f"这是追问点，不是造假结论。")

    # 2 积压：收入在退、库存变慢
    if rev is not None and rev < -config.DIAG_REV_PCT / 100.0 and inv_d is not None \
            and inv_d > config.DIAG_DAYS_DELTA:
        add("red", f"库存积压：营收 {_fmt_chg(rev)} 而存货周转 {_fmt_days(inv)}，"
                   f"货在变慢、收入在退，先看跌价准备与库龄结构。")

    # 3 增长含赊销：收入在涨、账期拉长
    if rev is not None and rev > config.DIAG_REV_PCT / 100.0 and ar_d is not None \
            and ar_d > config.DIAG_DAYS_DELTA:
        add("red", f"增长含赊销：营收 {_fmt_chg(rev)} 而应收周转 {_fmt_days(ar)}，"
                   f"收入里有一部分是放宽信用换来的；对照上表应收增速差是否连续两年超 15pct。")

    # 4 双降还加短债：最差的一格
    if quad == "down_down" and short_chg is not None and short_chg > config.DIAG_MOVE_PCT / 100.0:
        add("red", f"量价齐跌还加短债：短期有息负债 {_fmt_chg(short_chg)}，"
                   f"多为借新还旧或补经营缺口，重点看现金短债比。")

    # 5 利润靠占款：毛利在升、付款在拖
    if gm is not None and gm > config.DIAG_GM_DELTA and ap_d is not None \
            and ap_d > config.DIAG_DAYS_DELTA:
        add("watch", f"利润含占款：毛利率 {gm:+.1f}pct 而应付周转 {_fmt_days(ap)}，"
                    f"改善里有一部分是占用供应商的钱，要用经营现金流验证。")

    # 6 收入下滑仍扩产
    if rev is not None and rev < -config.DIAG_REV_PCT / 100.0 and fixed_chg is not None \
            and fixed_chg > config.DIAG_CAPEX_ALERT / 100.0:
        add("watch", f"收入收缩仍扩产：固定资产＋在建工程 {_fmt_chg(fixed_chg)}，"
                    f"营收 {_fmt_chg(rev)}；看在建工程进度与资金来源，折旧压力在两年后。")

    # 7 预收先行：收入在退、合同负债在增
    if rev is not None and rev < 0 and cl_chg is not None and cl_chg > config.CL_GROWTH_MIN:
        add("watch", f"预收先行：合同负债＋预收 {_fmt_chg(cl_chg)} 而营收 {_fmt_chg(rev)}，"
                    f"要么订单在补、要么预收政策变化，两者对下一期收入的含义相反。")

    # 8 备货赌单：收入在涨、库存变慢、预收也在增
    if rev is not None and rev > config.DIAG_REV_PCT / 100.0 and inv_d is not None \
            and inv_d > config.DIAG_DAYS_DELTA and cl_chg is not None and cl_chg > 0:
        add("watch", f"接单备货：营收 {_fmt_chg(rev)}、存货周转 {_fmt_days(inv)}、"
                    f"预收 {_fmt_chg(cl_chg)}，货压在仓库里有订单对应，风险低于单纯积压。")

    # 9 降价换现款：毛利在掉、账期反而缩短
    if gm is not None and gm < -config.DIAG_GM_DELTA and ar_d is not None \
            and ar_d < -config.DIAG_DAYS_DELTA:
        add("watch", f"降价换现款：毛利率 {gm:+.1f}pct 而应收周转 {_fmt_days(ar)}，"
                    f"让利换来的是现金，不是应收，现金流的压力小于利润表。")

    # 10 收缩靠占用上游：收入在退、付款在拖
    if rev is not None and rev < 0 and ap_d is not None and ap_d > config.DIAG_DAYS_DELTA:
        add("watch", f"收缩靠占款：营收 {_fmt_chg(rev)} 而应付周转 {_fmt_days(ap)}，"
                    f"多是被动占款（自己没钱付），供应商关系与议价能力同时要问。")

    # 11 费用买增长：收入在涨、毛利在掉、费用涨得比收入快
    if (rev is not None and rev > 0 and gm is not None and gm < 0
            and sell_chg is not None and sell_chg > rev):
        add("watch", f"费用买增长：销售费用 {_fmt_chg(sell_chg)} 快于营收 {_fmt_chg(rev)}，"
                    f"且毛利率 {gm:+.1f}pct，增长的成本落在费用和价格上。")

    return out


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def build_diagnosis(annual: list[dict[str, Any]], financial: bool = False,
                    periods: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """`financials.annual` / `financials.periods` → 四象限诊断。纯函数，不连库、不改入参。

    `periods` 是最新的若干个报告期（含半年报/季报，见 `compute._diagnose_periods`）：
    当年年报没出时用它做「当年半年报 vs 上年半年报」的比较。传 None（旧 report_src）时退回
    年报对年报，并在 `basis.fallback` 标明，供页面注明口径。

    返回 `available=False` 时只带 `reason`，调用方照原样显示一句说明。
    """
    if financial:
        return {"available": False,
                "reason": "金融股口径不适用：银行/保险/证券没有可比的有息负债、"
                          "应收/存货与合同负债口径，本节跳过。"}
    pair = _pick_pair(annual, periods)
    if pair is None:
        months = len([r for r in (annual or []) if isinstance(r, dict)])
        return {"available": False,
                "reason": (f"只有 {months} 个年报，且缺上年同期报告期，"
                           "无法做「本期 vs 上期」的科目变动解读。")}

    now, prev, span_days = pair["now"], pair["prev"], pair["span_days"]
    quadrant, metrics = _quadrant(now, prev)
    label, verdict = QUADRANTS.get(quadrant, QUADRANTS["unknown"])

    rows: list[dict[str, Any]] = []
    for key, name, kind in SUBJECTS:
        now_v, prev_v = _get(key, now, span_days), _get(key, prev, span_days)
        move, change = _move(now_v, prev_v, kind)
        thin = None
        ratio = _thin_ratio(key, now)
        if key in _THIN and move is not None:
            floor, what = _THIN[key]
            if ratio is None or ratio < floor:
                thin = (f"{what} {ratio * 100:.2f}%，基数过小，变动不解读"
                        if ratio is not None else f"{what}无法计算，变动不解读")
                move = None
        read = ""
        if thin:
            read = thin
        elif move in ("up", "down"):
            read = READS.get(key, {}).get(move, {}).get(quadrant, "")
            if not read and quadrant == "unknown":
                read = "—（缺营收或毛利率，不做象限解读）"
        elif move == "flat":
            read = "变动在阈值内，不解读。"
        else:
            read = "字段缺失，不解读。"
        rows.append({
            "key": key, "name": name, "kind": kind,
            "now": now_v, "prev": prev_v,
            "move": move, "move_label": MOVE_LABEL.get(move, "数据不足"),
            "change": change, "delta": change if kind == "days" else None,
            "chg_text": (_fmt_days({"prev": prev_v, "now": now_v, "delta": change},
                                   with_levels=False)
                         if kind == "days" and change is not None
                         else _fmt_chg(change)),
            "read": read,
        })

    by_key = {r["key"]: r for r in rows}
    m = dict(metrics)
    m.update({
        "quadrant": quadrant,
        "cash_now": by_key["cash"]["now"], "short_now": by_key["short_debt"]["now"],
        "cash_chg": by_key["cash"]["change"], "short_chg": by_key["short_debt"]["change"],
        "long_chg": by_key["long_debt"]["change"], "fixed_chg": by_key["fixed"]["change"],
        "sell_chg": by_key["sell"]["change"], "contract_chg": by_key["contract"]["change"],
    })
    conflicts = _conflicts(m, by_key)
    conflicts.sort(key=lambda c: 0 if c["level"] == "red" else 1)

    return {
        "available": True,
        "year": str(pair["now_date"])[:4], "base_year": str(pair["prev_date"])[:4],
        # 期别与口径：页面标题、脚注都读这一份，别在 render 里再算一遍「今年还是去年」
        "basis": {
            "kind": pair["kind"],
            "label": pair["label"],
            "now_date": pair["now_date"],
            "prev_date": pair["prev_date"],
            "span_days": span_days,
            # 旧 report_src 没有 periods，只能年报对年报，页面要注明
            "fallback": not periods,
        },
        "quadrant": quadrant, "label": label, "verdict": verdict,
        "metrics": metrics,
        # 阈值归位标记：调用方在文案里注明「在阈值内，按符号归类」
        "rev_near_flat": (metrics.get("rev_yoy") is not None
                          and abs(metrics["rev_yoy"]) < config.DIAG_REV_PCT / 100.0),
        "gm_near_flat": (metrics.get("gm_delta") is not None
                         and abs(metrics["gm_delta"]) < config.DIAG_GM_DELTA),
        "rows": rows,
        "conflicts": conflicts,
    }
