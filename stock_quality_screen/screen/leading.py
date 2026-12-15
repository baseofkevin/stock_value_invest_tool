# -*- coding: utf-8 -*-
"""按企业类型展示「领先信号」的**财报代理**，不新增数据源。

图片里的六类企业（连锁消费 / 品牌消费 / 工业设备 / 半导体 / 软件 / 周期行业）
要看的单店盈利、复购率、渠道渗透率、销量、订单、产能利用率、付费用户、续费率、
商品价格等，绝大多数都不是 `finance` 里的字段。这里只做两件事：

1. 用现有的 `stock.industry` + `stock.business`（business 为空时才退回主营分部）
   做规则初判，输出六类之一或「其他/未分类」；
2. 把图片里的信号映射到 `finance` 里已有的代理指标，明确标
   `direct = 直接` / `proxy = 代理` / `missing = 缺失`。缺的就写缺，不补 0。

口径说明：
* 代理读数复用 `screen.diagnose.build_diagnosis()` 的同期比较（年报优先、未出用
  当年半年报对上年半年报）和科目计算，不另造一套同比/周转天数；
* 本模块是纯函数：不连库、不发请求、不写结果，也不进入 Q 分；
* 分类是**规则初判**，不是工商登记的经营模式；混合型公司可能归到最接近的一类，
  页面必须把依据一起显示出来。
"""
from __future__ import annotations

from typing import Any

import config
from screen.diagnose import build_diagnosis
from screen.fmt import num, pct, signed_pct, yi
from screen.util import num as _num

#: 六类 + 其他。顺序同时是分数并列时的优先级（先出现的优先）。
#: industries = 行业基础分；keywords = 主营文本关键词分；avoid = 负向词。
#: 阈值 3：仅有行业基础分 2 分不强行归类，宁可进「其他」。
_TYPE_SPECS: dict[str, dict[str, Any]] = {
    "chain": {
        "label": "连锁消费",
        "industries": {"商贸零售": 3, "社会服务": 2, "休闲、生活及专业服务": 2},
        "keywords": {
            "连锁": 4, "零售": 2, "百货": 3, "超市": 3, "门店": 2,
            "药店": 3, "加盟": 3, "餐饮": 3, "免税": 2, "商贸": 2,
        },
        "avoid": {},
        "profit_source": "门店扩张",
        "signals": (
            {"name": "单店盈利", "metric": "gross", "proxy": "整体毛利率（无单店/店均口径）",
             "status": "proxy", "note": "库中没有门店数、店均收入；整体毛利率不等于单店盈利。"},
            {"name": "复购率", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有会员、交易或复购数据。"},
            {"name": "新店成功率", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有开店数、关店数或店龄数据。"},
        ),
        "supplements": ("rev", "sell", "contract"),
    },
    "brand": {
        "label": "品牌消费",
        "industries": {"食品饮料": 3, "美容护理": 2, "家用电器": 2,
                       "纺织服饰": 1, "轻工制造": 1, "白酒": 3},
        "keywords": {
            "品牌": 3, "白酒": 4, "食品": 2, "饮料": 2, "化妆品": 2,
            "珠宝": 2, "首饰": 2, "家居": 2, "床垫": 2, "服饰": 2,
            "鞋履": 1, "家电": 2, "电动自行车": 3, "消费品": 2,
        },
        "avoid": {"原料": -3, "代工": -3, "OEM": -3, "中间体": -3},
        "profit_source": "销量增长 + 定价权",
        "signals": (
            {"name": "渠道渗透率", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有渠道、经销商或终端数量。"},
            {"name": "销量增长", "metric": None, "proxy": None,
             "status": "missing", "note": "库中只有收入，没有销量和单价，无法拆量价。"},
            {"name": "提价能力", "metric": "gross", "proxy": "毛利率变化（价格−成本代理）",
             "status": "proxy", "note": "毛利率混合了价格、成本和产品结构，不能单独证明提价。"},
        ),
        "supplements": ("rev", "contract", "sell"),
    },
    "industrial": {
        "label": "工业设备",
        "industries": {"机械设备": 3, "电气设备": 3, "电力设备": 3,
                       "交运设备": 3, "国防军工": 3, "国防与装备": 3,
                       "汽车": 2, "电子": 1, "通信": 1},
        "keywords": {
            "设备": 2, "机械": 2, "装备": 2, "零部件": 2, "零配件": 2,
            "元器件": 2, "终端": 1, "电机": 2, "齿轮": 2, "轴承": 2,
            "泵": 1, "阀": 1, "储能": 2, "配电": 2, "用电": 2,
            "整机": 1, "工程机械": 2, "机床": 2, "船舶": 2, "扬声器": 2,
        },
        "avoid": {},
        "profit_source": "订单交付与收入确认",
        "signals": (
            {"name": "新增订单、在手订单", "metric": "contract",
             "proxy": "合同负债+预收（订单弱代理）", "status": "proxy",
             "note": "合同负债是预收款，不是订单；只能当弱代理，且并非所有设备公司都有。"},
            {"name": "客户扩产", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有客户资本开支；本公司固定资产/在建不是客户扩产。"},
        ),
        "supplements": ("rev", "inv_days", "fixed"),
    },
    "semiconductor": {
        "label": "半导体",
        "industries": {"电子": 1},
        "keywords": {
            "半导体": 4, "集成电路": 4, "芯片": 4, "晶圆": 4, "封测": 3,
            "分立器件": 3, "图像传感器": 3, "传感器": 2,
        },
        "avoid": {},
        "profit_source": "放量 + 规模效应",
        "signals": (
            {"name": "客户认证", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有客户认证或设计导入数据。"},
            {"name": "批量采购", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有客户订单或出货量数据。"},
            {"name": "产能利用率", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有产能、产量；收入/固定资产周转只能粗看。"},
        ),
        "supplements": ("rev", "contract", "fixed"),
    },
    "software": {
        "label": "软件",
        "industries": {"计算机": 2, "通信": 1, "传媒": 1, "互联网": 2},
        "keywords": {
            "软件": 4, "信息系统": 3, "信息安全": 3, "网络安全": 3,
            "大数据": 2, "人工智能": 2, "云": 1, "系统集成": 2,
            "数据库": 2, "操作系统": 2, "数字化": 1,
        },
        "avoid": {},
        "profit_source": "订阅收入 + 经营杠杆",
        "signals": (
            {"name": "付费用户增长", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有付费用户数或 ARPU。"},
            {"name": "续费率", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有续费、流失或 ARR 数据。"},
        ),
        "supplements": ("rev", "contract", "gross"),
    },
    "cyclical": {
        "label": "周期行业",
        "industries": {"基础化工": 3, "有色金属": 3, "钢铁": 3, "煤炭": 3,
                       "化石能源": 3, "石油石化": 3, "农林牧渔": 3,
                       "交通运输": 3, "房地产": 3, "建筑材料": 2,
                       "建筑装饰": 2, "公用事业": 2, "环保": 2},
        "keywords": {
            "养殖": 2, "生猪": 2, "钢铁": 2, "水泥": 2, "化工": 2,
            "煤炭": 2, "有色": 2, "航运": 2, "航空": 2, "房地产": 2,
            "建筑": 1, "基建": 2, "发电": 2, "电力": 1, "建材": 2,
            "大宗": 1, "周期": 1, "管道": 1,
        },
        "avoid": {},
        "profit_source": "毛利率提升",
        "signals": (
            {"name": "供需缺口", "metric": None, "proxy": None,
             "status": "missing", "note": "库中没有行业供需、产能或商品库存数据。"},
            {"name": "价格上涨", "metric": "gross", "proxy": "毛利率变化（价格−成本代理）",
             "status": "proxy", "note": "毛利率反映价格−成本，不等于商品价格。"},
            {"name": "库存下降", "metric": "inventory", "proxy": "总存货同比（总库存，非分产品）",
             "status": "direct", "note": "总存货不分产品；下降可能是主动去库，也可能是需求变化。"},
        ),
        "supplements": ("rev", "inv_days"),
    },
}

#: 给页面用的中文状态与 CSS 类。`direct` 直接来自字段，`proxy` 是代理，`missing` 是缺数据。
_STATUS = {
    "direct": ("直接", "clear"),
    "proxy": ("代理", "watch"),
    "missing": ("缺失", "unknown"),
}


def classify(meta: dict[str, Any] | None,
             mainop: dict[str, Any] | None = None) -> dict[str, Any]:
    """只做企业类型初判。返回 type_key / type_label / evidence / score。

    规则只用 `meta.industry` 和 `meta.business`；business 为空时才退回
    `mainop.products` 的名称。主营分部不参与常规打分，避免把「零售商卖的
    白酒」误当成「白酒品牌商」。纯函数，不连库。
    """
    meta = meta or {}
    industry = str(meta.get("industry") or "").strip()
    text = str(meta.get("business") or "").strip()
    if not text:
        text = "；".join(str(p.get("name") or "")
                        for p in ((mainop or {}).get("products") or [])
                        if isinstance(p, dict))
    scores: list[tuple[str, int, list[str]]] = []
    for key, spec in _TYPE_SPECS.items():
        score = int((spec.get("industries") or {}).get(industry, 0))
        hits: list[str] = []
        for word, weight in (spec.get("keywords") or {}).items():
            if word and word in text:
                score += int(weight)
                hits.append(word)
        for word, weight in (spec.get("avoid") or {}).items():
            if word and word in text:
                score += int(weight)
        scores.append((key, score, hits))
    best_key, best_score, best_hits = max(scores, key=lambda item: item[1])
    if best_score < 3:
        return {
            "type_key": "other",
            "type_label": "其他/未分类",
            "score": best_score,
            "evidence": (f"行业「{industry}」" if industry else "行业未知")
                        + "；主营未命中六类规则",
        }
    parts = []
    if industry:
        parts.append(f"行业「{industry}」")
    if best_hits:
        parts.append("主营关键词" + "".join(f"「{w}」" for w in best_hits[:4]))
    return {
        "type_key": best_key,
        "type_label": _TYPE_SPECS[best_key]["label"],
        "score": best_score,
        "evidence": "；".join(parts) or "规则命中",
    }


def _money_text(row: dict[str, Any]) -> str | None:
    now = row.get("now")
    if now is None:
        return None
    change = row.get("change")
    if change is None:
        return f"{yi(now)} 亿"
    return f"{yi(now)} 亿，同比 {signed_pct(change)}"


def _days_text(row: dict[str, Any]) -> str | None:
    now = row.get("now")
    if now is None:
        return None
    change = row.get("change")
    if change is None:
        return f"{num(now, 1)} 天"
    return f"{num(now, 1)} 天（{change:+.1f} 天）"


def _row_by_date(rows: list[dict[str, Any]], date: str) -> dict[str, Any] | None:
    for row in rows:
        if str(row.get("date") or "")[:10] == date:
            return row
    return None


def _inventory_text(data: dict[str, Any], diag: dict[str, Any]) -> tuple[str | None, str, float | None]:
    """总存货的本期/上期金额与变动。口径跟 4 象限一样，取同一对报告期。"""
    financials = data.get("financials") or {}
    basis = diag.get("basis") or {}
    now_date = str(basis.get("now_date") or "")[:10]
    prev_date = str(basis.get("prev_date") or "")[:10]
    if not now_date or not prev_date:
        return None, "期别缺失，无法读取总存货", None
    rows = [r for r in list(financials.get("periods") or [])
            + list(financials.get("annual") or []) if isinstance(r, dict)]
    now_row = _row_by_date(rows, now_date)
    prev_row = _row_by_date(rows, prev_date)
    if not now_row or not prev_row:
        return None, "报告期记录缺失，无法读取总存货", None
    now, prev = _num(now_row.get("inventory")), _num(prev_row.get("inventory"))
    if now is None or prev is None:
        return None, "存货字段缺失", None
    change = (now / prev - 1.0) if prev > 0 else None
    value = f"{yi(prev)}→{yi(now)} 亿"
    if change is not None:
        value += f"（{signed_pct(change)}）"
    note = "与 4 象限同口径。"
    revenue = (diag.get("metrics") or {}).get("revenue_now")
    if revenue:
        ratio = now / revenue
        if ratio < config.INV_MATERIAL_RATIO:
            note += f" 存货/营收 {pct(ratio * 100)}，基数过小，变动仅供参考。"
    return value, note, change


def _diag_metrics(data: dict[str, Any], diag: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """从诊断结果抽出有限的几个展示指标。不重算诊断，只复用它的 now/change。"""
    if not diag.get("available"):
        return {}
    metrics = diag.get("metrics") or {}
    rows = {r.get("key"): r for r in (diag.get("rows") or [])
            if isinstance(r, dict)}
    out: dict[str, dict[str, Any]] = {}

    rev = metrics.get("rev_yoy")
    if rev is not None:
        out["rev"] = {"label": "营收同比", "value": signed_pct(rev), "change": rev}
    gm_now, gm_prev = metrics.get("gm_now"), metrics.get("gm_prev")
    gm_delta = metrics.get("gm_delta")
    if gm_now is not None and gm_prev is not None and gm_delta is not None:
        out["gross"] = {
            "label": "毛利率",
            "value": f"{pct(gm_prev)}→{pct(gm_now)}（{gm_delta:+.2f}pct）",
            "delta": gm_delta,
        }
    contract = rows.get("contract")
    if contract:
        text = _money_text(contract)
        if text:
            out["contract"] = {"label": "合同负债+预收", "value": text,
                               "change": contract.get("change")}
    inv_days = rows.get("inv_days")
    if inv_days:
        text = _days_text(inv_days)
        if text:
            out["inv_days"] = {"label": "存货周转天数", "value": text,
                               "change": inv_days.get("change")}
    fixed = rows.get("fixed")
    if fixed:
        text = _money_text(fixed)
        if text:
            out["fixed"] = {"label": "固定资产+在建工程", "value": text,
                            "change": fixed.get("change")}
    sell = rows.get("sell")
    if sell:
        text = _money_text(sell)
        if text:
            out["sell"] = {"label": "销售费用", "value": text,
                           "change": sell.get("change")}
    inventory, inventory_note, inventory_change = _inventory_text(data, diag)
    if inventory:
        out["inventory"] = {"label": "总存货", "value": inventory,
                            "note": inventory_note, "change": inventory_change}
    return out


_QUAD_PHRASE = {
    "up_up": "营收增长且毛利率改善",
    "up_down": "营收增长但毛利率走弱",
    "down_up": "营收下降但毛利率改善",
    "down_down": "营收与毛利率同时下降",
    "flat": "营收与毛利率均在阈值内",
    "unknown": "营收或毛利率数据不足",
}
_PRICE_MEANING = {
    "up_up": "更像价格或产品结构改善，提价能力有代理迹象",
    "up_down": "更像以价换量或成本上升，提价能力证据不足",
    "down_up": "更像收缩促销或产品结构升级，提价能力有代理迹象但需求端不明",
    "down_down": "经营承压，提价能力证据不足",
    "flat": "没有明显量价方向",
    "unknown": "无法判断",
}
_CHAIN_MEANING = {
    "up_up": "更像存量业务效率或毛利结构改善，但无法区分开店、关店与同店贡献",
    "up_down": "更像以价换量或成本上升，但无法区分开店、关店与同店贡献",
    "down_up": "更像收缩低效业务或提价，但无法区分开店、关店与同店贡献",
    "down_down": "经营承压，但无法区分开店、关店与同店贡献",
    "flat": "没有明显的量价方向",
    "unknown": "无法判断",
}


def _move_word(change: float | None) -> str:
    if change is None:
        return "数据不足"
    flat = config.DIAG_MOVE_PCT / 100.0
    if change > flat:
        return "增加"
    if change < -flat:
        return "减少"
    return "基本持平"


def _metric_join(metrics: dict[str, dict[str, Any]], keys: tuple[str, ...]) -> str:
    parts = []
    for key in keys:
        item = metrics.get(key)
        if item and item.get("value"):
            parts.append(f"{item.get('label')} {item.get('value')}")
    return "、".join(parts)


def _cycle_meaning(quadrant: str, inv_word: str) -> str:
    if inv_word == "减少":
        if quadrant == "up_up":
            return "可作供需偏紧、价格改善的财务线索"
        if quadrant in ("up_down", "down_down"):
            return "更像以价换量或需求偏弱，无法区分主动去库与被动去库"
        return "库存下降但盈利方向不完整，不能据此判断周期"
    if inv_word == "增加":
        if quadrant == "up_up":
            return "更像补库或备货与价格改善并存，需防后续去库"
        if quadrant in ("up_down", "down_down"):
            return "库存与盈利双承压"
        return "库存上升但盈利方向不完整，不能据此判断周期"
    if inv_word == "基本持平":
        return "库存变动在阈值内，重点落在毛利率方向"
    return "库存方向不明，不能据此判断周期"


def _summary(type_key: str, diag: dict[str, Any],
             metrics: dict[str, dict[str, Any]]) -> str:
    """把「当前代理读数」翻成一句经营情况小结，所有判断都限定在代理层面。"""
    available = bool(diag.get("available"))
    quadrant = str(diag.get("quadrant") or "unknown")
    qphrase = _QUAD_PHRASE.get(quadrant, _QUAD_PHRASE["unknown"])
    price = _PRICE_MEANING.get(quadrant, _PRICE_MEANING["unknown"])
    chain = _CHAIN_MEANING.get(quadrant, _CHAIN_MEANING["unknown"])
    if type_key == "brand":
        if not available:
            return "财报数据不足，营收与毛利率方向都不可得；渠道渗透率、销量增长仍缺失，无法判断经营情况。"
        return (f"从财报代理看，当前{qphrase}，{price}；但渠道渗透率、销量增长仍缺失，"
                "毛利率混合了成本与产品结构，不能单独证明提价。")
    if type_key == "chain":
        if not available:
            return "财报数据不足，整体毛利率代理不可得；单店盈利、复购率、新店成功率仍缺失，无法判断门店经营质量。"
        return (f"从整体毛利率代理看，当前{qphrase}，{chain}；单店盈利、复购率、"
                "新店成功率仍缺失，不能判断门店扩张质量。")
    if type_key == "industrial":
        contract = metrics.get("contract")
        if not contract:
            return "合同负债+预收也未取到，订单弱代理为空；订单本身与客户扩产均缺失，无法判断交付与收入确认。"
        if contract.get("change") is None:
            return (f"合同负债+预收为 {contract.get('value')}，但缺少可比上期；"
                    "订单本身与客户扩产仍缺失，本公司固资/在建不能替代客户扩产。")
        return (f"合同负债+预收为 {contract.get('value')}，是预收款/订单的弱代理；"
                "订单本身与客户扩产仍缺失，本公司固资/在建不能替代客户扩产。")
    if type_key == "semiconductor":
        extra = _metric_join(metrics, ("rev", "contract", "fixed"))
        if not available:
            return "客户认证、批量采购、产能利用率三项均缺失，财报数据不足，无法形成有效小结。"
        if extra:
            return (f"客户认证、批量采购、产能利用率三项均缺失；补充代理仅有{extra}，"
                    "只能看财务痕迹，不能判断客户导入、放量或产能利用率。")
        return "客户认证、批量采购、产能利用率三项均缺失，补充代理也不足，无法判断客户导入、放量或产能利用率。"
    if type_key == "software":
        extra = _metric_join(metrics, ("rev", "contract", "gross"))
        if not available:
            return "付费用户增长、续费率两项均缺失，财报数据不足，无法形成有效小结。"
        if extra:
            return (f"付费用户增长、续费率两项均缺失；补充代理为{extra}。"
                    f"从收入与毛利率方向看，当前{qphrase}，但用户、续费与订阅收入质量仍无法判断。")
        return "付费用户增长、续费率两项均缺失，补充代理也不足，无法判断用户、续费与订阅收入质量。"
    if type_key == "cyclical":
        inventory = metrics.get("inventory")
        inv_change = (inventory or {}).get("change")
        if not available:
            return "财报数据不足，总存货、营收和毛利率都不可得；无法判断周期位置。"
        if inv_change is None:
            return (f"总存货数据缺失，当前只看得到{qphrase}；供需缺口、商品价格与库存方向都不完整，"
                    "不能确认周期位置。")
        inv_word = _move_word(inv_change)
        return (f"总存货同比 {signed_pct(inv_change)}，{qphrase}，"
                f"{_cycle_meaning(quadrant, inv_word)}；但供需缺口和商品价格仍缺失，不能确认周期位置。")
    return ""


def build_leading(data: dict[str, Any]) -> dict[str, Any]:
    """报告数据 → 类型初判 + 图片信号映射 + 代理读数。纯函数，不连库。

    返回的 `signals` 每项带 `status`（direct/proxy/missing）、`status_label`
    与 `note`；`supplements` 是图外、但库里真能算的补充代理。类型为 other 时
    `signals` 为空，页面只显示「未归入六类」，不强行套用。
    """
    data = data or {}
    meta = data.get("meta") or {}
    kind = classify(meta, data.get("mainop"))
    spec = _TYPE_SPECS.get(kind["type_key"])
    if not spec:
        return {
            "available": False,
            "type_key": "other",
            "type_label": kind["type_label"],
            "evidence": kind["evidence"],
            "profit_source": "",
            "signals": [],
            "supplements": [],
            "basis_label": "",
            "data_available": False,
            "summary": "未归入六类，无法按图片框架给出类型专属小结；只能回到营收、毛利率、存货、合同负债等通用财报指标。",
            "note": "本图六类未覆盖该股，未强行归类；不展示类型专属领先信号。",
        }

    financials = data.get("financials") or {}
    financial = bool((data.get("quality") or {}).get("not_applicable"))
    diag = build_diagnosis(financials.get("annual") or [], financial=financial,
                           periods=financials.get("periods"))
    metric_values = _diag_metrics(data, diag)
    data_available = bool(diag.get("available"))

    signals: list[dict[str, Any]] = []
    for raw in spec.get("signals") or ():
        metric = raw.get("metric")
        metric_data = metric_values.get(metric) if metric else None
        value = (metric_data or {}).get("value")
        status = raw.get("status") if value is not None else "missing"
        label, css = _STATUS.get(status, _STATUS["missing"])
        note = str(raw.get("note") or "")
        if metric and value is None:
            note = (note + " " if note else "") + "当前数据不足。"
        if metric == "inventory" and metric_data and metric_data.get("note"):
            note = (note + " " if note else "") + str(metric_data["note"])
        signals.append({
            "name": str(raw.get("name") or ""),
            "proxy": raw.get("proxy") or "",
            "value": value or "—",
            "status": status,
            "status_label": label,
            "status_css": css,
            "note": note,
        })

    supplements: list[dict[str, str]] = []
    for key in spec.get("supplements") or ():
        item = metric_values.get(key)
        if item and item.get("value"):
            supplements.append({"label": str(item.get("label") or key),
                                "value": str(item.get("value"))})

    return {
        "available": True,
        "type_key": kind["type_key"],
        "type_label": kind["type_label"],
        "evidence": kind["evidence"],
        "profit_source": spec.get("profit_source") or "",
        "signals": signals,
        "supplements": supplements,
        "basis_label": str((diag.get("basis") or {}).get("label") or ""),
        "data_available": data_available,
        "data_reason": str(diag.get("reason") or ""),
        "summary": _summary(kind["type_key"], diag, metric_values),
        "note": "以上是财报代理，不是门店/销量/订单/用户等经营数据；本块不进 Q 分。",
    }
