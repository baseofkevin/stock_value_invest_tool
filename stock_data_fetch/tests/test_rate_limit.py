"""熔断语义：**"上游限频"和"连不上"必须分开数**（离线，不联网）。

## 为什么单独建一个文件

2026-12-12 实测两轮全市场扫描，都在 2~5 分钟内以"连续 3 批一只都没取到"停住，
而日志里每一批失败的原话都是 `msg=服务限频`——上游是活的，只是这一分钟不给。
原来的 `api.ensure_bulk` 只有 `fail_fast` 一把刀，于是"限频"被当成"上游没了"，
4908 只扫到第 40 只就整轮放弃（`logs/run-20261212-181204.log`）。

本文件把改完之后的四条语义钉住：

1. 连续限频 ≤ `fail_fast` 批 → **不熔断**（继续跑）；
2. 连续限频到 `rate_fast` 批 → 才熔断，`aborted_by == "rate_limit"`；
3. 连续"连不上"到 `fail_fast` 批 → 立刻熔断，`aborted_by == "failure"`；
4. `pace` 在**批与批之间**生效，且最后一批之后不睡（少等一轮）。

跑法：

    cd /home/kevin/MyData/stock_value_invest_tool && \
    STOCKHUB_TMP=/home/kevin/DeepSeekHarness/.review-tmp \
    /home/kevin/.workbuddy/binaries/python/versions/3.13.12/bin/python3 \
        -m stock_data_fetch.tests.test_rate_limit
"""

from __future__ import annotations

import os
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent
sys.path.insert(0, str(PROJECT))

from stock_data_fetch import api, sources                        # noqa: E402
from stock_data_fetch import db                                  # noqa: E402
from stock_data_fetch.calendar import TradingCalendar            # noqa: E402
from stock_data_fetch.config import DEFAULT_CALENDAR, DEFAULT_SCHEMA  # noqa: E402
from stock_data_fetch.errors import (SourceUnavailable, ThrottleTimeout,
                                     is_rate_limited)  # noqa: E402
from stock_data_fetch.need import want                           # noqa: E402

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


def mkdtemp(prefix: str) -> Path:
    root = Path(os.environ.get("STOCKHUB_TMP") or PROJECT / ".testtmp")
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=root))


class FakeHub:
    """只实现 `ensure_bulk()` 真正用到的那几个属性。"""

    def __init__(self, conn, cal, target):
        self.conn = conn
        self.cal = cal
        self.target = target
        self.throttle = types.SimpleNamespace(cooling=lambda name: 0.0)
        self.cfg = None


class FailingRouter:
    """每批都抛同一个异常，并记录被问了几批。"""

    def __init__(self, exc_for):
        self.exc_for = exc_for
        self.calls = 0
        self.spec = sources.get("westock")

    def fetch(self, domain, codes, need, *, rounds=3, tries=3):
        self.calls += 1
        raise self.exc_for(len(codes))


def run(syms: int, *, router, fail_fast: int, rate_fast: int, pace: float = 0.0,
        sleeps: list | None = None):
    """跑一次 `ensure_bulk`，返回 `(Batch, 睡了几次)`。"""
    tmp = mkdtemp("rate-")
    db_path = tmp / "t.db"
    db.create_db(db_path, DEFAULT_SCHEMA)
    conn = db.connect(db_path)
    cal = TradingCalendar.load(DEFAULT_CALENDAR)
    end = "2026-11-13"
    need = want.kline(cal, end, bars=200, min_bars=150)
    codes = [f"sh{600000 + i}" for i in range(syms)]

    real_router, real_bulk = api._router, api.ensure_bulk
    real_time = api.time
    spies: list[float] = []

    def _sleep(sec):
        spies.append(sec)

    try:
        api._router = lambda hub, throttle: router
        api.time = types.SimpleNamespace(sleep=_sleep)
        out = api.ensure_bulk(FakeHub(conn, cal, end), "kline", codes, need,
                              fail_fast=fail_fast, rate_fast=rate_fast, pace=pace)
    finally:
        api._router, api.ensure_bulk, api.time = real_router, real_bulk, real_time
        conn.close()
    if sleeps is not None:
        sleeps.extend(spies)
    return out, len(spies)


def main() -> int:
    print("用例 1：连续限频 3 批，fail_fast=3 —— 不该熔断（改之前就死在这）")
    router = FailingRouter(lambda n: SourceUnavailable(
        "data_finance 上游限频（瞬态，冷却后重试）",
        transient=True, rate_limited=True, tool="data_finance"))
    out, _ = run(120, router=router, fail_fast=3, rate_fast=24)   # 120/40 = 3 批
    check("确实问了 3 批", router.calls == 3, str(router.calls))
    check("没有熔断", out.aborted is False, str(out.aborted))
    check("限频批数被记下来（给 CLI 说话用）", out.limited == 3, str(out.limited))
    check("这 120 只都记进 failed（这次确实没拿到）", len(out.failed) == 120,
          str(len(out.failed)))

    print("\n用例 2：连续限频到 rate_fast 批 → 熔断，原因写 rate_limit")
    router = FailingRouter(lambda n: SourceUnavailable(
        "查询财报异常：msg=服务限频", transient=True, rate_limited=True))
    out, _ = run(200, router=router, fail_fast=3, rate_fast=3)    # 200/40 = 5 批
    check("第 3 批就停（不是跑满 5 批）", router.calls == 3, str(router.calls))
    check("熔断了", out.aborted is True, str(out.aborted))
    check("原因=rate_limit", out.aborted_by == "rate_limit", out.aborted_by)
    check("剩下没问的票也进了 failed（不留空窗）", len(out.failed) == 200,
          str(len(out.failed)))

    print("\n用例 3：连续\"连不上\" 3 批 → 立刻熔断，原因写 failure")
    router = FailingRouter(lambda n: SourceUnavailable("连不上 https://x：超时"))
    out, _ = run(200, router=router, fail_fast=3, rate_fast=24)
    check("第 3 批就停", router.calls == 3, str(router.calls))
    check("熔断了", out.aborted is True, str(out.aborted))
    check("原因=failure", out.aborted_by == "failure", out.aborted_by)
    check("没被当成限频", out.limited == 0, str(out.limited))

    print("\n用例 4：pace 只睡在批与批之间（最后一批之后不睡）")
    class OkRouter:
        def __init__(self):
            self.calls = 0
            self.spec = sources.get("westock")

        def fetch(self, domain, codes, need, *, rounds=3, tries=3):
            self.calls += 1
            got = sources.Got()
            for sym in codes:                    # 回一根，保证这批"取到了"
                got.rows[sym] = [{"date": need.end, "open": 1.0, "high": 1.0,
                                  "low": 1.0, "close": 1.0,
                                  "volume": 1e3, "amount": 1e3}]
            return got, self.spec

    sleeps: list[float] = []
    out, n_sleep = run(120, router=OkRouter(), fail_fast=0, rate_fast=0,
                       pace=2.0, sleeps=sleeps)
    check("3 批 → 只睡 2 次", n_sleep == 2, f"睡了 {n_sleep} 次")
    check("睡的是 pace", all(s == 2.0 for s in sleeps), str(sleeps))
    check("3 批都成功", len(out.ok) == 120, str(len(out.ok)))

    print("\n用例 5：is_rate_limited 的判据（文案 + ctx 两条路）")
    check("ctx 标了就认", is_rate_limited(
        SourceUnavailable("随便写", rate_limited=True)) is True)
    check("中文原话认得（腾讯：服务限频）", is_rate_limited(
        SourceUnavailable("响应里没有可用的数据字段：…msg=服务限频")) is True)
    check("东财原话认得（服务器繁忙）", is_rate_limited("服务器繁忙") is True)
    check("连不上不认", is_rate_limited(SourceUnavailable("连不上 https://x：超时")) is False)
    check("None 不认", is_rate_limited(None) is False)
    check("ctx 显式 False 不被文案里的\"限频\"覆盖", is_rate_limited(
        SourceUnavailable("服务端超时，不是限频", rate_limited=False)) is False)
    check("ThrottleTimeout 也带 ctx（router 包装后不丢）", is_rate_limited(
        ThrottleTimeout("连接中断，最后一次：服务端超时", rate_limited=False)) is False)


    print("\n用例 6：刚自报过限频 + 这批 0 行 → 按限频计，不按\"连不上\"")
    class EmptyAfterLimitRouter:
        """模拟"上游限频时不抛异常、只回 0 行"：router 留过限频时间戳。"""

        def __init__(self):
            self.calls = 0
            self.spec = sources.get("westock")

        def rate_limited_recently(self, src, within=600.0):
            return True

        def fetch(self, domain, codes, need, *, rounds=3, tries=3):
            self.calls += 1
            return sources.Got(), self.spec

    router = EmptyAfterLimitRouter()
    out, _ = run(120, router=router, fail_fast=8, rate_fast=2)
    check("第 2 批就按限频熔断（不是等到 fail_fast=8）",
          out.aborted is True and out.aborted_by == "rate_limit",
          f"aborted={out.aborted} by={out.aborted_by}")
    check("限频批数=2", out.limited == 2, str(out.limited))

    class NoEvidenceRouter(EmptyAfterLimitRouter):
        def rate_limited_recently(self, src, within=600.0):
            return False

    router = NoEvidenceRouter()
    out, _ = run(120, router=router, fail_fast=8, rate_fast=2)
    check("没有任何限频证据的 0 行批 → 仍按硬失败（不误判成限频）",
          out.aborted is False and out.limited == 0,
          f"aborted={out.aborted} limited={out.limited}")

    print("\n" + "=" * 50)
    print(f"通过 {PASS} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print("  失败：" + f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
