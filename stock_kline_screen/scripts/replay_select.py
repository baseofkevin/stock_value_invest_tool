"""**离线**重放完整选股漏斗，算任意 ⑧ 参数组合下的最终名单。

**为什么不直接跑 CLI**：CLI 只跑"现行参数"一套，而且要联网取 K 线 /
profile / 行情，还要写 `results.db`。而调阈值时真正要做的是——**同一批数据、
同一套漏斗，换几组阈值看结果差多少**。这件事必须**不联网**才能跑得快、
跑得稳（限频退避期照样能跑）、跑得可复现（同一份库，任何时候跑出同一个数）。

**口径与真实 pipeline 对齐**：

| 环节 | 本脚本 | 真实 pipeline |
|---|---|---|
| 候选池 | need 窗口（`--n`+1 天）横截面的并集，`pct_chg` 为空的不进池；再剔金融/ST | 同，但 ST 来源是巨潮清单（本脚本离线，见下） |
| 启动日 | `rules.find_start()`（直接复用真函数） | 同 |
| 闸门 | `rules.judge()`（直接复用真函数） | 同 |
| ⑧ 四元组 | 命令行给 `(r_max, lr_max, window, gap)`，**不读全局常量** | CLI 参数 → 同一组 |
| 次新复检 | `stock.list_date`，取不到按"未知不剔" | `profile.list_date`，取数失败同样按"未知不剔" |

**已知偏差（两个）**：

1. 本脚本的次新判定只用本地 `stock` 表里已有的 `list_date`（目前覆盖约 485 只），
   真实 pipeline 是联网取全部幸存者的 `profile`。所以本脚本可能**漏剔少数次新股、
   名单略偏大**。要消掉这个偏差：

       python3 -m stock_kline_screen.scripts.replay_select --profile-refresh

2. 离线重放没有巨潮简称清单，ST/退市只能按 `scan.name` 判；而库里名称不带
   ST 前缀（2026-12-11 核实），所以本脚本可能**放进少量 ST/退市票**。
   线上 pipeline 走 `hub.official_names()`，不会漏。金融股不受这条影响——
   `stock.is_financial` / `industry` / 名称都在本地表里，与线上同口径。

**校验锚点**：2026-11-27 用现行参数（250 日 / 0.70 / 1.30）重放出的名单，
与 `results.db` 里 run_id=62 的 71 只**逐只一致**（交集 71 / 新增 0 / 流失 0）。

跑法：

    # 默认六档（含现行默认 0.55/1.50/750）
    python3 -m stock_kline_screen.scripts.replay_select --date 2026-12-02
    # 自定义阈值组合
    python3 -m stock_kline_screen.scripts.replay_select --date 2026-12-02 \\
        --configs "0.55/1.50/750,0.55/1.80/750,0.50/1.50/750"
    # 导出名单
    python3 -m stock_kline_screen.scripts.replay_select --date 2026-12-02 --json out.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
import time
from collections import Counter

from stock_data_fetch import config as CFG
from stock_data_fetch import results as results_db
from stock_data_fetch import universe as U

from ..params import (C3_RATIO, DD_GAP, EXCLUDE_INDUSTRIES, KLINE_BARS,
                      MA60_GAP, MIN_HISTORY, NEW_STOCK_YEARS)
from ..rules import find_start, judge

DEFAULT_CONFIGS = "0.70/1.30/250,0.55/1.80/250,0.60/1.80/250," \
                  "0.55/1.50/750,0.55/1.80/750,0.60/1.80/750"


def parse_configs(text: str) -> list[tuple[float, float, int]]:
    """`"r_max/lr_max/window,r_max/lr_max/window"` → `[(r, lr, window), ...]`。"""
    out: list[tuple[float, float, int]] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        bits = part.split("/")
        if len(bits) != 3:
            raise ValueError(f"配置格式应为 r_max/lr_max/window：{part!r}")
        r, lr, w = float(bits[0]), float(bits[1]), int(bits[2])
        if w <= 0:
            raise ValueError(f"窗口必须是正整数：{part!r}")
        out.append((r, lr, w))
    return out


def _load_scan(con: sqlite3.Connection, need: list[str],
               exclude_industries=EXCLUDE_INDUSTRIES):
    """候选池 = need 窗口各天横截面的并集，再剔金融 / ST / 退市整理 / 排除行业。

    2026-12-13 起与真实 pipeline 同一道池前闸（共用 `stock_data_fetch.universe`），
    否则重放出来的名单会比线上多出银行、券商和 ST 票。任一天缺失就抛——
    少一天就是少一批候选。
    """
    cross_by_day: dict[str, dict] = {}
    st_by_day: dict[str, set] = {}
    pool: set[str] = set()
    for d in need:
        rows = {}
        for sym, name, pct in con.execute(
                "SELECT symbol,name,pct_chg FROM scan WHERE date=?", (d,)):
            if pct is None:
                continue
            rows[sym] = {"name": name, "pct_chg": pct}
        if not rows:
            raise SystemExit(
                f"错误：{d} 的横截面是空的。先补横截面：\n"
                f"  python3 -m stock_kline_screen.scripts.backfill_scan --date {d}")
        cross_by_day[d] = rows
        st_by_day[d] = {s for s, r in rows.items() if U.is_st(r.get("name"))}
        pool.update(rows)

    profiles = {r[0]: {"name": r[1], "industry": r[2], "is_financial": r[3]}
                for r in con.execute(
                    "SELECT symbol,name,industry,is_financial FROM stock")}
    st_any = set().union(*st_by_day.values()) if st_by_day else set()
    names = {s: r.get("name") for s, r in cross_by_day[need[-1]].items()}
    kept, dropped = [], {}
    for c in sorted(pool):
        if c in st_any:
            dropped["st"] = dropped.get("st", 0) + 1
            continue
        p = profiles.get(c) or {}
        row = dict(p)
        row["quote_name"] = names.get(c) or p.get("name")
        row["name"] = p.get("name") or row["quote_name"]
        why = U.reason_of(row, exclude_industries=exclude_industries)
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append(c)
    return cross_by_day, st_by_day, kept, dropped, len(pool)


def _load_bars(con: sqlite3.Connection, S: str, max_bars: int,
               start: str | None = None) -> dict[str, list[dict]]:
    """每只票截止 S 的 K 线（升序）。

    窗口与真实 pipeline 的 `want.kline` 对齐：起点由交易日历决定（`start`），
    不是"最近 max_bars 根"——停牌股在窗口内根数会少，⑧ 要据此判
    「近 750 日 K 线不足」，按行数截取会把它误放行。
    """
    km: dict[str, list[dict]] = {}
    cur = None
    buf: list[dict] = []
    sql = ("SELECT symbol,date,open,high,low,close,volume,amount FROM kline "
           "WHERE date<=?")
    args: list[str] = [S]
    if start:
        sql += " AND date>=?"
        args.append(start)
    sql += " ORDER BY symbol,date"
    for sym, date, o, h, l, c, v, amt in con.execute(sql, args):
        if sym != cur:
            if cur is not None:
                km[cur] = buf[-max_bars:]
            cur = sym
            buf = []
        buf.append({"date": date, "open": o, "high": h, "low": l, "close": c,
                    "volume": v, "amount": amt})
    if cur is not None:
        km[cur] = buf[-max_bars:]
    return km


def _baseline_run(S: str, db: str | None) -> tuple[list[str], int | None]:
    """`results.db` 里该基准日最近一次 select 名单，用来做交集对比。"""
    try:
        con = results_db.connect(db)
    except Exception:                                    # noqa: BLE001
        return [], None
    try:
        row = con.execute(
            "SELECT id FROM run WHERE tool='select' AND target_date=? "
            "ORDER BY id DESC LIMIT 1", (S,)).fetchone()
        if not row:
            return [], None
        names = [x[0] for x in con.execute(
            "SELECT symbol FROM select_result WHERE run_id=?", (row[0],))]
        return names, row[0]
    except Exception:                                    # noqa: BLE001
        return [], None
    finally:
        con.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="离线重放选股漏斗，算任意 ⑧ 阈值/窗口下的最终名单（不联网）")
    ap.add_argument("--date", help="基准交易日（默认库里横截面最新的一天）")
    ap.add_argument("--n", type=int, default=4,
                    help="新鲜度窗口，与 CLI 的 --n 同义（默认 4，候选池 = 5 天并集）")
    ap.add_argument("--configs", default=DEFAULT_CONFIGS,
                    help="阈值组合，格式 r_max/lr_max/window，逗号分隔")
    ap.add_argument("--profile-refresh", action="store_true",
                    help="联网补幸存者的 profile（消掉次新判定偏差，会发网络请求）")
    ap.add_argument("--exclude-industry", action="append", default=None,
                    metavar="行业",
                    help="池前排除该行业，可重复；不传用默认 "
                         f"{'、'.join(EXCLUDE_INDUSTRIES)}；传空串 '' 关闭")
    ap.add_argument("--json", help="把名单导出到这个 JSON 文件")
    ap.add_argument("--db", help="共享库路径")
    a = ap.parse_args(argv)

    try:
        configs = parse_configs(a.configs)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    if not configs:
        print("错误：--configs 为空", file=sys.stderr)
        return 1

    t0 = time.time()
    con = sqlite3.connect(a.db if a.db else str(CFG.DEFAULT_DB))
    con.row_factory = sqlite3.Row
    cal = [r[0] for r in con.execute("SELECT DISTINCT date FROM kline ORDER BY date")]
    scan_days = [r[0] for r in con.execute("SELECT DISTINCT date FROM scan ORDER BY date")]
    if not cal or not scan_days:
        print("错误：库里没有 kline / scan 数据", file=sys.stderr)
        return 1

    S = a.date or scan_days[-1]
    if S not in cal:
        print(f"错误：{S} 不在 K 线日历里（{cal[0]} ~ {cal[-1]}）", file=sys.stderr)
        return 1
    i = cal.index(S)
    need = cal[max(0, i - a.n):i + 1]
    if len(need) < a.n + 1:
        print(f"错误：{S} 往前不足 {a.n + 1} 个交易日（只有 {need}）", file=sys.stderr)
        return 1

    print(f"基准日 {S}｜need 窗口 {need[0]} ~ {need[-1]}（{len(need)} 天）", flush=True)
    raw_ind = a.exclude_industry
    industries = (tuple(EXCLUDE_INDUSTRIES) if raw_ind is None
                  else tuple(x.strip() for x in raw_ind if x and x.strip()))
    cross_by_day, st_by_day, pool, pre, pool_before = _load_scan(
        con, need, industries)
    detail = []
    if pre.get("financial"):
        detail.append(f"金融 {pre['financial']} 只")
    if pre.get("st"):
        detail.append(f"ST/退市 {pre['st']} 只")
    if pre.get("industry"):
        detail.append(f"行业({'、'.join(industries)}) {pre['industry']} 只")
    print(f"候选池 {pool_before} 只"
          + (f"（剔 {'、'.join(detail)}）" if detail else "")
          + f" → {len(pool)} 只", flush=True)

    max_bars = max(KLINE_BARS, max(w for _, _, w in configs))
    bars_start = cal[max(0, i - max_bars + 1)]
    km = _load_bars(con, S, max_bars, bars_start)
    cnt = Counter(len(v) for v in km.values())
    print(f"K 线 {len(km)} 只｜满 {max_bars} 根 {cnt.get(max_bars, 0)} 只"
          f"｜≥750 根 {sum(n for k, n in cnt.items() if k >= 750)} 只", flush=True)

    dets: dict[str, tuple[dict, list[dict]]] = {}
    for c in pool:
        bars = km.get(c, [])
        if len(bars) < MIN_HISTORY:
            continue
        name = next((cross_by_day[d][c].get("name") for d in need if c in cross_by_day[d]), "")
        det, _ = find_start(c, name, bars, S)
        if det is None:
            continue
        dets[c] = (det, bars)
    print(f"过 find_start {len(dets)} 只", flush=True)

    # 次新判定：本地 list_date。取不到按"未知不剔"（与 pipeline 的失败处理一致）
    listed = {s: ld for s, ld in con.execute(
        "SELECT symbol,list_date FROM stock WHERE list_date IS NOT NULL AND list_date!=''")}
    con.close()
    cutoff = (dt.date.fromisoformat(S)
              - dt.timedelta(days=int(NEW_STOCK_YEARS * 365.25))).isoformat()

    profile: dict[str, dict] = {}
    if a.profile_refresh:
        from stock_data_fetch.hub import preflight
        from stock_data_fetch.need import want
        print("联网补 profile（次新判定用完整 list_date）...", flush=True)

    baseline, run_id = _baseline_run(S, None)
    base_set = set(baseline)

    print()
    print("=" * 104)
    print(f"{'配置 (r/lr/窗)':<20}{'进⑧前':>8}{'⑧剔':>7}{'⑧过':>7}"
          f"{'次新剔':>8}{'最终名单':>9}{'与基线交集':>11}{'新增':>7}{'流失':>7}")
    print("=" * 104)
    out: dict[str, list[str]] = {}
    for r_max, lr_max, window in configs:
        label = f"{r_max:g}/{lr_max:g}/{window}"
        pre = 0
        hit: list[str] = []
        rej: Counter = Counter()
        for c, (det, bars) in dets.items():
            ok0, _ = judge(det, bars, S, a.n, cross_by_day, st_by_day, {},
                           MA60_GAP, C3_RATIO, None)
            if not ok0:
                continue
            pre += 1
            ok, why = judge(det, bars, S, a.n, cross_by_day, st_by_day, {},
                            MA60_GAP, C3_RATIO, (r_max, lr_max, window, DD_GAP))
            if ok:
                hit.append(c)
            else:
                rej[why.split("（")[0].split("(")[0][:18]] += 1
        if a.profile_refresh and hit:
            hub = preflight()
            try:
                batch = hub.ensure_many("profile", hit, want.profile())
                profile = {s: r.rows[0] for s, r in batch.ok.items() if r.rows}
            finally:
                hub.close()
        drop = [c for c in hit
                if (profile.get(c, {}).get("list_date") or listed.get(c) or "") > cutoff]
        final = [c for c in hit if c not in set(drop)]
        fs = set(final)
        out[label] = final
        inter = len(fs & base_set) if base_set else 0
        print(f"{label:<20}{pre:>8}{pre - len(hit):>7}{len(hit):>7}{len(drop):>8}"
              f"{len(final):>9}{inter:>11}"
              f"{(len(fs - base_set) if base_set else 0):>7}"
              f"{(len(base_set - fs) if base_set else 0):>7}")
        if rej:
            print(f"{'':<20} ⑧剔除主因: "
                  + ", ".join(f"{k}:{v}" for k, v in rej.most_common(3)))
    print("=" * 104)
    if baseline:
        print(f"基线：results.db run_id={run_id} 的 {S} 名单 {len(baseline)} 只")
    else:
        print(f"基线：results.db 里没有 {S} 的 select 记录（不显示交集列）")
    print(f"耗时 {time.time() - t0:.0f}s")

    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"date": S, "need": need, "configs": out}, f,
                      ensure_ascii=False, indent=2)
        print(f"名单已写入 {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
