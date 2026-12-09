# -*- coding: utf-8 -*-
"""全局阈值与权重。

所有评分都显式写在这里，不把魔法数字散落在计算代码里。
修改权重/阈值不会改变数据口径，但会改变结论；版本号写入报告页脚。
"""
from __future__ import annotations

from pathlib import Path

VERSION = "0.9.15"   # 0.9.15：股本股东改用库里全部季度、删 QFII 图（holder REVISION=2）
                      # 0.9.14：2.13.0 建议（改造文档）：盈利结构改名 + 垄断性标注 + 存续安全
                      # 0.9.13：第二节新增「4象限企业发展趋势解读」（screen/diagnose.py）

PROJECT_DIR = Path(__file__).resolve().parent      # stock_quality_screen/
HUB_DIR = PROJECT_DIR.parent                       # stock_value_invest_tool/

# 默认输出目录指向**共享的 output/**，不是源码目录下的 html-report/。
#
# 原来这里是 `PROJECT_DIR / "html-report"`，于是每次跑都会在源码目录里撒一堆
# HTML。跑三五次之后 `stock_quality_screen/` 里躺着几十份报告和一个 html-report2/，
# 谁都说不清哪份是最新的。
#
# 现在各工具的产物统一进 `stock_value_invest_tool/output/<工具名>/`（见 output/README.md）。
# 这里只给到 `output/quality-screen`，**不带批次日期**——批次要按输入 CSV 的日期
# 分目录，而 `config.py` 在 import 时不知道这次跑的是哪份 CSV。
# `stock_report.py` 的 `_out_dir_for()` 拿到 CSV 后补上日期那一层。
#
# 这个值**不是**命令行 --out-dir 的默认值：那个参数已经删掉了（见 stock_report
# 模块文档）。产物位置只由 `_out_dir_for()` 算，保证可预测。
DEFAULT_OUT_DIR = str(HUB_DIR / "output" / "quality-screen")

# 批量模式的产物只有两处：`output/quality-screen/<批次日期>/` 里的单股 HTML、
# 同目录的导航页。输入 CSV 本身只读：批量不写任何 CSV，输入表一个字节都不动。

# ---- 图表窗口 -------------------------------------------------------------
TREND_YEARS = 5             # 利润率曲线看最近 5 年
TREND_QUARTERS = TREND_YEARS * 4   # 5 年 = 20 个报告季度

# ---- 估值参数 -------------------------------------------------------------
WACC = 9.0                  # 无风险利率 + 风险溢价，默认 9%；用于 ROIC−WACC 与盈利结构判断
RISK_FREE = 2.0

# ---- 金融股 ---------------------------------------------------------------
# 银行 / 保险 / 证券没有可比的 FCF、速动比率与有息负债口径，
# 强行打分只会得到“低质量”的假象，因此直接标记不适用、不出结论。
FINANCIAL_INDUSTRY_KEYWORDS = ("银行", "保险", "证券")

# ---- 质量分权重（合计 100） ----------------------------------------------
QUALITY_WEIGHTS = {
    "returns": 30,
    "cash": 25,
    "balance": 20,
    "durability": 15,
    "accounting": 10,
}

# 五个维度的中文名。以前这几个名字写在 score._group() 调用里、又写了一遍在
# render 的说明文字里，改一处就出现「表里叫资本回报、正文叫回报能力」。
QUALITY_GROUP_LABELS = {
    "returns": "资本回报",
    "cash": "现金创造力",
    "balance": "资产负债表",
    "durability": "成长与稳定",
    "accounting": "会计质量",
}

# 报告页脚要把权重写成「资本回报 30% + …」，文案与维度名保持同一份。
QUALITY_WEIGHT_TEXT = QUALITY_GROUP_LABELS

# ---- 质量分子项满分（每组合计必须等于组权重，0.9.0 起集中在这里） ---------
# 组内缺失的子项按 0 分计入组总分，所以子项满分之和一旦与组权重不等，
# 该组会系统性偏高或偏低——tests/test_quality.py 有断言守着这一点。
QUALITY_ITEM_MAX = {
    "returns": {"spread": 14, "above_wacc": 10, "roe": 6},                  # 30
    "cash": {"fcf_years": 6, "fcf_ni": 8, "cfo_ni": 7, "fcf_margin": 4},    # 25
    "balance": {"net_debt_ebit": 8, "interest": 6, "goodwill": 6},          # 20
    "durability": {"rev_cagr": 5, "gm_stability": 4, "roe_stability": 3, "dilution": 3},  # 15
    "accounting": {"accrual": 5, "deducted": 5},                            # 10
}

# ---- 质量分子项的打分区间（0.9.8 起） -------------------------------------
# 每项 (下界, 上界, 方向)：方向 up = 越大越好（到上界满分），down = 越小越好（到下界满分）。
# 以前这 13 组区间硬编码在 score.py 的 _item(...) 里，改 config 的满分只改一半：
# 满分改了、区间没改，Q 会悄悄偏。比值型子项（ROIC 高于 WACC 的年数、FCF 为正年数）
# 没有区间，按「已知年数里占几成」算，所以不在下表里。
QUALITY_ITEM_RANGES = {
    "returns": {
        "spread": (0.0, 15.0, "up"),          # ROIC − WACC，pct
        "roe": (8.0, 20.0, "up"),             # ROE 中位数，%
    },
    "cash": {
        "fcf_ni": (0.0, 1.0, "up"),           # FCF / 净利润
        "cfo_ni": (0.7, 1.2, "up"),           # CFO / 净利润
        "fcf_margin": (0.0, 15.0, "up"),      # FCF / 营收，%
    },
    "balance": {
        "net_debt_ebit": (0.0, 3.0, "down"),  # 净有息负债 / EBIT
        "interest": (3.0, 10.0, "up"),        # 利息保障倍数
        "goodwill": (0.0, 20.0, "down"),      # 商誉 / 归母净资产，%
    },
    "durability": {
        "rev_cagr": (0.0, 15.0, "up"),        # 营收 CAGR，%
        "gm_stability": (0.0, 5.0, "down"),   # 毛利率标准差，pct（还要再乘水平系数）
        "roe_stability": (0.0, 8.0, "down"),  # ROE 标准差，pct
        "dilution": (0.0, 3.0, "down"),       # 股本 CAGR，%
    },
    "accounting": {
        "accrual": (0.0, 10.0, "down"),       # 应计利润 / 总资产，%
        "deducted": (70.0, 100.0, "up"),      # 扣非净利润占比，%
    },
}

# ---- 质量分档（报告里的「分档」说明读这张表） -----------------------------
# (下限含, 档名)：等级只是标签，不参与打分、不改变结论。
QUALITY_GRADES = (
    (85.0, "优秀"),
    (75.0, "良好"),
    (65.0, "中等偏上"),
    (55.0, "中等"),
    (45.0, "偏弱"),
    (0.0, "差"),
)

# 报告里分数条的配色（只影响观感，不参与判断）：≥65 绿、<45 红，中间保持中性。
# 65 是「中等偏上」的下限，45 必须与 QUALITY_HARD_FLOOR 相同（tests/test_quality.py 有断言守着）。
SCORE_BAR_GOOD = 65.0
SCORE_BAR_BAD = 45.0

# ---- 毛利率稳定性的「水平」门槛（0.9.0 起） ------------------------------
# σ 只说明“稳不稳”，不说明“高不高”：毛利率 5% 的公司 σ 再小也是稳定的低毛利，
# 不该在稳定性这一格拿满 4 分。以 15% 为下限、25% 为满分线，
# 上限 25 与盈利结构「定价权」用的是同一个门槛，两处口径可以互相解释。
QUALITY_GM_LEVEL_FLOOR = 15.0
QUALITY_GM_LEVEL_FULL = 25.0
QUALITY_ACCRUAL_YEARS = 3        # 应计利润取近 N 年中位数，避开单年一次性项目

# 上市不足 3 年（年报 <3 个）不处理：5 年口径的 Q、稳定性 σ、CAGR 在 2 年数据上没有意义。
# 这是硬门槛——不足者整只股票跳过（批量标「跳过：上市不足 3 年」，不算失败），
# 不出「数据不足」的半成品报告。见 screen/validate.py::SkipStock。
MIN_ANNUAL_YEARS = 3

# ---- 风险阈值 -------------------------------------------------------------
# 检查 1 的四档判定用下面的 CASH_NI_*；第五节跟踪表的阈值也用 CASH_NI_OK，
# 不再单独维护一个 0.8 的“跟踪线”（两处口径打架会让读者以为哪个算错了）。
FCF_NEGATIVE_YEARS = 3
NET_DEBT_EBIT_MAX = 3.0
INTEREST_COVER_MIN = 3.0
# 商誉/归母净资产三档。0.9.8 前叫 MAX(0.20) / WARN(0.30)，名字与数值反着，
# 谁读都会把分支写反：WATCH 才是警惕线，HIT 是高危线，FATAL 是一票否决线。
GOODWILL_EQUITY_WATCH = 0.20
GOODWILL_EQUITY_HIT = 0.30
GOODWILL_EQUITY_FATAL = 0.50

# 应收占营收不足该比例时，增长率没有意义（茅台应收只有 260 万元），该子项跳过
AR_BASE_RATIO_MIN = 0.005
NONRECURRING_RATIO_MIN = 0.70     # 扣非净利润 / 净利润 下限，低于该值视为利润靠非经常性损益

# ---- 一票否决线（score._fatal() 的四条，报告第二节末段按这些数字生成说明） --
INTEREST_COVER_FATAL = 1.0     # 利息保障 <1：经营利润不够付利息
FATAL_NET_DEBT_EBIT = 4.0      # 连续 N 年经营现金流为负 且 净负债/EBIT > 4

# ---- 风险检查分组（0.8.0 起 14 项 / 4 组） -------------------------------
RISK_CHECK_COUNT = 14
RISK_GROUPS = ("真伪", "趋势", "质量", "安全")
# 命中后必须在结论行点名的硬判定项（不进入 _fatal()，只影响展示优先级）
RISK_HEADLINE_KEYS = ("cash_flow", "cash_debt")
# 金融股（银行/保险/证券）这些科目的口径与工商企业不可比，直接标不适用
FINANCIAL_INAPPLICABLE_CHECKS = (
    "margin_improve", "ar_gap", "inventory_gap", "construction", "cash_debt",
)

# ---- 第一节：盈利结构三证据（0.8.0 起替代 5 项加权评分；2.13.0 由「护城河」改名） --
MOAT_GROSS_MARGIN_MIN = 25.0     # 定价权：5 年毛利率中位数下限（%）
MOAT_GROSS_MARGIN_STD = 3.0      # 定价权：5 年毛利率标准差上限（pct）
MOAT_ROIC_SPREAD_MIN = 5.0       # 资本回报：ROIC − WACC 下限（pct）
MOAT_ROIC_ABOVE_YEARS = 4        # 资本回报：5 年中至少高于 WACC 的年数
MOAT_FCF_MARGIN_MIN = 5.0        # 现金创造：FCF/营收中位数下限（%）
MARGIN_IMPROVE_EPS = 0.05        # 毛利率环比判定容差（pct），差 0.01pct 不算改善
PAYABLE_SLIP_WEAK = 0.30         # 占款比 <0.3 = 几乎不占供应商款
PAYABLE_SLIP_STRONG = 1.00       # 占款比 ≥1 = 两头通吃

# ---- 第二节：14 项检查阈值 -----------------------------------------------
CASH_NI_GOOD = 1.00              # 净现比 >1 优秀
CASH_NI_OK = 0.70                # 0.7~1 健康
CASH_NI_WEAK = 0.30              # 0.3~0.7 警惕，<0.3 危险
CASH_NI_TWO_YEAR = 0.50          # 连续 2 年 <0.5 直接高危
CASH_DEBT_RATIO_MIN = 1.00       # 现金短债比 <1 紧张
CASH_DEBT_RATIO_FATAL = 0.50     # <0.5 高危
CASH_DEBT_RATIO_CALM = 5.00      # >5 一律显示"无短债压力"
AR_REV_GAP_ALERT = 0.15          # 应收增速差 >15pct 关注
AR_MATERIAL_RATIO = 0.02         # 应收/营收 <2% 只记录，不计命中
INV_REV_GAP_ALERT = 0.15         # 存货增速差 >15pct 关注
INV_REV_GAP_HIGH = 0.30          # >30pct 或连续 2 年 >15pct 高危
INV_MATERIAL_RATIO = 0.01        # 存货/营收 <1% 跳过（300058 存货 0.13 亿）
OTHER_AR_ASSETS_MAX = 0.02       # 其他应收款/总资产 2%
CL_GROWTH_MIN = 0.20             # 合同负债同比 20%
CL_REV_MIN = 0.02                # 合同负债占营收 2%
CL_RATIO_STRONG = 2.0            # 合同负债/营收 ≥2% 才算「预收型强势」（占款比低时的另一种强）
EXPENSE_GROWTH_GAP = 0.10        # 期间费用增速 − 营收增速 10pct
QUICK_RATIO_WATCH = 0.70         # 速动 <0.7 记 1 分（手册口径，不单独否决）

# ---- 第二节：4象限企业发展趋势解读（2026-12-08 起，screen/diagnose.py） -----------
# 同一个科目变动，在营收/毛利率不同走向下含义相反，所以要给「变多少才算变」
# 留一个噪声带：幅度在带内记「持平」，不解读——否则 ±1% 的波动会被写成
# 「增加」并套上一句结论很重的话术。
DIAG_MOVE_PCT = 5.0              # 金额类科目：同比 ±5% 以内算持平
DIAG_DAYS_DELTA = 5.0            # 周转天数：±5 天以内算持平
DIAG_REV_PCT = 3.0               # 营收：±3% 以内算「营收横盘」（决定象限）
DIAG_GM_DELTA = 0.5              # 毛利率：±0.5pct 以内算「毛利率横盘」（决定象限）
DIAG_CAPEX_ALERT = 10.0          # 固定资产＋在建工程同比 >10% 视为「在扩产」

# ---- 质量硬地板 -----------------------------------------------------------
# Q 低于该值 → 纯质量结论直接标「质量差」；买卖结论由估值工具用同一阈值判断。
QUALITY_HARD_FLOOR = 45.0

# ---- 第四节：股本股东 ----------------------------------------------------
# 2026-12-09 起不再限季度数：三张图直接用库里已有的全部季度历史（QFII 图已删）。


# ---- 数据完整度（只用于展示与估值工具的「可买」前置条件） -----------------
BUY_MIN_QUALITY_COVERAGE = 80.0        # Q 分数据覆盖低于 80%，估值工具不给出可买
BUY_CRITICAL_CHECKS = (                # 这些风险检查缺失时，估值工具不给出可买
    "cash_flow", "leverage", "goodwill", "nonrecurring", "cash_debt",
)
