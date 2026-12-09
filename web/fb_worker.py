"""子进程批量重算估值「基本面底」：stdin JSON `{"srcs": [...]}` → stdout JSON 数组。

由 `web/report.py` 调用，不给人直接用。和 `render_worker.py` 一样，存在的理由
是隔离估值工具里的顶层 `config.py`；这里只算派生块，不渲染 HTML，所以一次请求
可以把整页几十只票一起算完。

`screen.fundamental_bottom.build()` 只依赖 `report_src` 里的财务季度序列和年报，
不需要重新联网，也不需要重跑估值。个别票的数据坏了就返回空 dict，让调用方退回
入库时那份，不能因为一只票把整页拖垮。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError as exc:
        print(f"stdin 不是 JSON：{exc}", file=sys.stderr)
        return 2
    srcs = data.get("srcs") if isinstance(data, dict) else None
    if not isinstance(srcs, list):
        print("缺少 srcs 数组", file=sys.stderr)
        return 2

    # 工具目录放在 sys.path 最前：`screen/fundamental_bottom.py` 读的是该工具
    # 自己的顶层 config，不能被 web 进程里的同名模块污染。
    sys.path.insert(0, str(ROOT / "stock_valuation_screen"))
    sys.path.insert(0, str(ROOT))

    from screen.fundamental_bottom import build

    out: list[dict] = []
    for i, src in enumerate(srcs):
        if not isinstance(src, dict) or not src:
            out.append({})
            continue
        try:
            out.append(build(src))
        except Exception as exc:                 # noqa: BLE001 - 单票坏数据不拖垮整页
            print(f"src[{i}] 基本面底重算失败：{exc}", file=sys.stderr)
            out.append({})
    json.dump(out, sys.stdout, ensure_ascii=False)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":                    # pragma: no cover
    raise SystemExit(main())
