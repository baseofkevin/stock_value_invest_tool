"""把"命中"变成"磁盘上有这份 PDF，且库里记得它从哪来"。

分工很窄：**决定下哪一份、叫什么名字、放哪个目录、怎么跳过重复**。
真正的 HTTP 与解析在 `stock_data_fetch/cninfo.py`，索引的 SQL 在 `store.py`。

## 下哪两份

* `base`——当期主报告（这一季的季报/半年报/年报）；
* `prior`——**上年同期**那份。读财报必然要同比，手边没有基期就得回页面找数字；
  季报/半年报一份 0.2~1 MB，几百只也就几百 MB。
  年报基期默认不下（一份 3~8 MB，几百只就是几个 GB），开关在 `config.DOWNLOAD_PRIOR_ANNUAL`。

## 目录与命名

    data/reports/<报告期末>/<代码>_<名称>_<2026年三季报>.pdf

按报告期分目录（不是按运行日期）：同一份财报可能被两个季度看到（比如年报在次年被
当成基期），落在同一个目录才不会出现两份一模一样的文件。文件名带名称是给人看的
——400 份 `sh600519_2026年三季报.pdf` 在文件管理器里没法认。

## 幂等

**文件在、且不是 `--force`，就完全跳过**：不查巨潮、不下载、不动库里的那一行。
一季跑三遍只该有第一遍的流量。文件不在但库里有行（换机器 / 手滑删了），照旧重下。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from stock_data_fetch import cninfo

from . import config
from .store import ROLE_BASE, ROLE_PRIOR

__all__ = ["label_of", "filename_of", "path_of", "prior_period", "plan",
           "ensure", "ensure_season"]

_KIND_LABEL = {"一季报": "一季报", "半年报": "半年报", "三季报": "三季报", "年报": "年报"}

_BAD = re.compile(r"[\\/:*?\"<>|\s]+")


def label_of(period: str) -> str:
    """`2026-09-30` → `2026年三季报`。文件名与页面标题共用同一句。"""
    return f"{str(period)[:4]}年{_KIND_LABEL[cninfo.kind_of(period)]}"


def filename_of(symbol: str, name: str, period: str) -> str:
    """`sh600519` + `贵州茅台` + `2026-09-30` → `sh600519_贵州茅台_2026年三季报.pdf`。

    只清掉文件系统不认的字符，**不做音译、不截断**——名称是给人认的，
    改了就失去意义。长度由"代码 8 + 名称 ≤ 10 + 标签 9"决定，远够。
    """
    safe = _BAD.sub("", str(name or "")).strip() or "-"
    return f"{symbol}_{safe[:20]}_{label_of(period)}.pdf"


def prior_period(period: str) -> str:
    """上年同期：`2026-09-30` → `2025-09-30`（同季，不是上一季）。"""
    return f"{int(str(period)[:4]) - 1}{str(period)[4:]}"


def path_of(root: str | Path, symbol: str, name: str, period: str) -> Path:
    return Path(root) / str(period) / filename_of(symbol, name, period)


def plan(period: str, *, prior: bool | None = None) -> list[tuple[str, str]]:
    """这一季要下哪几份：`[(role, 报告期)]`。

    年报基期有独立开关（`DOWNLOAD_PRIOR_ANNUAL`），因为量级差一个数量级。
    """
    want_prior = config.DOWNLOAD_PRIOR if prior is None else bool(prior)
    if cninfo.kind_of(period) == "年报" and prior is None:
        want_prior = config.DOWNLOAD_PRIOR_ANNUAL
    out = [(ROLE_BASE, str(period))]
    if want_prior:
        out.append((ROLE_PRIOR, prior_period(period)))
    return out


def ensure(symbol: str, name: str, period: str, role: str, *,
           root: str | Path, force: bool = False) -> dict:
    """保证某只票某一份财报已在磁盘上，返回可直接进 `growth_report` 的行或说明。

    返回 `{row, status}`：`status ∈ {cached, downloaded, absent, failed}`。
    `absent` = 巨潮那边压根没有这一期（未披露 / 退市 / 代码对不上），**不是错误**，
    汇总里单列，免得把"这家还没发"报成"下载失败"。
    """
    target = path_of(root, symbol, name, period)
    if target.is_file() and target.stat().st_size > 0 and not force:
        return {"row": None, "status": "cached",
                "path": str(target), "bytes": target.stat().st_size}

    try:
        rows = cninfo.reports(symbol, period)
        pick = cninfo.pick(period, rows)
    except (cninfo.CninfoError, ValueError) as exc:
        return {"row": None, "status": "failed", "error": f"检索失败：{exc}"}
    if not pick:
        return {"row": None, "status": "absent",
                "error": f"巨潮没有 {symbol} {label_of(period)}"}

    try:
        size = cninfo.download(pick["url"], target)
    except (cninfo.CninfoError, OSError) as exc:
        return {"row": None, "status": "failed",
                "error": f"下载失败：{exc}"}

    row = {"period": str(period), "symbol": str(symbol), "role": role,
           "kind": pick.get("kind") or cninfo.kind_of(period),
           "title": pick.get("title"), "ann_id": pick.get("ann_id"),
           "url": pick.get("url"), "path": str(target), "bytes": size}
    return {"row": row, "status": "downloaded", "path": str(target), "bytes": size}


def ensure_season(hits, period: str, *, root: str | Path, force: bool = False,
                  prior: bool | None = None, pause: float | None = None,
                  say=None) -> dict:
    """一季的批量下载。`hits` 是 `screen.screen()` 出来的行（只要 symbol / name）。

    返回 `{rows, stat, errors}`：`rows` 是**新下载的**索引行（交给 `store.save_reports`），
    `stat` 是 `{cached/downloaded/absent/failed}` 计数，`errors` 是 `[(symbol, 原因)]`
    （只留前 40 条，够人看出是哪一类问题）。
    """
    rows: list[dict] = []
    stat = {"cached": 0, "downloaded": 0, "absent": 0, "failed": 0}
    errors: list[tuple[str, str]] = []
    gap = config.PDF_PAUSE if pause is None else pause
    jobs = [(r["symbol"], r.get("name") or "") for r in hits]
    plans = plan(period, prior=prior)
    total = len(jobs) * len(plans)
    done = 0

    for symbol, name in jobs:
        for role, want_period in plans:
            done += 1
            if say and (done == 1 or done % 40 == 0 or done == total):
                say(f"    ▸ 财报 {done}/{total}（{symbol} {role}）")
            got = ensure(symbol, name, want_period, role, root=root, force=force)
            stat[got["status"]] = stat.get(got["status"], 0) + 1
            if got["status"] == "downloaded":
                rows.append(got["row"])
            elif got["status"] in ("absent", "failed"):
                errors.append((f"{symbol}/{role}",
                               got.get("error") or got["status"]))
            if got["status"] == "downloaded" and gap:
                time.sleep(gap)

    return {"rows": rows, "stat": stat, "errors": errors[:40], "n_errors": len(errors)}
