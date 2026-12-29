"""持仓图分钟线。新浪 60 分钟行情按上海时间的时段终点标记。"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
_HOUR = timedelta(hours=1)
_FIRST = {time(10, 30), time(14)}
_HALF_DAY = {time(11, 30), time(15)}
_CLOSES = _FIRST | _HALF_DAY
_FIELDS = ("open", "high", "low", "close", "volume")


def _local(stamp: datetime) -> datetime:
    # 行情源未附时区的时间已经是上海本地时间。
    return stamp.astimezone(SHANGHAI).replace(tzinfo=None) if stamp.tzinfo else stamp


def _hourly(bars: list[dict], now: datetime) -> dict[datetime, dict]:
    rows = {}
    for bar in bars:
        try:
            end = _local(datetime.fromisoformat(bar["date"]))
            # 当前小时的收线时刻可晚于 now；尚未开始的时段不能展示。
            if end.weekday() >= 5 or end.time() not in _CLOSES or end - _HOUR >= now:
                continue
            if any(isinstance(bar[key], bool) for key in _FIELDS):
                continue
            op, high, low, close, volume = (float(bar[key]) for key in _FIELDS)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(isfinite(v) for v in (op, high, low, close, volume)):
            continue
        if not (0 < low <= min(op, close) <= max(op, close) <= high) or volume < 0:
            continue
        # 同一时段仅保留最后一条有效修订，合并时不重复累计成交量。
        rows[end] = dict(open=op, high=high, low=low, close=close, volume=volume)
    return rows


def minute_chart_stale(payload: dict, now: datetime) -> bool:
    """检查最近应已收线的周期。节假日和停牌无法仅凭工作日识别，仅提示可能滞后。"""
    now = _local(now)
    day = now.date()
    closes = _CLOSES if payload["period"] == "60m" else _HALF_DAY
    ended = [end for end in closes if end <= now.time() and day.weekday() < 5]
    if ended:
        expected = max(ended)
    else:
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        expected = time(15)
    target = datetime.combine(day, expected).isoformat(" ", timespec="minutes")
    # 暂定线不能掩盖上一根缺报，缓存跨过收线时刻也不能自动转为定稿。
    rows = payload["kline"]
    offset = 2 if payload["intraday"] else 1
    return len(rows) < offset or rows[-offset]["date"] != target


def build_minute_chart(bars: list[dict], period: str, now: datetime | None = None) -> dict:
    """从同一份小时行情生成 60/120 分钟图，now 为该行情抓取时刻。"""
    if period not in ("60m", "120m"):
        raise ValueError("分钟图只支持 60m 和 120m")
    now = _local(now or datetime.now(SHANGHAI))
    rows = _hourly(bars, now)
    kline = []
    latest = None
    for end, row in sorted(rows.items()):
        if period == "120m":
            # 只从 10:30 或 14:00 的首根开始，避免截断、缺报、午休和隔夜错配。
            if end.time() not in _FIRST:
                continue
            end += _HOUR
            second = rows.get(end)
            if second is None and now >= end:
                continue  # 未收盘可暂显首根，已结束的半日必须有完整两根。
            if second is not None:
                volume = row["volume"] + second["volume"]
                if not isfinite(volume):
                    continue
                row = dict(open=row["open"], high=max(row["high"], second["high"]),
                           low=min(row["low"], second["low"]), close=second["close"],
                           volume=volume)
        kline.append({"date": end.isoformat(" ", timespec="minutes"), **row})
        latest = end
    payload = {"period": period, "kline": kline,
               "latest_date": kline[-1]["date"] if kline else "",
               "intraday": latest is not None and latest > now}
    payload["needs_refresh"] = minute_chart_stale(payload, now)
    return payload
