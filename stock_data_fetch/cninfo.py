"""巨潮资讯（cninfo）的全市场简称清单。**只服务 ST/退市过滤，不再下载财报。**

## 为什么在数据层

原则三管的是"联网入口只能有一处"。这里保留的只有一份静态 JSON：

    http://www.cninfo.com.cn/new/data/szse_stock.json
    http://www.cninfo.com.cn/new/data/bj_stock.json

它给的是 `zwjc`（中文简称，**带 ST 前缀**）。库里所有名称来源（`stock.name` /
`price.name` / `scan.name`）都把前缀剥掉了，所以"剔 ST"这件事只能靠这份清单。
清单里还带 `orgId`，但 2026-12-12 起不再下载定期报告，那个字段已无用途。

**不写库、不落盘**：调用方（`stock_super_growth/cli.py`）只拿 `{code, name}`。
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request

__all__ = ["CninfoError", "market_list"]

TIMEOUT = 120.0
"""清单约 650 KB，用宽一点的超时；比财报 PDF 小得多。"""

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
"""必须像浏览器。巨潮对 `Python-urllib` 这类 UA 直接拒绝，与乐咕同一种病。"""

MARKET_LIST_URLS = ("http://www.cninfo.com.cn/new/data/szse_stock.json",
                    "http://www.cninfo.com.cn/new/data/bj_stock.json")
"""全市场清单（静态 JSON，沪深一份、北交所一份）。"""


class CninfoError(RuntimeError):
    """巨潮不可用（接口改名、网络断、返回不是 JSON）。"""


def _headers() -> dict:
    return {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "http://www.cninfo.com.cn/"}


def _open(url: str) -> bytes:
    req = urllib.request.Request(url, headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise CninfoError(f"巨潮 HTTP {e.code}：{url[:80]}…") from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise CninfoError(f"巨潮连接中断：{e}") from e


def market_list() -> list[dict]:
    """`[{code, name, org_id}]`——沪深 + 北交所两份静态清单合并。

    失败的那一份**跳过不抛**（北交所挂了不该拖累沪深）；两份都挂 → `CninfoError`。
    """
    out: list[dict] = []
    errors: list[str] = []
    for url in MARKET_LIST_URLS:
        try:
            rows = json.loads(_open(url).decode("utf-8", "replace"))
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
