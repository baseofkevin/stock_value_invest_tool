"""主流程端到端测试（**离线**：`FakeHub` 顶替共享库，一次网络都不打）。

跑法：

    cd /home/kevin/MyData/stock_value_invest_tool
    python3 -m stock_kline_screen.tests.test_pipeline

`test_rules` 测规则层；这个文件测的是规则串起来之后的那条链：
横截面 → 排除集 → K 线 → 裁决 → profile 补取 → 标注 → 写盘。

三类断言，每类都对应一次真实故障：

1. **计数自洽**：`候选池 == 入选 + 剔除`，且每只股票有且只有一个去向。这条不成立时，
   名单会悄悄少几只而报告看起来完全正常（原版遇到过一次）。
2. **历史不足 ≠ 取数失败**：次新股只有 36 根 K 线时，`ensure_many` 抛
   `InsufficientDepth`。若把它当致命错误，整跑中止——2026-11-14 真跑就是被
   `sh601091`（上市两个月）打断的。它必须走"剔除"，且剔除原因要能看出来是**数据深度**。
3. **基准日有成交却取不到 K 线 → 必须中止**：那不能按停牌放过，否则名单里少一只
   当周最该入选的票，而报告一句都不提。
"""


from __future__ import annotations

# 结果库指到临时目录：本文件被直接跑（不经 tests 包）时也要生效。
try:
    from . import _env  # noqa: F401  （作为包导入）
except ImportError:  # pragma: no cover - 直接跑文件
    import _env  # noqa: F401

import argparse
import contextlib
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent
sys.path.insert(0, str(PROJECT))

from stock_data_fetch.api import Batch, Range                 # noqa: E402
from stock_data_fetch.calendar import TradingCalendar         # noqa: E402
from stock_data_fetch.errors import InsufficientDepth, PartialData  # noqa: E402
from stock_kline_screen import pipeline as P                  # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def section(title: str) -> None:
    print(f"\n{title}")


def mkdtemp() -> Path:
    # 从测试文件位置推导项目根，不写死 `~/MyData/<项目名>`：
    # 项目 2026-11-15 改过名，写死的路径会让临时目录建到不存在的地方。
    # `__file__` = <项目根>/stock_kline_screen/tests/test_pipeline.py
    root = Path(__file__).resolve().parent.parent.parent / ".testtmp"
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="kline-e2e-", dir=root))


# ---------------------------------------------------------------- 造市场

def days(n: int = 120) -> list[str]:
    """连续 n 个"交易日"（跳过周末即可，日历只要求有序且是字符串日期）。"""
    import datetime as dt
    out, d = [], dt.date(2026, 5, 1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def bars_for(cal: list[str], *, spike: bool = True) -> list[dict]:
    """造一只"最后 5 天向上突破 MA20"的票。

    前面全部平在 10.00（MA20 = MA60 = 10.00），然后连涨 5 天到 10.50。
    `find_start` 的回扫停在 `ci = len-5`：`close(ci-1)=10.00` 不大于
    `MA20(ci-1)=10.00`，正好是规则要求的"真上穿"；`age = 4 = N`，⑦ 不剔除。
    **长度必须与 cal 一致**——造短了 `find_start` 会拿不到 S 那天的 bar。
    """
    n = len(cal)
    closes = [10.0] * (n - 5) + [10.1, 10.2, 10.3, 10.4, 10.5]
    vols = [1_000_000.0] * (n - 5) + ([5_000_000.0] if spike else [1_000_000.0]) \
        + [1_000_000.0] * 4
    rows = []
    for d, c, v in zip(cal, closes, vols):
        rows.append({"date": d, "open": c, "high": c * 1.01, "low": c * 0.99,
                     "close": c, "volume": v, "amount": 0.0})
    return rows


class FakeHub:
    """只实现 pipeline 用到的那几个入口。"""

    def __init__(self, *, cal: TradingCalendar, kline: dict[str, list[dict]],
                 scan: dict[str, list[dict]], fail: dict[str, Exception] | None = None,
                 profiles: dict[str, dict] | None = None,
                 quotes: dict[str, dict] | None = None,
                 official_names: dict[str, str] | None = None) -> None:
        self.cal = cal
        self.target = cal.days[-1]
        self.cfg = SimpleNamespace(state_dir=mkdtemp() / "state")
        self._kline = kline
        self._scan = scan
        self._fail = fail or {}
        self._profiles = profiles or {}
        self._quotes = quotes or {}
        self._official_names = official_names or {}
        self.calls: list[tuple[str, int]] = []

    def official_names(self):
        """巨潮简称清单的替身：库里名称不带 ST，测试也按这个事实造。"""
        return dict(self._official_names)

    # 横截面
    def scan_many(self, ds):
        return {d: self._scan.get(d, []) for d in ds}

    def scan_cached(self, d):
        return self._scan.get(d, [])

    def prune_scan(self):
        return None

    def prune_kline(self):
        return None

    def ensure_many(self, domain, symbols, need, **_):
        self.calls.append((domain, len(symbols)))
        b = Batch()
        for s in symbols:
            if s in self._fail:
                b.failed[s] = self._fail[s]
                continue
            rows = self._rows(domain, s)
            if rows is None:
                b.failed[s] = PartialData(f"{domain} 假失败")
            else:
                b.ok[s] = Range(domain=domain, symbol=s, rows=rows,
                                n=len(rows), start=rows[0].get("date") if rows else None,
                                end=rows[-1].get("date") if rows else None)
        return b

    def read(self, domain, s, need):
        """只读：`ensure_bulk` 之后 pipeline 靠它把已命中的那份读回来。"""
        rows = self._rows(domain, s) or []
        return Range(domain=domain, symbol=s, rows=rows, n=len(rows),
                     start=rows[0].get("date") if rows else None,
                     end=rows[-1].get("date") if rows else None)

    def ensure_bulk(self, domain, symbols, need, **_):
        """真实链路里它是"组级批量预取"；测试里直接退化为逐只 ensure_many——
        行为等价（成功进 ok、其余进 failed），只是没有批量收益。"""
        return self.ensure_many(domain, symbols, need)

    def _rows(self, domain, s):
        if domain == "kline":
            return self._kline.get(s)
        if domain == "profile":
            p = self._profiles.get(s)
            return [p] if p else None
        if domain == "quote":
            q = self._quotes.get(s)
            return [q] if q else None
        return None


def make_market(tmp: Path, *, drop: str | None = None, deep: str | None = None):
    """5 天窗口（S=最后一天），4 只票：好票 / ST / 历史不足 / 基准日无成交。"""
    cal = days()
    S = cal[-1]
    need = cal[-5:]
    good, st_stock, newish, illiquid = "sh600001", "sh600002", "sh600003", "sh600004"

    kline = {good: bars_for(cal), st_stock: bars_for(cal), newish: bars_for(cal)[-36:]}
    scan = {}
    for d in need:
        rows = []
        for sym, name in ((good, "好票"), (st_stock, "烂票"), (newish, "次新")):
            chg = 3.0 if d == cal[-5] else (0.0 if d != S else 1.0)
            rows.append({"date": d, "symbol": sym, "name": name,
                         "close": 10.0, "pct_chg": chg})
        scan[d] = rows

    fail = {}
    if deep:
        fail[deep] = InsufficientDepth("点数不足（库 36 / 需 71）", domain="kline", symbol=deep)
    if drop:
        fail[drop] = PartialData("限频截断", domain="kline", symbol=drop)

    hub = FakeHub(cal=TradingCalendar(cal, cal[0], cal[-1]), kline=kline, scan=scan,
                  fail=fail,
                  profiles={good: {"symbol": good, "list_date": "2010-01-01",
                                   "industry": "白酒", "is_financial": 0},
                            st_stock: {"symbol": st_stock, "name": "烂票",
                                       "list_date": "2010-01-01",
                                       "industry": "化工", "is_financial": 0}},
                  quotes={good: {"symbol": good, "trade_date": S, "circ_mv": 1e10,
                                 "total_mv": 2e10, "price": 10.5},
                          st_stock: {"symbol": st_stock, "trade_date": S, "circ_mv": 1e10,
                                     "total_mv": 2e10, "price": 10.5}},
                  official_names={st_stock[2:]: "*ST 烂票"})
    return hub, S, {"good": good, "st": st_stock, "new": newish, "illiquid": illiquid}


def args(n: int = 4) -> argparse.Namespace:
    # dd_max=0 → ⑧ 关闭。夹具只有 80 来根 K 线，开着 ⑧ 会把所有用例卡在
    # 「月线不足」，而这里要验的是别的闸门。⑧ 另有用例（test_dd_gate_*）。
    return argparse.Namespace(
        date=None, n=n, ma60_gap=0.0, db=None,
        dd_max=0.0, dd_lr=1.30, dd_months=36)


def run_quiet(hub, a, st=None):
    """跑一次，捕获输出。`st` 传一个 dict 就把内部状态回填进去。

    原来这些断言都是读 `output/kline-screen/result_<S>.json` 验的；2026-11-15
    按要求删掉了那份 JSON（当时的产物只剩 CSV，现在连 CSV 也没了，只留
    results.db），改为直接拿 `run(..., into=st)` 回填的内存状态——比读盘更直接，
    也不会出现"盘上的和跑出来的不一致"。
    """
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = P.run(a, hub, into=st)
    return rc, buf.getvalue()


# ---------------------------------------------------------------- 用例

def test_happy_path() -> None:
    section("正常链路：一只票走完全部 9 步并落库")
    hub, S, codes = make_market(mkdtemp())
    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("退出码 0", rc == 0, str(rc))
    # 2026-11-15 起不再产出 CSV/HTML：名单只进 results.db（web 看板读它），
    # 所以这里改成"output 目录一个文件都不该有"。
    outdir = Path(str(hub.cfg.state_dir.parent)) / "output" / "kline-screen"
    check("output 目录里没有产物文件（CSV/HTML 已移除）",
          not outdir.exists() or not list(outdir.iterdir()),
          str(sorted(p.name for p in outdir.iterdir())) if outdir.exists() else "不存在")

    final = st["final"]
    check("候选池 = 入选 + 剔除（计数自洽）",
          st["pool_n"] == len(final) + sum(st["rej_raw"].values()),
          f'{st["pool_n"]} vs {len(final)}+{sum(st["rej_raw"].values())}')
    check("每只股票都有去向（剔除代码 ∪ 名单 = 候选池）",
          set(st["rej_code"]) | {x["code"] for x in final} == set(st["pool"]),
          f'{len(set(st["rej_code"]) | {x["code"] for x in final})} vs {len(st["pool"])}')
    check("落库行数 = 名单只数", st.get("n_csv") == len(final), str(len(final)))
    check("好票入选了（规则链真的能选出票）",
          codes["good"] in {x["code"] for x in final},
          str([x["code"] for x in final]))
    check("金融/行业标注落地", final and final[0]["sw1"] != "未分类",
          str(final[:1]))
    # 2026-12-04 删掉了「毛利率改善」标注，`finance` 域不再为选股服务。
    # 这条断言守着"别再悄悄加回来"——它每跑一次要多打一轮财务数据。
    check("没有取 finance 域", all(c[0] != "finance" for c in hub.calls), str(hub.calls))
    check("名单里不再带毛利率标注字段",
          all(not ({"turn_p1", "turn_gm"} & set(x)) for x in final),
          str(sorted(final[0]) if final else "无名单"))
    check("横截面只查了 5 天（不重复扫）", all(c[0] != "scan" for c in hub.calls), str(hub.calls))


def test_st_excluded() -> None:
    section("排除集：*ST 在池前剔除，不进 K 线")
    hub, _, codes = make_market(mkdtemp())
    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("*ST 没进候选池", codes["st"] not in st["pool"], str(codes["st"]))
    check("池前剔除记了 ST", st["prefilter"].get("st", 0) >= 1, str(st["prefilter"]))
    check("没有进入 K 线阶段", codes["st"] not in st["km"], str(st.get("km", {}).keys()))
    check("终端写明了 ST/退市剔除", "ST/退市" in out, out[-300:])
    check("计数仍然自洽", st["pool_n"] == len(st["final"]) + sum(st["rej_raw"].values()),
          str(st["pool_n"]))


def test_historical_run_skips_current_st_list() -> None:
    section("历史补跑：不拿当前巨潮 ST 清单做前视")
    hub, S, codes = make_market(mkdtemp())
    bank, broker, delist = add_ineligible(hub, S)
    hub.target = "2026-12-31"          # 把 S 变成“过去”：当前 ST 名单不能代表那天
    a = args()
    a.date = S
    st = {}
    rc, out = run_quiet(hub, a, st)
    check("跑通", rc == 0, str(rc))
    check("历史补跑没有用当前 ST 清单剔除",
          {codes["st"], delist} <= set(st["pool"]), str(st["pool"]))
    check("终端明确说了不启用", "不启用" in out, out[-300:])
    check("金融仍然照剔（2 只）",
          st["prefilter"].get("financial") == 2
          and not ({bank, broker} & set(st["pool"])),
          f'{st["prefilter"]} / {sorted(st["pool"])}')


def add_ineligible(hub, S: str):
    """往市场里塞 2 只金融 + 1 只退市整理，返回代码。

    金融一只走行业/名称（招商银行，`is_financial=0` 是已核实的标注缺口），
    一只走 `is_financial=1`（东方财富，行业标成信息技术）——三路判定都要覆盖。
    """
    bank, broker, delist = "sh600036", "sz300059", "sz000010"
    profiles = {
        bank: {"symbol": bank, "name": "招商银行", "industry": "银行",
               "is_financial": 0, "list_date": "2002-04-09"},
        broker: {"symbol": broker, "name": "东方财富", "industry": "信息技术",
                 "is_financial": 1, "list_date": "2010-03-19"},
        delist: {"symbol": delist, "name": "XX整理", "industry": "化工",
                 "is_financial": 0, "list_date": "2010-01-01"},
    }
    # 退市标记也只在巨潮清单里：库里名字是干净的「XX整理」。
    hub._official_names[delist[2:]] = "XX退"
    cal = hub.cal.days
    for sym, p in profiles.items():
        hub._kline[sym] = bars_for(cal)
        hub._profiles[sym] = p
        hub._quotes[sym] = {"symbol": sym, "trade_date": S, "circ_mv": 1e10,
                            "total_mv": 2e10, "price": 10.5}
        for d in cal[-5:]:
            hub._scan[d].append({"date": d, "symbol": sym,
                                 "name": p["name"], "close": 10.0,
                                 "pct_chg": 1.0})
    return bank, broker, delist


def test_financial_and_delisting_excluded() -> None:
    section("排除集：金融 + 退市整理也在池前剔除（2026-12-13）")
    hub, S, codes = make_market(mkdtemp())
    bank, broker, delist = add_ineligible(hub, S)
    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("跑通", rc == 0, str(rc))
    check("2 只金融 + 1 只退市都没进候选池",
          not ({bank, broker, delist} & set(st["pool"])),
          str(sorted(set(st["pool"]))))
    check("池前剔除账对：金融 2 只 / ST+退市 2 只",
          st["prefilter"] == {"financial": 2, "st": 2}, str(st["prefilter"]))
    check("候选池从 6 只降到 2 只", (st["pool_before"], st["pool_n"]) == (6, 2),
          f'{st["pool_before"]} -> {st["pool_n"]}')
    check("金融/退市没有进入 K 线阶段",
          not ({bank, broker, delist} & set(st["km"])), str(sorted(st["km"])))
    check("终端打印池前剔除",
          "金融 2 只" in out and "ST/退市 2 只" in out, out[-400:])


def add_excluded_industry_stocks(hub, S: str) -> dict[str, str]:
    """每个默认排除行业塞一只各道闸都能过的票。"""
    out = {}
    for sym, industry in (("sz000513", "医药生物"),
                          ("sz000610", "休闲、生活及专业服务"),
                          ("sz000611", "商贸零售"),
                          ("sz000612", "房地产"),
                          ("sz000613", "传媒"),
                          ("sz000614", "交通运输"),
                          ("sz000615", "公用事业")):
        out[industry] = sym
        hub._kline[sym] = bars_for(hub.cal.days)
        hub._profiles[sym] = {"symbol": sym, "name": "行业好票",
                              "industry": industry, "is_financial": 0,
                              "list_date": "2010-01-01"}
        hub._quotes[sym] = {"symbol": sym, "trade_date": S, "circ_mv": 1e10,
                            "total_mv": 2e10, "price": 10.5}
        for d in hub.cal.days[-5:]:
            hub._scan[d].append({"date": d, "symbol": sym, "name": "行业好票",
                                 "close": 10.0, "pct_chg": 1.0})
    return out


def test_excluded_industries_by_default() -> None:
    section("排除集：默认排除医药/休闲生活/商贸零售/房地产/传媒/交通运输/公用事业（2027-01-01）")
    hub, S, _ = make_market(mkdtemp())
    stocks = add_excluded_industry_stocks(hub, S)

    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("跑通", rc == 0, str(rc))
    check("七个行业都没进候选池", not (set(stocks.values()) & set(st["pool"])),
          str(sorted(set(stocks.values()) & set(st["pool"]))))
    check("池前剔除记了行业 7 只", st["prefilter"].get("industry") == 7,
          str(st["prefilter"]))
    check("七个行业都没进入 K 线阶段",
          not (set(stocks.values()) & set(st.get("km", {}))),
          str(sorted(set(stocks.values()) & set(st.get("km", {})))))
    check("终端写明行业剔除",
          "行业(" in out and all(ind in out for ind in stocks), out[-600:])

    # 显式传空列表/空字符串 = 关闭行业排除，这些票应回到池里并一路入选。
    a = args()
    a.exclude_industry = [""]
    st2 = {}
    rc2, _ = run_quiet(hub, a, st2)
    check("传空串后关闭行业排除（跑通）", rc2 == 0, str(rc2))
    check("关闭后七个行业回到候选池", set(stocks.values()) <= set(st2["pool"]),
          str(sorted(set(stocks.values()) - set(st2["pool"]))))
    check("关闭后不再记行业剔除", "industry" not in st2["prefilter"],
          str(st2["prefilter"]))
    check("关闭后可入选主名单",
          set(stocks.values()) <= {x["code"] for x in st2["final"]},
          str([x["code"] for x in st2["final"]]))


def test_pct_no_longer_gates() -> None:
    section("涨幅已不参与判定（2026-12-03）：0.2% 的微涨启动也能入选")
    hub, S, codes = make_market(mkdtemp())
    flat = "sh600005"
    cal = hub.cal.days
    # 结构上是合格的「真上穿」（bars_for 造的），只把 5 天涨幅都设成 0.2%。
    # 历史上它会被两道东西拦下：先是 `_load_cross` 的池前涨幅过滤（2026-12-03
    # 已删），再是 ③ 的 [0.5%, 20.5%] 区间（同一天删）。两处都删掉之后，
    # 它必须一路走到名单里——这正是「不误杀微涨启动」的验收点。
    hub._kline[flat] = bars_for(cal)
    # 既然它现在真能入选，就得给它流通市值——否则会卡在 [6/6] 的行情断言上。
    hub._profiles[flat] = {"symbol": flat, "list_date": "2010-01-01",
                           "industry": "机械设备", "is_financial": 0}
    hub._quotes[flat] = {"symbol": flat, "trade_date": S, "circ_mv": 1e10,
                         "total_mv": 2e10, "price": 10.5}
    for d in cal[-5:]:
        hub._scan[d].append({"date": d, "symbol": flat, "name": "横盘票",
                             "close": 10.0, "pct_chg": 0.2})
    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("跑通", rc == 0, str(rc))
    check("进了候选池", flat in st["pool"], str(st["pool"]))
    check("涨 0.2% 也进了名单，不再被涨幅拦下",
          flat in {d["code"] for d in st["final"]},
          str(st["rej_code"].get(flat)))
    check("计数仍自洽", st["pool_n"] == len(st["final"]) + sum(st["rej_raw"].values()),
          str(st["pool_n"]))


def test_depth_not_fatal() -> None:
    section("历史不足（次新）→ 剔除，不中止整跑")
    hub, S, codes = make_market(mkdtemp(), deep="sh600003")
    st = {}
    rc, out = run_quiet(hub, args(), st)
    key = [k for k in st["rej_raw"] if "历史不足" in k]
    check("没有抛异常（rc=0）", rc == 0, str(rc))
    check("剔除原因写的是「K线历史不足」而不是「取数失败」", bool(key),
          str(st["rej_raw"]))
    check("这只票的去向是 FS 阶段",
          st["rej_code"].get(codes["new"], ["", ""])[0] == "FS",
          str(st["rej_code"].get(codes["new"])))
    check("计数仍然自洽", st["pool_n"] == len(st["final"]) + sum(st["rej_raw"].values()),
          str(st["pool_n"]))
    check("终端里明确说了「历史不足」", "历史不足" in out, out[-300:])


def test_hard_fail_aborts() -> None:
    section("基准日有成交但取不到 K 线 → 中止（不许当成停牌）")
    hub, S, codes = make_market(mkdtemp(), drop="sh600001")
    try:
        run_quiet(hub, args())
        check("应抛 RuntimeError", False)
    except RuntimeError as e:
        check("抛 RuntimeError 且点名代码", codes["good"] in str(e), str(e))


def test_window_too_short() -> None:
    section("参数与窗口边界")
    hub, _, _ = make_market(mkdtemp())
    try:
        run_quiet(hub, args(n=200))
        check("窗口长于可用历史 → 报错", False)
    except P.CliError as e:
        check("窗口长于可用历史 → CliError", "交易日不足" in str(e), str(e))

    # --turn-pct / --turn-min / --turn-max 已随换手模块删除；改用 ⑧ 的月线窗口校验。
    bad = args()
    bad.dd_months = 6
    try:
        run_quiet(hub, bad)
        check("--dd-months < 12 → 报错", False)
    except P.CliError as e:
        check("--dd-months < 12 → CliError", "dd-months" in str(e), str(e))


def test_ma120_label_and_watchlist() -> None:
    section("MA120 只做标签；旧规则不过但新规则过的票进入扩展观察池")
    cal = days(200)
    S = cal[-1]
    need = cal[-5:]
    good, watch_sym = "sh600001", "sh600005"

    # 观察票：前 133 天 5.00 → 50 天涨到 10.00 → 12 天跌到 7.50 →
    # 连续 5 天反弹到 9.40。启动日(第 1 根反弹) MA20/MA60 ≈ 0.891 < 0.90
    # （旧规则不过），但 MA120 近 20 日斜率 ≈ +8.5%（新规则过）；
    # 量能 5 倍、距启动 4 日。
    closes = ([5.0] * 133 + [10.0] * 50 + [7.5] * 12
              + [9.0, 9.1, 9.2, 9.3, 9.4])
    watch_bars = []
    for j, (d, c) in enumerate(zip(cal, closes)):
        watch_bars.append({"date": d, "open": c, "high": c * 1.01,
                           "low": c * 0.99, "close": c,
                           "volume": 5_000_000.0 if j == 195 else 1_000_000.0,
                           "amount": 0.0})

    kline = {good: bars_for(cal), watch_sym: watch_bars}
    scan = {}
    for d in need:
        rows = []
        for sym, name in ((good, "好票"), (watch_sym, "观察票")):
            rows.append({"date": d, "symbol": sym, "name": name,
                         "close": 10.0, "pct_chg": 0.0})
        scan[d] = rows

    hub = FakeHub(
        cal=TradingCalendar(cal, cal[0], cal[-1]), kline=kline, scan=scan,
        profiles={good: {"symbol": good, "list_date": "2010-01-01",
                         "industry": "白酒", "is_financial": 0},
                  watch_sym: {"symbol": watch_sym, "list_date": "2010-01-01",
                              "industry": "化工", "is_financial": 0}},
        quotes={good: {"symbol": good, "trade_date": S, "circ_mv": 1e10,
                       "total_mv": 2e10, "price": 10.5},
                watch_sym: {"symbol": watch_sym, "trade_date": S,
                            "circ_mv": 1e10, "total_mv": 2e10, "price": 9.9}})
    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("跑通", rc == 0, str(rc))
    check("好票进主名单", [x["code"] for x in st["final"]] == [good],
          str([x["code"] for x in st["final"]]))
    check("观察票不在主名单", watch_sym not in [x["code"] for x in st["final"]])
    check("观察票进入扩展观察池",
          [x["code"] for x in st["watch"]] == [watch_sym],
          str([x["code"] for x in st["watch"]]))
    check("观察票被旧规则挡下，原因记在主名单剔除里",
          "MA20 < MA60" in st["rej_code"][watch_sym][1],
          str(st["rej_code"].get(watch_sym)))
    if st["watch"]:
        w = st["watch"][0]
        check("观察票 MA120 标签为通过", w.get("ma120_ok") is True, str(w.get("ma120_ok")))
        check("观察票 MA120 斜率已计算",
              w.get("ma120_slope") is not None,
              str(w.get("ma120_slope")))
    check("终端输出出现扩展观察池", "扩展观察池 1 只" in out)
    check("终端输出主名单独有 MA120 标签",
          "MA120斜率" in out and "通过" in out)
    check("终端不再显示 MA20/60 列", "MA20/60" not in out)


def test_new_stock_line_removed() -> None:
    section("「上市满 5 年」次新线已删除（2027-01-01）：上市 1 年也能入选")
    import datetime as dt
    hub, S, _ = make_market(mkdtemp())
    young = "sh600006"
    cal = hub.cal.days
    listed = (dt.date.fromisoformat(S) - dt.timedelta(days=365)).isoformat()
    hub._kline[young] = bars_for(cal)
    hub._profiles[young] = {"symbol": young, "name": "次新股",
                            "list_date": listed, "industry": "测试",
                            "is_financial": 0}
    hub._quotes[young] = {"symbol": young, "trade_date": S, "circ_mv": 1e10,
                          "total_mv": 2e10, "price": 10.5}
    for d in cal[-5:]:
        hub._scan[d].append({"date": d, "symbol": young, "name": "次新股",
                             "close": 10.0, "pct_chg": 1.0})
    st = {}
    rc, out = run_quiet(hub, args(), st)
    check("跑通", rc == 0, str(rc))
    check("上市仅 1 年也进主名单",
          young in {x["code"] for x in st["final"]},
          str(st["rej_code"].get(young)))
    check("不再记录次新剔除",
          not any("次新" in k for k in st["rej_raw"]),
          str(st["rej_raw"]))
    check("终端不再打印次新复检", "次新复检" not in out, out[-400:])


def main() -> int:
    test_happy_path()
    test_st_excluded()
    test_historical_run_skips_current_st_list()
    test_financial_and_delisting_excluded()
    test_excluded_industries_by_default()
    test_pct_no_longer_gates()
    test_new_stock_line_removed()
    test_depth_not_fatal()
    test_hard_fail_aborts()
    test_window_too_short()
    test_ma120_label_and_watchlist()

    print("\n" + "=" * 60)
    if FAIL:
        print(f"通过 {PASS} 项，失败 {len(FAIL)} 项")
        for name in FAIL:
            print(f"  - {name}")
        return 1
    print(f"通过 {PASS} 项，失败 0 项")
    return 0


if __name__ == "__main__":
    sys.exit(main())
