"""首页持仓日K的收盘日期判断（独立于量化数据源策略）。"""
import asyncio
import json
import logging
from contextlib import closing
from datetime import date, datetime, time, timedelta
from math import isfinite
from time import monotonic
from zoneinfo import ZoneInfo

from app.models.database import get_db
from app.services.dates import parse_bar_date
from app.services.market import (
    calc_boll, calc_kdj, calc_ma, calc_macd, calc_volume_ratio, fetch_kline_tencent,
)
from app.services.regime import classify_regime

SHANGHAI = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)
_slots = asyncio.Semaphore(4)
_pending: dict[str, asyncio.Task] = {}
_retry_after: dict[str, tuple[date, float]] = {}
_MA_PERIODS = (3, 8, 20, 60, 120, 250)
_INDICATORS = (
    *(f"ma{n}" for n in _MA_PERIODS), "boll_upper", "boll_lower", "kdj_k", "kdj_d", "kdj_j",
    "macd_dif", "macd_dea", "macd_hist", "regime_label", "volume_ratio",
)


def _ending_date(bars: list[dict]) -> str:
    return str(bars[-1].get("date", "")) if bars else ""


def cached_day(bars: list[dict], now: datetime) -> date | None:
    raw = _ending_date(bars)
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None
    return day if raw == day.isoformat() and day <= now.date() else None


def _asof_label(bars: list[dict], now: datetime) -> str:
    confirmed = cached_day(bars, now)
    if confirmed is not None:
        return confirmed.isoformat()
    # 旧缓存只有月日，未核实时不向页面报告猜测的年份。
    raw = _ending_date(bars)
    return raw if len(raw) == 5 else ""


def _needs_refresh(bars: list[dict], cutoff: date, now: datetime) -> bool:
    previous = cached_day(bars, now)
    if previous is not None:
        return previous < cutoff
    legacy = _ending_date(bars)
    if len(legacy) == 5 and cutoff < now.date():
        # 历史报价不能覆盖可能比它更新的旧缓存；今日收盘报价则可验证未知年份。
        upper, = parse_bar_date([legacy], anchor=now)
        if upper == upper and cutoff < upper.date() <= now.date():
            return False
    return True


def closed_day(quote: dict, now: datetime, *, bootstrap: bool = False) -> date | None:
    stamp = quote.get("quote_time", "")
    volume = quote.get("volume", 0)
    if (not isinstance(stamp, str) or len(stamp) != 14 or not stamp.isascii() or not stamp.isdigit()
            or not isfinite(volume) or volume <= 0):
        return None
    try:
        tick = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
    except ValueError:
        return None
    if tick > now or tick.weekday() >= 5:
        return None
    if tick.time() >= time(15):
        return tick.date()
    # 冷缓存可先建历史；本标的尚未确认收盘的那根绝不能入库。
    return tick.date() - timedelta(days=1) if bootstrap else None


async def fetch_closed_bars(code: str, cutoff: date, previous: date | None, minimum: int) -> list[dict]:
    raw = await fetch_kline_tencent(code, days=275, full_date=True)
    bars = []
    latest = date.min
    for bar in raw:
        try:
            day = date.fromisoformat(bar["date"])
            if day.isoformat() != bar["date"]:
                return []
            o, h, l, c, v = (bar[k] for k in ("open", "high", "low", "close", "volume"))
        except (KeyError, TypeError, ValueError):
            return []
        if day > cutoff:
            continue
        if (day <= latest or day.weekday() >= 5 or not all(map(isfinite, (o, h, l, c, v)))
                or not (0 < l <= min(o, c) <= max(o, c) <= h and v >= 0)):
            return []
        bars.append(bar)
        latest = day
    if len(bars) < minimum or (previous is not None and latest <= previous):
        return []
    return bars


def _read_cache(code: str, now: datetime) -> tuple[str | None, dict]:
    with closing(get_db()) as conn:
        row = conn.execute(f"SELECT kline_data, {', '.join(_INDICATORS)} FROM positions WHERE code=?", (code,)).fetchone()
    if row is None:
        return None, {}
    data = dict(row)
    raw = data.pop("kline_data")
    data["kline"] = json.loads(raw or "[]")
    data["kline_asof"] = _asof_label(data["kline"], now)
    return raw, data


async def _refresh(code: str, quote: dict, now: datetime) -> dict:
    try:
        raw, old = _read_cache(code, now)
        if not old:
            return {}
        bootstrap = len(old["kline"]) < 10
        cutoff = closed_day(quote, now, bootstrap=bootstrap)
        previous = cached_day(old["kline"], now)
        if cutoff is None or not _needs_refresh(old["kline"], cutoff, now):
            return old
        bars = []
        try:
            # 超时包含等槽位的时间：慢源不拖住整个首页。
            async with asyncio.timeout(6), _slots:
                bars = await asyncio.wait_for(
                    fetch_closed_bars(code, cutoff, previous, max(10, len(old["kline"]))), timeout=3,
                )
        except (TimeoutError, OSError, TypeError, ValueError) as exc:
            logger.warning("持仓日K %s 拉取失败: %s", code, type(exc).__name__)
        quote_date = datetime.strptime(quote["quote_time"], "%Y%m%d%H%M%S").date()
        # 同源日棒若连收盘报价累计成交量都没追上，仍是盘中快照。
        lagging = (bars and bars[-1]["date"] == quote_date.isoformat()
                   and bars[-1]["volume"] + 1 < quote["volume"])
        if not bars or lagging or (not bootstrap and bars[-1]["date"] != cutoff.isoformat()):
            _retry_after[code] = (cutoff, monotonic() + 60)
            return old

        asof = bars[-1]["date"]
        upper, _, lower = calc_boll(bars)
        metrics = (
            *(calc_ma(bars, n) for n in _MA_PERIODS), upper, lower, *calc_kdj(bars),
            *calc_macd(bars), classify_regime(bars).get("label", ""), calc_volume_ratio(bars),
        )
        fields = ", ".join(f"{k}=?" for k in _INDICATORS)
        with closing(get_db()) as conn, conn:
            changed = conn.execute(
                f"UPDATE positions SET kline_data=?, {fields} WHERE code=? AND kline_data IS ?",
                (json.dumps(bars, allow_nan=False), *metrics, code, raw),
            ).rowcount
        # 其他进程可能已更新过缓存，不覆盖并发结果。
        if not changed:
            return _read_cache(code, now)[1]
        return dict(zip(_INDICATORS, metrics), kline=bars, kline_asof=asof)
    finally:
        _pending.pop(code, None)


async def _refresh_position(p: dict, quote: dict, now: datetime) -> None:
    p["kline_asof"] = _asof_label(p["kline"], now)
    cutoff = closed_day(quote, now, bootstrap=len(p["kline"]) < 10)
    if cutoff is None or not _needs_refresh(p["kline"], cutoff, now):
        return
    code = p["code"]
    job = _pending.get(code)
    if job is None:
        expiry = _retry_after.get(code)
        if expiry and expiry[0] == cutoff and expiry[1] > monotonic():
            return
        _retry_after.pop(code, None)
        job = _pending[code] = asyncio.create_task(_refresh(code, quote, now))
    p.update(await asyncio.shield(job))


async def refresh_positions(positions: list[dict], quotes: dict, now: datetime) -> None:
    stamp = monotonic()
    for code, (_, expiry) in list(_retry_after.items()):
        if expiry <= stamp:
            del _retry_after[code]
    await asyncio.gather(*(_refresh_position(p, quotes.get(p["code"], {}), now) for p in positions))
