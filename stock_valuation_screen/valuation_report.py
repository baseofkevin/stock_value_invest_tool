#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""估值与机构预期 CLI。

2026-12-07 从 `stock_quality_screen` 拆出：质量工具只算 Q 与风险，
本工具只算 V、历史分位、机构预期与「质量 × 估值」的买卖结论。

单股票：
    python3 valuation_report.py --stock-code 600519
    python3 valuation_report.py --stock-code 600519 --bundle tests/fixtures/mini_bundle.json

批量：
    python3 valuation_report.py --from-select 2026-11-13
    python3 valuation_report.py --csv 我的持仓.csv

Q 分从质量结果库（`quality_result`）读取，本工具不重算质量。**结果只写
results.db 的 `valuation_result` 表**，看结果用 `./run.py runweb` 的「估值」页或
`/stock/<代码>?focus=valuation`。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from screen.batch import CsvError, read_csv_table  # noqa: E402
from screen.compute import build_report_data  # noqa: E402
from screen.detail import build_detail  # noqa: E402
from screen.fetch import (DataError, close_hub, fetch_all, load_bundle,  # noqa: E402
                          normalize_code, set_quiet)
from screen.render import render_html  # noqa: E402
from screen.score import compute_valuation  # noqa: E402
from screen.validate import ScreenError, SkipStock, validate  # noqa: E402
from stock_data_fetch.clock import market_today  # noqa: E402

SKIP_SCORE_TEXT = f"跳过：本地财报不足 {config.MIN_ANNUAL_YEARS} 期"


class ReportResult:
    """一只股票的结果。"""

    __slots__ = ("code", "name", "data", "skipped", "error", "gaps", "payload",
                 "quality_ctx")

    def __init__(self, code: str = "", name: str = "", data: dict | None = None,
                 skipped: bool = False, error: str = "", gaps=None,
                 payload: dict | None = None, quality_ctx: dict | None = None):
        self.code = code
        self.name = name
        self.data = data
        self.skipped = skipped
        self.error = error
        self.gaps = gaps or []
        self.payload = payload or {}
        self.quality_ctx = quality_ctx or {}


# ---------------------------------------------------------------------------
# 质量结果 → 本工具的 Q 上下文
# ---------------------------------------------------------------------------

def _inner_payload(row: dict | None) -> dict:
    """结果库里的 payload 可能套两层：外层是行，内层才是 detail/report_src。"""
    payload = (row or {}).get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    seen = 0
    while isinstance(payload.get("payload"), dict) and seen < 3:
        payload = payload["payload"]
        seen += 1
    return payload


def _quality_ctx(row: dict | None) -> dict:
    """从质量行里取 Q、致命项、风险检查、买入阻断。

    `available=False` 表示这一批没有这只票的质量结果——估值照算，但结论只能
    是「数据不足」。金融股的质量结果是 `not_applicable`，这里同样区分开。
    """
    if not row:
        return {"available": False, "q": None, "q_grade": "", "fatal": [],
                "risks": [], "blockers": [], "q_coverage": None,
                "not_applicable": False}
    payload = _inner_payload(row)
    detail = payload.get("detail") or {}
    q_block = detail.get("q") or {}
    dq = detail.get("data_quality") or {}
    q = row.get("q")
    if q is None:
        q = payload.get("q_score", payload.get("q"))
    q_grade = row.get("q_grade") or payload.get("q_grade") or q_block.get("grade") or ""
    risks = []
    for c in detail.get("risks") or []:
        risks.append({
            "key": c.get("key") or "",
            "name": c.get("name") or "",
            "status": c.get("status") or "",
        })
    fatal = list(detail.get("fatal") or payload.get("fatal") or [])
    not_applicable = bool(q_block.get("not_applicable") or q_grade == "金融股不适用")
    return {
        "available": True,
        "q": q,
        "q_grade": q_grade,
        "fatal": fatal,
        "risks": risks,
        "blockers": list(dq.get("blockers") or []),
        "q_coverage": dq.get("coverage"),
        "not_applicable": not_applicable,
        # 仅给 detail 用，不参与决策
        "quality_data_quality": dq,
    }


def _quality_rows(target_date: str | None) -> dict[str, dict]:
    """`{symbol: quality_row}`：这一批的质量结果；没有就空。"""
    try:
        from stock_data_fetch import results as results_db
        rows = results_db.latest_for("quality", target_date)
    except Exception:                            # noqa: BLE001
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        sym = r.get("symbol") or ""
        if sym:
            out[sym] = r
            out[sym[-6:]] = r
    return out


def _quality_row_for(symbol: str) -> dict | None:
    """单只模式：这只票最近一次质量结果（跨批次找，不限定日期）。"""
    try:
        from stock_data_fetch import results as results_db
        rows = results_db.history("quality", symbol)
    except Exception:                            # noqa: BLE001
        return None
    return rows[-1] if rows else None


# ---------------------------------------------------------------------------
# 一只股票：取数 → 计算 → 校验
# ---------------------------------------------------------------------------

def _generate(stock_code: str, *, bundle: str = "", timeout: float = 90.0,
              name_override: str = "", retries: int = 0,
              retry_wait: float = 60.0,
              quality_ctx: dict | None = None) -> ReportResult:
    if bundle:
        raw = load_bundle(bundle)
    else:
        try:
            raw = fetch_all(stock_code, timeout=timeout, retries=retries,
                            retry_wait=retry_wait)
        finally:
            # 取数完**无论如何**都关掉本线程的 Hub（SQLite 连接是线程私有的）。
            close_hub()
    data = build_report_data(raw["calls"], raw["code"])
    data["data_gaps"] = raw.get("errors") or []
    if quality_ctx is None:
        # 单只模式：现场从结果库找这只票最近一次质量结果。
        qctx = _quality_ctx(_quality_row_for(raw["code"]))
    else:
        # 批量模式：只认这一批（target_date）的质量结果，不拿旧批次凑数。
        qctx = dict(quality_ctx)
    compute_valuation(data, qctx)
    data["quality_ref"] = qctx
    validate(data)

    name = (name_override.strip() or data["meta"].get("name")
            or data["meta"]["code"])
    return ReportResult(code=data["meta"]["code"], name=name, data=data,
                        gaps=raw.get("errors") or [], quality_ctx=qctx)


def _payload(data: dict | None, quality_ctx: dict | None = None) -> dict:
    """从内存里的报告数据取几个能直接查的字段。"""
    if not data:
        return {}
    dec = data.get("decision") or {}
    v = data.get("valuation_score") or {}
    qctx = quality_ctx or data.get("quality_ref") or {}
    fc = data.get("forecast") or {}
    return {
        "reason": dec.get("reason") or "",
        "label": dec.get("label") or "",
        "q": qctx.get("q"),
        "q_grade": qctx.get("q_grade") or "",
        "v": v.get("score"),
        "v_grade": v.get("grade") or "",
        "target_price": fc.get("target_price"),
        "coverage": int(fc.get("coverage") or 0),
        # 看板个股页要的明细（V 分项、估值分位、机构预测、现金底线、基本面底）。
        "detail": build_detail(data, qctx),
        # 原版报告（HTML）压成一段存库，看板 /stock/<code>/report/valuation 原样吐。
        "report_html": _pack_report(data),
        # 实时渲染用的入参：看板每次请求拿它调 render_html() 重画。
        "report_src": _pack_src(data),
    }


def _pack_src(data: dict | None) -> str:
    if not data:
        return ""
    try:
        from stock_data_fetch import results as results_db
        return results_db.pack_json(data)
    except Exception:                          # noqa: BLE001
        return ""


def _pack_report(data: dict) -> str:
    try:
        from stock_data_fetch import results as results_db
        return results_db.pack_html(render_html(data))
    except Exception:                          # noqa: BLE001
        return ""


def _score_line(data: dict) -> str:
    """CLI 摘要里的 V/Q 那一行。"""
    def cell(block):
        score = (block or {}).get("score")
        if isinstance(score, (int, float)):
            return f"{score:.1f} / 100"
        return "不适用" if (block or {}).get("not_applicable") else "—"

    qctx = data.get("quality_ref") or {}
    q_text = (f"{qctx['q']:.1f} / 100" if isinstance(qctx.get("q"), (int, float))
              else ("不适用" if qctx.get("not_applicable") else "—"))
    line = (f"  估值分 V {cell(data.get('valuation_score') or {})}"
            f"   质量分 Q {q_text}（取自质量初筛）")
    v = data.get("valuation_score") or {}
    hist = v.get("historical") or {}
    if v.get("fallback"):
        line += (f"\n  V 口径：{v.get('method_label') or '兜底口径'}"
                 f"（{v.get('fallback_reason') or '机构预期不足'}）")
    elif v.get("score") is None and hist.get("available") and hist.get("score") is not None:
        line += (f"\n  历史分位参考 {hist['score']:.1f} / 100"
                 f"（{hist.get('grade') or '—'}，{hist.get('verdict') or ''}；"
                 f"样本 {hist.get('sample_weeks') or 0} 周）· 只展示，不参与结论")
    return line


# ---------------------------------------------------------------------------
# 名单来源
# ---------------------------------------------------------------------------

_DATE_RE = re.compile(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})")


def _resolve_date(text: str | None) -> str | None:
    if not text:
        return None
    m = _DATE_RE.search(str(text))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def _items_from_results(target_date: str | None) -> list[tuple[str, str]]:
    try:
        from stock_data_fetch import results as results_db
        rows = results_db.symbols_for("select", target_date)
    except Exception:                            # noqa: BLE001
        return []
    return [(r["symbol"], r.get("name") or "") for r in rows if r.get("symbol")]


def _items_from_csv(path: str) -> list[tuple[str, str]]:
    table = read_csv_table(path)
    out = []
    for row in table.rows:
        raw = (row.get(table.code_column) or "").strip()
        if raw:
            out.append((raw, (row.get("名称") or "").strip()))
    return out


def _existing(target_date: str | None) -> dict[str, dict]:
    try:
        from stock_data_fetch import results as results_db
        rows = results_db.latest_for("valuation", target_date)
    except Exception:                            # noqa: BLE001
        return {}
    out = {}
    for r in rows:
        sym = r.get("symbol") or ""
        out[sym] = r
        out[sym[-6:]] = r
    return out


def _reusable(hit: dict) -> bool:
    payload = hit.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            return False
    if not isinstance(payload, dict):
        return False
    inner = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
    return bool(payload.get("report_src") or inner.get("report_src"))


def _row_fields(payload: dict) -> dict:
    if not payload:
        return {}
    return {
        "q": payload.get("q"),
        "q_grade": payload.get("q_grade"),
        "v": payload.get("v"),
        "v_grade": payload.get("v_grade"),
        "conclusion": payload.get("label") or payload.get("conclusion") or "",
        "reason": payload.get("reason") or "",
        "target_price": payload.get("target_price"),
        "coverage": payload.get("coverage"),
    }


def _save_results(results: dict[str, ReportResult], target_date: str | None,
                  kind: str = "batch") -> None:
    try:
        from stock_data_fetch import results as results_db
    except Exception:                            # noqa: BLE001
        return
    rows = []
    for code, result in results.items():
        payload = _payload(result.data, result.quality_ctx) or result.payload
        if not payload:
            continue
        fields = _row_fields(payload)
        if not fields:
            continue
        rows.append({"symbol": code, "name": result.name, **fields,
                     "payload": payload})
    # 主动跳过的（本地财报不足 3 期）单独记 n_skip——它不是失败；
    # 剩下的"有结果但拿不到 payload"才算失败。整批全跳过时也要留台账。
    skipped = sum(1 for r in results.values() if r.skipped)
    if not rows and not skipped:
        return
    results_db.save("valuation", rows,
                    target_date or market_today().isoformat(),
                    argv="stock_valuation_screen", kind=kind,
                    n_fail=max(0, len(results) - len(rows) - skipped),
                    n_skip=skipped)


# ---------------------------------------------------------------------------
# 单股票 / 批量
# ---------------------------------------------------------------------------

def _run_single(args: argparse.Namespace) -> int:
    try:
        result = _generate(args.stock_code, bundle=args.bundle,
                           timeout=args.timeout, name_override=args.name,
                           retries=args.retries, retry_wait=args.retry_wait)
    except SkipStock as exc:
        print(f"跳过  {args.stock_code}：{exc}")
        return 0
    except (DataError, ScreenError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"未预期错误：{exc}", file=sys.stderr)
        return 3

    _save_results({result.code: result}, None, kind="single")

    if not args.quiet:
        data = result.data or {}
        dec = data.get("decision") or {}
        print(f"已写入结果库  {result.code} {result.name}")
        print(_score_line(data))
        print(f"  结论    {dec.get('label') or '—'}：{dec.get('reason') or ''}")
    return 0


def _run_batch(args: argparse.Namespace) -> int:
    if args.name:
        print("错误：批量模式不能用 --name（每只股票用自身公司名）", file=sys.stderr)
        return 2
    if args.workers < 1:
        print("错误：--workers 必须大于等于 1", file=sys.stderr)
        return 2

    if args.from_select is not None:
        target_date = _resolve_date(args.from_select)
        items = _items_from_results(target_date)
        source = f"结果库 选股 {target_date or '最近一次'}"
        save_kind = "batch"
    else:
        target_date = market_today().isoformat()
        try:
            items = _items_from_csv(args.csv_input)
        except CsvError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2
        source = os.path.basename(args.csv_input)
        save_kind = "csv"
    if not items:
        print("错误：名单是空的，没有可算的股票", file=sys.stderr)
        return 2

    codes: list[str] = []
    names: dict[str, str] = {}
    row_count = 0
    invalid = 0
    for raw, name in items:
        row_count += 1
        try:
            code = normalize_code(raw)
        except ValueError as exc:
            print(f"  跳过 {raw}：{exc}", file=sys.stderr)
            invalid += 1
            continue
        names.setdefault(code, name)
        if code not in codes:
            codes.append(code)

    quality_rows = _quality_rows(target_date)
    existing = {} if args.force else _existing(target_date)
    reused: dict[str, dict] = {}
    pending: list[str] = []
    for code in codes:
        hit = existing.get(code) or existing.get(code[-6:])
        if hit and _reusable(hit):
            reused[code] = hit
        else:
            pending.append(code)

    if not args.quiet:
        if args.force:
            print("--force：忽略库里已有结论，全部重算")
        tail = f"，库里已有 {len(reused)} 只" if reused else ""
        print(f"待算 {len(pending)} 只{tail}")

    results: dict[str, ReportResult] = {}
    for code, hit in reused.items():
        try:
            payload = json.loads(hit.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        results[code] = ReportResult(code=code, payload=payload,
                                     name=hit.get("name") or names.get(code, ""),
                                     quality_ctx=_quality_ctx(quality_rows.get(code)
                                                              or quality_rows.get(code[-6:])))

    if pending:
        pool = ThreadPoolExecutor(max_workers=args.workers)
        futures = {pool.submit(
            _generate, code, timeout=args.timeout,
            name_override=names.get(code, ""),
            retries=args.retries, retry_wait=args.retry_wait,
            quality_ctx=_quality_ctx(quality_rows.get(code)
                                     or quality_rows.get(code[-6:]))): code
            for code in pending}
        total = len(futures)
        try:
            for done, future in enumerate(as_completed(futures), 1):
                code = futures[future]
                try:
                    result = future.result()
                except SkipStock as exc:
                    result = ReportResult(code=code, skipped=True)
                    if not args.quiet:
                        print(f"[{done:>3}/{total}] {code}  跳过：{exc}", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001
                    result = ReportResult(code=code, error=str(exc))
                    print(f"[{done:>3}/{total}] {code} 生成失败：{exc}", file=sys.stderr)
                results[code] = result
                if not args.quiet and result.data:
                    label = (result.data.get("decision") or {}).get("label") or ""
                    print(f"[{done:>3}/{total}] {result.name} {code}  {label}")
        except KeyboardInterrupt:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            _save_results(results, target_date, kind=save_kind)
            print("\n已中断：已完成的结果已写入 results.db；"
                  "重新运行会跳过库里已有的票。", file=sys.stderr)
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(130)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    _save_results(results, target_date, kind=save_kind)

    ok = sum(1 for r in results.values() if r.data or r.payload)
    skipped = sum(1 for r in results.values() if r.skipped)
    failed = max(0, row_count - ok - skipped)
    if not args.quiet:
        print(f"\n批量完成：成功 {ok} 只（复用 {len(reused)} 只），跳过 {skipped} 只，"
              f"失败 {failed + invalid} 只，共 {row_count} 行")
        no_v = sum(1 for r in results.values()
                   if _row_fields(_payload(r.data, r.quality_ctx) or r.payload or {}).get("v")
                   is None)
        if no_v:
            print(f"  V 分留空 {no_v} 只（没有机构覆盖或缺少预测；估值位置照常展示）")
        no_q = sum(1 for r in results.values()
                   if not (r.quality_ctx or {}).get("available"))
        if no_q:
            print(f"  没有质量结果 {no_q} 只（结论按「数据不足」处理；先跑质量初筛）")
        print(f"  名单    {source}")
        print("  结果    results.db（./run.py runweb 查看）")
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------------------
# 参数
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="估值与机构预期：V 分 + 历史分位 + 机构预期，结果写入 results.db"
    )
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--stock-code", help="股票代码，如 600519 / sh600519 / 600519.SH")
    source.add_argument(
        "--csv", "--csv-input", dest="csv_input", metavar="CSV",
        help="批量模式：读该 CSV 的代码列（代码 / 股票代码 / 证券代码 / code）。"
             "输入只读，不会被改动，也不会产出新的 CSV。",
    )
    source.add_argument("--from-select", metavar="日期", nargs="?", const="", default=None,
                        help="批量模式：直接用结果库里这一天的选股名单（省略日期=最近一次）")
    p.add_argument("--name", default="", help="覆盖公司名（仅单股票模式）")
    p.add_argument("--bundle", default="", help="离线采集包路径（旧 raw JSON），不发网络请求")
    p.add_argument("--timeout", type=float, default=90.0, help="单次取数超时秒数，默认 90")
    p.add_argument("--workers", type=int, default=4, help="批量并发线程数，默认 4")
    p.add_argument("--retries", type=int, default=2,
                   help="取数失败后的重试次数（限频 / 非 JSON / 超时），默认 2")
    p.add_argument("--retry-wait", type=float, default=60.0,
                   help="重试前等待秒数，默认 60")
    p.add_argument("--force", action="store_true",
                   help="批量模式忽略库里已有结论，全部重算")
    p.add_argument("--quiet", action="store_true", help="只输出错误")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.retries < 0:
        print("错误：--retries 不能小于 0", file=sys.stderr)
        return 2
    if args.retry_wait < 0:
        print("错误：--retry-wait 不能小于 0", file=sys.stderr)
        return 2
    set_quiet(args.quiet)
    try:
        if args.csv_input or args.from_select is not None:
            return _run_batch(args)
        return _run_single(args)
    except KeyboardInterrupt:
        print("\n已中断。重新运行同一条命令即可从库里已有的结论继续。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
