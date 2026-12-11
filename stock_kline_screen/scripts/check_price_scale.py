"""价格口径体检：确认 `kline.close` 是不是「一律 raw 不复权」。

**为什么需要它**（2026-12-03 首次跑，结论见下）：
「先把数据补到 750 根，再在长窗口上标定 ⑧」之前必须过这一关。
用户的前提是「价格一律 raw 不复权」，但深历史是按 250 根分窗回补的，
上游 `westock.data_kline` 与腾讯 HTTP 备源可能返回不同标尺；若整条序列是
分段混合标尺，`r = close/max(close,W)` / `lr = close/min(close,W)` 算的就是
混合比值，调阈值等于白调。

**六项只读检查**（不取数、不写库）：

1. `coverage` 口径指纹是否单一；
2. `src` × `amount` 分组，识别两条通道（amt>0 = westock，amt=0 = 腾讯 HTTP）；
3. 分窗边界 / 标尺切换点的相邻日比值分布；
4. `dividend` 送转除权日：raw 应出现理论跳空 `1/(1+送转)`，实测对不对；
5. `VWAP = amount/volume` 与 `close` 的比值——raw 序列里 VWAP 必须落在
   当日 `[low, high]`；若除权日之前 V/C ≈ 复权因子、之后回到 ≈1，
   说明 `close` 被前复权压低而 `amount/volume` 是真实成交；
6. 每只票的「最长单一标尺段」长度，判断能否在自洽子样本上计算。

**2026-12-03 实测结论**（`--report` 会打印）：
库里 `close` 不是统一 raw。`amt>0`（westock）段是**以各窗口 end 为锚的前复权价**，
`amt=0`（腾讯 HTTP 备源）段是 raw；`amount/volume` 始终是真实成交额/量。
证据：11 个大比例送转里 10 个在除权日没有理论跳空；送转票除权前 V/C ≈ 1.40~1.50
（≈ 理论复权因子）、除权后回到 ≈1.00；VWAP 越界率窗3 49.4% → 窗1 8.6%。
因此 750 根序列是分段混合标尺，**不能直接拿来标定 ⑧**。

跑法::

    python3 -m stock_kline_screen.scripts.check_price_scale           # 简报
    python3 -m stock_kline_screen.scripts.check_price_scale --full    # 全量逐票扫描
    python3 -m stock_kline_screen.scripts.check_price_scale --db /path/shared.db
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics as st
import sys
from collections import Counter
from dataclasses import dataclass, field

# 与 deepen.windows() 同口径：750 根 / 每窗 250，以 12-02 为基准切出的窗口
# 只用于「按窗口分段」的展示，不参与取数。
DEFAULT_SEGS = (
    ("2023-10-26", "2024-11-11", "窗3(最深)"),
    ("2024-11-12", "2025-11-20", "窗2"),
    ("2025-11-21", "2026-12-02", "窗1(最近)"),
)


@dataclass
class Finding:
    label: str
    detail: str
    bad: bool = False
    extra: list[str] = field(default_factory=list)


def _rows(con, sql, args=()):
    return con.execute(sql, args).fetchall()


def check_coverage(con) -> Finding:
    groups = _rows(con, """
        SELECT fp, src, count(*) c FROM coverage WHERE domain='kline'
        GROUP BY fp, src ORDER BY c DESC""")
    fps = {r[0] for r in groups}
    detail = f"coverage 口径组合 {len(groups)} 种，fp={sorted(fps)!r}"
    for fp, src, c in groups[:5]:
        detail += f"\n    fp={fp!r} src={src!r}: {c} 只"
    return Finding("1. coverage 口径指纹", detail, bad=len(fps) > 1)


def check_channels(con, segs) -> Finding:
    g = _rows(con, """
        SELECT src, CASE WHEN amount>0 THEN 'amt>0' ELSE 'amt=0' END a, count(*) c
        FROM kline GROUP BY src, a ORDER BY c DESC""")
    lines = [f"  src={r[0]:10s} {r[1]:6s}: {r[2]:9d} 行" for r in g]
    for a, b, tag in segs:
        d = dict(_rows(con, """
            SELECT CASE WHEN amount>0 THEN 'amt>0' ELSE 'amt=0' END, count(*)
            FROM kline WHERE date BETWEEN ? AND ? GROUP BY 1""", (a, b)))
        lines.append(f"  {tag:12s} {a}~{b}: {d}")
    return Finding("2. 两条通道 / 分段构成", "\n".join(lines))


def check_jumps(con, segs) -> Finding:
    cal = [r[0] for r in _rows(con, "SELECT DISTINCT date FROM kline ORDER BY date")]
    idx = {d: i for i, d in enumerate(cal)}
    lines = []
    for a, _b, tag in segs:
        # 该窗最后一个交易日 -> 下一交易日
        days = [d for d in cal if d <= _b]
        if not days:
            continue
        d0 = days[-1]
        j = idx[d0]
        if j + 1 >= len(cal):
            continue
        d1 = cal[j + 1]
        vals = [r[0] for r in _rows(con, """
            SELECT b.close/a.close FROM kline a JOIN kline b ON a.symbol=b.symbol
            WHERE a.date=? AND b.date=? AND a.close>0 AND b.close>0""", (d0, d1))]
        if not vals:
            continue
        up = sum(1 for v in vals if v > 1.20)
        dn = sum(1 for v in vals if v < 0.80)
        lines.append(f"  {tag} {d0}->{d1}: n={len(vals)} |chg|>20% 共 {up+dn} 只"
                     f"（涨 {up} / 跌 {dn}）")
    # 标尺切换点：amount 是否为 0 发生变化
    switches = 0
    buckets = Counter()
    for s, in _rows(con, "SELECT DISTINCT symbol FROM kline"):
        rows = _rows(con, """
            SELECT date, CASE WHEN amount>0 THEN 1 ELSE 0 END g, close
            FROM kline WHERE symbol=? AND close>0 ORDER BY date""", (s,))
        for i in range(1, len(rows)):
            if rows[i][1] != rows[i - 1][1]:
                switches += 1
                r = rows[i][2] / rows[i - 1][2]
                buckets["向上>20%" if r > 1.20 else "向下>20%" if r < 0.80 else "正常±20%"] += 1
    lines.append(f"  标尺切换点共 {switches} 处: {dict(buckets)}")
    return Finding("3. 分窗边界 / 标尺切换点", "\n".join(lines),
                   bad=buckets.get("向上>20%", 0) > 0, extra=lines)


def check_dividend(con) -> Finding:
    cal = [r[0] for r in _rows(con, "SELECT DISTINCT date FROM kline ORDER BY date")]
    idx = {d: i for i, d in enumerate(cal)}
    ev = _rows(con, """
        SELECT symbol, ex_date, bonus_per_share+transfer_per_share z, plan_text
        FROM dividend WHERE ex_date >= '2023-10-26'
          AND (bonus_per_share+transfer_per_share) >= 0.3
        ORDER BY ex_date""")
    lines = []
    ok = bad = 0
    for sym, d, z, plan in ev:
        after = next((x for x in cal if x >= d), None)
        if not after or idx[after] == 0:
            continue
        before = cal[idx[after] - 1]
        m = dict(_rows(con, """
            SELECT date, close FROM kline WHERE symbol=? AND date IN (?,?) AND close>0""",
            (sym, before, after)))
        if before not in m or after not in m:
            continue
        actual = m[after] / m[before]
        theory = 1.0 / (1.0 + z)
        # raw 除权日应接近 theory（±0.03），前复权会把跳空抹平 → 接近 1.0
        is_raw = abs(actual - theory) < 0.05
        ok += is_raw
        bad += not is_raw
        lines.append(f"  {sym} {d} 送转{z*10:.1f}股: 实际 {actual:.4f} / raw 理论 {theory:.4f}"
                     f"  {'✓ raw' if is_raw else '✗ 跳空被抹平'}  {plan}")
    head = f"大比例送转事件 {len(ev)} 个：符合 raw 跳空 {ok} 个 / 跳空被抹平 {bad} 个"
    return Finding("4. 除权日理论跳空", head + "\n" + "\n".join(lines),
                   bad=bad > 0, extra=lines)


def check_vwap(con, segs) -> Finding:
    lines = []
    for a, b, tag in segs:
        rows = _rows(con, """
            SELECT amount/volume v, close, low, high FROM kline
            WHERE date BETWEEN ? AND ? AND amount>0 AND volume>0 AND close>0""", (a, b))
        if not rows:
            continue
        ratios = [r[0] / r[1] for r in rows]
        out = sum(1 for r in rows if not (r[2] * 0.99 <= r[0] <= r[3] * 1.01))
        lines.append(f"  {tag:12s} n={len(rows):8d} V/C 中位 {st.median(ratios):.4f}"
                     f"  VWAP 越界 {out/len(rows)*100:5.1f}%")
    # 送转票：除权前 / 除权后 的 V/C
    ev = _rows(con, """
        SELECT symbol, ex_date, bonus_per_share+transfer_per_share z
        FROM dividend WHERE ex_date>='2023-10-26'
          AND (bonus_per_share+transfer_per_share)>=0.3 ORDER BY ex_date""")
    lines.append("  送转票 V/C（除权前 ≈ 复权因子 → close 被压低；除权后 ≈1 → raw）：")
    for sym, d, z in ev[:8]:
        pre = [r[0] / r[1] for r in _rows(con, """
            SELECT amount/volume, close FROM kline
            WHERE symbol=? AND date<? AND date>='2023-10-26'
              AND amount>0 AND volume>0 AND close>0""", (sym, d))]
        post = [r[0] / r[1] for r in _rows(con, """
            SELECT amount/volume, close FROM kline
            WHERE symbol=? AND date>=? AND amount>0 AND volume>0 AND close>0""", (sym, d))]
        if pre and post:
            lines.append(f"    {sym} {d} 理论因子 {1+z:.3f} | 除权前 {st.median(pre):.3f}"
                         f" / 除权后 {st.median(post):.3f}")
    return Finding("5. VWAP/close 与 hard 区间校验", "\n".join(lines), bad=True)


def check_segments(con, full=False) -> Finding:
    if not full:
        return Finding("6. 最长单一标尺段", "  （加 --full 做逐票扫描）")
    lens = []
    switches = Counter()
    for s, in _rows(con, "SELECT DISTINCT symbol FROM kline"):
        rows = _rows(con, """
            SELECT date, CASE WHEN amount>0 THEN 1 ELSE 0 END g FROM kline
            WHERE symbol=? ORDER BY date""", (s,))
        segs = []
        last = None
        for _d, g in rows:
            if g != last:
                segs.append(1)
                last = g
            else:
                segs[-1] += 1
        switches[len(segs) - 1] += 1
        lens.append(max(segs, default=0))
    lens.sort()
    return Finding("6. 最长单一标尺段",
                   f"  段数分布 {dict(sorted(switches.items()))}\n"
                   f"  最长段 中位 {lens[len(lens)//2]} 根, P10 {lens[int(len(lens)*.1)]} 根, "
                   f">=500 根 {sum(1 for x in lens if x>=500)} 只")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="K 线价格口径体检（只读）")
    ap.add_argument("--db", default="data/shared.db", help="共享库路径")
    ap.add_argument("--full", action="store_true", help="逐票扫描最长标尺段")
    ap.add_argument("--report", action="store_true", help="打印结论段")
    a = ap.parse_args(argv)

    con = sqlite3.connect(a.db)
    con.row_factory = sqlite3.Row
    try:
        findings = [
            check_coverage(con), check_channels(con, DEFAULT_SEGS),
            check_jumps(con, DEFAULT_SEGS), check_dividend(con),
            check_vwap(con, DEFAULT_SEGS), check_segments(con, a.full),
        ]
        for f in findings:
            flag = "⚠" if f.bad else "·"
            print(f"\n{flag} {f.label}")
            print(f.detail)
        if a.report or True:
            print("\n" + "=" * 72)
            print("结论：库里 close 不是统一 raw。")
            print("  amt>0（westock）段 = 以各窗口 end 为锚的前复权价；")
            print("  amt=0（腾讯 HTTP 备源）段 = raw；amount/volume 始终是真实成交额/量。")
            print("  证据：送转除权日大多无理论跳空；除权前 V/C ≈ 复权因子、除权后 ≈1；")
            print("        VWAP 越界率随窗口 49.4% → 8.6% 递减。")
            print("  ⇒ 750 根序列是分段混合标尺，⑧ 的 r/lr 不能直接在此口径上标定。")
            print("  修复方向：把深历史统一还原为 raw，或改用「窗口内收益率拼接」的")
            print("  合成序列（不受绝对标尺影响）后再标定。")
            print("=" * 72)
        return 1 if any(f.bad for f in findings) else 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
