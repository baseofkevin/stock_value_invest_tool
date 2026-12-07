"""市场时钟：全项目唯一的「现在」入口。

A 股的一切日期判断（收盘宽限、基准日、周线是否走完、财报/标注是否过期）
都以 **Asia/Shanghai** 为准，而不是运行机器所在时区。容器里常见 `TZ=UTC`，
裸 `datetime.now()` 会把北京时间 15:05 当成 07:05 或 23:05，导致盘中数据
被当成收盘数据，或者周线未完成被当成完整周。

测试需要固定时间时不要改系统时钟，直接给调用方传 `now=` / `today=`；
需要"当前"的默认值才走这里。
"""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    MARKET_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:                       # pragma: no cover - 极端精简镜像
    # 没有 tzdata 时退化为固定 +08:00。中国不实行夏令时，固定偏移与 IANA 规则
    # 在 1991 年以后等价；比退回 UTC 正确得多。
    MARKET_TZ = dt.timezone(dt.timedelta(hours=8), name="Asia/Shanghai")


def market_now() -> dt.datetime:
    """带 Asia/Shanghai 时区的当前时间。"""
    return dt.datetime.now(MARKET_TZ)


def market_today() -> dt.date:
    """市场时区下的今天。"""
    return market_now().date()


def market_today_iso() -> str:
    """市场时区下的今天，`YYYY-MM-DD`。"""
    return market_today().isoformat()


def market_now_iso(timespec: str = "seconds") -> str:
    """市场时区下的当前时间戳，带 `+08:00` 偏移。"""
    return market_now().isoformat(timespec=timespec)
