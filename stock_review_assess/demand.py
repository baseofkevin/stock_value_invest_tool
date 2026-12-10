"""合同负债（预收款）→ 订单方向：一句措辞 + 悬停明细。

**一处判定，两处显示**：

* `/cycle` 页把它并进「位置」标签，做成限定语（`web/app.py::_demand_suffix`）；
* `/review` 页把它当「提示」列里的一条（`review.py::_notes`）。

之所以收在一个函数里，是因为两页要讲的是**同一件事**。各写一份的后果不是
"多几行代码"，而是同一只票在两个页面上的说法慢慢跑偏——一边说"订单回升"，
一边说"需求仍强"，看的人只会怀疑哪个是真的。

**只做提示**：不参与赔率分、不改变分档和排序，也不改任何标签。它回答的是
"要不要多看一眼"，不是"能不能买"——和硬门槛一样，只标识、不否决。

口径（阈值在 `config.py`）：

    同比 ≥ GATE3_CL_YOY_MIN（+20%）   → 订单在变厚
    同比 ≤ GATE3_CL_YOY_FAIL（−10%）  → 订单在流失
    中间                              → 当作"平稳"，不说
    占年化营收 < CL_SHARE_MIN（2%）    → 占比太小，同比的大百分比只是噪声，不说
    两期缺一期 / 没有营收             → 算不出同比，不说

措辞跟着周期位置走：低位问"能不能起来了"，高位问"是不是还撑着"。
没有位置（非周期股、这一批没跑周期）按 `neutral` 处理。
"""
from __future__ import annotations

from . import config


def _yi(value, digits: int = 1) -> str:
    """元 → 亿元。合同负债动辄几亿，用元写在提示里没人读得出来。"""
    if value is None:
        return "—"
    try:
        return f"{float(value) / 1e8:,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def metrics(cl, prev, rev) -> dict:
    """三个原始数 → 同比、占年化营收。缺数就是 `None`（调用方按"没有"处理）。

    `yoy` 用**去年同季**而不是上一季：合同负债在年末集中确认，环比比出来的
    多半是季节性。`share` 的分母是年化营收（本季 × 4），不是单季——
    否则 Q1 的占比会凭空大四倍。
    """
    yoy = cl / prev - 1.0 if (cl is not None and prev and prev > 0) else None
    share = cl / (rev * 4.0) if (cl is not None and rev and rev > 0) else None
    return {"value": cl, "prev": prev, "yoy": yoy, "share": share}


#: (位置, 方向) → 措辞。位置只有 low / high / neutral 三值，方向只有 up / down。
_WORDING = {
    ("low", "up"): "订单回升",
    ("low", "down"): "订单仍弱",
    ("neutral", "up"): "订单回升",
    ("neutral", "down"): "订单走弱",
    ("high", "up"): "订单仍强",
    ("high", "down"): "需求转弱",
}


def detail(info: dict, yoy: float, share: float) -> str:
    """一句话摆事实：金额、去年同季、同比、占比。悬停气泡的第一行。"""
    return (f"合同负债 {_yi(info.get('value'))} 亿（去年同季 "
            f"{_yi(info.get('prev') or 0)} 亿），同比 {yoy:+.0%}，"
            f"占年化营收 {share:.1%}")


def judge(info: dict | None, position: str | None = None) -> dict | None:
    """合同负债 → 订单方向。说不清就返回 `None`——**宁可不占位置**。

    `info` 是 `metrics()` 的输出（`{value, prev, yoy, share}`），
    `position` 取 `low / high / neutral`，其它值一律按 `neutral` 措辞。
    """
    if not info:
        return None
    yoy, share = info.get("yoy"), info.get("share")
    if yoy is None or share is None or share < config.CL_SHARE_MIN:
        return None
    if yoy >= config.GATE3_CL_YOY_MIN:
        direction, tone = "up", "good"
    elif yoy <= config.GATE3_CL_YOY_FAIL:
        direction, tone = "down", "warn"
    else:
        return None

    key = ((position or "neutral"), direction)
    return {
        "key": "order",
        "label": _WORDING.get(key) or _WORDING[("neutral", direction)],
        "tone": tone,
        "direction": direction,
        "value": info.get("value"),
        "prev": info.get("prev"),
        "yoy": yoy,
        "share": share,
        "detail": detail(info, yoy, share),
    }
