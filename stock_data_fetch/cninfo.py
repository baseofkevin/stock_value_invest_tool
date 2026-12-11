"""巨潮资讯（cninfo）：定期报告的检索与 PDF 下载。**本仓库里唯一打巨潮的地方。**

## 为什么在数据层

原则三管的是"联网入口只能有一处"，不是"必须用整套 hub / router / coverage"。
巨潮的**形状对不上个股域**：它按"公告 × 一天"给，一只票一个报告期通常只有
一份主报告，没有区间、没有覆盖口径、也不需要令牌桶（一季几百份 PDF，串行
下载 + 固定间隔已经够礼貌）。所以这里照 `market.py` 的路子来：

    stock_data_fetch/cninfo.py   只负责 HTTP 与解析，**不写库、不落盘**
    stock_super_growth/reports.py 决定"下哪一份、存哪、怎么记账"

## 三个实测结论（2026-12-11）

1. `topSearch` 拿 `orgId`、`hisAnnouncement` 按 `category` 拿公告列表、
   `static.cninfo.com.cn/finalpage/...PDF` 直下，三个接口都通；
   沪深京**同一套参数**，北交所的 `orgId` 前缀是 `gfbj`。
2. 一份季报约 200 KB ~ 1 MB，年报 3~8 MB。所以"当期 + 上年同期"按季报算是
   几百 MB/季，按年报算是几个 GB/季——下载量必须由调用方按 report 类型取舍。
3. 公告标题里的年份**是财报年份**，不是披露年份：`2025-12-31` 的年报叫
   「2025年年度报告」，披露却在 2026 年 4 月。所以按标题对年份、按 `seDate`
   框披露窗口，两者都要，只按其中一个匹配会取到隔壁那一期。

## 标题里的噪音

同一份报告常常同时有「摘要」「英文版」「（更新后）」「已取消」几条。摘要与英文版
不是主报告（内容不全 / 不是给中文读者看的），取消的那份更没有正文。这里只在
`pick()` 里做一次排除，规则写在一个地方，不散到调用方。
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = ["CninfoError", "kind_of", "org_id", "market_list", "seed_org",
           "reports", "pick", "download", "CATEGORY", "pdf_url"]

TIMEOUT = 20.0
"""单次 HTTP 超时（秒）。检索接口很快；PDF 另有一档更宽的（`PDF_TIMEOUT`）。"""

PDF_TIMEOUT = 120.0
"""下载 PDF 的超时。年报 8 MB、链路差的时候 20 秒真的不够，但也不该无限等。"""

RETRY = 3
"""检索接口最多试几次。与 `market.RETRY` 同一个理由：偶发断连不是坏了。"""

RETRY_WAIT = (0.8, 2.0)
"""两次重试之间等多久（秒）。零等待重试对"连接被掐"几乎无用。"""

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
"""必须像浏览器。巨潮对 `Python-urllib` 这类 UA 直接拒绝，与乐咕同一种病。"""

SEARCH_URL = "http://www.cninfo.com.cn/new/information/topSearch/query"
QUERY_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_URL = "http://static.cninfo.com.cn/"

MARKET_LIST_URLS = ("http://www.cninfo.com.cn/new/data/szse_stock.json",
                    "http://www.cninfo.com.cn/new/data/bj_stock.json")
"""全市场清单（静态 JSON，沪深一份、北交所一份）。

**两个用途，都不涉及"财报数字"**：

1. `zwjc`（中文简称）**带 ST 前缀**——`ST信通` / `*ST天润`。库里所有名称来源
   （`stock.name` / `price.name` / `scan.name`）都把前缀剥掉了，2026-12-11 核实
   5031 只里带 `ST` 的 0 只，所以"剔 ST"这件事只能靠这份清单；
2. `orgId`——检索公告要它。一次清单请求（约 650 KB）换掉"每只票一次 topSearch"，
   一季省几百次请求。

清单里 6271 条含退市与摘牌，**不当作股票池**：池子仍以 `shared.db.stock` 为准
（那是数据层维护的、有财报域覆盖口径的名单），这份只用来查名字和机构号。
"""
REFERER = "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice"

CATEGORY = {
    "年报": "category_ndbg_szsh",
    "半年报": "category_bndbg_szsh",
    "一季报": "category_yjdbg_szsh",
    "三季报": "category_sjdbg_szsh",
}
"""报告类型 → 巨潮的 `category` 编码。四个都在，缺一个就会去隔壁类型里捞。"""

_QUARTER_KIND = {
    "03-31": "一季报",
    "06-30": "半年报",
    "09-30": "三季报",
    "12-31": "年报",
}

_NOISE = ("摘要", "英文", "English", "english", "已取消", "取消", "撤回")
"""不是主报告的标题特征。`pick()` 里一次性排除，调用方不用各写一遍。"""


class CninfoError(RuntimeError):
    """巨潮不可用（接口改名、网络断、返回不是 JSON）。

    与 `market.SourceError` 分开是为了让调用方能只接住巨潮的失败——
    报告下载挂掉不该被当成"财报取数失败"，两者的重试策略完全不同。
    `status` 只填 HTTP 层，用来区分"问错了"（4xx）和"上游抽风"（5xx / 断连）。
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- HTTP

def _headers(extra: dict | None = None) -> dict:
    h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9",
         "Referer": REFERER}
    h.update(extra or {})
    return h


def _open(url: str, *, data: bytes | None = None, timeout: float = TIMEOUT):
    """把一个请求完整走完，返回 `bytes`。4xx 立刻抛，5xx/断连留给重试。"""
    req = urllib.request.Request(url, data=data, headers=_headers(
        {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
         "X-Requested-With": "XMLHttpRequest"} if data else None))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise CninfoError(f"巨潮 HTTP {e.code}：{url[:80]}…", status=e.code) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise CninfoError(f"巨潮连接中断：{e}") from e


def _post_json(url: str, params: dict, *, retry: int = RETRY):
    body = urllib.parse.urlencode(params).encode()
    last: Exception | None = None
    for attempt in range(max(1, retry)):
        try:
            return json.loads(_open(url, data=body).decode("utf-8", "replace"))
        except CninfoError as e:
            if e.status is not None and 400 <= e.status < 500:
                raise                       # 问错了，重试只会得到同一个 4xx
            last = e
        except ValueError as e:             # 不是 JSON：上游改了返回格式
            last = e
        if attempt + 1 >= max(1, retry):
            break
        time.sleep(RETRY_WAIT[min(attempt, len(RETRY_WAIT) - 1)])
    raise CninfoError(f"巨潮请求失败（试了 {max(1, retry)} 次）：{url[:60]}…（{last}）")


# ---------------------------------------------------------------- 编码映射

def kind_of(period: str) -> str:
    """`2026-09-30` → `三季报`。报告期不是季末 → `ValueError`（别猜成上一季）。"""
    tail = str(period)[5:10]
    try:
        return _QUARTER_KIND[tail]
    except KeyError:
        raise ValueError(f"不是标准报告期末：{period!r}") from None


def _code6(symbol: str) -> str:
    """`sh600519` → `600519`。巨潮只认 6 位数字。"""
    s = str(symbol).lower()
    return s[2:] if s[:2] in ("sh", "sz", "bj") else s


def _column(symbol: str) -> str:
    """`column` 参数。实测沪深共用 `szse` 这一列；北交所单列。"""
    return "bj" if str(symbol).lower().startswith("bj") else "szse"


def _year_of_title(period: str) -> str:
    """标题里该出现的年份。**年报用报告期年份**（`2025-12-31` → `2025年年度报告`）。"""
    return str(period)[:4]


_ORG_CACHE: dict[str, str] = {}
"""`6 位代码 → orgId`。**键是 6 位代码，不是 `sh600519`**——`seed_org()` 灌的是清单里
的裸代码，两处键必须一样，否则"灌了 600 条却一条都命中不了"这种错查起来很费时间。"""


def org_id(symbol: str, *, retry: int = RETRY) -> str:
    """查 `orgId`（巨潮的内部机构号）。查不到 → `CninfoError`，**不返回空串**。

    空串会让后续检索静默返回"0 条公告"，看上去像"这家公司没发过财报"——
    而这通常是代码写错了（北交所 / 退市股 / 代码前缀不对），必须报出来。
    """
    code = _code6(symbol)
    if code in _ORG_CACHE:
        return _ORG_CACHE[code]
    data = _post_json(SEARCH_URL, {"keyWord": code, "maxNum": "10"},
                      retry=retry)
    rows = data if isinstance(data, list) else []
    hit = next((r for r in rows
                if str(r.get("code") or "") == code), None)
    if not hit or not hit.get("orgId"):
        raise CninfoError(f"巨潮查不到 {symbol} 的机构号（代码写错或已退市？）")
    _ORG_CACHE[code] = str(hit["orgId"])
    return _ORG_CACHE[code]


# ---------------------------------------------------------------- 全市场清单

def market_list(*, retry: int = RETRY) -> list[dict]:
    """`[{code, name, org_id}]`——沪深 + 北交所两份静态清单合并。

    失败的那一份**跳过不抛**（北交所挂了不该拖累沪深）；两份都挂 → `CninfoError`。
    """
    out: list[dict] = []
    errors: list[str] = []
    for url in MARKET_LIST_URLS:
        try:
            raw = _open(url, timeout=PDF_TIMEOUT)      # 600 KB，用宽超时
            rows = json.loads(raw.decode("utf-8", "replace"))
        except (CninfoError, ValueError) as exc:
            errors.append(f"{url.rsplit('/', 1)[-1]}: {exc}")
            continue
        for r in _market_rows(rows):
            code = str(r.get("code") or "").strip()
            name = str(r.get("zwjc") or "").strip()
            if code and name:
                out.append({"code": code, "name": name,
                            "org_id": str(r.get("orgId") or "")})
    if not out:
        if not errors:
            errors.append("两份清单都解析出 0 条（返回形状又变了？）")
        raise CninfoError("巨潮全市场清单取不到（" + "；".join(errors) + "）")
    return out


def _market_rows(payload) -> list:
    """两份清单的返回形状**不一样**（实测）：沪深那份是裸列表，北交所那份可能包在
    `{"stockList": [...]}` 里；不同 `Accept` 也会让同一份返回换壳。
    三种形状都认——认不出就返回空，交给调用方判"没取到"，不当成成功。
    """
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("stockList", "data", "list"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def seed_org(rows) -> int:
    """把清单里的 `orgId` 灌进缓存（`code → orgId`），返回灌进去几条。

    灌的是 6 位代码的键（`_ORG_CACHE` 用的也是它），所以一只 `sh600519`
    后面查 `org_id()` 时一次请求都不用发。
    """
    n = 0
    for r in rows or []:
        code, oid = str(r.get("code") or ""), str(r.get("org_id") or "")
        if code and oid:
            _ORG_CACHE[code] = oid
            n += 1
    return n


# ---------------------------------------------------------------- 检索

def pdf_url(adjunct_url: str) -> str:
    """`finalpage/2026-10-31/1225.PDF` → 完整 URL。已经是 URL 就原样返回。"""
    u = str(adjunct_url or "").strip()
    if u.startswith("http"):
        return u
    return STATIC_URL + u.lstrip("/")


def _date_of(ms) -> str | None:
    """`announcementTime` 是毫秒时间戳（东八区）。转成 `YYYY-MM-DD`。"""
    try:
        return time.strftime("%Y-%m-%d", time.localtime(int(ms) / 1000))
    except (TypeError, ValueError, OSError):
        return None


def reports(symbol: str, period: str, *, retry: int = RETRY) -> list[dict]:
    """某只票**某个报告期**的定期报告公告（可能是 0 条、也可能好几条）。

    披露窗口取 `报告期 ~ 报告期+150 天`：法定截止最晚是"年报次年 4-30"，
    报告期 12-31 加 150 天正好落在 5 月底，够框住。窗口太窄会漏掉延期披露的，
    太宽会把隔壁那一期一起捞进来（`pick()` 还要再按标题年份过滤一次）。
    """
    kind = kind_of(period)
    start = str(period)
    end = _plus_days(start, 150)
    params = {
        "stock": f"{_code6(symbol)},{org_id(symbol, retry=retry)}",
        "tabName": "fulltext", "pageSize": "30", "pageNum": "1",
        "column": _column(symbol), "category": CATEGORY[kind],
        "plate": "", "seDate": f"{start}~{end}", "searchkey": "", "secid": "",
        "sortName": "", "sortType": "", "isHLtitle": "true",
    }
    data = _post_json(QUERY_URL, params, retry=retry)
    if not isinstance(data, dict):
        return []
    out: list[dict] = []
    for a in (data.get("announcements") or []):
        title = str(a.get("announcementTitle") or "").replace("<em>", "").replace("</em>", "")
        adj = a.get("adjunctUrl")
        if not adj:
            continue
        out.append({
            "ann_id": str(a.get("announcementId") or ""),
            "title": title.strip(),
            "url": pdf_url(adj),
            "date": _date_of(a.get("announcementTime")),
            "kind": kind,
        })
    return out


def _plus_days(day: str, days: int) -> str:
    import datetime as dt
    d = dt.date.fromisoformat(str(day)[:10])
    return (d + dt.timedelta(days=days)).isoformat()


def pick(period: str, rows: list[dict]) -> dict | None:
    """从一组公告里挑出**主报告**那一份。找不到 → `None`（不猜）。

    排序偏好：标题年份/类型对得上 → 标题里出现「第X季度报告 / 半年度报告 /
    年度报告」→ 不是摘要/英文/取消 → 披露最早的那一份（首发的，而不是后续更正版）。

    为什么优先首发而不是更正版：更正版通常只改一段数字，正文其余部分与首发一致，
    而且**常常把整份重贴**——对读财报的人来说首发那份才是"当时看到的"。
    真需要更正版时，页面上会把它作为附件列出来（`pick` 只负责主份）。
    """
    kind = kind_of(period)
    year = _year_of_title(period)
    want = {"一季报": "第一季度报告", "半年报": "半年度报告",
            "三季报": "第三季度报告", "年报": "年度报告"}[kind]

    def score(r: dict) -> tuple:
        title = r.get("title") or ""
        clean = not any(w in title for w in _NOISE)
        has_year = year in title
        has_kind = want in title
        # 更正/更新版排在后面（`0` 在前），其余按披露日升序
        revised = any(w in title for w in ("更正", "更新", "修订"))
        return (0 if (clean and has_year and has_kind) else 1,
                1 if revised else 0,
                r.get("date") or "9999-12-31")

    cand = [r for r in rows if not any(w in (r.get("title") or "") for w in _NOISE)]
    if not cand:
        return None
    return sorted(cand, key=score)[0]


# ---------------------------------------------------------------- 下载

def download(url: str, dest, *, retry: int = RETRY) -> int:
    """下载一份 PDF 到 `dest`，返回字节数。

    **先写 `.part` 再 `os.replace`**：直接往目标文件写，一次断网就留下一个
    半截 PDF——它长得像下载好了（文件在、大小不为 0），下次运行还会跳过它。
    原子替换让"存在"只可能意味着"整份"。

    校验 `%PDF` 头：巨潮在限频或参数错时会回一个 HTML 错误页，`urllib` 不会
    因为 Content-Type 不是 pdf 就报错，200 + 一段 HTML 是真实发生过的事。
    """
    from pathlib import Path

    p = Path(dest)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".part")
    last: Exception | None = None
    for attempt in range(max(1, retry)):
        try:
            blob = _open(url, timeout=PDF_TIMEOUT)
            if not blob[:4] == b"%PDF":
                head = blob[:120].decode("utf-8", "replace").strip()
                raise CninfoError(f"不是 PDF（返回的是 {head[:60]!r}）：{url[:70]}")
            tmp.write_bytes(blob)
            tmp.replace(p)
            return len(blob)
        except CninfoError as e:
            if e.status is not None and 400 <= e.status < 500:
                raise
            last = e
        except OSError as e:                # 磁盘满 / 权限：重试也没用
            raise CninfoError(f"写文件失败：{p}（{e}）") from e
        if attempt + 1 >= max(1, retry):
            break
        time.sleep(RETRY_WAIT[min(attempt, len(RETRY_WAIT) - 1)])
    tmp.unlink(missing_ok=True)
    raise CninfoError(f"下载失败（试了 {max(1, retry)} 次）：{url[:70]}…（{last}）")
