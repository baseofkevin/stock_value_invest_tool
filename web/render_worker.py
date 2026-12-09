"""子进程渲染入口：`python3 web/render_worker.py <tool>` ← stdin JSON → stdout HTML。

由 `web/report.py` 调用，**不给人直接用**。存在的唯一理由是隔离同名 `config`：

    top      stock_judge_top.render.html.html_report(r)
    quality / valuation  screen.render.render_html(data)
    cycle    cycle.render.render(stock, decision, metrics, charts, rise=...)

输入结构（`web/report.py` 写入）：`{"tool":…, "src":…, "payload":…}`；
`payload` 只有 cycle 用得到（`render()` 的第二个参数就是入库的那份 decision）。

失败时把原因写 stderr、退出码非零；stdout 只放 HTML，不掺日志。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TOOL_DIR = {
    "top": "stock_judge_top",
    "quality": "stock_quality_screen",
    "valuation": "stock_valuation_screen",
    "cycle": "stock_cycle_elastic",
}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    tool = args[0] if args else ""
    if tool not in TOOL_DIR:
        print(f"未知工具：{tool!r}", file=sys.stderr)
        return 2
    try:
        data = json.load(sys.stdin)
    except ValueError as exc:
        print(f"stdin 不是 JSON：{exc}", file=sys.stderr)
        return 2
    src = data.get("src")
    if not isinstance(src, dict) or not src:
        print("缺少 src（渲染入参）", file=sys.stderr)
        return 2

    # 工具目录放在 sys.path 最前：里面那个顶层 `config.py` 才是该工具的 config。
    # ROOT 也留着 —— top 的渲染模块是包内相对导入（`from ..extras import`），
    # 必须按 `stock_judge_top.render.html` 导入才走得通。
    sys.path.insert(0, str(ROOT / TOOL_DIR[tool]))
    sys.path.insert(0, str(ROOT))

    if tool == "top":
        from stock_judge_top.render.html import html_report
        html = html_report(src)
    elif tool in ("quality", "valuation"):
        if tool == "valuation":
            from screen.render import refresh_derived, render_html
            src = refresh_derived(src)
        else:
            from screen.render import render_html
        html = render_html(src)
    else:
        from cycle import render as cycle_render
        html = cycle_render.render(src["stock"], data.get("payload") or {},
                                   src.get("metrics") or {}, src.get("charts") or {},
                                   rise=src.get("rise"))

    sys.stdout.write(html)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":                    # pragma: no cover
    raise SystemExit(main())
