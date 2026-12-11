"""`python3 -m stock_super_growth.tests` —— 跑全部测试，返回非 0 表示有失败。

与 `stock_judge_top.tests` 同款入口：验收要跑的套数已经到九套，手敲
`python3 -m unittest discover -s stock_super_growth/tests -t .` 这种长命令
早晚漏一条，而漏掉的正好是挂掉的那条。

五份文件都在这里列全：新增一个 `test_*.py` 记得同步
（`__init__.py` 里不枚举是故意的——`discover` 也能跑，两处名单不重复维护）。
"""

from __future__ import annotations

import importlib
import sys
import unittest

MODULES = ("test_pool", "test_screen", "test_store", "test_reports", "test_cli")


def main() -> int:
    bad: list[str] = []
    for name in MODULES:
        print(f"\n{'=' * 60}\n{name}\n{'=' * 60}", flush=True)
        mod = importlib.import_module(f"stock_super_growth.tests.{name}")
        suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful():
            bad.append(name)

    print(f"\n{'=' * 60}")
    if bad:
        print(f"\033[31m{len(MODULES)} 个测试文件中 {len(bad)} 个失败："
              f"{', '.join(bad)}\033[0m")
        return 1
    print(f"\033[32m{len(MODULES)} 个测试文件全部通过\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
