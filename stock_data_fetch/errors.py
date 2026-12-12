"""异常树。

设计约束：异常只回答"发生了什么"，不回答"该怎么办"。
该怎么办写在 `CONTRACT-stock_data_fetch.md` §10 的那张表里，由**调用方**决定——代码里不做策略判断，
否则各工具会各自拿到一个"已经替它做过决定"的异常，而它们的取舍本来就不一样。

每个异常带一个 `code`（进程退出码），工具可以直接 `sys.exit(e.code)`。
"""

from __future__ import annotations


class StockfetchError(Exception):
    """所有异常的基类。"""

    code = 1

    def __init__(self, message: str, **ctx: object) -> None:
        super().__init__(message)
        self.message = message
        self.ctx = ctx

    def __str__(self) -> str:  # pragma: no cover - 只影响展示
        if not self.ctx:
            return self.message
        extra = " ".join(f"{k}={v}" for k, v in self.ctx.items())
        return f"{self.message}（{extra}）"


class MarketOpenError(StockfetchError):
    """处于交易时段。半成品 bar 不能当收盘价，所以整体拦下。"""

    code = 2


class HubNotReady(StockfetchError):
    """库打不开、建不了、或 PRAGMA 没落实（多半在网络盘/只读盘）。"""

    code = 3


class SchemaMismatch(StockfetchError):
    """`user_version` 与代码期望不符。不自动迁移，只报错让人重建。"""

    code = 3


class InsufficientDepth(StockfetchError):
    """区间够但点数不够。**绝不降级返回部分数据**——那会产出一份看起来正常的错报告。"""

    code = 4


class PartialData(StockfetchError):
    """上游限频，组级重试 3 轮后仍缺。已取到的部分已经落库，下次运行会继续补。"""

    code = 5


class EmptyResult(StockfetchError):
    """上游返回空表，且不属于"次新股 / 停牌"这两种合法空。

    实测：参数名写错（`codes` 而不是逗号 `code`）不报错，会拼成 `[sh600519` 并返回空 `nodes`。
    所以空表必须当错，不能静默写 0 行。
    """

    code = 5


class ThrottleTimeout(StockfetchError):
    """等配额或冷却超时。"""

    code = 6


class FactorError(StockfetchError):
    """复权数据自相矛盾（如 `P_ref <= 0`）。不允许跳过，跳过会让 qfq 静默偏高。"""

    code = 7


class HoleUnreachable(StockfetchError):
    """永久缺口导致点数不足。**唯一允许调用方逐股跳过的异常。**"""

    code = 8


class SourceUnavailable(StockfetchError):
    """源不可达：缺令牌、鉴权失败、接口变更、连续空表。

    **只在 `router` 内部流动，不该到达各工具**——router 会把它翻译成"降级到备源"或
    "`PartialData`"。给退出码 9 只是为了让它在日志里有个明确标识；工具端不需要处理它。
    """

    code = 9


#: "上游说它配额用完了"的几种说法。**只用来区分冷却策略，不改变"这次没取到"这件事**。
#: 逐字对齐见备注：腾讯自选股 `msg=服务限频`、东财 `服务器繁忙`。
_RATE_MARKERS = ("限频", "服务繁忙", "服务器繁忙", "rate limit", "too many requests",
                 "roundtrip timeout", "quota")


def is_rate_limited(exc: BaseException | str | None) -> bool:
    """这次失败是不是**上游自报配额/限频**（而不是连不上、鉴权失败、接口变了）。

    为什么要分出来（2026-12-12）：全市场财报扫描里这两类失败的**正确处置相反**——

    * 限频：上游是活的，只是这一分钟不给。放慢、继续跑，几分钟后自己会恢复；
    * 连不上 / 鉴权失败：继续跑一万批也一样失败，该立刻熔断并告诉人。

    混在一起时，`api.ensure_bulk` 的熔断只能一刀切：连续 3 批空就整轮放弃，于是
    "上游限频"被当成"上游没了"，4908 只扫到第 40 只就停（实测日志
    `logs/run-20261212-181204.log`）。分开之后，限频只计入一个宽松得多的独立阈值。

    判据先看 `ctx['rate_limited']`（适配器能确定时直接标），再看文案关键词——
    `McpClient` 把上游的原话塞在异常消息里，中文"服务限频"是腾讯自选股的实际说法。

    **`ctx` 里显式给了 `rate_limited` 就信它，哪怕值是 False**（2026-12-12 修）：
    适配器把"服务端超时"和"上游限频"分开标之后，前者的消息里不该再靠关键词判——
    否则 `_exhausted()` 统一写成"上游限频/服务端超时"时，所有瞬态失败都会被算成限频。
    """
    if exc is None:
        return False
    if isinstance(exc, BaseException):
        ctx = getattr(exc, "ctx", None) or {}
        if "rate_limited" in ctx:
            return bool(ctx["rate_limited"])
        text = str(exc)
    else:
        text = str(exc)
    low = text.lower()
    return any(m in low for m in _RATE_MARKERS)
