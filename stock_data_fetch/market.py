"""市场级取数：指数 / 宏观 / 全市场横截面。**数据层里唯一不按"个股"取数的模块。**

## 为什么放在数据层

分层原则的第一条是「**互联网上的数据只从 `stock_data_fetch` 取**」。2026-12-04 之前
这条原则有两个例外：`stock_market_trend` 和 `stock_extreme_point` 各自带一份 `urllib`
代码（共 578 行），各自写 UA、超时、重试、Referer，而且**同一家上游写了两遍**
（东财 `push2his` 的 `kline` 接口，一个取周K、一个取指数单日收盘）。
东财改了 `f61` 的口径、或者开始掐连接，要改两个地方，还很容易只改一处——
实际发生过：`RemoteDisconnected` 只在其中一个包里接住了，另一个包直接把它抛给用户。

现在 HTTP 层只有这一份，两个包各剩「落到哪张表」（`store.py` / `store_raw.py`）。

## 但它们仍然不 import hub / router / coverage / throttle

这是**故意**的，不是没来得及接：

* 它们的数据**不进个股的覆盖口径**。「某一天的全市场横截面」和「一只票的某段区间」
  是两种形状，`coverage` 表的 `fp` 指纹、洞的判定、`verdict` 全部按后者设计；
  硬塞进去只会得到一张对不上的覆盖表。
* 它们的请求量小到不需要节流：横截面一天 6 个请求，大势一周 6 个。
  `throttle` 的令牌桶是为「几百批 × 几千行」设计的，给它 6 个请求等于纯开销。
* 它们不该被 `schema` 版本闸卡住。数据层升 schema 要删库重建，而这两个包的数据
  是「一天一份」的横截面，删了就补不回来（横截面是当期快照，历史不重发）。

所以这里只提供 `fetch_*` 函数：**取回行，不写库**。写库留在各自包里。

## 六个上游

| 函数 | 上游 | 给谁用 |
|---|---|---|
| `index_week` / `index_day` | 东财 `push2his`（klt=102 / 101） | 大势的周K判定、看板日线视图 |
| `index_snapshot` | 东财 `push2his`（klt=101，单日） | 冷热极点的沪深300 那一行 |
| `index_perf` | 中证 `index-perf` | 大势的滚动 PE（ERP 的分子） |
| `bond10y` | 东财 `RPTA_WEB_TREASURYYIELD` | ERP 的分母 |
| `below_na` | 乐咕破净统计 | 情绪那一路 |
| `market_temperature` | 有知有行 `/data/market` 页面 | `/trend` 叠加的全市场温度（只画，不判定） |
| `market_snapshot` / `market_one` | 东财 `RPT_VALUEANALYSIS_DET` | 冷热极点的全市场横截面 |

## 五个必须知道的边界

1. **中证滞后一到两个交易日**（2026-11-20 实测：东财已有 11-20 收盘，中证最新 11-19）。
   所以结果行里的 `data_asof` 取「最旧的那一路」，页面照实标「数据截至」。
2. **乐咕 2027-01-01 换了接口**：旧的 `below-net-asset-statistics-data` 已 404，
   新接口是 `/api/stock-data/below-net-asset-statistics`。token 不再是页面上的固定值，
   而是**当天日期的 MD5**（`YYYY-MM-DD`，市场时区）；并且要先 GET 一次页面拿到
   `acw_tc` / `JSESSIONID` 会话 cookie，直接打接口会 401，UA 不对会 403。
   这一路失败不影响趋势和估值，降级在调用方（`stock_market_trend.__main__`）。
3. **东财周K的「当周」是实时更新的**。周五盘后跑拿到完整一周，盘中跑只有半周，
   所以大势这个包只该在盘后跑（`run.py all` 本来就是盘后）。
4. **横截面当天要等收盘后才有**。盘中查「今天」返回 `9201 返回数据为空`，
   非交易日同样为空——都不是接口坏了，`market_snapshot` 返回空列表，
   由调用方决定报错还是换一天。**别把它当成 `SourceError`**，那样有人会去改
   `reportName`，改完仍然为空。
5. **全市场温度抓的是页面，不是它的 API**。有知有行的 `robots.txt` 对 `/data/`
   是 `Allow: /`、对 `/api/` 是 `Disallow`，所以 `market_temperature` 解析的是
   `/data/market` 服务端渲染进 `data-history` 属性的 JSON，不碰接口。站点声明
   没有公开开发者 API，引用要标注「有知有行」+ 原 URL。页面改版时这个属性会
   消失 → 抛 `SourceError`，调用方降级成「图上沿用旧数据」，不阻断 `run.py all`。
"""

from __future__ import annotations

from .clock import market_today

import datetime as dt
import hashlib
import html
import http.client
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

# ---- 可调数值（其余常量是上游契约，不是参数）--------------------------------

TIMEOUT = 20.0
"""单次 HTTP 超时（秒）。这几个源都很快，20 秒没回来说明网络有问题。"""

PERF_TIMEOUT = 90.0
"""中证 `index-perf` 单独放宽：一次回 970KB，20 秒不够（实测偶发 30s+）。"""

RETRY = 3
"""单个源最多试几次。

原来只有 2 次、且两次之间**零等待**，实测代价很直接：东财 `push2his` 偶发
`RemoteDisconnected`（连接被掐、不是 4xx），第二次立刻重发往往撞在同一秒的同一个
限流窗口上，于是整路降级成"沿用上次数据"——而真实原因只是掐了一次连接。
现在 3 次 + `RETRY_WAIT` 退避，把"偶发"和"真坏了"分开。

**不要因为它像 `router` 的"冷却重试"就把次数加大**：那边一周 5000 只票、有配额桶与
自适应等待；这边一周只有 5 个请求，多试两次的收益已经到头，再大只会让一条 403 的
源白等（4xx 不重试，见 `_get_json`）。
"""

RETRY_WAIT = (0.8, 2.0)
"""两次重试之间等多久（秒）。第 n 次失败后等 `RETRY_WAIT[min(n, len-1)]`。"""

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
"""上游都看 UA。**必须是像样的浏览器 UA**，两个坑都踩过（2026-12-04 实测）：

- 默认的 `Python-urllib/3.13` 在乐咕上直接 403；
- 原先那个自造的 `Mozilla/5.0 (stock_data_fetch.market)` **现在也 403** ——
  乐咕只认 `Mozilla/5.0 (…) AppleWebKit/… Chrome/…` 这种完整形态。
  同一个 URL 换成下面这串就是 200（409,921 字节，2005 至今全历史），token 完全有效。

也就是说 `python -m stock_market_trend` 每周报的「全A破净率 抓取失败（HTTP 403）」
从来不是令牌过期，是 UA 被当成机器人。改 UA 前先照这个顺序排除，别去动 token。
"""

BOND_START = "2015-01-01"
"""10Y 国债只取近十年——ERP 的分位窗口就是 10 年，更早的用不上。"""

PERF_START = "2015-01-01"
"""中证日频 PE 的默认起点。与国债同一个起点，ERP = 1/PE − 国债，两边窗口必须对齐。"""

WEEK_LIMIT = 600
"""沪深300 周K 默认取多少根：约 11 年。"""

DAY_LIMIT = 3000
"""日K 默认取多少根：约 12 年（一年约 243 个交易日）。

和周K 的 600 根对齐还不够——周K 是 11 年，日K 同区间要 2700 根左右，
给 3000 是留余量，让两个序列的左端落在同一个年份上。
"""


class SourceError(RuntimeError):
    """上游不可用（接口改名、网络断、返回不是 JSON）。**与「这一天没数据」分开。**

    继承 `RuntimeError` 是为了历史兼容：迁过来之前大势那边抛的就是 `RuntimeError`，
    调用方的 `except Exception` 不用改。`status` 只在 HTTP 层填，用来区分
    「问错了」（4xx，重试无用）和「上游抽风」（5xx / 断连，值得再试一次）。
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- HTTP

def _get_text(url: str, *, referer: str = "", timeout: float = TIMEOUT,
              cookie_jar: http.cookiejar.CookieJar | None = None) -> str:
    """GET 回原文。测试里换掉这个函数（或给 `get=` 注入），不必真的联网。

    **必须接住 `RemoteDisconnected`**：连续请求后东财会直接掐连接（不是返回 4xx，
    而是 `http.client.RemoteDisconnected`，它是 `OSError` 的子类，`URLError` 接不住）。
    漏接就会以一个「看不懂的异常」穿过 CLI 直达用户。
    """
    headers = {"User-Agent": UA, "Accept": "application/json,*/*",
               "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    try:
        if cookie_jar is None:
            open_fn = urllib.request.urlopen
        else:
            open_fn = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(cookie_jar)).open
        with open_fn(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise SourceError(f"上游 HTTP {e.code}：{url[:80]}…", status=e.code) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise SourceError(f"上游连接中断：{e}") from e


def _get_json(url: str, params: dict | None = None, *, referer: str = "",
              timeout: float = TIMEOUT, retry: int = RETRY,
              cookie_jar: http.cookiejar.CookieJar | None = None):
    """带 UA + 退避重试的 GET，返回解析后的 JSON（可能是 dict，也可能是数组）。

    重试只针对网络层异常，**不针对 4xx**——4xx 是「问错了」，重试一次只会得到同一个
    4xx，白白多等一个超时。**403 是例外中的例外**：乐咕的 403 曾经是 UA 被判成机器人
    （见 `UA`），换成浏览器 UA 就好了，所以它压根不该走到重试这一步。

    两次尝试之间**必须等**（`RETRY_WAIT`）。零等待的重试对"连接被掐"几乎无用：
    上游限的是单位时间内的请求，立刻重发往往撞在同一个窗口里。
    """
    qs = urllib.parse.urlencode(params or {})
    full = f"{url}?{qs}" if qs else url
    last: Exception | None = None
    for attempt in range(max(1, retry)):
        try:
            return json.loads(_get_text(full, referer=referer, timeout=timeout,
                                        cookie_jar=cookie_jar))
        except SourceError as e:
            if e.status is not None and 400 <= e.status < 500:
                raise
            last = e
        except ValueError as e:          # 不是 JSON：上游改了返回格式
            last = e
        if attempt + 1 >= max(1, retry):
            break
        pause = RETRY_WAIT[min(attempt, len(RETRY_WAIT) - 1)]
        time.sleep(pause)
    raise SourceError(f"请求失败（试了 {max(1, retry)} 次）：{full[:80]}…（{last}）")


# ---------------------------------------------------------------- 解析

def _num(v) -> float | None:
    """上游的数值可能是字符串、`'-'`、`None`。一律退化成 None，**不猜、不填 0**。

    填 0 的两个后果都很严重：亏损股的 PE 会变成 0（被当成「极度便宜」），
    缺失的收盘价会变成 0（涨跌幅算成 -100%）。
    """
    if v in (None, "", "-", "--"):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _date(v) -> str | None:
    """`"2018-01-02 00:00:00"` / `20260626` / `"2026-11-19"` → `"2018-01-02"`。"""
    if v is None:
        return None
    s = str(v).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return None


# 两个包历史上各有一份同名工具，保留别名，迁过来时调用点一个字都不用改。
_f = _num
_d8 = _date


# ---------------------------------------------------------------- 1. 沪深300 K 线

KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
KLINE_REFERER = "https://quote.eastmoney.com/"
KLINE_FIELDS = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
"""列序：日期,开,收,高,低,成交量,成交额,振幅,涨跌幅,涨跌额,换手率。

`f61` 是**换手率**，这是选东财而不是中证的全部理由：中证官方不给换手率，
而大势里「地量」那条只能靠换手率判断（成交额会被点位高低带偏）。
"""

INDEX_SECID = "1.000300"
"""东财的 `secid`：`1.` 是沪市，`0.` 是深市。"""

INDEX_SYMBOL = "sh000300"
INDEX_NAME = "沪深300"


def _kline(klt: str, limit: int, *, tail: dict | None = None) -> list[dict]:
    """`push2his` 的公共解析。`klt`：102 = 周，101 = 日。`tail` 是额外的查询参数。"""
    params = {
        "secid": INDEX_SECID,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": KLINE_FIELDS,
        "klt": klt,
        "fqt": "0",
        "end": "20500101",
        "lmt": str(limit),
    }
    params.update(tail or {})
    data = _get_json(KLINE_URL, params, referer=KLINE_REFERER)
    rows = []
    for line in ((data.get("data") or {}).get("klines") or []):
        p = str(line).split(",")
        if len(p) < 11:
            continue
        rows.append({
            "date": p[0], "open": _num(p[1]), "close": _num(p[2]),
            "high": _num(p[3]), "low": _num(p[4]),
            "volume": _num(p[5]), "amount": _num(p[6]),
            "amplitude": _num(p[7]), "pct_chg": _num(p[8]),
            "turnover": _num(p[10]),
        })
    return rows


def index_week(limit: int = WEEK_LIMIT) -> list[dict]:
    """沪深300 **周K**：一次给 11 年，`turnover` 是周换手率。"""
    rows = _kline("102", limit)
    if not rows:
        raise SourceError("东财周K 返回空")
    return rows


def index_day(limit: int = DAY_LIMIT) -> list[dict]:
    """沪深300 **日K**：字段序与周K 完全一样，`f61` 仍是换手率，只是按日计。

    为什么要有它：周K 一周只有一根、且周中给的是半根；日K 是一天一根、收盘即定稿。
    所以它是唯一能在「隔两三周才跑一次」时把中间每一天补齐的原件——
    跑一次就把全历史日线 upsert 进来，漏跑的交易日一天不缺，看板的日线视图因此连续。

    **它不参与任何判定**：趋势的 MA20/MA60 是「周」语义，量能四线是「近 52 周中位数」
    派生的，换日频等于把整套阈值推翻重来。这份数据只喂看板的日线视图。
    """
    rows = _kline("101", limit)
    if not rows:
        raise SourceError("东财日K 返回空")
    return rows


def index_snapshot(day: str, *, get=None) -> dict | None:
    """`day` 的沪深300 收盘一行；这一天没数据返回 `None`。

    指数不在 `RPT_VALUEANALYSIS_DET` 里，而且它不是「某只股票」，不该混进 `price`
    （会多出一只没有 PE/PB/PS 的「票」，把家数和涨跌幅统计带偏）。所以单独一张表。

    非交易日 / 当天 K 线还没生成时接口给 `data: null` 或空 `klines`，返回 `None`；
    接口报错才抛 `SourceError`——这两种必须分开，否则冷热极点会把「今天还没收盘」
    报成「接口坏了」。
    """
    params = {"secid": INDEX_SECID,
              "fields1": "f1,f2,f3,f4,f5,f6",
              "fields2": KLINE_FIELDS,
              "klt": "101", "fqt": "1",
              "beg": day.replace("-", ""), "end": day.replace("-", "")}
    url = KLINE_URL + "?" + urllib.parse.urlencode(params)
    body = (get or _get_text)(url, referer=KLINE_REFERER)
    try:
        payload = json.loads(body)
    except ValueError as e:
        raise SourceError(f"东财沪深300 K 线返回的不是 JSON：{str(body)[:120]}") from e
    if payload.get("rc") not in (0, None):
        raise SourceError(f"东财沪深300接口报错（rc={payload.get('rc')}）")
    data = payload.get("data") or {}
    for line in data.get("klines") or []:
        parts = str(line).split(",")
        if len(parts) < 9 or parts[0] != day:
            continue
        # f51..f61 = 日期,开,收,高,低,量,额,振幅,涨跌幅,涨跌额,换手
        return {
            "date": day,
            "symbol": INDEX_SYMBOL,
            "name": str(data.get("name") or INDEX_NAME),
            "close": _num(parts[2]),
            "pct_chg": _num(parts[8]),
            "src": "eastmoney",
        }
    return None


# ---------------------------------------------------------------- 2. 中证日频 PE

PERF_URL = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
PERF_REFERER = "https://www.csindex.com.cn/"


def index_perf(start: str = PERF_START, end: str | None = None) -> list[dict]:
    """中证官方：沪深300 **日频收盘 + 滚动市盈率**，`peg` 字段就是 PE(TTM)。

    为什么不用第三方：官方一次给 2015 至今、`peg` 零空值，而且与收盘同源，
    趋势和估值口径自洽。代价是**滞后一到两个交易日**（见模块头第 1 条边界）。
    """
    end = end or market_today().isoformat()
    data = _get_json(PERF_URL, {
        "indexCode": "000300",
        "startDate": start.replace("-", ""),
        "endDate": end.replace("-", ""),
    }, referer=PERF_REFERER, timeout=PERF_TIMEOUT)

    rows = []
    for item in (data.get("data") or []):
        day = _date(item.get("tradeDate"))
        if not day:
            continue
        rows.append({
            "date": day,
            "close": _num(item.get("close")),
            "pe_ttm": _num(item.get("peg")),
            "sample_size": _num(item.get("consNumber")),
        })
    if not rows:
        raise SourceError("中证 index-perf 返回空")
    return rows


# ---------------------------------------------------------------- 3. 10 年国债

BOND_URL = "https://datacenter.eastmoney.com/api/data/get"
BOND_TOKEN = "894050c76af8597a853f5b408b759f5d"   # 网页端公开令牌，非个人凭证
BOND_PAGE = 500
BOND_MAX_PAGE = 40


def bond10y(start: str = BOND_START) -> list[dict]:
    """10 年国债收益率（%）。东财把中美各期限塞在一张表里，`EMM00166466` 是中国的 10 年。"""
    rows: list[dict] = []
    page = 1
    while page <= BOND_MAX_PAGE:
        data = _get_json(BOND_URL, {
            "type": "RPTA_WEB_TREASURYYIELD",
            "sty": "ALL",
            "st": "SOLAR_DATE",
            "sr": "-1",
            "token": BOND_TOKEN,
            "p": str(page), "ps": str(BOND_PAGE),
            "pageNo": str(page), "pageNum": str(page),
            "filter": f"(SOLAR_DATE>='{start}')",
        }, referer="https://data.eastmoney.com/")

        result = data.get("result") or {}
        batch = result.get("data") or []
        for item in batch:
            day = str(item.get("SOLAR_DATE") or "")[:10]
            val = _num(item.get("EMM00166466"))
            if day and val is not None:
                rows.append({"date": day, "value": val})
        pages = int(result.get("pages") or 1)
        if page >= pages or not batch:
            break
        page += 1

    if not rows:
        raise SourceError("东财国债收益率返回空")
    rows.sort(key=lambda r: r["date"])
    return rows


# ---------------------------------------------------------------- 4. 破净率

#: 2027-01-01 起的新接口（旧 `/stockdata/below-net-asset-statistics-data` 已 404）。
BELOW_URL = "https://www.legulegu.com/api/stock-data/below-net-asset-statistics"
BELOW_REFERER = "https://www.legulegu.com/stockdata/below-net-asset-statistics"


def below_token(day: str | None = None) -> str:
    """乐咕新接口的 token：当天日期 `YYYY-MM-DD` 的 MD5（与页面 JS 同一算法）。"""
    return hashlib.md5((day or market_today().isoformat()).encode("utf-8")).hexdigest()


def below_na(market: str = "1") -> list[dict]:
    """全A破净股统计（2005 至今）。`marketId=1` 是全部A股。

    这个接口直接返回一个数组（不是 `{data: [...]}`），与其他几个不一样。

    2027-01-01 起要两步：先 GET 页面拿会话 cookie（`acw_tc` / `JSESSIONID`），
    再带 `token=md5(当天日期)` 调 `/api/stock-data/...`。只打接口会 401，
    旧 token 也不行；页面本身仍是 200，别把它当成接口还活着。
    """
    jar = http.cookiejar.CookieJar()
    try:
        _get_text(BELOW_REFERER, referer=BELOW_REFERER, cookie_jar=jar)
    except SourceError:
        pass                     # 拿不到 cookie 也试一次接口，错误留给下面报
    payload = _get_json(BELOW_URL,
                        {"marketId": market, "token": below_token()},
                        referer=BELOW_REFERER, cookie_jar=jar)
    data = payload.get("data") if isinstance(payload, dict) else payload

    rows = []
    for item in data if isinstance(data, list) else []:
        day = str(item.get("date") or "")[:10]
        below = _num(item.get("belowNetAsset"))
        total = _num(item.get("totalCompany"))
        if not day or below is None or not total:
            continue
        rows.append({
            "date": day,
            "value": round(below / total * 100, 4),
            "below": int(below),
            "total": int(total),
        })
    if not rows:
        raise SourceError("乐咕破净率返回空")
    rows.sort(key=lambda r: r["date"])
    return rows


# ---------------------------------------------------------------- 5. 全市场温度

TEMP_URL = "https://youzhiyouxing.cn/data/market"
TEMP_REFERER = "https://youzhiyouxing.cn/"

_TEMP_PANEL = 'id="panel-market-temp-history"'
"""这页有三块同构面板（全市场 / 指数 / 中债），只认第一块，免得以后抓错。"""

_TEMP_HISTORY = re.compile(r'data-history="([^"]*)"')
"""温度序列就写在这个属性里（HTML 转义过的 JSON 数组），不是 XHR 拉的。"""


def market_temperature(*, get=None) -> list[dict]:
    """全市场温度（有知有行，周频，2004-12-31 起）+ 万得全A 收盘。

    **抓的是页面，不是它的 API**：`robots.txt` 里 `/api/` 是 Disallow，
    `/data/market` 是 Allow。温度是服务端渲染进 `data-history` 的一段 JSON
    （HTML 转义过），一次 GET 拿全 22 年，不跑 JS、不登录、不要 token。

    返回 `degree`（0–100）与 `wind_all_a`（点）。**这是第三方口径**：用全市场
    PE/PB 算的分位，本项目不复现、也不拿它做任何判定，只给 `/trend` 叠图。

    缺温度的周（春节/国庆那种被砍短的周它会整周不记）在这里**保留原样**——
    不取最近值硬补，对齐是 `series.temperature_series()` 的事。
    """
    body = (get or _get_text)(TEMP_URL, referer=TEMP_REFERER)
    at = body.find(_TEMP_PANEL)
    m = _TEMP_HISTORY.search(body, at if at >= 0 else 0)
    if m is None:
        raise SourceError("有知有行页面里找不到 data-history（页面可能改版）")
    try:
        data = json.loads(html.unescape(m.group(1)))
    except (TypeError, ValueError) as e:
        raise SourceError(f"全市场温度的 data-history 不是合法 JSON：{e}") from e
    rows: dict[str, dict] = {}
    for item in data if isinstance(data, list) else []:
        day = _date(item.get("date"))
        if day is None:
            continue
        deg = _num(item.get("degree"))
        rows[day] = {"date": day,
                     "degree": None if deg is None else int(round(deg)),
                     "wind_all_a": _num(item.get("close"))}
    if not rows:
        raise SourceError("有知有行全市场温度为空")
    return [rows[d] for d in sorted(rows)]


# ---------------------------------------------------------------- 6. 全市场横截面

DATA_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
DATA_REFERER = "https://data.eastmoney.com/"

SNAP_PAGE_SIZE = 1000
"""横截面分页。实测全市场 5579 只 / 1000 行一页 = 6 页。"""

SNAP_MAX_PAGES = 30
"""翻页上限。真翻到 30 页说明返回的已经不是「一天的全市场」了，宁可报错也不闷头取。"""

COLUMNS = ("SECUCODE,TRADE_DATE,SECURITY_NAME_ABBR,CLOSE_PRICE,CHANGE_RATE,"
           "PE_TTM,PB_MRQ,PS_TTM,TOTAL_MARKET_CAP,NOTLIMITED_MARKETCAP_A")
"""要的列。`SECUCODE`（`600519.SH`）是唯一能拼出 `sh600519` 的字段——
`SECURITY_CODE`（`600519`）丢了市场，沪深的 000xxx 会撞在一起。"""

B_SHARE_PREFIX = (("sh", "900"), ("sz", "200"))
"""B 股代码前缀，**入库前剔掉**。

这个接口把沪深 B 股也一起返回（`900xxx.SH` / `200xxx.SZ`），而项目里其余所有数据
（`stock` / `kline` / `scan`）都只有 A 股 + 北交所。留着它们会让「全市场多少只有价」
多出约 100 只，与其它表对不上账。按前缀剔除而不是白名单——白名单会在交易所
新增代码段（如 2024 年的 `920xxx`）时把新股静默漏掉。
"""


def market_snapshot(day: str, *, page_size: int | None = None,
                    symbol: str | None = None, get=None) -> list[dict]:
    """取 `day` 的**全市场**横截面，返回价格行（可能为空）。

    `symbol` 非空时只取那一只（附加 `SECUCODE` 过滤，只翻一页）。
    `get` 只为测试注入（默认走 `_get_text`）。

    空列表表示「这一天上游没有数据」——盘中查今天、非交易日、上游还没算完，
    都是这种情形，由调用方决定报错还是换一天。
    """
    size = int(page_size or SNAP_PAGE_SIZE)
    raw: list[dict] = []
    page = 1
    reader = get or _get_text
    # 单只只翻一页；上游即使忽略 SECUCODE 过滤，也不会在这里无限翻全市场。
    max_pages = 1 if symbol else SNAP_MAX_PAGES
    while page <= max_pages:
        body = reader(_url(day, page, size, symbol=symbol), referer=DATA_REFERER)
        try:
            payload = json.loads(body)
        except ValueError as e:
            raise SourceError(f"东财估值横截面返回的不是 JSON：{str(body)[:120]}") from e
        if payload.get("success") is False:
            # `9201 返回数据为空` 是**这一天没有数据**，不是接口坏了。
            # 当成 SourceError 会误导成「接口改名了」，于是有人去改 reportName——
            # 改完仍然为空，白折腾。
            msg = str(payload.get("message") or "")
            if str(payload.get("code")) == "9201" or "为空" in msg:
                break
            raise SourceError(f"东财接口报错（{payload.get('code')}）：{msg}。"
                              "多半是 reportName / columns 改名了")
        result = payload.get("result") or {}
        data = result.get("data") or []
        if not data:
            break
        raw.extend(data)
        pages = int(result.get("pages") or 1)
        if page >= min(pages, max_pages):
            break
        page += 1

    off = sorted({d for d in (_date(r.get("TRADE_DATE")) for r in raw)
                  if d and d != day})
    if off:
        raise SourceError(
            f"{day} 的估值横截面里混进了别的交易日（{', '.join(off[:3])}）。"
            "多半是上游把请求的日期忽略了，与 filter 一起复查")

    return [r for r in (_row(raw_row, day) for raw_row in raw) if r is not None]


def market_one(day: str, code: str, *, page_size: int | None = None,
               get=None) -> dict | None:
    """取一只票在 `day` 的估值横截面，返回一行数据或 `None`。

    只负责**取数和解析**，不落库；调用方拿到行后自己做单只 upsert（保留当天其它行）。
    """
    symbol = normalize_symbol(code)
    if not symbol:
        raise SourceError(f"股票代码认不出：{code!r}（要 002096 / sz002096 / 002096.SZ）")
    rows = market_snapshot(day, page_size=page_size or 50, symbol=symbol, get=get)
    for row in rows:
        if row.get("symbol") == symbol:
            return row
    return None


def normalize_symbol(value: str | None) -> str:
    """把用户输入的代码统一成 `sz002096` / `sh600519` / `bj920992`。

    接受 `002096`、`sz002096`、`002096.SZ` 三种写法。认不出返回空串，
    由调用方报错——**不要猜**一个市场前缀去打上游。
    """
    s = str(value or "").strip().lower()
    if not s:
        return ""
    if "." in s:
        code, _, market = s.rpartition(".")
        market = market.lower()
        if market in ("sh", "sz", "bj") and len(code) == 6 and code.isdigit():
            return market + code
        return ""
    if s[:2] in ("sh", "sz", "bj"):
        body = s[2:]
        return s if len(body) == 6 and body.isdigit() else ""
    if len(s) != 6 or not s.isdigit():
        return ""
    if s.startswith("92") or s.startswith(("4", "8")):
        return "bj" + s
    if s.startswith(("6", "9")):
        return "sh" + s
    if s.startswith(("0", "3")):
        return "sz" + s
    return ""


def _url(day: str, page: int, size: int, *, symbol: str | None = None) -> str:
    filter_expr = f"(TRADE_DATE='{day}')"
    if symbol:
        # symbol 已在 normalize_symbol 里校验过，这里只拼 SECUCODE。
        # 这个接口的 filter 只认双引号包住带点的代码；用单引号会报
        # `9501 参数预处理错误`，而用 `and` 连接会被静默忽略、返回全市场。
        filter_expr += f'(SECUCODE="{symbol[2:].upper()}.{symbol[:2].upper()}")'
    params = {"reportName": "RPT_VALUEANALYSIS_DET", "columns": COLUMNS,
              "pageNumber": page, "pageSize": size,
              "sortColumns": "SECURITY_CODE", "sortTypes": "1",
              "source": "HSF10", "client": "PC",
              "filter": filter_expr}
    return DATA_URL + "?" + urllib.parse.urlencode(params)


def _row(raw: dict, day: str) -> dict | None:
    """一行横截面 → 价格表的一行。**缺失一律 None，不填 0。**

    `CHANGE_RATE` 上游是**百分数**（`-1.548886737657` = 跌 1.55%），直接落库不做换算；
    `TOTAL_MARKET_CAP` / `NOTLIMITED_MARKETCAP_A` 单位是元。
    """
    symbol = _symbol_of(raw.get("SECUCODE"))
    if symbol is None:
        return None
    return {
        "date": day,
        "symbol": symbol,
        "name": (str(raw.get("SECURITY_NAME_ABBR") or "").strip() or None),
        "close": _num(raw.get("CLOSE_PRICE")),
        "pct_chg": _num(raw.get("CHANGE_RATE")),
        "pe_ttm": _num(raw.get("PE_TTM")),
        "pb_mrq": _num(raw.get("PB_MRQ")),
        "ps_ttm": _num(raw.get("PS_TTM")),
        "total_mv": _num(raw.get("TOTAL_MARKET_CAP")),
        "circ_mv": _num(raw.get("NOTLIMITED_MARKETCAP_A")),
        # 落库时写进 `src`，与 `updated_at` 一起留痕：将来若换源/加备源，
        # 库里能直接看出某一天是哪条路取回来的。
        "src": "eastmoney",
    }


def _symbol_of(secucode) -> str | None:
    """`"600519.SH"` → `"sh600519"`；B 股与认不出的返回 `None`。"""
    s = str(secucode or "").strip().upper()
    if "." not in s:
        return None
    code, _, mkt = s.rpartition(".")
    if not code.isdigit():
        return None
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt)
    if prefix is None:
        return None
    if any(prefix == p and code.startswith(c) for p, c in B_SHARE_PREFIX):
        return None
    return prefix + code


__all__ = [
    # 指数
    "index_week", "index_day", "index_snapshot", "index_perf",
    # 宏观
    "bond10y", "below_na",
    # 横截面
    "market_snapshot", "market_one", "normalize_symbol",
    "SourceError",
    "INDEX_SYMBOL", "INDEX_NAME", "COLUMNS", "B_SHARE_PREFIX",
    "WEEK_LIMIT", "DAY_LIMIT", "BOND_START",
]
