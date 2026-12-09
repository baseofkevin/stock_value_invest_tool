"""个股报告：用工具**自己的渲染器**现画（2026-12-05 起，实时渲染）。

为什么不能在 web 进程里直接 import
---------------------------------
三个工具各有一个**顶层同名** `config.py`（`cycle/render.py`、`screen/render.py`
里都是 `import config`），一个解释器里只能有一个 `config`：先 import 谁，
后 import 的那个就会读到别人的阈值，报告里的门槛、档位、措辞会集体漂移。
所以渲染放在**子进程**里跑（`render_worker.py`）：子进程的 `sys.path` 只放该工具
目录，和命令行 `cd 工具目录 && python3 xxx_report.py` 完全同一条路。

输入从哪来
----------
工具入库时把「渲染入参」压进 `payload.report_src`（`stock_data_fetch.results.pack_json`），
这里解出来直接喂给渲染函数。所以改模板、改文案、加章节**立刻生效**，不用重跑批次；
估值页的「基本面底」是派生块，渲染前会按当前代码用入参里的季度序列重算
（`screen.render.refresh_derived`），删观察项、改判据同样不用等下一批。
旧行没有 `report_src` → 退回 `payload.report_html` 那段入库时的快照（调用方处理）。

缓存
----
渲染一次约 0.2–0.5 秒（起 Python + 读模板），同一只票来回切标签没必要重画。
缓存的键带**工具目录的代码指纹**（文件 mtime+size 的哈希）：改一行模板，
指纹一变，旧缓存自然失效。"实时"是对代码实时，不是对时钟实时——数据换了会写新
`run_id`，那也是新的键。

失败绝不 500
-----------
子进程超时 / 崩溃 / 输出空 → 返回空串，调用方退回快照。看板是观察工具，
一份报告画不出来不该让整页变 500 堆栈。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(__file__).resolve().with_name("render_worker.py")
FB_WORKER = Path(__file__).resolve().with_name("fb_worker.py")

#: 结果库的 tool 名 → 仓库里的工具目录（子进程的 sys.path[0]）
TOOL_DIR = {
    "top": "stock_judge_top",
    "quality": "stock_quality_screen",
    "valuation": "stock_valuation_screen",
    "cycle": "stock_cycle_elastic",
}

#: 单份报告的超时。真实渲染 0.3 秒上下；给到 30 秒是兜住极端情况（磁盘慢、
#: 导入链上意外卡住），不是正常耗时。
TIMEOUT = 30

#: 指纹只认这些后缀：模板、样式、渲染代码。图片/测试/示例不动缓存。
_FP_SUFFIX = (".py", ".html", ".css")

_CACHE: dict[tuple[str, str, str], str] = {}
_CACHE_MAX = 256


def fingerprint(tool: str) -> str:
    """工具目录里渲染相关文件的 mtime+size 指纹（改代码 → 缓存失效）。"""
    base = ROOT / TOOL_DIR.get(tool, "")
    h = hashlib.sha256()
    h.update(f"{tool}|{WORKER.stat().st_mtime_ns}".encode())
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in _FP_SUFFIX:
                continue
            if "__pycache__" in path.parts:
                continue
            stat = path.stat()
            h.update(f"{path.relative_to(base)}|{stat.st_mtime_ns}|{stat.st_size}".encode())
    return h.hexdigest()


def render(tool: str, src: dict, payload: dict | None = None,
           cache_key: str = "") -> str:
    """用工具的渲染器把 `src` 画成整份 HTML；失败返回空串。

    `payload` 只有 cycle 需要：`render(stock, decision, ...)` 的 `decision`
    就是入库的那份 payload（三判断 + 明细 + 报告原文都在里面）。top / quality
    的渲染器只吃一份入参，不必把几十 KB 的 payload 再塞进管道。
    """
    if tool not in TOOL_DIR or not src:
        return ""
    # 缓存键要带上入参的摘要：同一只票在不同批次里 run_id 可能相同（测试库、
    # 重建过的库），只靠 run_id+symbol 会把上一份的 HTML 端给下一份。
    digest = hashlib.sha256(
        json.dumps(src, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    if tool == "cycle":                        # decision 也参与渲染，摘要里得有它
        digest = hashlib.sha256(
            (digest + json.dumps(payload or {}, sort_keys=True,
                                 default=str)).encode("utf-8")).hexdigest()
    key = (tool, cache_key, digest, fingerprint(tool))
    hit = _CACHE.get(key)
    if hit is not None:
        return hit

    body = {"src": src}
    if tool == "cycle":
        body["payload"] = payload or {}
    try:
        proc = subprocess.run(
            [sys.executable, str(WORKER), tool],
            input=json.dumps(body, ensure_ascii=False, default=str).encode("utf-8"),
            capture_output=True, timeout=TIMEOUT, cwd=str(ROOT),
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[web.report] {tool} 渲染失败：{type(exc).__name__}: {exc}",
              file=sys.stderr)
        return ""
    if proc.returncode != 0:
        why = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        print(f"[web.report] {tool} 渲染退出码 {proc.returncode}："
              f"{why[-1] if why else '无输出'}", file=sys.stderr)
        return ""

    html = proc.stdout.decode("utf-8", "replace")
    if not html.strip():
        return ""
    if len(_CACHE) >= _CACHE_MAX:                 # 粗糙但够用：整表清掉，不搞 LRU
        _CACHE.clear()
    _CACHE[key] = html
    return html


def fundamental_bottoms(srcs: list[dict]) -> list[dict]:
    """批量重算估值「基本面底」；失败返回空列表，调用方退回入库结论。

    单独起一个 worker（`fb_worker.py`）而不是 import：估值工具的顶层 `config`
    和 web 进程里的同名模块会互相污染。`srcs` 是 `db.report_src()` 解出来的
    估值渲染入参；返回顺序与入参一致，坏票是空 dict。
    """
    if not srcs:
        return []
    try:
        proc = subprocess.run(
            [sys.executable, str(FB_WORKER)],
            input=json.dumps({"srcs": srcs}, ensure_ascii=False).encode("utf-8"),
            capture_output=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[web.report] 基本面底重算失败：{type(exc).__name__}: {exc}",
              file=sys.stderr)
        return []
    if proc.returncode != 0:
        why = (proc.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        print(f"[web.report] 基本面底重算退出码 {proc.returncode}："
              f"{why[-1] if why else '无输出'}", file=sys.stderr)
        return []
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []
