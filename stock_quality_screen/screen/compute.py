# -*- coding: utf-8 -*-
"""把接口返回整理成计算用数据；不落盘、不生成 JSON 文件。"""
from __future__ import annotations

from datetime import date
from typing import Any

import config
from screen.holder import build_shareholder
from screen.util import num, year_of

ANNUAL_SUFFIX = "-12-31"


def _response(call: dict[str, Any] | None) -> dict[str, Any]:
    if not call:
        return {}
    resp = call.get("response")
    return resp if isinstance(resp, dict) else {}


def _find_call(calls: list[dict[str, Any]], tool: str) -> dict[str, Any] | None:
    for call in reversed(calls):
        if call.get("tool") == tool:
            return call
    return None


def _data(call: dict[str, Any] | None) -> Any:
    return _response(call).get("data")


def _code_data(payload: Any, code: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    if payload.get(code) and isinstance(payload[code], dict):
        return payload[code]
    # data_finance 的外层还有 data/code
    inner = payload.get("data")
    if isinstance(inner, dict):
        if inner.get(code) and isinstance(inner[code], dict):
            return inner[code]
        for value in inner.values():
            if isinstance(value, dict) and ({"balance", "income", "cashflow"} & set(value)):
                return value
    return payload


def _rows(call: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not call:
        return []
    resp = _response(call)
    result = resp.get("result")
    if isinstance(result, dict) and isinstance(result.get("data"), list):
        return [x for x in result["data"] if isinstance(x, dict)]
    data = resp.get("data")
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def _merge_rows(calls: list[dict[str, Any]], tool: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for call in calls:
        if call.get("tool") == tool:
            rows.extend(_rows(call))
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = str(row.get("TRADE_DATE") or row.get("REPORT_DATE") or "")
        if key and key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _date(row: dict[str, Any]) -> str:
    raw = str(row.get("EndDate") or row.get("REPORT_DATE") or row.get("date") or "")
    return raw[:10] if len(raw) >= 10 else ""


def _first_num(*values: Any) -> float | None:
    """按顺序取第一个能解析成数值的字段。

    不能用 `num(a) or num(b)`：那样会把合法的 0 当成缺失（归母净利恰为 0 时会误用 TTM）。
    """
    for value in values:
        v = num(value)
        if v is not None:
            return v
    return None


def _annual_dates(dates: list[str]) -> list[str]:
    return sorted([d for d in dates if d.endswith(ANNUAL_SUFFIX)], reverse=True)


def _quarter_label(d: str) -> str:
    try:
        year = d[:4]
        month = int(d[5:7])
        quarter = (month - 1) // 3 + 1
        return f"{year[2:]}Q{quarter}"
    except (ValueError, TypeError):
        return d


def _margin_trend(merged: dict[str, dict[str, dict[str, Any]]],
                  quarters: int = config.TREND_QUARTERS) -> dict[str, Any]:
    """最近 N 个报告期的单季毛利率、归母净利率。

    只用接口已返回的 _Q 字段，不做累计差分；缺失就留空，图上断线。
    """
    dates = sorted(merged)[-quarters:]
    points: list[dict[str, Any]] = []
    for d in dates:
        inc = merged.get(d, {}).get("income", {})
        revenue = num(inc.get("OperatingRevenue_Q"))
        if revenue is None:
            revenue = num(inc.get("TotalOperatingRevenue_Q"))
        cost = num(inc.get("OperatingCost_Q"))
        parent_np = num(inc.get("NPParentCompanyOwners_Q"))
        cf = merged.get(d, {}).get("cashflow", {})
        # 单季经营现金流净额；和毛利率/净利率一样不做累计差分，缺了就断线。
        ocf = num(cf.get("NetOperateCashFlow_Q"))
        gross = ((revenue - cost) / revenue * 100.0) if (revenue and cost is not None) else None
        net = (parent_np / revenue * 100.0) if (revenue and parent_np is not None) else None
        points.append({
            "date": d,
            "label": _quarter_label(d),
            "revenue": revenue,
            "ocf": ocf,
            "gross": gross,
            "net": net,
        })
    return {
        "points": points,
        "count": len(points),
        "start": dates[0] if dates else "",
        "end": dates[-1] if dates else "",
    }


def _quarter_series(merged: dict[str, dict[str, dict[str, Any]]],
                    quarters: int = 12) -> dict[str, Any]:
    """最近 N 个报告期的单季 / TTM 序列，专供第三节「企业的基本面底」。

    ## 为什么另起一个键，而不是扩 `margin_trend`
    `margin_trend` 是第一节画图用的 20 点毛利率/净利率曲线，形状被
    `render._margin_chart()` 与 `score._margin_improve()` 依赖，改一个字段
    就要重新验证整条链。基本面底只需要数值、不画图，另起 `quarter_series`
    最省心，旧调用方一行都不用动。

    ## 为什么一律取单季 / TTM，不取累计
    财报里不带 `_Q` 的值是「年初至今累计」：Q1→Q4 天然递增，拿它做
    「连续 2–3 季度止跌」会读出一串永远在涨的假改善；`ROEWeighted`
    同理。所以单季扣非、单季经营现金流用 `_Q` 字段，回报率用 `ROETTM`，
    并且由 `fundamental_bottom` 只跟**上年同季**比。

    ## 单季字段缺失时的差分兜底
    实测最近 8 期单季扣非覆盖约 82%、累计扣非约 96%。缺 `_Q` 时不用
    归母净利冒充（口径会变），而是用**同年**累计值差分补出单季：Q1 累计
    即单季，Q2/Q3/Q4 = 本期累计 − 同年上一期累计。跨年不差分（年初重置）。
    """
    dates = sorted(merged)[-quarters:]

    def _single(i: int, q_section: str, q_field: str,
                cum_section: str, cum_field: str) -> float | None:
        v = num(merged[dates[i]].get(q_section, {}).get(q_field))
        if v is not None:
            return v
        cum = num(merged[dates[i]].get(cum_section, {}).get(cum_field))
        if cum is None:
            return None
        if dates[i][5:7] <= "03":                 # 一季报：累计就是单季
            return cum
        year = dates[i][:4]
        for j in range(i - 1, -1, -1):
            if dates[j][:4] != year:              # 跨年不差分，年初累计已重置
                break
            prev = num(merged[dates[j]].get(cum_section, {}).get(cum_field))
            if prev is not None:
                return cum - prev
        return None

    points: list[dict[str, Any]] = []
    for i, d in enumerate(dates):
        inc = merged[d].get("income", {})
        bal = merged[d].get("balance", {})
        cf = merged[d].get("cashflow", {})
        revenue_q = _first_num(inc.get("OperatingRevenue_Q"),
                               inc.get("TotalOperatingRevenue_Q"))
        cost_q = num(inc.get("OperatingCost_Q"))
        parent_q = num(inc.get("NPParentCompanyOwners_Q"))
        gross_q = ((revenue_q - cost_q) / revenue_q * 100.0
                   if (revenue_q and cost_q is not None) else None)
        net_q = ((parent_q / revenue_q * 100.0)
                 if (revenue_q and parent_q is not None) else None)
        points.append({
            "date": d,
            "label": _quarter_label(d),
            "revenue_q": revenue_q,
            # 单季扣非在 weStock 的 cashflow 表里；累计扣非在 income 表里
            "deducted_q": _single(i, "cashflow", "NPDeductNonRecurringPL_Q",
                                  "income", "NPDeductNonRecurringPL"),
            "parent_q": parent_q,
            "ocf_q": _single(i, "cashflow", "NetOperateCashFlow_Q",
                             "cashflow", "NetOperateCashFlow"),
            "ocf_ttm": num(cf.get("NetOperateCashFlowTTM")),
            "np_ttm": num(inc.get("NPParentCompanyOwnersTTM")),
            "revenue_ttm": num(inc.get("OperatingRevenueTTM")),
            "roe_ttm": num(inc.get("ROETTM")),
            "gross_q": gross_q,
            "net_q": net_q,
            "ar": num(bal.get("BillAccReceivable")),
            "receivable_fin": num(bal.get("ReceivablesFin")),
            "inventory": num(bal.get("Inventories")),
        })
    return {
        "points": points,
        "count": len(points),
        "start": dates[0] if dates else "",
        "end": dates[-1] if dates else "",
    }


def _period_record(d: str, parts: dict[str, dict[str, Any]], capex: dict[int, float]) -> dict[str, Any]:
    inc = parts.get("income", {})
    bal = parts.get("balance", {})
    cf = parts.get("cashflow", {})
    y = year_of(d)
    revenue = _first_num(inc.get("OperatingRevenue"), inc.get("TotalOperatingRevenue"))
    parent_np = _first_num(inc.get("NPParentCompanyOwners"), inc.get("NPParentCompanyOwnersTTM"))
    net_margin = num(inc.get("NetProfitRatio"))
    total_np = (revenue * net_margin / 100.0) if revenue is not None and net_margin is not None else None
    ocf = _first_num(cf.get("NetOperateCashFlow"), cf.get("NetOperateCashFlowTTM"))
    cx = capex.get(y) if y is not None else None
    fcf = (ocf - cx) if (ocf is not None and cx is not None) else None
    equity = num(bal.get("SEWithoutMI"))
    total_equity = num(bal.get("TotalShareholderEquity"))
    debt = num(bal.get("InterestBearDebt"))
    cash = num(bal.get("CashEquivalents"))
    goodwill = num(bal.get("GoodWill"))
    # **不要拿 0 填“查不到”**：0 会让风险检查直接判 clear，等于替一家
    # 商誉未知的公司背书。保留 None + imputed 标记，由 score.py 转成
    # unknown，并进入“关键风险检查缺失”的可买阻断。
    goodwill_imputed = bool(bal) and "GoodWill" not in bal
    ebit = _first_num(bal.get("EBIT"), inc.get("EBIT"))
    fin_exp = num(inc.get("FinancialExpense"))
    shares = num(bal.get("PaidInCapital"))
    return {
        "date": d,
        "year": y,
        "revenue": revenue,
        "net_profit": parent_np,
        "net_profit_total": total_np,
        "deducted": num(inc.get("NPDeductNonRecurringPL")),
        "gross_margin": num(inc.get("GrossIncomeRatio")),
        "net_margin": net_margin,
        "roe": _first_num(inc.get("ROEWeighted"), inc.get("ROE")),
        "roa": num(inc.get("ROA")),
        "roic": num(inc.get("ROIC")),
        "ocf": ocf,
        "ocf_ttm": num(cf.get("NetOperateCashFlowTTM")),
        "icf": num(cf.get("NetInvestCashFlow")),
        "fcf_fin": num(cf.get("NetFinanceCashFlow")),
        "capex": cx,
        "fcf": fcf,
        "fcf_margin": (fcf / revenue) if (fcf is not None and revenue) else None,
        "total_assets": num(bal.get("TotalAssets")),
        "equity": equity,
        "total_equity": total_equity,
        "debt": debt,
        "cash": cash,
        "goodwill": goodwill,
        "goodwill_imputed": goodwill_imputed,
        "current_ratio": num(bal.get("CurrentRatio")),
        "quick_ratio": num(bal.get("QuickRatio")),
        "working_capital": num(bal.get("WorkingCapital")),
        "ebit": ebit,
        "finance_expense": fin_exp,
        "shares": shares,
        "ar": num(bal.get("BillAccReceivable")),
        # 应收票据在部分公司（如茅台）走「应收款项融资」，单看 BillAccReceivable 会算成零应收。
        "receivable_fin": num(bal.get("ReceivablesFin")),
        "inventory": num(bal.get("Inventories")),
        "payable": num(bal.get("NotAccountsPayable")),
        "other_ar": num(bal.get("OtherReceivableED")),
        "other_ap": num(bal.get("OtherPayableED")),
        "contract_liability": num(bal.get("ContractLiability")),
        "advance_payment": num(bal.get("AdvancePayment")),
        "short_loan": num(bal.get("ShortTermLoan")),
        "ncl_1y": num(bal.get("NonCurrentLiabilityIn1Year")),
        "construction": num(bal.get("TConstruInProcess")),
        "fixed_asset": num(bal.get("TotalFixedAsset")),
        "sell_expense": num(inc.get("OperatingExpense")),
        "admin_expense": num(inc.get("TotalAdminExpense")),
        "rnd_expense": num(inc.get("RAndD")),
        "np_ttm": num(inc.get("NPParentCompanyOwnersTTM")),
    }


#: 第二节第 2 块「4象限企业发展趋势解读」要用的报告期字段（screen/diagnose.py 读取）。
#: 只留需要的 17 个键，9 个报告期约 1.5KB —— 整份 report_src 已经 gzip，
#: 不必为了省这点体积让 diagnose 再去猜哪些字段能算。
DIAG_PERIOD_FIELDS = (
    "date", "year", "revenue", "gross_margin", "cash", "ar", "receivable_fin",
    "inventory", "payable", "contract_liability", "advance_payment",
    "short_loan", "ncl_1y", "debt", "fixed_asset", "construction", "sell_expense",
)


def _diagnose_periods(merged: dict[str, dict[str, dict[str, Any]]],
                      capex: dict[int, float], limit: int = 9) -> list[dict[str, Any]]:
    """最近 N 个报告期的精简记录（按日期降序），供科目变动做同期比较。

    ## 为什么不能只用 `annual`
    年报要到次年 3–4 月才出。8 月以后半年报已经在手，报告却还拿「2025 年报 vs
    2024 年报」比，等于把最新的半年扔了。这里把半年报也带出来，由
    `diagnose._pick_pair()` 决定用年报还是用当年半年报对上年半年报。

    ## 为什么按日期降序取 9 期
    一年 5 个报告期（03/06/09/12 + 上年 12）；要保证「当年半年报」和
    「上年半年报」都在窗口里，9 期留了一年余量。

    字段是 `_period_record()` 的子集：季报/半年报的 FCF、ROE 这类累计口径
    不参与单季判断，带了只会增加 report_src 体积，不带。
    """
    dates = sorted(merged, reverse=True)[:limit]
    out: list[dict[str, Any]] = []
    for d in dates:
        rec = _period_record(d, merged[d], capex)
        out.append({k: rec.get(k) for k in DIAG_PERIOD_FIELDS})
    return out


CHECK_SERIES_LIMIT = 6


def _check_basis(records: dict[str, dict[str, Any]],
                 annual: list[dict[str, Any]]) -> dict[str, Any]:
    """14 项企业质量信号检查的比较期：年报 / 半年报两档，和第二节第 2 块同一口径。

    用户口径（2026-12-08 两次确认）：

    * 当年年报已出（最新报告期是 12-31）→ 用年报序列；
    * 当年年报未出 → 用**当年半年报 vs 上年半年报**，即使三季报已出也不用三季报；
    * 当年半年报还没出（例如只有一季报）→ 退回年报序列。

    返回的是**同一期别的序列**（不把半年报混进年报序列）：`series` 供
    “连续两年/近三年”这类趋势判断，`now/prev/prev2` 供逐项同比。这样 5 年
    趋势、连续两期、基数年都落在同一张对照表里，不会出现“拿半年报和年报比”。
    """
    def pack(seg: list[dict[str, Any]], kind: str, label: str) -> dict[str, Any]:
        seg = [r for r in seg if isinstance(r, dict)]
        return {
            "kind": kind,
            "label": label,
            "series": seg,
            "now": seg[-1] if seg else {},
            "prev": seg[-2] if len(seg) >= 2 else {},
            "prev2": seg[-3] if len(seg) >= 3 else {},
        }

    annual_sorted = sorted([r for r in (annual or []) if isinstance(r, dict)],
                           key=lambda r: (r.get("year") or 0, str(r.get("date") or "")))
    dates = sorted(d for d in records if d)
    latest_date = dates[-1] if dates else ""
    if latest_date and latest_date[5:10] != "12-31":
        year = int(latest_date[:4])
        halves = [records[d] for d in dates if d[5:10] == "06-30"]
        now = next((r for r in halves if str(r.get("date"))[:10] == f"{year}-06-30"), None)
        prev = next((r for r in halves
                     if str(r.get("date"))[:10] == f"{year - 1}-06-30"), None)
        if now is not None and prev is not None:
            seg = [r for r in halves if str(r.get("date"))[:10] <= f"{year}-06-30"]
            seg = seg[-CHECK_SERIES_LIMIT:]
            return pack(seg, "interim", f"{year} 半年报 vs {year - 1} 半年报")

    seg = annual_sorted[-CHECK_SERIES_LIMIT:]
    if not seg:
        return {}
    label = (f"{seg[-1].get('year')} 年报 vs {seg[-2].get('year')} 年报"
             if len(seg) >= 2 else f"{seg[-1].get('year')} 年报")
    return pack(seg, "annual", label)


def _structure(annual: list[dict[str, Any]], years: int = 5) -> dict[str, Any]:
    """第一节用的结构指标（按年度升序），只做展示，不参与 Q 打分。

    - 占款比 = 应付账款 ÷（应收 + 应收款项融资 + 存货）：>1 两头通吃，越小越是自己垫钱。
      手册 6.4 写的是（应收+存货）÷ 应付，但对茅台这种存货是基酒的公司会得出 15 倍假信号，
      所以反过来做分子分母。
    - 合同负债/营收：销售端的预收议价能力，和占款比一起读才有意义。
    - 在建工程/固定资产：连续上升 = 扩产期，2~3 年后折旧压利润。
    """
    rows: list[dict[str, Any]] = []
    for rec in list(reversed(annual))[-years:]:
        ar = (rec.get("ar") or 0.0) + (rec.get("receivable_fin") or 0.0)
        inv = rec.get("inventory") or 0.0
        ap = rec.get("payable")
        revenue = rec.get("revenue")
        cl = (rec.get("contract_liability") or 0.0) + (rec.get("advance_payment") or 0.0)
        cip, fa = rec.get("construction"), rec.get("fixed_asset")
        rows.append({
            "year": rec.get("year"),
            "bargain": (ap / (ar + inv)) if (ap is not None and (ar + inv) > 0) else None,
            "payable": ap,
            "ar_inv": (ar + inv) if (ar or inv) else None,
            "contract_ratio": (cl / revenue * 100.0) if (revenue and cl) else None,
            "contract": cl if cl else None,
            "construction_ratio": (cip / fa * 100.0) if (cip is not None and fa) else None,
            "debt": rec.get("debt"),
        })
    bargain = [r["bargain"] for r in rows if r["bargain"] is not None]
    # 趋势是「最后一个有数据的年 − 第一个有数据的年」，标签必须跟着实际跨度走：
    # 写死「三年」而窗口是 5 年时，读者会拿 5 年的变化当成 3 年的。
    bargain_years = [r["year"] for r in rows if r["bargain"] is not None and r.get("year")]
    if len(bargain_years) >= 2:
        span_years = bargain_years[-1] - bargain_years[0] + 1
    else:
        span_years = len(bargain_years) or None
    cl_ratios = [r["contract_ratio"] for r in rows if r["contract_ratio"] is not None]
    cl_vals = [r["contract"] for r in rows if r["contract"] is not None]
    return {
        "rows": rows,
        "bargain_latest": bargain[-1] if bargain else None,
        "bargain_trend": (bargain[-1] - bargain[0]) if len(bargain) >= 2 else None,
        "bargain_trend_years": span_years,
        "contract_latest": cl_ratios[-1] if cl_ratios else None,
        "contract_yoy": ((cl_vals[-1] / cl_vals[-2] - 1) * 100.0
                         if len(cl_vals) >= 2 and cl_vals[-2] else None),
    }


def build_financials(calls: list[dict[str, Any]], code: str) -> dict[str, Any]:
    fin_call = _find_call(calls, "data_finance")
    payload = _code_data(_data(fin_call), code)
    sections = payload if isinstance(payload, dict) else {}
    merged: dict[str, dict[str, dict[str, Any]]] = {}
    for section in ("income", "balance", "cashflow"):
        for row in sections.get(section) or []:
            d = _date(row)
            if d:
                merged.setdefault(d, {})[section] = row

    capex: dict[int, float] = {}
    for row in _merge_rows(calls, "RPT_F10_FINANCE_GCASHFLOW"):
        d = str(row.get("REPORT_DATE") or "")[:10]
        y = year_of(d)
        v = num(row.get("CONSTRUCT_LONG_ASSET"))
        # 东财这个字段是「年初至今累计」：同一年的 03-31/06-30/09-30/12-31 是递增的。
        # 只认 12-31 的年报行，否则降序遍历时会被同年 Q1 的数覆盖，把年度 capex 低估、
        # FCF 虚高（600519：2025 年报 31.28 亿 vs Q1 9.01 亿）。
        if y is not None and v is not None and d.endswith(ANNUAL_SUFFIX):
            capex[y] = v

    all_dates = sorted(merged, reverse=True)
    annual_dates = _annual_dates(all_dates)
    # 一次算齐所有报告期的完整记录：年报序列给 Q / 第一节，`check` 给 14 项检查
    # 按“年报 / 半年报”两档取同一期别的序列（见 _check_basis）。
    records = {d: _period_record(d, merged[d], capex) for d in merged}
    annual = [records[d] for d in annual_dates[:6]]
    latest_date = all_dates[0] if all_dates else ""
    latest = dict(records.get(latest_date) or {})
    # 最新报告期是季报时，不能用“单季 OCF - 全年 capex”算 FCF；
    # 展示和估值统一使用最近年报 FCF，TTM 只作为参考字段。
    if annual:
        latest["fcf"] = annual[0].get("fcf")
        latest["fcf_margin"] = annual[0].get("fcf_margin")
        latest["fcf_basis"] = "最近年报"

    # 最新报告期的 TTM 字段（如果接口给了）
    if latest_date and latest_date in merged:
        inc = merged[latest_date].get("income", {})
        cf = merged[latest_date].get("cashflow", {})
        latest.update({
            "revenue_ttm": num(inc.get("OperatingRevenueTTM")),
            "net_profit_ttm": num(inc.get("NPParentCompanyOwnersTTM")),
            "ocf_ttm": num(cf.get("NetOperateCashFlowTTM")),
            "eps_ttm": num(inc.get("EPSTTM")),
        })

    return {
        "annual": annual,
        "latest": latest,
        "capex_years": sorted(capex),
        "margin_trend": _margin_trend(merged),
        "quarter_series": _quarter_series(merged),
        "structure": _structure(annual),
        # 第二节第 2 块「4象限企业发展趋势解读」的同期比较用（年报没出时取半年报）
        "periods": _diagnose_periods(merged, capex),
        # 第 1 块 14 项质量信号检查的比较期（与第 2 块同一套年报/半年报规则）
        "check": _check_basis(records, annual),
    }


def _quote(calls: list[dict[str, Any]], code: str) -> dict[str, Any]:
    payload = _data(_find_call(calls, "data_quote"))
    q = _code_data(payload, code)
    return q if isinstance(q, dict) else {}


def _profile(calls: list[dict[str, Any]], code: str) -> dict[str, Any]:
    payload = _data(_find_call(calls, "data_profile"))
    p = _code_data(payload, code)
    return p if isinstance(p, dict) else {}


def market_cap_yi(quote: dict[str, Any],
                  price: float | None = None) -> tuple[float | None, float | None]:
    """返回 (亿元市值, 元市值)；接口单位可能是元/万元/亿元，用价格×股本校准。

    `price` 传入时按该价重算（用于收盘口径），不再用接口那个实时市值。
    """
    shares = num(quote.get("total_shares"))
    if price and price > 0 and shares:
        yuan = price * shares
        return (yuan / 1e8, yuan)
    raw = num(quote.get("total_market_cap"))
    price = num(quote.get("price"))
    calc = (price * shares) if (price and shares) else None
    if raw is None:
        return (None, calc)
    factor = 1e8
    if calc:
        candidates = (1.0, 1e4, 1e8)
        factor = min(candidates, key=lambda f: abs(raw * f - calc))
    yuan = raw * factor
    return (yuan / 1e8, yuan)


def _mainop(calls: list[dict[str, Any]], annual: list[dict[str, Any]]) -> dict[str, Any]:
    """产品/业务分部：取最近年报 MAINOP_TYPE=2，计算收入占比和毛利率。"""
    rows: list[dict[str, Any]] = []
    for call in calls:
        if call.get("tool") == "RPT_F10_FN_MAINOP":
            rows.extend(_rows(call))
    if not rows:
        return {"available": False, "period": "", "products": []}

    dates = sorted({str(r.get("REPORT_DATE") or "")[:10] for r in rows if str(r.get("REPORT_DATE") or "")[:10]}, reverse=True)
    target = annual[0].get("date") if annual else ""
    annual_dates = [d for d in dates if d.endswith(ANNUAL_SUFFIX)]
    if target not in dates:
        target = annual_dates[0] if annual_dates else (dates[0] if dates else "")

    products: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if str(row.get("REPORT_DATE") or "")[:10] != target:
            continue
        if str(row.get("MAINOP_TYPE") or "") != "2":
            continue
        name = str(row.get("ITEM_NAME") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        revenue = num(row.get("MAIN_BUSINESS_INCOME"))
        cost = num(row.get("MAIN_BUSINESS_COST"))
        ratio = num(row.get("MBI_RATIO"))
        if ratio is not None and ratio > 1.5:
            ratio = ratio / 100.0
        gross = ((revenue - cost) / revenue * 100.0) if (revenue and cost is not None and revenue > 0) else None
        products.append({
            "name": name,
            "revenue": revenue,
            "revenue_yi": (revenue / 1e8) if revenue is not None else None,
            "ratio_pct": (ratio * 100.0) if ratio is not None else None,
            "cost": cost,
            "gross_margin": gross,
        })
    products.sort(key=lambda x: x.get("revenue") or 0, reverse=True)
    if products:
        total = sum((p.get("ratio_pct") or 0) for p in products)
        if total <= 0:
            rev_sum = sum((p.get("revenue") or 0) for p in products)
            for p in products:
                p["ratio_pct"] = ((p.get("revenue") or 0) / rev_sum * 100.0) if rev_sum else None
    return {"available": bool(products), "period": target, "products": products}

def build_report_data(calls: list[dict[str, Any]], code: str,
                      extra: dict[str, Any] | None = None) -> dict[str, Any]:
    financials = build_financials(calls, code)
    quote = _quote(calls, code)
    profile = _profile(calls, code)
    annual = financials["annual"]
    latest = financials["latest"]
    # 质量报告不画估值序列，价格只用于显示市值与现价：直接用行情。
    # 盘中 quote 被闸住时，fetch 会用目标日 K 线收盘合成 quote（src 以 derived:
    # 开头），此时不能再说"实时价"。
    price = num(quote.get("price")) or num(quote.get("prev_close"))
    price_basis = ("收盘价" if str(quote.get("src") or "").startswith("derived")
                   else "实时价")
    cap_yi, cap_yuan = market_cap_yi(quote, price=price)

    latest_year = annual[0]["year"] if annual else (latest.get("year"))

    return {
        "meta": {
            "code": code,
            "name": str(profile.get("name") or quote.get("name") or code),
            "industry": str(profile.get("industry") or profile.get("sector") or "暂无披露"),
            "business": str(profile.get("business") or ""),
            "price": price,
            "price_basis": price_basis,
            "price_date": str(quote.get("time") or "")[:10],
            "live_price": num(quote.get("price")),
            "market_cap_yi": cap_yi,
            "market_cap_yuan": cap_yuan,
            "quote_date": str(quote.get("time") or "")[:10],
            "report_year": latest_year,
            "latest_date": latest.get("date") or "",
            "annual_count": len(annual),
        },
        "financials": financials,
        "profile": profile,
        "mainop": _mainop(calls, annual),
        "shareholder": build_shareholder((extra or {}).get("shareholder")),
    }
