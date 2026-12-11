"""重标定 ⑧「底部位置闸」的 `r` / `lr` 阈值（多基准日 × 多窗口）。

**为什么要单独一个脚本**（2026-12-03）：
`params.DD_R_MAX=0.70` / `DD_LR_MAX=1.30` 是 **250 日窗口**上的标定值。窗口拉到
500/750 日后，r（距区间高点）会变松、lr（离区间低点）会变紧，两个阈值需要**反向调**，
不能把 250 日的数字直接搬过去。

**为什么不直接用库里的 `close`**（见 `check_price_scale.py`）：
体检发现 `kline.close` 不是统一 raw——`amt>0`（westock）段在送转除权日没有理论跳空，
`amt=0`（腾讯 HTTP 备源）段是 raw，两者拼接处存在标尺跳变（101 处 >20% 的向上跳）。
直接拿 `close` 算 `max/min` 会把不同标尺的极值混在一起，标出来的阈值不可用。

**解法：稳健合成序列**（与 ⑧ 现有 `DD_GAP=-0.21` 的除权哲学一致，但作用在点上而非票上）：
把窗口内相邻日收益率累乘成一条净值曲线，凡 `|单日涨跌| > 21%` 的点视为
「除权/标尺切换」，该日收益记 0（视为连续），不让它污染极值。无跳变时
`净值 = close / close[0]`，与 ⑧ 原语义**完全等价**；有跳变时才是正确推广。

    p[0] = 1
    p[i] = p[i-1] × (1 + chg_i),  其中 |chg_i| > 0.21 时 chg_i = 0
    r  = p[-1] / max(p)
    lr = p[-1] / min(p)

这样 r/lr 只取决于**收益率序列**，与绝对价格标尺无关。

**样本**：全市场（能凑满窗口的票）+ 结果库里各基准日的历史入选名单做对照。
基准日默认从 `results.db` 的 `run(tool='select')` 取最近若干个，也可用 `--dates` 指定。

跑法::

    python3 -m stock_kline_screen.scripts.calibrate_dd
    python3 -m stock_kline_screen.scripts.calibrate_dd --dates 2026-11-06,2026-11-13,2026-11-20,2026-11-27
    python3 -m stock_kline_screen.scripts.calibrate_dd --windows 250,500,750 --json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics as st
import sys

JUMP = 0.21          # 与 params.DD_GAP 同源：单日 |涨跌| 超过它视为除权/标尺切换
R_GRID = (0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
LR_GRID = (1.30, 1.50, 1.80, 2.00, 2.50)


def load_prices(con):
    """把全库 close 对齐到全局交易日历，缺失记 0。返回 (cal, idx, arr)。"""
    cal = [r[0] for r in con.execute("SELECT DISTINCT date FROM kline ORDER BY date")]
    idx = {d: i for i, d in enumerate(cal)}
    n = len(cal)
    arr = {}
    cur_sym = None
    for sym, date, close in con.execute(
            "SELECT symbol, date, close FROM kline ORDER BY symbol, date"):
        if sym != cur_sym:
            arr[sym] = [0.0] * n
            cur_sym = sym
        if close and close > 0:
            arr[sym][idx[date]] = close
    return cal, idx, arr


def robust_series(closes):
    """窗口内收益率累乘成的净值曲线；|chg|>JUMP 的点视为跳变、收益记 0。"""
    out = [1.0]
    for i in range(1, len(closes)):
        chg = closes[i] / closes[i - 1] - 1
        if abs(chg) > JUMP:
            chg = 0.0
        out.append(out[-1] * (1 + chg))
    return out


def raw_ratio(closes):
    last = closes[-1]
    return last / max(closes), last / min(closes)


def robust_ratio(closes):
    p = robust_series(closes)
    return p[-1] / max(p), p[-1] / min(p)


def q(vals, p):
    if not vals:
        return float("nan")
    v = sorted(vals)
    return v[min(len(v) - 1, int(len(v) * p))]


def window_at(arr, sym, end_i, W, robust):
    """取 end_i 往左 W 个有效收盘价（升序）。不足 W 返回 None。"""
    a = arr[sym]
    out = []
    j = end_i
    while j >= 0 and len(out) < W:
        if a[j] > 0:
            out.append(a[j])
        j -= 1
    if len(out) < W:
        return None
    out.reverse()
    return robust_ratio(out) if robust else raw_ratio(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="重标定 ⑧ 的 r/lr 阈值")
    ap.add_argument("--db", default="data/shared.db")
    ap.add_argument("--results", default="results.db")
    ap.add_argument("--dates", help="逗号分隔的基准日；默认取结果库最近 5 个 select 基准日")
    ap.add_argument("--windows", default="250,500,750")
    ap.add_argument("--robust", type=int, default=1,
                    help="1=稳健合成序列(默认)；0=原始 close 口径作对照")
    ap.add_argument("--json", action="store_true", help="额外输出 JSON 摘要")
    a = ap.parse_args(argv)

    windows = [int(x) for x in a.windows.split(",")]
    con = sqlite3.connect(a.db)
    try:
        cal, idx, arr = load_prices(con)
    finally:
        con.close()

    # 基准日
    if a.dates:
        dates = [d.strip() for d in a.dates.split(",") if d.strip()]
    else:
        rc0 = sqlite3.connect(a.results)
        rows = rc0.execute("""SELECT DISTINCT target_date FROM run
                              WHERE tool='select' ORDER BY target_date DESC LIMIT 5""").fetchall()
        rc0.close()
        dates = sorted(r[0] for r in rows)
        # 750 根窗口只有以最新交易日为 end 才凑得满（库跨度固定），补上它
        last = cal[-1]
        if last not in dates:
            dates.append(last)
    # 无论哪种分支，都从结果库取各基准日最近一次 select 的入选名单
    names = {}
    rc = sqlite3.connect(a.results)
    for d in dates:
        rid = rc.execute("""SELECT max(id) FROM run WHERE tool='select' AND target_date=?""",
                         (d,)).fetchone()[0]
        names[d] = {r[0] for r in rc.execute(
            "SELECT symbol FROM select_result WHERE run_id=?", (rid,))} if rid else set()
    rc.close()

    print(f"口径: {'稳健合成序列(|chg|>21% 视为跳变置0)' if a.robust else '原始 close'}"
          f" | 窗口 {windows} | 基准日 {dates}")
    print("=" * 100)

    summary = {}
    for S in dates:
        if S not in idx:
            print(f"\n[{S}] 不在交易日历，跳过")
            continue
        end_i = idx[S]
        print(f"\n===== 基准日 {S} =====")
        per_w = {}
        for W in windows:
            vals = []
            for sym in arr:
                got = window_at(arr, sym, end_i, W, bool(a.robust))
                if got:
                    vals.append((sym, got[0], got[1]))
            if not vals:
                print(f"  W={W:3d} 无样本（该基准日往前凑不满 {W} 根），跳过")
                continue
            rs = [v[1] for v in vals]
            lrs = [v[2] for v in vals]
            base = {v[0] for v in vals if v[1] <= 0.70 and v[2] <= 1.30}
            per_w[W] = dict(n=len(vals), r_med=q(rs, .5), r_p10=q(rs, .1), r_p90=q(rs, .9),
                            lr_med=q(lrs, .5), lr_p10=q(lrs, .1), lr_p90=q(lrs, .9),
                            p_r=sum(1 for x in rs if x <= .70) / len(rs),
                            p_lr=sum(1 for x in lrs if x <= 1.30) / len(lrs),
                            p_both=len(base) / len(vals), base=base, vals=vals)
            d = per_w[W]
            print(f"  W={W:3d} n={len(vals):5d} | r 中位 {d['r_med']:.3f} "
                  f"P10 {d['r_p10']:.3f} P90 {d['r_p90']:.3f} | "
                  f"lr 中位 {d['lr_med']:.2f} P10 {d['lr_p10']:.2f} P90 {d['lr_p90']:.2f}")
            print(f"        0.70/1.30 通过: r {d['p_r']*100:5.1f}%  lr {d['p_lr']*100:5.1f}%  "
                  f"双条件 {d['p_both']*100:5.1f}% ({len(base)} 只)")
        # 同一批幸存者（实际入选名单）在各窗口下的形态与阈值保留率
        if names.get(S):
            cohort = names[S]
            print(f"  ── 同一批幸存者：历史入选名单 {len(cohort)} 只 ──")
            for W, d in per_w.items():
                sub = [(s, r, lr) for s, r, lr in d["vals"] if s in cohort]
                if not sub:
                    continue
                rs = [x[1] for x in sub]
                lrs = [x[2] for x in sub]
                keep = []
                for rmax, lrmax in ((.70, 1.30), (.60, 1.80), (.55, 1.80), (.50, 2.00)):
                    n = sum(1 for _s, r, lr in sub if r <= rmax and lr <= lrmax)
                    keep.append(f"{rmax:.2f}/{lrmax:.2f}:{n}/{len(sub)}({n/len(sub)*100:.0f}%)")
                print(f"    W={W:3d} 可比 {len(sub):3d} 只 | r 中位 {q(rs,.5):.3f} "
                      f"P10 {q(rs,.1):.3f} P90 {q(rs,.9):.3f} | "
                      f"lr 中位 {q(lrs,.5):.2f} P90 {q(lrs,.9):.2f}")
                print(f"          保留率 " + "  ".join(keep))
            if windows[0] in per_w:
                b250 = per_w[windows[0]]["base"]
                print(f"    原 250 日全市场双条件名单 {len(b250)} 只, 与历史名单交集 "
                      f"{len(b250 & cohort)} 只")
        # 漂移：250 日基准名单 -> 各长窗口同阈值还剩多少
        if len(windows) > 1 and windows[0] in per_w:
            b = per_w[windows[0]]["base"]
            for W in windows[1:]:
                if W not in per_w:
                    continue
                nb = per_w[W]["base"]
                print(f"  同阈值 250→{W}: 原通过 {len(b)} → 交集 {len(b & nb)} "
                      f"(流失 {len(b - nb)}, 新放进 {len(nb - b)}), 合计 {len(nb)}")
        summary[S] = {W: {k: v for k, v in d.items() if k not in ("base", "vals")}
                      for W, d in per_w.items()}

    if not summary:
        print("\n没有任何可标定的窗口/基准日组合，退出。")
        return 1

    # 跨基准日汇总：长窗口阈值网格
    print("\n" + "=" * 100)
    print("候选阈值网格：各窗口「双条件通过率」跨基准日的均值（%）")
    # 用最后一个基准日做代表，输出网格 + 与 250 基准名单的重合
    S = dates[-1]
    end_i = idx[S]
    print(f"（以 {S} 为代表日）")
    base250 = []
    for sym in arr:
        got = window_at(arr, sym, end_i, windows[0], bool(a.robust))
        if got:
            base250.append((sym, got[0], got[1]))
    b250 = {sym for sym, r, lr in base250 if r <= .70 and lr <= 1.30}
    for W in windows:
        vals = []
        for sym in arr:
            got = window_at(arr, sym, end_i, W, bool(a.robust))
            if got:
                vals.append((sym, got[0], got[1]))
        if not vals:
            print(f"  W={W}: 无样本，跳过网格")
            continue
        print(f"\n  W={W} (n={len(vals)})   r_max \\ lr_max " +
              "".join(f"{x:>8.2f}" for x in LR_GRID))
        for rmax in R_GRID:
            row = []
            for lrmax in LR_GRID:
                n = sum(1 for _s, r, lr in vals if r <= rmax and lr <= lrmax)
                row.append(n / len(vals) * 100)
            print(f"    {rmax:>6.2f}              " + "".join(f"{x:>8.1f}" for x in row))
        print("    与 250 日基准名单(0.70/1.30)的重合：")
        for rmax, lrmax in ((0.70, 1.30), (0.55, 1.80), (0.50, 2.00), (0.60, 1.80)):
            new = {s for s, r, lr in vals if r <= rmax and lr <= lrmax}
            print(f"      r<={rmax:.2f} lr<={lrmax:.2f}: 新名单 {len(new):5d} 只, "
                  f"交集 {len(new & b250):4d}, 原名单流失 {len(b250 - new):4d}, 新放进 {len(new - b250):4d}")

    if a.json:
        print("\nJSON_SUMMARY=" + json.dumps(
            {S: {str(W): d for W, d in pw.items()} for S, pw in summary.items()},
            ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
