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


def apply_quotes(positions, quotes):
    """首页和定时刷新共用更新条件。晚到的响应不能让报价倒退。"""
    if not quotes:
        return {}
    updated = {}
    fields = ("latest_price", "change_pct", "high", "low", "open_price", "volume")
    with closing(get_db()) as conn, conn:
        for position in positions:
            code = position["code"]
            q = quotes.get(code) or {}
            stamp = q.get("quote_time")
            if not isinstance(stamp, str) or len(stamp) != 14 or not stamp.isdigit():
                continue
            try:
                tick = datetime.strptime(stamp, "%Y%m%d%H%M%S")
            except ValueError:
                continue
            price = q.get("latest_price")
            if not isinstance(price, (int, float)) or not isfinite(price) or price <= 0:
                continue
            values = [q.get(key, position.get(key, 0)) for key in fields]
            if not all(isinstance(v, (int, float)) and isfinite(v) for v in values):
                continue
            label = tick.isoformat(" ")
            # 兼容旧库的紧凑时间戳和首页使用的标准日期时间。
            changed = conn.execute("""
                UPDATE positions SET latest_price=?, change_pct=?, high=?, low=?, open_price=?,
                    volume=?, quote_time=?, updated_at=CURRENT_TIMESTAMP
                WHERE code=? AND CASE
                    WHEN length(quote_time)=14 AND quote_time NOT GLOB '*[^0-9]*' THEN quote_time
                    ELSE coalesce(strftime('%Y%m%d%H%M%S', quote_time), '') END <= ?
            """, (*values, label, code, stamp))
            if changed.rowcount:
                position.update(zip(fields, values))
                position["quote_time"] = label
                updated[code] = q
            else:
                # 读取行情期间另一请求可能已写入更晚的报价，同时校正页面中的快照。
                newer = conn.execute("""
                    SELECT latest_price, change_pct, high, low, open_price, volume, quote_time
                    FROM positions WHERE code=?
                """, (code,)).fetchone()
                if newer:
                    position.update(dict(newer))
    return updated


def _ending_date(bars: list[dict]) -> str:
    return str(bars[-1].get("date", "")) if bars else ""


def _iso_day(raw: str) -> date | None:
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        return None
    return day if raw == day.isoformat() else None


def cached_day(bars: list[dict], now: datetime) -> date | None:
    day = _iso_day(_ending_date(bars))
    return day if day is not None and day <= now.date() else None


def _asof_label(bars: list[dict], now: datetime) -> str:
    confirmed = cached_day(bars, now)
    if confirmed is not None:
        return confirmed.isoformat()
    # 旧缓存只有月日，未核实时不向页面报告猜测的年份。
    raw = _ending_date(bars)
    return raw if len(raw) == 5 else ""


def _needs_refresh(bars: list[dict], cutoff: date, now: datetime) -> bool:
    previous = cached_day(bars, now)
    return previous is None or previous < cutoff


def _legacy_advances(old: list[dict], bars: list[dict]) -> bool:
    """用完整日期序列唯一定位旧末日，不按访问日补年份。"""
    short = len(old) < 10
    minimum = len(old) if short else 10
    ohlcv = ("open", "high", "low", "close", "volume")
    matches = []
    for end, bar in enumerate(bars, 1):
        day = bar["date"]
        overlap = min(end, len(old))
        if overlap < minimum or old[-1].get("date") not in (day, day[5:]):
            continue
        # 长缓存允许窗口裁掉旧历史；短缓存必须逐根匹配完整的日期及 OHLCV。
        if all(cached.get("date") in (actual["date"], actual["date"][5:])
               and (not short or all(cached.get(k) == actual[k] for k in ohlcv))
               for cached, actual in zip(old[-overlap:], bars[end-overlap:end])):
            matches.append(end)
    # 同日不重写（即使候选成交量通过报价校验），多解或无解也不重写。
    return len(matches) == 1 and matches[0] < len(bars)


def _drops_cached_day(old: list[dict], bars: list[dict]) -> bool:
    # 只守住重叠窗口内已知的交易日，不猜旧年份，也不比较复权价格。
    first, last = bars[0]["date"], bars[-1]["date"]
    dates = {bar["date"] for bar in bars}
    return any(first <= day <= last and day not in dates and _iso_day(day) is not None
               for bar in old if isinstance(day := bar.get("date"), str))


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
    raw = await fetch_kline_tencent(code, days=275, full_date=True, require_success=True)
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
        # 腾讯报价累计量和日线成交量均按手比较；少一手也不能确认收盘。
        lagging = (bars and bars[-1]["date"] == quote_date.isoformat()
                   and bars[-1]["volume"] < quote["volume"])
        # 只有盘中冷启动才能退到更早的历史日；收盘报价要求对应日棒。
        require_cutoff = quote_date == cutoff
        unverified = bars and old["kline"] and previous is None and not _legacy_advances(old["kline"], bars)
        if (not bars or lagging or unverified or (require_cutoff and bars[-1]["date"] != cutoff.isoformat())
                or _drops_cached_day(old["kline"], bars)):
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
