"""启动日定位、逐条裁决与剔除原因归一。

从原版 `kline_screen/rules.py` 原样搬来，只有三处改动，每处都有充分理由：

1. **bar 从 3 元组 `(date, close, volume)` 改成 dict。** hub 的 `kline` 行是
   `{"date","open","high","low","close","volume","amount"}`，硬转元组是给
   两个数据形状之间加一道没有收益的翻译层。
2. **`judge` 的 ③ 不再检查 `IsDelisted` / `Ifsuspend`。** 原版从服务端横截面行
   读这两个标记；共享库的 `scan` 只存"当日有价"的股票（`ClosePrice > 0`），
   停牌/退市股**根本不在行里**——`d0 not in cross_by_day` 那条分支已经先拦了。
   保留检查只会对着一个恒不存在的字段空转。
3. **`cross_by_day` 的行从服务端字段（`ChangePCT`）改成库列（`pct_chg`）。**
   数值与单位（百分数）完全一致。

2026-12-03 又删掉两条裁决：

4. **③ 的「启动日涨幅 ∈ [0.5%, 20.5%]」**（连同 `chg_lo` / `chg_hi` 两个参数）。
   四个基准日实测：仅靠它挡下的票全部是 0.27%~0.48% 的**微涨启动**（公用事业、
   环保、纺织、建筑里的低估值慢牛），拿它当噪音误杀，与本模块「宽口径候选池、
   后面再人工看行业与基本面」的定位相悖。上限 20.5% 更是从没生效过——主板 10%、
   创业板/科创板 20.00% 都落区间内，只有北交所 30% 会被挡。③ 保留的只是
   「启动日必须查得到横截面行」这条**数据完整性兜底**，不是筛选条件。
5. **⑥ 「启动后未跌破 MA20」**（恒不触发，见 `judge` 末尾的说明与 README §3.6）。

2026-12-21 起 `find_start` 额外计算 MA120 趋势标签（`ma120_slope` / `ma120_ok`），
`judge` 默认主名单行为不变；它只用于输出标签和扩展观察池（README §7）。
"""

from __future__ import annotations

import re

from .params import (MA120_LOOKBACK, MA120_TOL, MIN_HISTORY,
                     NEW_STOCK_YEARS)


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def ma(v, n, i):
    return sum(v[i - n + 1:i + 1]) / n if i >= n - 1 else None


def find_start(code, name, bars, S):
    """在 S 日回溯该股的启动日 d*。失败时返回 (None, 原因)。

    `bars` 是 hub `kline` 行（dict），按日期升序。
    """
    if not bars:
        return None, "无K线数据"
    i = next((j for j, x in enumerate(bars) if x["date"] == S), None)
    if i is None:
        return None, f"K线无 {S} 数据"
    if i < MIN_HISTORY:
        # i 是 S 的 0 基下标，bars[:i+1] 实际有 i+1 根。
        return None, f"K线历史不足({i + 1}根，需≥{MIN_HISTORY + 1})"
    cl = [x["close"] for x in bars]
    vo = [x["volume"] for x in bars]
    up = 0
    for j in range(i, 19, -1):
        m = ma(cl, 20, j)
        if m and cl[j] > m:
            up += 1
        else:
            break
    if up == 0:
        return None, "未站上 MA20"
    ci = i - (up - 1)
    # 回扫最多到索引 20（i≥70 时约 51 天），若股票连续更久站在 MA20 上方，
    # ci 会停在回扫边界而不是真正的上穿日。规则文档 §2.1 ① 要求
    # 「收(d*−1) ≤ MA20(d*−1) 且 收(d*) > MA20(d*)」，这里补齐前半句的断言。
    if ci > 0:
        mprev = ma(cl, 20, ci - 1)
        if mprev is not None and cl[ci - 1] > mprev:
            return None, "非真上穿（连续站上 MA20 超过回扫上限）"
    m120 = ma(cl, 120, ci)
    m120_prev = ma(cl, 120, ci - MA120_LOOKBACK)
    ma120_slope = ((m120 / m120_prev - 1) * 100
                   if m120 is not None and m120_prev else None)
    ma120_ok = (m120 >= m120_prev * MA120_TOL
                if m120 is not None and m120_prev is not None else None)
    return {"code": code, "name": name, "d_star": bars[ci]["date"], "age": i - ci,
            "close": cl[i], "ma20": ma(cl, 20, i), "ma60": ma(cl, 60, i),
            "cl_s": cl[ci], "m20s": ma(cl, 20, ci), "m60s": ma(cl, 60, ci),
            "m120s": m120, "m120_prev": m120_prev,
            "ma120_slope": ma120_slope, "ma120_ok": ma120_ok,
            "vcross": (vo[ci] / (sum(vo[ci - 5:ci]) / 5)
                       if ci >= 5 and sum(vo[ci - 5:ci]) else 0),
            "_ci": ci, "_i": i}, ""


def dd_gate(det, bars, r_max, lr_max, months, gap):
    """⑧ 底部位置：**跌得够深**（r）且**离底够近**（lr）。返回 (是否通过, 原因)。

    2026-12-30 起按**月线**口径：高低点取最近 `months` 个**完整月**的月末收盘，
    S 所在月不参与高低点（避免月中半根周/月线），S 当天收盘仍作为当前价：
      r  = close(S) / max(月收盘, 近 months 个完整月)   —— 距窗口最高点还有多少
      lr = close(S) / min(月收盘, 近 months 个完整月)   —— 从窗口最低点涨了多少

    `r ≤ 0.70` 保证「确实跌下来了一轮」，`lr ≤ 1.30` 保证「刚起来、不是反弹
    了一大截」。只有 r 是不够的：2026-11-27 实测 r=0.50 时仍留下 sz002931
    锋龙股份（距 250 日低点 3.06×，从底部反弹两倍），同时砍掉贴底的华电新能
    (lr=1.07)、特变电工 (1.09)、久立特材 (1.10)；补上 lr 才把这两头都拨正。

    除权票（raw 价格不可比）在这里**剔除**而不是放行：月线窗口覆盖的日线中
    出现单日
    ≤ -21% 的跌幅，说明有送转/拆分把价格序列打断了，`r`/`lr` 算出来的是
    两个不同标尺的比值，放行等于用假数据做判断。北交所涨跌幅 30%，正常的
    一天就能跌 21%，所以 bj 跳过这段检测。
    """
    if not r_max:
        # `--dd-max 0` 是 ⑧ 的**总开关**：关掉它连 lr 一起不查，否则「关闭 ⑧」
        # 会因为 `--dd-lr` 的默认值 1.30 仍然生效而变成「半开」——那是让人意外的行为。
        # 只想查 lr 的话把 dd_max 设成 0.99，不要靠 dd_lr 单独开。
        return True, ""
    i = det["_i"]
    if i < 0 or i >= len(bars):
        return False, "⑧ 缺少 S 日 K 线，无法判定底部位置"
    s_date = str(bars[i].get("date") or "")
    cur_month = s_date[:7]
    month_close: dict[str, float] = {}
    for b in bars[:i + 1]:
        d = str(b.get("date") or "")
        if len(d) < 7 or d[:7] >= cur_month:
            continue
        c = fnum(b.get("close"))
        if c is not None:
            month_close[d[:7]] = c          # bars 升序：每月最后一根收盘
    if len(month_close) < months:
        return False, (f"⑧ 近{months}个完整月线不足（仅{len(month_close)}个，"
                       f"无法判定底部位置）")
    seg_months = sorted(month_close)[-months:]
    first_month = seg_months[0]
    # 日线除权检测仍用日线（月收盘会掩盖单日 -21% 的断点）；只查月线窗口覆盖的日线
    seg_daily = [b for b in bars[:i + 1]
                 if str(b.get("date") or "")[:7] >= first_month]
    if gap and not str(det["code"]).startswith("bj"):
        for j in range(1, len(seg_daily)):
            a, b = (fnum(seg_daily[j - 1].get("close")),
                    fnum(seg_daily[j].get("close")))
            if a and b is not None and b / a - 1 < gap:
                return False, (f"⑧ 疑似除权（{seg_daily[j]['date']} 单日"
                               f"{(b / a - 1) * 100:+.1f}%），raw 价格不可比")
    cl = [month_close[m] for m in seg_months]
    last = fnum(bars[i].get("close"))
    if last is None:
        return False, "⑧ 缺少 S 日收盘价，无法判定底部位置"
    hi, lo = max(cl), min(cl)
    if hi <= 0 or lo <= 0:
        return False, f"⑧ 近{months}个月收盘价异常（含 0）"
    r = last / hi
    if r_max and r > r_max:
        return False, (f"⑧ 距{months}个月高仅跌{(1 - r) * 100:.1f}%"
                       f"（需≥{(1 - r_max) * 100:.0f}%）")
    lr = last / lo
    if lr_max and lr > lr_max:
        return False, (f"⑧ 已离{months}个月低{(lr - 1) * 100:.0f}%"
                       f"（需≤{(lr_max - 1) * 100:.0f}%）")
    return True, ""


def judge(det, bars, S, N, cross_by_day, st_by_day, new_by_day,
          gap, c3, dd=None, *, old_rule=True, new_rule=False):
    """逐条裁决。返回 (是否入选, 剔除原因)。

    现存四条：⑦ 新鲜度 → ④ 均线结构 → ⑤ ST/次新 → ⑧ 底部位置。
    ② 放量已于 2026-12-30 删除（量能倍数仍计算并展示，但不再参与裁决）；
    ③ 只剩数据完整性兜底（启动日查得到横截面行），⑥ 已于 2026-12-03 删除
    （定义性条件，恒不触发）。④ 的 MA20 三日斜率已于 2026-12-03 删除
    （与 ⑧ 功能重叠，实测收益无差异，README §3.8）。
    ① 毛利率改善已于 2026-12-04 连同 `finance` 取数一起删除（只做标注、从不淘汰票，
    见 README §1.5）。

    `dd` 是 ⑧ 的参数四元组 `(r_max, lr_max, months, gap)`；`None` = 关闭 ⑧
    （旧调用点、单测里不传就保持原行为）。

    `old_rule` / `new_rule` 是 2026-12-21 加的可选开关，只给「扩展观察池」用：
      * 默认 `old_rule=True, new_rule=False` = 主名单的现行裁决，行为不变；
      * `old_rule=False, new_rule=True` = 旧 ④a/④b 不要求，但要求 MA120 趋势通过，
        用来找出「旧规则不过、但新规则过」的观察池票。
    """
    c = det["code"]
    d0 = det["d_star"]
    if det["age"] > N:
        return False, f"⑦ 距启动{det['age']}日 > N={N}"
    # ③ 的涨幅判定已于 2026-12-03 删除，这里只留**数据完整性兜底**：启动日
    # 必须在横截面里查得到该股。它不是筛选条件——查不到就等于「无法确认那天
    # 真的在交易」；而 ⑤ 的 ST 判定读的是 st_by_day[d0]，d0 缺失时会取到空集、
    # 把停牌股静默放行。宁可给一个明确原因，也不让数据缺口伪装成「通过」。
    #
    # age 是「该股自己的 K 线索引差」，不是市场交易日差。若窗口内停牌，
    # d* 的实际日期可能早于 need[0]，而 cross_by_day 只覆盖 need → 若不单列
    # 原因，就会被误记成「未通过日频条件」，污染追溯信息。
    if d0 not in cross_by_day:
        return False, f"③ 启动日({d0})不在本次覆盖窗口（该股存在停牌）"
    if c not in cross_by_day[d0]:
        return False, f"③ 启动日({d0})缺横截面数据（停牌或数据缺口）"
    if old_rule:
        if det["m20s"] is None or det["m60s"] is None:
            return False, "④ 启动日无均线数据"
        if det["m20s"] < det["m60s"] * c3:
            return False, f"④ 启动日 MA20 < MA60×{c3}"
    if new_rule:
        if det.get("ma120_ok") is None:
            return False, "④ 启动日无 MA120 数据"
        if not det["ma120_ok"]:
            return False, (f"④ 启动日 MA120 20日斜率 < "
                           f"{(MA120_TOL - 1) * 100:+.0f}%")
    # ④c「MA20(d*) > MA20(d*−3)×0.99」已于 2026-12-03 删除。它与 ⑧ 回答的是
    # 同一个问题（还在下跌途中吗），实测四个基准日里它挡下的票有 65%~90%
    # 随后照样被 ⑧ 挡死；97 个基准日、1819 条样本的前瞻 20 日收益差异
    # −0.13pp，落在噪声内。详见 README §3.8。
    if gap and det["cl_s"] / det["m60s"] >= gap:
        return False, f"④ 启动日 距MA60 ≥ {gap}"
    if c in st_by_day.get(d0, set()):
        return False, "⑤ ST"
    if c in new_by_day.get(d0, set()):
        return False, f"⑤ 次新（未满{NEW_STOCK_YEARS:g}年）"
    # d* 当天不是 ST/次新，不代表 S 日也不是。S 一定在 need 里，
    # 这两个集合已取到，复检成本为零；否则「d* 之后被 ST」的股票仍会入选。
    if c in st_by_day.get(S, set()):
        return False, "⑤ S日 ST"
    if c in new_by_day.get(S, set()):
        return False, f"⑤ S日 次新（未满{NEW_STOCK_YEARS:g}年）"
    # ⑥「启动后未跌破 MA20」已于 2026-12-03 删除。它在数学上恒不触发：
    # `find_start` 的 d* 就是「从 S 往回数、连续站在 MA20 上方那一段的起点」，
    # 因此 [ci, i] 每天都必然满足 close > MA20，那个循环永远走不到 return。
    # 留着它只会让读代码的人以为这里有一道独立风控（README §3.6）。
    if dd:
        ok, why = dd_gate(det, bars, *dd)
        if not ok:
            return False, why
    return True, ""


def old_rule_failed(reason):
    """主裁决的 `why` 是否停在旧 ④a/④b（均线可得或 MA20≥MA60×C3）。

    扩展观察池只在「主名单被旧规则挡下」时才有意义；其他原因（⑦③⑤⑧）
    即使换用新规则也不该放进来。单独抽出来，避免 pipeline 里直接匹配文案。
    """
    return (reason == "④ 启动日无均线数据"
            or reason.startswith("④ 启动日 MA20 < MA60×"))


REJ_STAGE = {"FS": "find_start 定位启动日",
             "JD": "judge 逐条裁决"}


def reason_cat(why):
    """把剔除原因归一成**聚合键**：可变数字 → #，固定均线周期放行。

    只用于「剔除统计」的顶层分组（把 `⑦ 距启动4日 > N=4` 等合成一行），
    **不得**当作唯一账本。真实参数保留在「剔除明细」的原文键里，
    逐股对应关系保留在「剔除代码」里，否则历史 JSON 无法反推当时阈值。

    `MA20`/`MA60` 是写死在 find_start()/judge() 里的固定周期，一并抹成 `MA#`
    只会让统计表读不出是哪条均线，因此放行 `MA\\d+`；其余数字仍归一。
    """
    return re.sub(r"MA\d+|[\d.]+",
                  lambda m: m.group(0) if m.group(0).startswith("MA") else "#",
                  why)


#: 聚合键 → 能读给人看的一行。`#` 只是分组的占位符（"距启动#日 > N=#"），
#: 直接印出来像程序漏填了变量——用户只会以为是 bug。
_LABELS = (
    ("⑦ 距启动", "⑦ 启动日距今天数超过 N（--n，默认 4）"),
    ("④ 启动日 MA20 < MA60", "④ 启动日 MA20 低于 MA60 的要求倍数"),
    ("④ 启动日 距MA60", "④ 启动日已高于 MA60 允许上限"),
    ("⑤ 次新", f"⑤ 次新（上市不满 {NEW_STOCK_YEARS:g} 年）"),
    ("⑧ 距", "⑧ 距窗口最高收盘跌幅不足（--dd-max）"),
    ("⑧ 已离", "⑧ 已离窗口最低收盘过远（--dd-lr）"),
    ("⑧ 疑似除权", "⑧ 疑似除权，raw 价格不可比"),
    ("⑧ 近", "⑧ 窗口内 K 线/有效价不足（数据不可比）"),
)


def reason_label(cat: str) -> str:
    """把 `reason_cat()` 的聚合键变成人话；认不出来的就把 `#` 换成省略号。"""
    for prefix, label in _LABELS:
        if cat.startswith(prefix):
            return label
    return cat.replace("#", "…")
