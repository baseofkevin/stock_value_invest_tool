"""`python -m stock_super_growth` 的入口。与其它模块同一个写法（`__main__.py` 只转调）。"""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
