"""规则层测试：`find_start` 与 `judge`。

跑法：

    cd /home/kevin/MyData/stock_value_invest_tool && \
    python3 -m stock_kline_screen.tests.test_rules

全部离线：bar 是手工构造的 dict（hub `kline` 行形状），横截面行是
`{"symbol","pct_chg","name",...}`（hub `scan` 行形状）。

这组用例从原工具 tests/test_screen.py 的思路重建（数值断言沿用原版
口径，保证迁移不漂移），容器形状换成 hub 的 dict。
"""


from __future__ import annotations

# 结果库指到临时目录：本文件被直接跑（不经 tests 包）时也要生效。
try:
    from . import _env  # noqa: F401  （作为包导入）
except ImportError:  # pragma: no cover - 直接跑文件
    import _env  # noqa: F401

import datetime as dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent          # stock_value_invest_tool/
sys.path.insert(0, str(PROJECT))

from stock_kline_screen.params import C3_RATIO, MIN_HISTORY, NEW_STOCK_YEARS  # noqa: E402
from stock_kline_screen.rules import (dd_gate, find_start, judge, ma,  # noqa: E402
                                      reason_cat, reason_label)

PASS = 0
FAIL: list[str] = []


def check(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


S = "2026-11-13"


def mkbars(closes, vols):
    """构造 hub kline 形状的 bar 序列（日期升序、volume 是股、amount 是元）。"""
    n = len(closes)
    base = dt.date.fromisoformat(S) - dt.timedelta(days=n - 1)
    out = []
    for i, (c, v) in enumerate(zip(closes, vols)):
        d = (base + dt.timedelta(days=i)).isoformat()
        out.append({"date": d, "open": c, "high": c, "low": c, "close": c,
                    "volume": float(v), "amount": c * v})
    return out


def mkmonthly(closes):
    """每个元素一根月 K（日期取每月 15 日，只用于 `dd_gate` 的月份分组）。"""
    out = []
    y, m = 2020, 1
    for c in closes:
        out.append({"date": f"{y:04d}-{m:02d}-15", "open": c, "high": c,
                    "low": c, "close": c, "volume": 100.0, "amount": c * 100})
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def launch(total=120, n_up=30, flat=10.0, brk=11.0, vflat=1000.0, vbrk=3000.0):
    """横盘 `total-n_up` 根后放量上穿，再连涨 `n_up` 根（含 S）。

    d* = 第 (total-n_up) 根（0 基），age = n_up - 1，i = total-1。
    上穿日成交 3000 / 前 5 日均 1000 → vcross = 3.0。

    上穿段是**线性上升**而不是平台：`find_start` 从 S 往回扫时要求
    `cl[j] > MA20(j)` 一直成立，平台段的 MA20 会追平价格
    （实测踩过：`(19×10+11)/20` 只在窗口跨过断点那几根成立，
    一旦整窗都在平台内，MA20 = 价格，回扫第一步就 break）。
    """
    n_flat = total - n_up
    closes = [flat] * n_flat + [brk + i * 0.01 for i in range(n_up)]
    vols = [vflat] * n_flat + [vbrk] + [vflat * 2] * (n_up - 1)
    return mkbars(closes, vols)


def full_up(total=120, vflat=1000.0):
    """整条序列都在线性上升 → 回扫触边界 → 「非真上穿」。"""
    closes = [10.0 + i * 0.01 for i in range(total)]
    return mkbars(closes, [vflat] * total)


def cross_row(chg):
    """hub scan 行的最小形状（judge 只读 `pct_chg`）。"""
    return {"pct_chg": chg, "name": "测试股"}


# ================================================================ find_start

def test_find_start() -> None:
    print("\nfind_start")
    check("空 bars → 无K线数据",
          find_start("sh600000", "x", [], S) == (None, "无K线数据"))
    check("S 不在 bars 里",
          find_start("sh600000", "x", mkbars([10] * 5, [1] * 5), "2026-01-01")[1]
          == "K线无 2026-01-01 数据")
    bars = mkbars([10.0] * 70, [100] * 70)          # 只有 70 根，i=69 < 70
    check("历史不足报根数（70 根 < 71）",
          find_start("sh600000", "x", bars, S)[1] == f"K线历史不足(70根，需≥{MIN_HISTORY + 1})")

    # 全程横盘：从没站上 MA20
    flat = mkbars([10.0] * 120, [100] * 120)
    check("横盘 → 未站上 MA20",
          find_start("sh600000", "x", flat, S) == (None, "未站上 MA20"))

    # 正常上穿
    bars = launch(total=120, n_up=30)
    det, why = find_start("sh600000", "测试股", bars, S)
    check("正常上穿能定位", det is not None, why)
    if det:
        d_star = bars[90]["date"]
        check("d* 是第一个上穿日", det["d_star"] == d_star, f"{det['d_star']} vs {d_star}")
        check("age = i - ci", det["age"] == 29, str(det["age"]))
        check("vcross = 3000/1000 = 3.0", det["vcross"] == 3.0, str(det["vcross"]))
        check("name 原样带出", det["name"] == "测试股")

    # 一直站在 MA20 上（回扫触及边界索引 20）→ 非真上穿
    long_up = full_up(total=120)
    det2, why2 = find_start("sh600000", "x", long_up, S)
    check("连续站上超过回扫上限 → 非真上穿",
          det2 is None and "非真上穿" in why2, why2)

    # 上穿后小幅回踩（跌破 MA20 的那天之后才再站上）：
    # 构造 10→11（30 根）→回 10.0（1 根）→11（…）不算——那会改变 d*。
    # 注：原 ⑥「启动后未跌破 MA20」已于 2026-12-03 删除（恒真），见 test_judge。


# ================================================================ judge

def test_judge() -> None:
    print("\njudge（现存四条：⑦④⑤⑧；② 放量已于 2026-12-30 删除）")
    # N=4 是每周口径：启动日必须在最近 5 个交易日内 → n_up=5（age=4）。
    bars = launch(total=120, n_up=5)
    det, _ = find_start("sh600000", "测试股", bars, S)
    d0 = det["d_star"]
    cross_by_day = {S: {}, d0: {"sh600000": cross_row(1.77)}}
    st_by_day, new_by_day = {}, {}

    def go(N=4, gap=0.0, c3=C3_RATIO):
        return judge(det, bars, S, N, cross_by_day, st_by_day, new_by_day,
                     gap, c3)

    ok, why = go()
    check("基准场景入选", ok and why == "", f"{ok} {why}")

    ok, why = go(N=3)
    check("① age(4) > N=3 → 剔除", not ok and "距启动" in why, why)

    # ③ 自 2026-12-03 起只剩「启动日必须查得到横截面行」这条数据兜底。
    ok, why = judge(det, bars, S, 4, {S: {}}, {}, {}, 0.0, C3_RATIO)
    check("③ 启动日不在覆盖窗口 → 剔除（停牌）", not ok and "覆盖窗口" in why, why)

    ok, why = judge(det, bars, S, 4, {S: {}, d0: {}}, {}, {}, 0.0, C3_RATIO)
    check("③ 启动日在窗口内但查不到该股 → 剔除（数据缺口）",
          not ok and "缺横截面数据" in why, why)

    # 涨幅不再参与判定：0.2% 的微涨启动、甚至涨幅字段缺失，都照过。
    for chg, label in ((0.2, "0.2% 微涨"), (None, "字段缺失")):
        crossx = {S: {}, d0: {"sh600000": {"pct_chg": chg}}}
        ok, why = judge(det, bars, S, 4, crossx, {}, {}, 0.0, C3_RATIO)
        check(f"③ 启动日涨幅{label} → 照过（涨幅已不参与判定）", ok is True, why)

    # ④ MA20 < MA60×0.98：阴跌后上穿（上穿段线性上升，理由见 launch 的 docstring）
    closes = [12.0 - i * 0.02 for i in range(90)] + [10.5 + i * 0.01 for i in range(30)]
    vols4 = [100.0] * 90 + [3000.0] + [200.0] * 29
    bars4 = mkbars(closes, vols4)
    det4, why4 = find_start("sh600000", "x", bars4, S)
    check("阴跌后上穿能定位", det4 is not None, why4)
    if det4:                                   # 能定位就测 ④ 的比例剔除
        cross5 = {S: {}, det4["d_star"]: {"sh600000": cross_row(1.0)}}
        ok, why = judge(det4, bars4, S, 29, cross5, {}, {}, 0.0, 0.98)
        check("④ MA20 < MA60×0.98 → 剔除", not ok and "MA20 < MA60" in why, why)

    # ④ 距 MA60 太远
    ok, why = go(gap=0.5)
    check("④ close@S / MA60 ≥ 0.5 → 剔除（距MA60）",
          not ok and "距MA60" in why, why)

    # ⑤ ST（d* 日与 S 日两处都查）
    st_by_day = {d0: {"sh600000"}}
    ok, why = judge(det, bars, S, 4, cross_by_day, st_by_day, {}, 0.0, C3_RATIO)
    check("⑤ d* 日 ST → 剔除", not ok and why == "⑤ ST", why)
    st_by_day = {S: {"sh600000"}}
    ok, why = judge(det, bars, S, 4, cross_by_day, st_by_day, {}, 0.0, C3_RATIO)
    check("⑤ S 日 ST → 剔除", not ok and why == "⑤ S日 ST", why)

    new_by_day = {S: {"sh600000"}}
    ok, why = judge(det, bars, S, 4, cross_by_day, {}, new_by_day, 0.0, C3_RATIO)
    check("⑤ S 日次新 → 剔除", not ok and "次新" in why, why)
    check("⑤ 次新年限现在是 5 年",
          NEW_STOCK_YEARS == 5.0 and "未满5年" in why, f"{NEW_STOCK_YEARS} / {why}")

    # ⑥（启动后未跌破 MA20）已于 2026-12-03 删除：d* 的定位方式就保证 [d*, S]
    # 每天在 MA20 上方，那条循环恒不触发。这里留一条回归断言：同样的干净场景
    # 仍然入选，证明删掉它没有改变任何结论。
    ok6, why6 = judge(det, bars, S, 4, cross_by_day, {}, {}, 0.0, C3_RATIO)
    check("⑥ 删除后基准场景仍入选", ok6 is True and why6 == "", why6)


# ================================================================ ⑧ / ④c 回归

def test_ma20_slope_removed() -> None:
    """④c「MA20(d*) > MA20(d*−3)×0.99」已于 2026-12-03 删除，此处做回归。

    构造一个「MA20 还在陡降、价格刚站上去」的场景（正是旧 ④c 想挡的
    「下跌中继反弹」），断言这样的启动日在 ④ 这一层不再被拦。
    """
    print("\n④c 删除后的回归（MA20 三日斜率不再参与裁决）")
    # 涨 60 根 8.0→12.0，急跌 10 根 12.0→9.5，第 71 根反弹到 11.5（刚站上 MA20，
    # 但 20 日均线仍在陡降）。这正是旧 ④c 想挡的「下跌中继反弹」。
    closes = [8.0 + i * (4.0 / 59) for i in range(60)]
    closes += [12.0 - i * (2.5 / 9) for i in range(10)]
    closes += [11.5]
    vols = [1000.0] * (len(closes) - 1) + [30000.0]
    bars = mkbars(closes, vols)
    det, why = find_start("sh600000", "x", bars, S)
    check("急跌后上穿能定位到启动日", det is not None, why)
    if det is None:
        return

    cl = [x["close"] for x in bars]
    m20, m20_3 = ma(cl, 20, det["_ci"]), ma(cl, 20, det["_ci"] - 3)
    check("构造场景确实「MA20 三日跌逾 1%」（旧版必被 ④c 拦）",
          m20 is not None and m20_3 is not None and m20 < m20_3 * 0.99,
          f"MA20(d*)={m20:.3f} MA20(d*−3)={m20_3:.3f}")

    d0 = det["d_star"]
    cross = {S: {}, d0: {"sh600000": cross_row(1.0)}}
    ok, why = judge(det, bars, S, 4, cross, {}, {}, 0.0, C3_RATIO)
    check("④c 删除后不再因 MA20 斜率出局", ok is True, why)


def test_dd_gate() -> None:
    print("\n⑧ 底部位置（月线：r = 距窗口高 / lr = 距窗口低）")
    # 36 个完整月从 20 阴跌到 10（-50%），当前月（最后一根）抬到 10.6
    down = [20.0 - i * (10.0 / 35) for i in range(36)]
    bars = mkmonthly(down + [10.60])
    det = {"code": "sh600000", "_i": len(bars) - 1}
    ok, why = dd_gate(det, bars, 0.70, 1.30, 36, -0.21)
    check("跌 47%、离底 6% → 通过", ok and why == "", why)

    # r 不达标：当前月从 10 弹到 15（跌 25%，离底 50%）
    b2 = mkmonthly(down + [15.0])
    ok, why = dd_gate({"code": "sh600000", "_i": len(b2) - 1}, b2, 0.70, 1.30, 36, -0.21)
    check("r 不达标 → 剔除（距高仅跌 25%）", not ok and "距36个月高仅跌" in why
          and "需≥30%" in why, why)

    # r 达标（13.5/20=0.675）但 lr 不达标（13.5/10=1.35）
    b3 = mkmonthly(down + [13.5])
    ok, why = dd_gate({"code": "sh600000", "_i": len(b3) - 1}, b3, 0.70, 1.30, 36, -0.21)
    check("lr 不达标 → 剔除（已离底 35%）", not ok and "已离36个月低35" in why, why)

    ok, why = dd_gate({"code": "sh600000", "_i": len(b3) - 1}, b3, 0.70, 0, 36, -0.21)
    check("--dd-lr 0 → 只查 r，同一只放行", ok is True, why)

    # 窗口不足
    short = mkmonthly(down[:30] + [10.60])
    ok, why = dd_gate({"code": "sh600000", "_i": len(short) - 1}, short,
                      0.70, 1.30, 36, -0.21)
    check("完整月不足窗口 → 剔除（不猜）", not ok and "月线不足" in why, why)

    # 疑似除权：在月线窗口内插一根单日 -30% 的日 K
    bex = mkmonthly(down + [10.60])
    prev = bex[19]["close"]
    bex[20] = {"date": bex[20]["date"][:8] + "10", "open": prev, "high": prev,
               "low": prev, "close": prev, "volume": 100.0, "amount": prev * 100}
    bex.insert(21, {"date": bex[20]["date"][:8] + "15", "open": prev * 0.7,
                    "high": prev * 0.7, "low": prev * 0.7,
                    "close": prev * 0.7, "volume": 100.0,
                    "amount": prev * 0.7 * 100})
    ok, why = dd_gate({"code": "sh600000", "_i": len(bex) - 1}, bex, 0.70, 1.30, 36, -0.21)
    check("窗口内单日 -30% → 判除权、剔除", not ok and "疑似除权" in why, why)

    ok, why = dd_gate({"code": "bj430047", "_i": len(bex) - 1}, bex, 0.70, 1.30, 36, -0.21)
    check("北交所 → 跳过除权检测（30% 跌停是正常行情）",
          "疑似除权" not in why, why)

    ok, why = dd_gate({"code": "sh600000", "_i": len(bex) - 1}, bex, 0, 0, 36, -0.21)
    check("--dd-max 0 → ⑧ 整体关闭", ok is True and why == "", why)


def test_reason_cat() -> None:
    print("\nreason_cat")
    check("数字归一成 #",
          reason_cat("⑦ 距启动4日 > N=4") == "⑦ 距启动#日 > N=#")
    check("MA20/MA60 周期保留",
          reason_cat("未站上 MA20") == "未站上 MA20")
    check("百分比归一", reason_cat("⑧ 距36个月高仅跌22.8%（需≥30%）")
          == "⑧ 距#个月高仅跌#%（需≥#%）")


def test_reason_label() -> None:
    """聚合键是给程序分组的，印给用户看必须是人话：`#` 不能出现在屏幕上。"""
    print("\nreason_label")
    cases = ["⑦ 距启动4日 > N=4", "④ 启动日 MA20 < MA60×0.97",
             "⑧ 已离36个月低35%（需≤30%）",
             "⑤ 次新（2024-05-06 上市，未满5年）",
             "④ 启动日 距MA60 ≥ 0.1"]
    for raw in cases:
        label = reason_label(reason_cat(raw))
        check(f"无 # 占位符：{label}", "#" not in label)
    check("没匹配上的也不留 #",
          "#" not in reason_label("⑨ 某条新规则#日"))
    check("原因原文照旧", reason_label("未站上 MA20") == "未站上 MA20")


def main() -> int:
    test_find_start()
    test_judge()
    test_ma20_slope_removed()
    test_dd_gate()
    test_reason_cat()
    test_reason_label()
    print("\n" + "=" * 60)
    print(f"通过 {PASS} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败：" + "、".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
