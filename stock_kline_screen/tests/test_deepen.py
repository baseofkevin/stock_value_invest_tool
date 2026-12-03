"""`deepen.windows()` 的边界用例。

回补窗口是「上游单只单次 250 根」逼出来的，一旦算错就会：窗与窗之间漏一天
（永久缺口）、或者重复请求同一段（白烧配额）。这两件事都不会报错，只会在
数据里留下一个洞或让整跑慢一倍，所以单独锁住。

不联网、不碰库：只给一个假的日历，验切窗的算术。
"""

from __future__ import annotations

import datetime as dt

try:                                     # 作为包导入（python -m stock_kline_screen.tests）
    from . import _env  # noqa: F401
except ImportError:                      # pragma: no cover - 直接跑文件
    import _env  # noqa: F401

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
PROJECT = HERE.parent.parent.parent
sys.path.insert(0, str(PROJECT))

from stock_kline_screen.deepen import windows  # noqa: E402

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


class FakeCal:
    """只实现 `windows()` 用到的两个入口：`days` 与 `start_for_bars()`。"""

    def __init__(self, n: int = 800):
        d0 = dt.date(2023, 1, 1)
        self.days = []
        while len(self.days) < n:
            if d0.weekday() < 5:                        # 只取工作日，够用了
                self.days.append(d0.isoformat())
            d0 += dt.timedelta(days=1)

    def start_for_bars(self, end: str, bars: int) -> str:
        i = self.days.index(end)
        return self.days[max(0, i - int(bars) + 1)]


def test_windows() -> None:
    print("\ndeepen.windows（按 250 根切窗）")
    cal = FakeCal(800)
    end = cal.days[-1]

    w = windows(cal, end, 750, 250)
    check("750 根 → 3 窗", len(w) == 3, str(w))
    check("第一窗以基准日收尾", w[0][1] == end, str(w[0]))
    check("每窗 250 根", all(
        cal.days.index(e) - cal.days.index(s) + 1 == 250 for s, e in w), str(w))
    check("窗与窗首尾相接、不重不漏", all(
        cal.days.index(w[i + 1][1]) + 1 == cal.days.index(w[i][0])
        for i in range(len(w) - 1)), str(w))
    check("总跨度 750 根",
          cal.days.index(w[0][1]) - cal.days.index(w[-1][0]) + 1 == 750, str(w))

    same = windows(cal, end, 250, 250)
    check("目标 = 一窗时只切一窗", len(same) == 1 and same[0] == w[0], str(same))

    short = windows(cal, cal.days[200], 750, 250)
    check("日历不够长时提前停（不越界）", short and len(short) < 3, str(short))
    check("最左窗起点就是日历第一天",
          short[-1][0] == cal.days[0], str(short[-1]))


def main() -> int:
    test_windows()
    print(f"\n通过 {PASS} 项，失败 {len(FAIL)} 项")
    if FAIL:
        print("失败：" + "、".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
