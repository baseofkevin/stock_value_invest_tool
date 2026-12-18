# -*- coding: utf-8 -*-
"""估值模块的全局阈值与权重。

2026-12-07 从 `stock_quality_screen` 拆出：估值与机构预期独立成一个工具。
这里只放估值/机构预期/决策矩阵相关常量；质量分 Q 的阈值留在质量工具里。
改权重/阈值不会改变数据口径，但会改变结论；版本号写入报告页脚。
"""
from __future__ import annotations

from pathlib import Path

VERSION = "1.4.0"      # 1.4.0：历史分位拆为 PE/PB/PS 40 + 换手率 10

PROJECT_DIR = Path(__file__).resolve().parent      # stock_valuation_screen/
HUB_DIR = PROJECT_DIR.parent                       # stock_value_invest_tool/

# ---- 图表窗口 -------------------------------------------------------------
VALUATION_YEARS = 10        # PE/PB/PS 走势图取最近 10 年；不足 10 年按全部可用历史
TREND_YEARS = 5             # 计算层仍会构建利润率曲线；估值报告不画它
TREND_QUARTERS = TREND_YEARS * 4

# ---- 股价区间位置（只展示，不进入 V / 结论） ------------------------------
# 口径（2026-12-08 与需求方确认）：
#   * 价格用**不复权 raw**，与选股工具一致；
#   * 历史最高 / 最低取日 K 的 high / low，窗口最多 10 年，库里有几年用几年；
#   * 判定「当前价是否落在区间下三分之一」：
#         下三分之一上沿 = 最低价 + (最高价 − 最低价) × 1/3
#         当前价 ≤ 上沿 → 满足
#   * K 线只读库里现有数据，不为这一项单独联网回补 10 年。
PRICE_RANGE_YEARS = 10
PRICE_RANGE_MAX_BARS = 2500      # ≈10 年日 K；read() 只取最近这么多根
PRICE_RANGE_MIN_BARS = 250       # 少于约 1 年不给区间位置，避免用几周的高低点下判断
PRICE_RANGE_LOWER_FRACTION = 1.0 / 3.0

# ---- 现金扣除与底线估值 -----------------------------------------------
CASH_ANCHOR_YEARS = (3, 5, 10, 15, 20)   # 底线价值 = 货币资金 + N × 最近年报净利润总额
# 可计分子项不足两项时，用最保守的 N 年现金底线兜底 V；安全边际映射到 0~100。
CASH_FALLBACK_YEARS = 3
CASH_MARGIN_RANGE = (-50.0, 50.0)        # 安全边际 -50% → 0 分，+50% → 100 分

# ---- 金融股 ---------------------------------------------------------------
FINANCIAL_INDUSTRY_KEYWORDS = ("银行", "保险", "证券")

# 本地年报不足 3 期：机构覆盖与历史分位都没有足够样本，跳过而不是出半成品。
# 判的是库里的年报期数，不是上市日期；浅库存由数据层先深取（见 finance.py）。
MIN_ANNUAL_YEARS = 3

# ---- 估值分权重（合计 100，综合口径） ------------------------------------
# V = 历史估值位置 50（PE/PB/PS 40 + 换手率 10） + 机构预期 30 + 现金底线 20
# 机构预期内部：目标价空间 10 + 预测 PE 10 + 未来净利增速 10
# 现金底线内部：扣现金 PE 10 + 3 年现金底线（市值/底线）10
VALUATION_WEIGHTS = {
    "historical_percentile": 40,
    "turnover_percentile": 10,
    "target_upside": 10,
    "forecast_pe": 10,
    "profit_growth": 10,
    "ex_cash_pe": 10,
    "cash_anchor": 10,
}

HISTORY_GROUP_LABEL = "PE/PB/PS/换手率 历史分位"

VALUATION_WEIGHT_TEXT = {
    "historical_percentile": "PE/PB/PS 历史分位",
    "turnover_percentile": "换手率历史分位",
    "target_upside": "机构目标价空间",
    "forecast_pe": "预测 PE 相对当前 PE",
    "profit_growth": "预期未来净利增速",
    "ex_cash_pe": "扣现金 PE",
    "cash_anchor": "3 年现金底线（市值/底线）",
}

# 打分区间：原始值从低到高线性映射到 0~100
VALUATION_RANGES = {
    "target_upside": (-30.0, 30.0),   # 目标价空间，0% 得 50 分
    "forecast_pe": (-20.0, 20.0),     # 当前 PE / 预测 PE - 1，0% 得 50 分
    "profit_growth": (-15.0, 25.0),   # 未来 1~3 年净利增速均值，0% 得 37.5 分
}

# 扣现金 PE =（市值 − 货币资金）÷ 净利润；越低越便宜，40x 以上 0 分。
# 现金 > 市值（扣现金市值为负）直接 100 分：市场付的钱已经低于账上现金。
CASH_PE_RANGE = (0.0, 40.0)

# 3 年现金底线用「市值 / 底线」倍数打分：1x（市值等于底线）→100，10x→0。
# 不用安全边际百分比，是因为多数公司 3 年底线远低于市值，百分比会挤在 0 分；
# 倍数保留区分度，且报告第一节本来就展示这个倍数。
CASH_CAP_TIMES_RANGE = (1.0, 10.0)

# ---- 历史分位的七档（报告「估值位置」那段话用） --------------------------
VAL_BANDS = (
    (0.0, 10.0, "历史底部", "明显偏便宜"),
    (10.0, 30.0, "下三分之一", "偏便宜"),
    (30.0, 45.0, "中偏低", "略偏便宜"),
    (45.0, 55.0, "正中", "中性"),
    (55.0, 70.0, "中偏高", "略偏贵"),
    (70.0, 90.0, "上三分之一", "偏贵"),
    (90.0, 100.1, "历史顶部", "明显偏贵"),
)
VAL_SPREAD_TOL = 25.0
VAL_SPREAD_STRONG = 45.0
VAL_MIN_SAMPLE_WEEKS = 52
HIST_VAL_MIN_METRICS = 2

# 换手率历史分位：曲线用周均，评分用最新 20 日均；自身历史样本至少 52 周。
# 现有库里只有当前流通股本，历史换手率按「成交量 ÷ 当前流通股本」近似；
# 送转/增发/解禁会带来偏差，报告需注明。
TURNOVER_CURRENT_DAYS = 20
TURNOVER_MIN_WEEKS = 52

# ---- 质量 × 估值决策矩阵 --------------------------------------------------
# Q 的硬地板与买入类 key 必须与质量工具保持同一个数：
#   stock_quality_screen/config.py::QUALITY_HARD_FLOOR
#   stock_quality_screen/config.py::BUY_KEYS
# 两边不一致时 `tests/test_config_contract.py` 会红。
QUALITY_HARD_FLOOR = 45.0
BUY_KEYS = ("buy", "buy_ok", "buy_small", "buy_trial")

# 可买的数据前置条件（机构覆盖由本工具算；Q 覆盖/关键检查由质量结果带进来）
BUY_MIN_INSTITUTION_COVERAGE = 3
BUY_MIN_QUALITY_COVERAGE = 80.0
BUY_CRITICAL_CHECKS = (
    "cash_flow", "leverage", "goodwill", "nonrecurring", "cash_debt",
)
RISK_HEADLINE_KEYS = ("cash_flow", "cash_debt")

DECISION_MATRIX = (
    {
        "q_min": 75.0,
        "rules": (
            {"v_min": 65.0, "key": "buy", "label": "推荐买入",
             "reason": "质量好且估值便宜", "text": "推荐买入"},
            {"v_min": 50.0, "key": "watch_price", "label": "好公司，等价格",
             "reason": "质量通过，估值尚未到舒服区间", "text": "等价格"},
            {"v_min": 35.0, "key": "expensive", "label": "好公司，但偏贵，等价格",
             "reason": "质量通过，估值偏贵", "text": "偏贵"},
            {"v_min": None, "key": "expensive", "label": "好公司，但太贵",
             "reason": "质量通过，估值明显偏贵", "text": "太贵"},
        ),
    },
    {
        "q_min": 65.0,
        "rules": (
            {"v_min": 80.0, "key": "buy", "label": "推荐买入",
             "reason": "质量中等偏上，估值明显低估", "text": "推荐买入"},
            {"v_min": 70.0, "key": "buy_ok", "label": "可买",
             "reason": "质量中等偏上，估值便宜", "text": "可买"},
            {"v_min": 50.0, "key": "watch", "label": "观察",
             "reason": "质量中等偏上，估值不够便宜", "text": "观察"},
            {"v_min": None, "key": "avoid", "label": "回避",
             "reason": "质量中等偏上，但估值不便宜", "text": "回避"},
        ),
    },
    {
        "q_min": 55.0,
        "rules": (
            {"v_min": 75.0, "key": "buy_small", "label": "小仓买入",
             "reason": "质量一般，估值足够便宜，仅小仓", "text": "小仓买入"},
            {"v_min": 50.0, "key": "watch", "label": "观察",
             "reason": "质量一般，估值不够便宜", "text": "观察"},
            {"v_min": None, "key": "avoid", "label": "回避",
             "reason": "质量一般且估值不便宜", "text": "回避"},
        ),
    },
    {
        "q_min": 45.0,
        "rules": (
            {"v_min": 80.0, "key": "buy_trial", "label": "小仓试错",
             "reason": "质量偏弱，只在明显低估时小仓", "text": "小仓试错"},
            {"v_min": 65.0, "key": "watch", "label": "观察",
             "reason": "质量偏弱，估值不够便宜", "text": "观察"},
            {"v_min": None, "key": "avoid", "label": "回避",
             "reason": "质量偏弱且估值不便宜", "text": "回避"},
        ),
    },
)

# ---- 第三节：企业的基本面底（纯展示，不进 V/结论） -----------------------
# 口径与原质量工具完全一致：单季 _Q / TTM，只跟上一年同季比。
FB_SERIES_QUARTERS = 12
FB_SHOW_QUARTERS = 8
FB_MIN_QUARTERS = 6
FB_TREND_POINTS = 3
FB_ROE_SLIP_MAX = 1.0
FB_AR_INV_RATIO_SLIP = 0.03
FB_CASH_NI_LONG_YEARS = 5
FB_CASH_NI_MIN_YEARS = 3
FB_CASH_NI_LONG_MIN = 0.70
FB_CASH_NI_TARGET = 1.00

# ---- 展示用阈值（基本面底与分数条配色） -----------------------------------
CASH_NI_OK = 0.70                # 净现比 ≥0.7 健康
CASH_NI_WEAK = 0.30              # <0.3 危险
SCORE_BAR_GOOD = 65              # 分数条 ≥65 绿色
SCORE_BAR_BAD = 45               # <45 红色
