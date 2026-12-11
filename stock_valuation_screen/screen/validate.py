# -*- coding: utf-8 -*-
"""轻量校验：只检查估值计算链能否安全渲染。"""
from __future__ import annotations

import math
from typing import Any

import config


class ScreenError(RuntimeError):
    pass


class SkipStock(ScreenError):
    """不满足处理条件（如本地年报不足 3 期），跳过而不算失败。"""


def _finite(value: Any) -> bool:
    try:
        return value is None or math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def validate(data: dict[str, Any]) -> None:
    meta = data.get("meta") or {}
    if not meta.get("code"):
        raise ScreenError("缺少股票代码")
    annual = (data.get("financials") or {}).get("annual") or []
    if not annual:
        raise ScreenError("没有可用年报，无法做估值")
    if len(annual) < config.MIN_ANNUAL_YEARS:
        raise SkipStock(
            f"本地财报不足 {config.MIN_ANNUAL_YEARS} 期（仅 {len(annual)} 个年报），"
            "先补齐财报再算")
    v = data.get("valuation_score") or {}
    # V 允许为空：无机构覆盖或缺少估值/增速时，报告应显示“数据不足”，而不是直接失败。
    if not _finite(v.get("score")):
        raise ScreenError("估值分不是有效数字")
    if not (data.get("decision") or {}).get("label"):
        raise ScreenError("缺少结论")
    if not data.get("tracking"):
        raise ScreenError("缺少跟踪清单")
