"""综合扫描的沪深京 A 股名单和按标的复用的 K 线。"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import tempfile
import threading
import time
import zlib
from concurrent.futures import CancelledError
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from app.quant.data import cache

_ROOT = Path(__file__).resolve().parents[2]
_LOCAL_LIST = _ROOT / "data" / "astock_universe.json"
_SINA = "https://vip.stock.finance.sina.com.cn/quotes_service/api/"
_COUNT = _SINA + "json_v2.php/Market_Center.getHQNodeStockCount"
_LIST = _SINA + "jsonp.php/IO.XSRV2.CallbackList['x']/Market_Center.getHQNodeDataSimple"
_BARS = "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService.getKLineData"
_TENCENT = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
_TENCENT_LEGACY = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
_SESSION = threading.local()
_PACE_LOCK = threading.Lock()
_next_request = 0.0
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_COLUMNS = ["date", "open", "high", "low", "close", "volume"]
_DAILY_COLUMNS = [*_COLUMNS, "turnover"]
_QUOTE_ERRORS = (requests.RequestException, KeyError, TypeError, ValueError, IndexError, OverflowError)
# 当前静态名单已超过五千只。防止少量候选、错误节点或异常计数被当作全 A。
_MIN_STOCKS = 5000
logger = logging.getLogger(__name__)


def _get(url, **params):
    global _next_request
    # 快速响应或批量错误时也控制请求频率。缓存命中不进入这里。
    with _PACE_LOCK:
        now = time.monotonic()
        start = max(now, _next_request)
        _next_request = start + 0.2
    if start > now:
        time.sleep(start - now)
    # 每个扫描线程复用自己的连接。避免逐只创建 TLS 连接或并发访问同一 Session。
    if not hasattr(_SESSION, "client"):
        _SESSION.client = requests.Session()
        _SESSION.client.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"})
    response = _SESSION.client.get(url, params=params, timeout=(3, 8))
    if response.status_code == 429:
        with _PACE_LOCK:
            _next_request = max(_next_request, time.monotonic() + 5)
    response.raise_for_status()
    return response


def _jsonp(response):
    text = response.text.strip()
    start = text.find("([")
    if start < 0:
        raise ValueError("新浪数据格式异常")
    return json.JSONDecoder().raw_decode(text, start + 1)[0]


def _symbol(code: str) -> str:
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("无效代码")
    if code.startswith(("92", "4", "8")):
        return "bj" + code
    return ("sh" if code.startswith(("6", "5", "9")) else "sz") + code


def _stocks(items):
    stocks = {}
    for item in items:
        code, name = str(item["code"]), str(item["name"] or "").strip()
        if not name or not code.startswith(("00", "30", "60", "68", "92", "4", "8")):
            continue
        ticker = _symbol(code)
        if ticker == item.get("symbol", ticker):
            stocks[code] = {"symbol": code, "name": name}
    return stocks


def _live_list(cancelled):
    total = int(_get(_COUNT, node="hs_a").json())
    if not _MIN_STOCKS <= total <= 15_000:
        raise ValueError("全 A 计数异常")
    # 与 ETF 榜使用同一新浪简表，一次请求通常即可取全。如被限制页长，
    # 以实际页长续取。按代码排序，避免盘中按成交额换位导致重漏。
    stocks = {}
    page_size = total
    for page in range(1, 151):
        if cancelled():
            raise CancelledError
        items = _jsonp(_get(_LIST, node="hs_a", sort="symbol", asc=1, page=page, num=page_size))
        if page == 1:
            page_size = len(items)
        if not items or len(items) != min(page_size, total - len(stocks)):
            raise ValueError("全 A 名单缺页")
        before = len(stocks)
        stocks.update(_stocks(items))
        if len(stocks) != before + len(items):
            raise ValueError("全 A 名单重复或格式错误")
        if len(stocks) == total:
            if {_symbol(code)[:2] for code in stocks} != {"sh", "sz", "bj"}:
                raise ValueError("全 A 名单缺少交易所")
            return list(stocks.values())
    raise ValueError("全 A 名单未取全")


def market_universe(cancelled=lambda: False) -> tuple[list[dict], dict]:
    """仅完整名单可标记为实时全 A。取不到时显式降级到仓库的沪深快照。"""
    if cancelled():
        raise CancelledError
    try:
        stocks = _live_list(cancelled)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        if cancelled():
            raise CancelledError from exc
        logger.warning("全 A 实时名单校验失败，尝试本地名单：%s", type(exc).__name__)
        try:
            stocks = list(_stocks(json.loads(_LOCAL_LIST.read_text(encoding="utf-8"))).values())
            if len(stocks) < _MIN_STOCKS:
                raise ValueError("静态名单过少")
        except (OSError, ValueError, TypeError, KeyError) as local_error:
            raise RuntimeError("无法获取完整市场名单，请稍后重试") from local_error
        return stocks, {"source": "本地沪深 A 股快照",
                        "warning": "实时名单未取全，已改用本地沪深快照。未覆盖北交所，可能遗漏新股或包含已退市标的。"}
    if cancelled():
        raise CancelledError
    return stocks, {"source": "新浪财经 · 沪深京 A 股（含 ST）", "warning": ""}


def _turnover(row):
    # 腾讯 newfqkline 第八列为当日换手率（%），第七列可含分红信息。
    # 市场间成交量有手/股之别，且流通股本会变，不能用最新股本回推历史。
    if len(row) < 8 or type(row[7]) not in (str, float, int):
        return None
    try:
        percent = float(row[7])
    except (ValueError, OverflowError):
        return None
    # 零值可能是占位或低于数据源精度，重复交易可使 ETF 换手超过 100%。
    # 这两种情况均不能作为筹码置换比例，保留缺数而不做截断。
    return percent / 100 if 0 < percent <= 100 else None


def _daily_rows(symbol, url):
    result = _get(url, param=f"{symbol},day,,,640,qfq").json()
    if not isinstance(result, dict) or str(result.get("code", 0)) != "0":
        raise ValueError("腾讯日线不可用")
    stock = result["data"][symbol]
    raw = isinstance(stock, dict) and (stock.get("qfqday") or stock.get("day"))
    if not raw or not all(isinstance(row, list) and len(row) >= 6 for row in raw):
        raise ValueError("腾讯日线格式异常")
    return [[a[0], a[1], a[3], a[4], a[2], a[5], _turnover(a) if url == _TENCENT else None]
            for a in raw]


def _fetch_rows(symbol, timeframe):
    if timeframe == "1d":
        try:
            return _daily_rows(symbol, _TENCENT)
        except _QUOTE_ERRORS:
            # 原有源保留信号、趋势、箱体分析，不把缺失换手当成 0。
            if not symbol.startswith("bj"):
                return _daily_rows(symbol, _TENCENT_LEGACY)
    # 旧版腾讯北交所日线只有一根，继续用新浪日棒和前复权因子兜底。
    hourly = timeframe == "60m"
    data = _jsonp(_get(_BARS, symbol=symbol, scale=60 if hourly else 240,
                       ma="no", datalen=1023 if hourly else 640))
    rows = [[a["day"], a["open"], a["high"], a["low"], a["close"], a["volume"]] for a in data]
    if not hourly and rows:
        text = _get(f"https://finance.sina.com.cn/realstock/company/{symbol}/qfq.js").text
        rates = json.JSONDecoder().raw_decode(text.partition("=")[2].lstrip())[0]["data"]
        factors = pd.Series({a["d"]: float(a["f"]) for a in rates}).sort_index()
        # 除权日起采用新的前复权因子，成交量不调整。因子缺失不能冒用未复权价。
        aligned = factors.reindex([a[0] for a in rows], method="ffill").to_numpy()
        if not np.isfinite(aligned).all() or (aligned <= 0).any():
            raise ValueError("前复权因子不完整")
        for row, factor in zip(rows, aligned):
            row[1:5] = [float(value) / factor for value in row[1:5]]
            row.append(None)
    return rows


def _frame(rows, timeframe):
    if not rows or not isinstance(rows, list):
        raise ValueError("无行情")
    frame = pd.DataFrame(rows, columns=_DAILY_COLUMNS if timeframe == "1d" else _COLUMNS)
    if timeframe == "1d":
        rates = pd.to_numeric(frame["turnover"], errors="coerce").astype(float)
        frame["turnover"] = rates.where((rates > 0) & (rates <= 1))
    dates = pd.to_datetime(frame["date"], errors="raise")
    # 来源错把日线作为小时线时必须报缺失，不能把两者混作同周期。
    if timeframe == "60m":
        if not dates.dt.strftime("%H:%M").isin(["10:30", "11:30", "14:00", "15:00"]).all():
            raise ValueError("小时线时间不符")
    elif not dates.eq(dates.dt.normalize()).all():
        raise ValueError("日线时间不符")
    frame["date"] = dates
    values = frame[_COLUMNS[1:]].astype(float)
    if not np.isfinite(values.to_numpy()).all():
        raise ValueError("行情数值异常")
    frame[_COLUMNS[1:]] = values
    valid = (values > 0).all(axis=1) & (values.high >= values.low)
    frame = frame[valid & dates.ge("2024-01-01")].drop_duplicates("date", keep="last")
    if frame.empty:
        raise ValueError("无有效行情")
    return frame.sort_values("date").reset_index(drop=True)


def _slot(now: datetime):
    minute = now.hour * 60 + now.minute
    phase = "pre" if minute < 570 else ("close" if minute >= 900 else str(minute // 15))
    return now.strftime("%Y%m%d") + phase


def _save(path, slot, rows):
    # 独立于原有逐日 pickle 缓存，每个代码和周期只保留一份，避免全市场每天增量堆积。
    content = gzip.compress(json.dumps([slot, rows], separators=(",", ":")).encode(), compresslevel=1)
    if len(content) > 64 * 1024:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def load_bars(symbol: str, timeframe: str, refresh: bool) -> pd.DataFrame:
    """日线 turnover 为 (0,1] 的逐日换手比例，缺失为 NaN。分钟线不填换手。"""
    if timeframe not in ("1d", "60m"):
        raise ValueError("仅支持日线和 60 分钟线")
    ticker = _symbol(symbol)
    path = Path(cache.CACHE_DIR) / "overview" / f"{ticker}_{timeframe}.json.gz"
    slot = _slot(datetime.now(_SHANGHAI))
    if timeframe == "1d":
        slot = "turnover-v1:" + slot  # 旧日线只有六列，不复用旧缓存。
    if cache.ENABLE_DISK_CACHE and not refresh:
        try:
            with gzip.open(path, "rb") as f:
                saved_slot, rows = json.loads(f.read(512 * 1024))
            if saved_slot == slot:
                return _frame(rows, timeframe)
        except (OSError, EOFError, zlib.error, TypeError, ValueError, KeyError):
            pass
    try:
        rows = _fetch_rows(ticker, timeframe)
        frame = _frame(rows, timeframe)
    except _QUOTE_ERRORS:
        return pd.DataFrame(columns=_DAILY_COLUMNS if timeframe == "1d" else _COLUMNS)
    if cache.ENABLE_DISK_CACHE:
        try:
            _save(path, slot, rows)
        except OSError:
            logger.warning("无法写入综合扫描行情缓存")
    return frame
