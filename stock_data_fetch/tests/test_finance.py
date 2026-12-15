"""`finance.pull()` / `finance.warm()` 的契约测试（离线）。

这个文件守四件事，都是"错了不报错"的那类：

1. **向上游要满 43 期。** 财报是各工具共享的缓存，`coverage` 的 `fp` 不含期数，
   谁先跑谁定深度。quality 只要 20 期但若只向上游要 20，之后 cycle 的判断③
   就静默降级成"只有 5 年"，而报告标题仍写「10 年分位」。
2. **返回时按调用方的 `periods` 截。** 深度归数据层，视野归调用方。
3. **每行补 `EndDate`。** 三个下游都按日期解析，只给 `period` 会被全跳过、
   报告出一张空表。
4. **空表重试后仍然为空 → 抛**，不返回空列表（否则下游安静地出"0 季度"报告）。

跑法：

    cd /home/kevin/MyData/stock_value_invest_tool && \
    python3 -m stock_data_fetch.tests.test_finance
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent
sys.path.insert(0, str(PROJECT))

from stock_data_fetch import finance as fin                     # noqa: E402
from stock_data_fetch.errors import EmptyResult, InsufficientDepth  # noqa: E402
from stock_data_fetch.need import latest_report_period  # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(f"{name}{('：' + detail) if detail else ''}")
        print(f"  ❌ {name}" + (f"（{detail}）" if detail else ""))


def rows(n: int = 4, with_end_date: bool = False) -> dict:
    """`finance_full()` 形状的返回：三张表、每行只带 `period`。"""
    periods = [f"2025-{m:02d}-30" for m in (3, 6, 9, 12)][:n]
    out = {"income": [], "balance": [], "cashflow": []}
    for p in periods:
        inc = {"period": p, "OperatingRevenue_Q": 100.0}
        if with_end_date:
            inc["EndDate"] = "2026-09-29"
        out["income"].append(inc)
        out["balance"].append({"period": p, "TotalFixedAsset": 50.0})
        out["cashflow"].append({"period": p, "CONSTRUCT_LONG_ASSET": 7.0})
    return out


class FakeHub:
    """只实现 `pull()` / `warm()` 用到的属性。`conn` 只有 force 那条路要用。"""

    def __init__(self, full=None, raise_times=0, exc=None, target="2026-12-04",
                 conn=None):
        self.target = target
        self.conn = conn
        self.full = full if full is not None else rows()
        self.raise_times = raise_times
        self.exc = exc or EmptyResult("上游返回空", domain="finance", symbol="sh600519")
        self.ensure_calls: list[tuple] = []
        self.bulk_calls: list[tuple] = []

    def ensure(self, domain, symbol, need, **kw):
        self.ensure_calls.append((domain, symbol, need, kw))
        if len(self.ensure_calls) <= self.raise_times:
            raise self.exc
        return None

    def finance_full(self, symbol, need):
        return self.full


class FakeBatch:
    ok = {}
    failed = {}


class TestNeedDepth:
    def run(self) -> None:
        print("\n向上游要满 43 期，返回时按调用方的 periods 截")
        h = FakeHub()
        fin.pull(h, "sh600519", periods=20, wait=0)
        need = h.ensure_calls[-1][2]
        check("periods=20 → 上游仍按 43 期请求", need.extra.get("periods") == 43,
              str(need.extra.get("periods")))
        check("min_points 缺省是 1（期数不够不在这里判死）", need.min_points == 1,
              str(need.min_points))

        h2 = FakeHub()
        out = fin.pull(h2, "sh600519", periods=20, wait=0)
        check("返回只给 20 期以内的实际行数", len(out["income"]) == 4, str(len(out["income"])))

        h3 = FakeHub()
        fin.pull(h3, "sh600519", periods=44, wait=0)
        check("periods=44 保持 44（不小于 43）",
              h3.ensure_calls[-1][2].extra.get("periods") == 44,
              str(h3.ensure_calls[-1][2].extra.get("periods")))

        h4 = FakeHub()
        fin.pull(h4, "sh600519", wait=0)
        check("不传 periods 时按 43", h4.ensure_calls[-1][2].extra.get("periods") == 43,
              str(h4.ensure_calls[-1][2].extra.get("periods")))

        h5 = FakeHub(target="2026-12-04")
        fin.pull(h5, "sh600519", target="2026-08-15", wait=0)
        need5 = h5.ensure_calls[-1][2]
        # 2026-08-15 这天"已披露"的最新报告期是 2026-03-31（半年报截止 08-31），
        # 用 hub.target（12-04 → 09-30）会把一期未披露的报告算进来。
        check("target 覆盖 hub.target（补跑历史不落到未来）",
              need5.end == latest_report_period("2026-08-15"), str(need5.end))
        check("与 hub.target 算出来的确实不同",
              need5.end != latest_report_period(h5.target),
              f"{need5.end} vs {latest_report_period(h5.target)}")


        nd = fin.market_need("2026-10-15", 6, end="2026-09-30")
        check("market_need(end=) 覆盖按法定截止日推出来的目标",
              nd.end == "2026-09-30", str(nd.end))
        check("浅口径仍按 periods 设门槛",
              nd.min_points == 6 and nd.extra.get("periods") == 6,
              f"min={nd.min_points}, periods={nd.extra}")


class TestRows:
    def run(self) -> None:
        print("\n行形状：EndDate 补齐、原有值不被覆盖、按 periods 截断")
        h = FakeHub()
        out = fin.pull(h, "sh600519", wait=0)
        check("三张表都在", list(out) == ["income", "balance", "cashflow"], str(list(out)))
        check("每行补了 EndDate", all(r["EndDate"] == r["period"] for r in out["income"]))
        check("原始字段名没改", "OperatingRevenue_Q" in out["income"][0])

        h2 = FakeHub(full=rows(with_end_date=True))
        out2 = fin.pull(h2, "sh600519", wait=0)
        check("上游已有 EndDate 时不覆盖", out2["income"][0]["EndDate"] == "2026-09-29",
              out2["income"][0]["EndDate"])
        check("原 period 仍在", out2["income"][0]["period"] == "2025-03-30")

        h3 = FakeHub()
        out3 = fin.pull(h3, "sh600519", periods=2, wait=0)
        check("periods=2 取最近两期",
              [r["period"] for r in out3["income"]] == ["2025-09-30", "2025-12-30"],
              str([r["period"] for r in out3["income"]]))
        check("balance 同步截断", len(out3["balance"]) == 2, str(len(out3["balance"])))


class TestRetry:
    def run(self) -> None:
        print("\n重试只对 EmptyResult，用尽后抛（不返回空列表）")
        h = FakeHub(raise_times=2)
        fin.pull(h, "sh600519", tries=4, wait=0)
        check("空两次后第三次成功 → 共 3 次 ensure", len(h.ensure_calls) == 3,
              str(len(h.ensure_calls)))

        h2 = FakeHub(raise_times=9)
        try:
            fin.pull(h2, "sh600519", tries=4, wait=0)
        except EmptyResult:
            raised = True
        else:
            raised = False
        check("重试用尽 → 抛 EmptyResult", raised)
        check("最多试 4 次（不无限重试）", len(h2.ensure_calls) == 4, str(len(h2.ensure_calls)))

        h3 = FakeHub(raise_times=9, exc=InsufficientDepth("深度不足", domain="finance",
                                                          symbol="sh600519", n=3,
                                                          need=40))
        try:
            fin.pull(h3, "sh600519", tries=4, wait=0)
        except InsufficientDepth:
            raised3 = True
        else:
            raised3 = False
        check("非 EmptyResult 立刻上抛", raised3)
        check("非 EmptyResult 不重试", len(h3.ensure_calls) == 1, str(len(h3.ensure_calls)))

        h4 = FakeHub(full={"income": [], "balance": [], "cashflow": []})
        try:
            fin.pull(h4, "sh600519", tries=2, wait=0)
        except EmptyResult as exc:
            msg = str(exc)
        else:
            msg = ""
        check("取到了但利润表为空 → 抛 EmptyResult", "利润表为空" in msg, msg or "（没抛）")


class TestForceAndWarm:
    def run(self) -> None:
        print("\nforce 是真重取（删覆盖）/ warm 走 ensure_bulk")
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE coverage(domain TEXT NOT NULL, symbol TEXT NOT NULL,"
                     " fp TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0,"
                     " PRIMARY KEY(domain, symbol, fp))")
        conn.execute("INSERT INTO coverage(domain,symbol,fp,n) VALUES('finance','sh600519','"
                     + fin.need("2026-12-04").fp + "',20)")
        conn.execute("INSERT INTO coverage(domain,symbol,fp,n) VALUES('finance','sz000001','',9)")
        conn.commit()

        h = FakeHub(conn=conn)
        fin.pull(h, "sh600519", force=True, wait=0)
        left = conn.execute("SELECT COUNT(*) FROM coverage WHERE symbol='sh600519'").fetchone()[0]
        check("force=True 删掉这只票的覆盖（否则 ensure 直接命中旧库存）", left == 0, str(left))
        other = conn.execute("SELECT COUNT(*) FROM coverage WHERE symbol='sz000001'").fetchone()[0]
        check("只删这一只，不碰别人的覆盖", other == 1, str(other))
        check("删完再 ensure（不是靠 force 标记）",
              "force" not in h.ensure_calls[-1][3], str(h.ensure_calls[-1][3]))

        conn2 = sqlite3.connect(":memory:")
        conn2.execute("CREATE TABLE coverage(domain TEXT NOT NULL, symbol TEXT NOT NULL,"
                      " fp TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0,"
                      " PRIMARY KEY(domain, symbol, fp))")
        conn2.execute("INSERT INTO coverage(domain,symbol,fp,n) VALUES('finance','sh600519','"
                      + fin.need("2026-12-04").fp + "',20)")
        conn2.commit()
        h2 = FakeHub(conn=conn2)
        fin.pull(h2, "sh600519", wait=0)
        kept = conn2.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
        check("不传 force 时不动覆盖", kept == 1, str(kept))

        calls = {}

        def fake_bulk(hub, domain, syms, need):
            calls.update(domain=domain, syms=list(syms), periods=need.extra.get("periods"))
            return FakeBatch()

        orig = fin.api.ensure_bulk
        fin.api.ensure_bulk = fake_bulk
        try:
            batch = fin.warm(h2, ["sh600519", "sz000001"], periods=44)
        finally:
            fin.api.ensure_bulk = orig
        check("warm 走 finance 域", calls.get("domain") == "finance", str(calls.get("domain")))
        check("warm 带全名单", calls.get("syms") == ["sh600519", "sz000001"], str(calls.get("syms")))
        check("warm 期数 ≥ 43", (calls.get("periods") or 0) >= 43, str(calls.get("periods")))
        check("warm 返回 Batch", isinstance(batch, FakeBatch))


class TestShallowCoverage:
    """浅扫留下的 6 期不算命中（2026-12-11：同仁堂/保利发展只有 1 个年报）。

    市场级浅扫按 `LIGHT_PERIODS=6` 记覆盖，而各工具为了"期数不够也出报告"
    一律传 `min_points=1`——6 >= 1 命中，深取永远不发生。所以由 `pull()` /
    `warm()` 自己判：浅覆盖直接删掉重取。

    **2026-12-12 起不看上市日**：`stock.list_date` 只有 `profile` 域会写，
    市场级浅扫只取 `finance`，全库 4431/5031 只的 `list_date` 是 NULL。
    原先"查不到上市日 → 不深取"等于把闸对九成股票关掉，605080 正是被它漏掉的。
    """

    @staticmethod
    def _conn(n: int, list_date: str | None = None) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE coverage(domain TEXT NOT NULL, symbol TEXT NOT NULL,"
                     " fp TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0,"
                     " partial INTEGER NOT NULL DEFAULT 0,"
                     " PRIMARY KEY(domain, symbol, fp))")
        conn.execute("CREATE TABLE stock(symbol TEXT PRIMARY KEY, list_date TEXT)")
        conn.execute("INSERT INTO stock(symbol,list_date) VALUES('sh600085',?)",
                     (list_date,))
        conn.execute("INSERT INTO coverage(domain,symbol,fp,n,partial)"
                     " VALUES('finance','sh600085',?,?,0)",
                     (fin.need("2026-12-11").fp, n))
        conn.commit()
        return conn

    def run(self) -> None:
        print("\n浅扫的 6 期不算命中：深取不看上市日，深库存照旧")
        conn = self._conn(6, "1997-06-25")
        h = FakeHub(conn=conn, target="2026-12-11")
        fin.pull(h, "sh600085", periods=20, wait=0)
        left = conn.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
        check("老股 + n=6 → 删掉浅覆盖、按 43 期重取", left == 0, str(left))
        check("重取仍然走 ensure（不是绕开数据层）",
              h.ensure_calls and h.ensure_calls[-1][2].extra.get("periods") == 43,
              str(h.ensure_calls[-1][2].extra.get("periods")) if h.ensure_calls else "no call")

        unknown = self._conn(6, None)
        hu = FakeHub(conn=unknown, target="2026-12-11")
        fin.pull(hu, "sh600085", periods=20, wait=0)
        left_unknown = unknown.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
        check("list_date 为 NULL 也重取（605080 的情况：浅扫没取过 profile）",
              left_unknown == 0, str(left_unknown))

        young = self._conn(6, "2025-01-01")
        hy = FakeHub(conn=young, target="2026-12-11")
        fin.pull(hy, "sh600085", periods=20, wait=0)
        kept = young.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
        check("次新股也不留浅覆盖：重取后按上游实际深度记，n>6 自然不再算浅",
              kept == 0, str(kept))

        deep = self._conn(43, "1997-06-25")
        hd = FakeHub(conn=deep, target="2026-12-11")
        fin.pull(hd, "sh600085", periods=20, wait=0)
        kept_deep = deep.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
        check("深库存（n=43）照旧命中", kept_deep == 1, str(kept_deep))

        conn2 = self._conn(6, "1997-06-25")
        h2 = FakeHub(conn=conn2, target="2026-12-11")
        calls = {}

        def fake_bulk(hub, domain, syms, need):
            calls.update(domain=domain, syms=list(syms))
            return FakeBatch()

        orig = fin.api.ensure_bulk
        fin.api.ensure_bulk = fake_bulk
        try:
            fin.warm(h2, ["sh600085"], target="2026-12-11")
        finally:
            fin.api.ensure_bulk = orig
        left2 = conn2.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
        check("warm 也先清掉浅覆盖（否则批量阶段又把它当命中跳过）",
              left2 == 0, str(left2))
        check("清完仍把整份名单交给批量通道",
              calls.get("syms") == ["sh600085"], str(calls))


def main() -> int:
    for case in (TestNeedDepth(), TestRows(), TestRetry(), TestForceAndWarm(),
                 TestShallowCoverage()):
        case.run()
    print("\n" + "=" * 50)
    print(f"通过 {PASS} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print("  失败：" + f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
