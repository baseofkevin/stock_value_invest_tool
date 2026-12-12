"""备用财报源：东方财富 F10「主要财务指标」。**只服务筛选，不进 `shared.db`。**

## 为什么要有它

`data_finance`（腾讯自选股）是本模块**唯一的必需上游**，而它的配额小得离谱：
2026-12-12 实测 1 秒/次连发，第 8 次请求就回
`查询财报异常：error_type=2 suggest=2 msg=服务限频`；配额将尽时它还不报错，只
**少回几只**（10 只回 8 只、2 只）。那天两轮实跑都在 2~5 分钟内被限频挡停，
全市场 4908 只只填上 32 / 74 只。没有第二条腿时，"限频"就等于"这一季的名单只能
覆盖库里已有的那 1800 只"。

## 为什么不写进 `shared.db`（这是最要紧的一条）

东财这份数据只有**筛选要的那两个单季同比**，没有完整三表。而 `finance` 表的
`raw_json` 是"一期一行、三表并排"——把只有 `income` 两个字段的 raw_json 写进去，
`api._write_finance` 会用它覆盖原有的 `balance` / `cashflow`，于是：

* `/review` 的 `cut_q`（单季扣非，取自 `cashflow.NPDeductNonRecurringPL_Q`）变成 None；
* `cut_ttm` 跟着变 None，`/cycle` 与质量页的样本数凭空少一截；
* 而**页面照出、不报错**——`stmt.missing()` 只看键在不在，不看键里有没有东西。

所以：备份源的数据**只进 `results.db` 的 `growth_backup`**，与 `growth_result`
同库同生命周期（丢了重跑就有）。`shared.db` 一个字节都不碰，这是本包从
2026-12-12 起就定下的边界（见 `config.py` 模块头）。

## 口径：哪两个数是上游给的，哪个是我们算的

| 列 | 来源 | 说明 |
|---|---|---|
| `rev_yoy_q` | `DJD_TOI_YOY` | **上游算好的单季同比**，与 westock 的 `OperatingRevenueGrowRate_Q` 同一个意思 |
| `cut_yoy_q` | `DJD_DEDUCTDPNP_YOY` | **上游算好的单季扣非同比**，对应 `NPParentCompanyCutYOY_Q` |
| `rev_cum` / `cut_cum` | `OPERATE_INCOME_PK` / `KCFJCXSYJLR` | 累计值原样 |
| `rev_q` / `cut_q` | 相邻两期累计相减 | **派生**，缺上期就是 None（不猜） |
| `cut_ttm` | 最近四季单季之和 | **派生**，缺一期就是 None |

判命中的两条线（`screen.judge`）用的全是**上游原值**，一分钱派生都没有；
派生的三个只进页面展示。这是有意分开的：万一东财改了差分的边界，
名单不会跟着错。

## 一个必须说清的口径差

`DJD_TOI_YOY` 是「**营业总收入**单季同比」，westock 的 `OperatingRevenue_Q` 系列是
「**营业收入**单季同比」。两者在实业公司上通常差 0~2 个百分点（营业收入不含
利息收入/已赚保费等），本期实测贵州茅台 `DJD_TOI_YOY=3.00` vs 累计营业收入同比
`1.96`。所以：**备份源判出来的名单与 westock 判出来的可能差几只**，
`growth_result` 里用哪个源判的要看 `cli` 打印的那行统计。不把两者混成"同一个数"，
是这条路径唯一诚实的做法。

## 批量与配额（2026-12-12 实测）

* `filter=(SECUCODE in (...))`：**8 只稳定，10 只起回 `服务器繁忙`**（软限频，
  换 1.5 秒间隔也一样）。所以 `BACKUP_BATCH = 8`，别为省请求数往上调。
* 批间 1.6 秒稳定；单批 0.2~0.5 秒。按 4908 只算 ≈ 614 次请求 ≈ 16 分钟。
* `columns=` 一定要裁到用得上的那几列：`ALL` 是 165 个字段、每行 4 KB，
  裁完 10 列后整批 5 KB（差 80 倍）。
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

log = logging.getLogger("stock_super_growth.backup")

__all__ = ["fetch", "secucode", "parse", "flat", "cover", "SOURCE_NAME",
           "REFERENCES"]

SOURCE_NAME = "eastmoney_derived"
"""写进 `growth_backup.src` 的标识。**不叫 `eastmoney`**：同一张表里若混进真的
东财三表数据，这个标记就得能区分"只够筛选"与"完整三表"。"""

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT_NAME = "RPT_F10_FINANCE_MAINFINADATA"

COLUMNS = ("SECUCODE,REPORT_DATE,REPORT_TYPE,DJD_TOI_YOY,DJD_DEDUCTDPNP_YOY,"
           "TOTALOPERATEREVE,OPERATE_INCOME_PK,KCFJCXSYJLR,PARENTNETPROFIT")

UA = "Mozilla/5.0 (stock_super_growth/0.1)"

#: 上游"忙"的几种说法。都是瞬态：缓一下重发就好，**不是**这只票没数据。
_BUSY_MARKERS = ("服务器繁忙", "繁忙", "rate limit", "too many requests")

REFERENCES = {
    "rev_yoy_q": "DJD_TOI_YOY（单季营业总收入同比，上游原值）",
    "cut_yoy_q": "DJD_DEDUCTDPNP_YOY（单季扣非净利润同比，上游原值）",
    "rev_cum":   "OPERATE_INCOME_PK（累计营业收入，元）",
    "cut_cum":   "KCFJCXSYJLR（累计扣非归母净利润，元）",
}
"""字段出处。给人查账用：页面上一列数字说不清是哪个口径时，先看这张表。"""

_SUFFIX = {"SH": "sh", "SZ": "sz", "BJ": "bj"}


def secucode(symbol: str) -> str | None:
    """`sh600519` → `600519.SH`；认不出来返回 None（不猜，猜错等于问错票）。"""
    s = str(symbol or "").strip().lower()
    if len(s) != 8 or s[:2] not in ("sh", "sz", "bj") or not s[2:].isdigit():
        return None
    return f"{s[2:]}.{s[:2].upper()}"


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _period(v) -> str | None:
    """`"2026-09-30 00:00:00"` → `"2026-09-30"`；不是季末就丢掉。"""
    day = str(v or "")[:10]
    if len(day) != 10 or day[4] != "-":
        return None
    return day if day[5:10] in ("03-31", "06-30", "09-30", "12-31") else None


def _prev_quarter(period: str) -> str:
    """上一个报告期（**序列上的上一位**，一季报的上一位是去年年报）。

    别拿它判断"要不要做差分"：差分在**一季报**那里要停（一季报的累计就是单季，
    减去年年报等于把去年的全年当成去年四季度）。这两件事不一样，2026-12-12
    第一版就是混成了一个函数（一季报返回 None），于是 TTM 永远算不出来——
    因为往回走到 03-31 就断了，四季窗口永远凑不满。
    """
    y, md = int(period[:4]), period[5:10]
    if md == "03-31":
        return f"{y - 1}-12-31"
    if md == "06-30":
        return f"{y}-03-31"
    if md == "09-30":
        return f"{y}-06-30"
    return f"{y}-09-30"


def _single(per: dict[str, dict], period: str, field: str) -> float | None:
    """某期的单季值（= 本期累计 − 上期累计；**一季报本身就是单季**）。

    全模块**只有这一处**做这个减法：`parse()` 用它填 `rev_q`/`cut_q`，
    `_cut_ttm()` 用它拼四季。两处各写一遍的话，页面上的"单季"和"TTM"早晚会对不上，
    而且只在"某一期缺报"时才现形——最难查的那种。

    缺上期 → None，**不拿去年同期顶替**：那是同比的分母，不是减法的减数。
    """
    raw = per.get(period) or {}
    cum = _num(raw.get(field))
    if period[5:10] == "03-31":           # 一季报：累计即单季，不做减法
        return cum
    prev_cum = _num((per.get(_prev_quarter(period)) or {}).get(field))
    if cum is None or prev_cum is None:
        return None
    return cum - prev_cum


def parse(rows, *, periods: int = config.PERIODS,
          until: str | None = None) -> dict[str, dict[str, dict]]:
    """东财原始行 → `{symbol: {period: fin}}`。**纯函数，不联网**，好测。

    `until` 给了就只留 ≤ 它的报告期（判 `2026-09-30` 这一季时，
    库里混进 `2026-12-31` 的预告不该被当成"上期"）。

    单季金额一律"相邻两期累计相减"，缺上期/上期不在同一套数据里就是 None——
    **不拿"上一年的同期"顶替**（那是同比的分母，不是减法的减数）。
    """
    by_code: dict[str, dict[str, dict]] = {}
    for raw in rows or []:
        code = str(raw.get("SECUCODE") or "").strip().upper()
        if not code or "." not in code:
            continue
        num, suf = code.split(".", 1)
        sym = f"{_SUFFIX.get(suf, suf.lower())}{num}"
        period = _period(raw.get("REPORT_DATE"))
        if not period:
            continue
        if until and period > until:
            continue
        by_code.setdefault(sym, {})[period] = raw

    out: dict[str, dict[str, dict]] = {}
    for sym, per in by_code.items():
        keep = sorted(per, reverse=True)[:max(1, int(periods))]
        out[sym] = {}
        for period in keep:
            raw = per[period]
            out[sym][period] = {
                "period": period,
                "rev_yoy_q": _num(raw.get("DJD_TOI_YOY")),
                "cut_yoy_q": _num(raw.get("DJD_DEDUCTDPNP_YOY")),
                "rev_cum": _num(raw.get("OPERATE_INCOME_PK")),
                "cut_cum": _num(raw.get("KCFJCXSYJLR")),
                "rev_q": _single(per, period, "OPERATE_INCOME_PK"),
                "cut_q": _single(per, period, "KCFJCXSYJLR"),
                "cut_ttm": _cut_ttm(per, period, keep),
                "src": SOURCE_NAME,
            }
    return out


def _q(per: dict[str, dict], period: str) -> float | None:
    """单季扣非。`_single` 的具名包装，只给 `_cut_ttm` 读起来顺一点。"""
    return _single(per, period, "KCFJCXSYJLR")


def _cut_ttm(per: dict[str, dict], period: str, keep: list[str]) -> float | None:
    """最近四季单季扣非之和；四季不齐就是 None（**不乘 4、不用累计顶替**）。

    只在 `keep` 里找（那是本次真取回来的期数）——拿库里别的期凑，会让
    同一列在不同次运行里含义不同，页面上的"TTM"就不再是同一个东西。
    """
    window, cur = [], period
    while cur and len(window) < 4:
        if cur not in keep:
            return None
        window.append(cur)
        cur = _prev_quarter(cur)
    if len(window) < 4:
        return None
    qs = [_q(per, p) for p in window]
    return sum(qs) if all(x is not None for x in qs) else None


# ---------------------------------------------------------------- 取数

def _get(codes: list[str], page: int, timeout: float) -> tuple[dict | None, str]:
    """一次 `in` 查询。返回 `(json or None, 失败原话)`。

    **不复用连接**：东财这个接口是短查询，Keep-Alive 的收益不如"每次都是干净连接"
    省心（复用到半死的连接时会拿到 `RemoteDisconnected`，重试还得自己判）。
    """
    flt = "(SECUCODE in (" + ",".join(f'"{c}"' for c in codes) + "))"
    qs = urllib.parse.urlencode({
        "reportName": REPORT_NAME,
        "columns": COLUMNS,
        "filter": flt,
        "pageSize": str(page),
        "pageNumber": "1",
        "sortColumns": "REPORT_DATE",
        "sortTypes": "-1",
        "source": "HSF10",
        "client": "PC",
    })
    req = urllib.request.Request(f"{URL}?{qs}", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, f"连不上：{exc}"
    if not payload.get("success"):
        return None, str(payload.get("message") or payload)[:120]
    return payload, ""


def _is_busy(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _BUSY_MARKERS)


def fetch(symbols, *, periods: int = config.PERIODS, until: str | None = None,
          batch: int | None = None, pace: float | None = None,
          tries: int | None = None, on_batch=None,
          sleep=time.sleep) -> tuple[dict[str, dict[str, dict]], dict]:
    """`(数据, 统计)`。数据形状同 `parse()`，统计给 CLI 打一行。

    **一批失败不抛**：这只票这次没拿到就进 `failed`，由调用方按「未核实」处理。
    跟数据层 `ensure_bulk` 的契约一致——全市场扫描不该被单只票拦停。

    **批量大小会自己缩（2026-12-12 实测后加的）**：东财的 `服务器繁忙` 不只是"这一批
    太大"，而是"这个窗口的配额快用完了"——实测同一分钟里 4 只回 32 行、8 只就繁忙。
    所以从 `batch` 起步，**忙就减半重试同一批**（8→4→2→1），成功后每次 +1 慢慢回升。
    不在"忙"上死磕固定 8 只：那会把 614 次请求变成 614 × 3 次重试，全烧在拒绝上。

    `sleep` 可注入：测试里传个空函数就不必真等 16 分钟。
    """
    batch = int(batch or config.BACKUP_BATCH)
    pace = config.BACKUP_PACE_S if pace is None else pace
    tries = int(tries or config.BACKUP_TRIES)

    pairs = [(s, secucode(s)) for s in (symbols or [])]
    wanted = [(s, c) for s, c in pairs if c]
    stat = {"ok": 0, "failed": len(pairs) - len(wanted), "requests": 0,
            "busy": 0, "shrink": 0, "size": batch}
    if not wanted:
        return {}, stat

    size = max(1, min(batch, len(wanted)))
    data: dict[str, dict[str, dict]] = {}
    at = 0
    while at < len(wanted):
        chunk = wanted[at:at + size]
        rows, err, busy = _ask([c for _, c in chunk], periods, pace, tries, sleep,
                               stat, retry_same=(size == 1))
        # 忙 + 还能缩 → 不前进，用更小的批把这一批再问一次（同一批票，不丢）
        if busy and size > 1:
            size = max(1, size // 2)
            stat["shrink"] += 1
            log.info("东财忙，批量降到 %d 只再试（第 %d 只起）", size, at + 1)
            continue

        parsed = parse(rows, periods=periods, until=until)
        for sym, _ in chunk:
            if parsed.get(sym):
                data[sym] = parsed[sym]
                stat["ok"] += 1
            else:
                stat["failed"] += 1
        if err and not rows:
            log.warning("东财备份：这一批 %d 只没取到（%s）", len(chunk), err)
        at += len(chunk)
        # 成功一次就慢慢长回去：一次抖动不该让后面 600 批都按 1 只跑。
        # 上限取 `len(wanted)`：2 只的请求不该把下一批"计划"成 3 只（只是统计，
        # 但显示成 3 会让人以为接口吃下了 3 只）。
        size = min(batch, len(wanted), size + 1) if not busy else size
        stat["size"] = size
        if on_batch is not None:
            on_batch(at, len(wanted), stat["ok"], stat["failed"])
        if pace and at < len(wanted):
            sleep(pace)
    return data, stat


def _ask(codes: list[str], periods: int, pace: float, tries: int, sleep,
         stat: dict, *, retry_same: bool = True) -> tuple[list[dict], str, bool]:
    """问一批，返回 `(原始行, 最后一句错话, 是不是"忙")`。

    **`retry_same=False` 时，第一次"忙"就返回、不重发**（2026-12-12 实测的取舍）：
    东财的繁忙是配额窗口级的，同一批原地重发三次多半还是三次拒绝（实测 8 只连拒，
    而缩到 4 只立刻回 32 行）。所以"缩批"比"重发"有效——调用方拿到 `busy=True`
    会减半再来，那一批票一只都不丢。

    只有缩到 1 只（没法再缩）时才按 `tries` 退避重发：这时"忙"可能只是瞬时抖动，
    而缩无可缩，重发是唯一能做的。
    """
    err = ""
    busy = False
    attempts = max(1, tries) if retry_same else 1
    for attempt in range(attempts):
        page = max(20, len(codes) * (periods + 2))
        payload, err = _get(codes, page, timeout=30)
        stat["requests"] += 1
        if payload is not None:
            return ((payload.get("result") or {}).get("data") or []), "", False
        busy = _is_busy(err)
        if not busy:
            return [], err, False              # 参数错/接口变了：重发也没用
        stat["busy"] += 1
        if attempt + 1 < attempts:
            sleep(max(1.0, pace) * (attempt + 1) * 3)
    return [], err, busy


def flat(data, period: str) -> dict[str, dict]:
    """`{symbol: {period: fin}}` → `{symbol: fin}`，只取这一期。

    页面/判定要的从来只是"这一季"，把六期一起传下去会让调用方每处都写一遍
    `per.get(period)`，漏一处就变成"取到了但判不了"。
    """
    out: dict[str, dict] = {}
    for sym, per in (data or {}).items():
        row = (per or {}).get(period)
        if row:
            out[sym] = dict(row)
    return out


def cover(fins: dict[str, dict], rows: dict[str, dict]) -> tuple[dict[str, dict], list[str]]:
    """把备份的行并进 `fins`（`fins` 已有的不覆盖）。返回 `(合并结果, 靠备份补上的票)`。

    为什么 `fins` 优先：库里那份是完整三表（含 `cut_q`/`cut_ttm`），备份只有筛选
    要的两个同比——同一个数字有两个出处时，取信息更全的那个，页面上才不会一半空白。
    """
    out = dict(fins or {})
    filled: list[str] = []
    for sym, row in (rows or {}).items():
        if sym not in out:
            out[sym] = dict(row)
            filled.append(sym)
    return out, filled
