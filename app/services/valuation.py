"""指数估值均值回归 — 数据服务 + 策略复刻回测

数据：乐咕乐股 PE 序列（akshare stock_index_pe_lg，月频快照，2005 至今）
    + 新浪指数日线收盘（stock_zh_index_daily），PE 前向填充到日频。
指标：当前 PE、滚动 10 年均值、溢价 %、历史分位、理论均值回归回撤 = 均值/当前 - 1。
策略复刻：PE 高于滚动均值 X% → 减仓；溢价回落到 Y% 以内 → 再进入。对比一直持有。
"""
from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from threading import Lock
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from app.services.valuation_signals import METHODS, features, simulate, summarize

logger = logging.getLogger(__name__)

# 月频观测允许约两周延迟，超过期限停止沿用，防止旧 PE 伪造连续样本。
MAX_PE_AGE_DAYS = 45
CACHE_VERSION = 2
_source_lock = Lock()

# akshare 支持的指数（乐咕 PE 序列）
PE_INDEXES = {
    "沪深300": "000300",
    "上证50": "000016",
    "中证500": "000905",
    "中证1000": "000852",
    "创业板50": "399673",
    "上证红利": "000015",
}


def _fetch_pe_monthly(symbol: str) -> pd.DataFrame:
    """乐咕 PE-TTM 序列：date / pe"""
    import akshare as ak
    df = ak.stock_index_pe_lg(symbol=symbol)
    out = df[["日期", "滚动市盈率"]].rename(columns={"日期": "date", "滚动市盈率": "pe"})
    return out


def _fetch_index_daily(code: str) -> pd.DataFrame:
    """指数日线收盘：date / close。
    2026-11-13 由东财 index_zh_a_hist 切换为新浪 stock_zh_index_daily：
    东财源对本机持续 RemoteDisconnected（全区间/短区间均断连），新浪源 6 指数全验证可用。
    新浪 symbol 需交易所前缀：399xxx 深市(sz)，其余沪市(sh)。"""
    import akshare as ak
    prefix = "sz" if code.startswith("399") else "sh"
    df = ak.stock_zh_index_daily(symbol=f"{prefix}{code}")
    out = df[["date", "close"]].copy()
    out["date"] = pd.to_datetime(out["date"])
    out = out[out["date"] >= pd.Timestamp("2005-01-01")]  # 与原东财口径一致（PE 序列亦自 2005）
    return out


def _observations(raw: pd.DataFrame, column: str) -> pd.DataFrame:
    """按交易日期对齐，同一天以源中最后一条有效记录为准。"""
    df = raw[["date", column]].copy()
    dates = pd.to_datetime(df["date"])
    if dates.dt.tz is not None:
        dates = dates.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    df["date"] = dates.dt.normalize()
    df[column] = pd.to_numeric(df[column], errors="coerce")
    valid = df["date"].notna() & np.isfinite(df[column]) & (df[column] > 0)
    if column == "close" and not valid.all():
        raise ValueError("指数交易日期或收盘价无效，暂停估值回测")
    df = df[valid].drop_duplicates("date", keep="last").sort_values("date")
    if df.empty:
        raise ValueError("未取得有效的指数收盘价或 PE 观测")
    return df.reset_index(drop=True)


def build_daily(symbol: str) -> pd.DataFrame:
    """按交易日向后查找当时已有的 PE 观测，保留观测日期。"""
    # 两个接口都依赖 AkShare，避免冷启动时多个请求并发初始化 V8。
    with _source_lock:
        pe = _observations(_fetch_pe_monthly(symbol), "pe").rename(columns={"date": "pe_date"})
        px = _observations(_fetch_index_daily(PE_INDEXES[symbol]), "close")
    px = px[px["date"] >= pe["pe_date"].iloc[0]]
    if px.empty:
        raise ValueError("指数交易日没有可用的历史 PE 观测")
    df = pd.merge_asof(px, pe, left_on="date", right_on="pe_date", direction="backward")
    expired = (df["date"] - df["pe_date"]).dt.days > MAX_PE_AGE_DAYS
    if expired.iloc[-1]:
        last = df.iloc[-1]
        raise ValueError(f"截至 {last.date:%Y-%m-%d}，最近 PE 观测为 {last.pe_date:%Y-%m-%d}，"
                         f"已超过 {MAX_PE_AGE_DAYS} 天，暂停估值回测")
    # 不可直接删除失效行后拼接前后两段行情，否则“下一交易日”可能跨越数月。
    if expired.any():
        gap_end = expired[expired].index[-1]
        df = df.iloc[gap_end + 1:].reset_index(drop=True)
    if len(df) < 601:
        raise ValueError(f"自 {df.date.iloc[0]:%Y-%m-%d} 起仅有 {len(df)} 个连续有效交易日，"
                         "至少需要 600 日预热及 1 日收益")
    # 滚动 10 年（约 2440 交易日）PE 均值
    df["roll_mean"] = df["pe"].rolling(2440, min_periods=600).mean()
    # 当前 PE 在全部历史中的分位
    # 同值取最大排名，等价于截至当日 <= 当前 PE 的比例，避免逐日遍历历史。
    df["percentile"] = df["pe"].expanding(min_periods=120).rank(method="max", pct=True)
    df["premium"] = df["pe"] / df["roll_mean"] - 1.0
    df.attrs.update(cache_version=CACHE_VERSION, truncated=bool(expired.any()))
    return df


def snapshot(df: pd.DataFrame) -> dict:
    """最新一行的均值回归体检"""
    if df.empty or pd.isna(df["roll_mean"].iloc[-1]):
        raise ValueError("最新交易日缺少有效的估值均值")
    last = df.iloc[-1]
    cur_pe = float(last["pe"])
    mean_pe = float(last["roll_mean"])
    reversion_dd = mean_pe / cur_pe - 1.0 if cur_pe > 0 else 0.0
    return {
        "date": last["date"].strftime("%Y-%m-%d"),
        "pe_date": last["pe_date"].strftime("%Y-%m-%d"),
        "max_pe_age_days": MAX_PE_AGE_DAYS,
        "coverage_start": df["date"].iloc[0].strftime("%Y-%m-%d"),
        "truncated": df.attrs.get("truncated", False),
        "close": round(float(last["close"]), 2),
        "pe": round(cur_pe, 2),
        "pe_10y_mean": round(mean_pe, 2),
        "premium_pct": round(float(last["premium"]) * 100, 1),
        "percentile": round(float(last["percentile"]) * 100, 1),
        "reversion_drawdown_pct": round(reversion_dd * 100, 1),
    }


def _backtests(df, selected, exit_premium, reenter_premium, exit_ratio):
    frame = features(df)
    trials = {}
    for method, label in METHODS.items():
        trial = simulate(frame, method, exit_premium, reenter_premium, exit_ratio)
        trials[method] = {"method": method, "label": label, **summarize(frame, trial)}
    chosen = trials[selected]
    chosen["params"] = {"exit_premium_pct": round(exit_premium * 100, 1),
                        "reenter_premium_pct": round(reenter_premium * 100, 1),
                        "exit_ratio_pct": round(exit_ratio * 100, 1)}
    events = [{k: v for k, v in e.items() if k != "index"} for e in chosen["events"]]
    chosen["event_marks"] = events
    chosen["events"] = events[-30:]
    return frame, chosen, [{k: v for k, v in t.items() if k not in ("events", "event_marks", "params")}
                           for t in trials.values()]


CACHE_DIR = Path(__file__).resolve().parents[2] / "data"
CACHE_TTL_HOURS = 6


def _cache_path(symbol: str) -> Path:
    safe = symbol.replace("/", "_")
    return CACHE_DIR / f"valuation_{safe}.pkl"


def _usable_cache(df: pd.DataFrame) -> bool:
    if not isinstance(df, pd.DataFrame) or df.attrs.get("cache_version") != CACHE_VERSION:
        return False
    if len(df) < 601 or not {"date", "pe_date", "close", "pe", "roll_mean", "premium", "percentile"} <= set(df):
        return False
    dates = df["date"].dt.normalize()
    age = (dates - df["pe_date"]).dt.days
    return (dates.is_monotonic_increasing and dates.is_unique and age.between(0, MAX_PE_AGE_DAYS).all()
            and np.isfinite(df[["close", "pe"]]).all().all()
            and (df[["close", "pe"]] > 0).all().all()
            and np.isfinite(df[["roll_mean", "premium", "percentile"]].iloc[599:]).all().all())


def _load_df_cached(symbol: str) -> pd.DataFrame:
    """旧版本、损坏或已过期的缓存须重新对齐。重建成功后再原子替换。"""
    cp = _cache_path(symbol)
    try:
        if cp.exists() and 0 <= datetime.now().timestamp() - cp.stat().st_mtime < CACHE_TTL_HOURS * 3600:
            cached = pd.read_pickle(cp)
            if _usable_cache(cached):
                return cached
    except Exception as exc:
        logger.warning("估值缓存读取失败，重新拉取 %s (%s)", symbol, type(exc).__name__)
    df = build_daily(symbol)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=CACHE_DIR, delete=False) as f:
            temp = Path(f.name)
        try:
            df.to_pickle(temp)
            saved = temp.stat()
            temp.replace(cp)
            # 此标记仅附在本次返回值上，不写入磁盘。
            df.attrs["_published"] = (cp, saved.st_ino, saved.st_mtime_ns, saved.st_size, CACHE_VERSION)
        finally:
            temp.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("估值缓存写入失败 %s (%s)", symbol, type(exc).__name__)
    return df


# 同一指数的一次刷新只建立一份日线。只缓存已验证、本地快照未变的参数结果。
_locks = {symbol: Lock() for symbol in PE_INDEXES}
_reports = {symbol: OrderedDict() for symbol in PE_INDEXES}


def _snapshot_key(symbol):
    path = _cache_path(symbol)
    try:
        stat = path.stat()
    except OSError:
        return None
    if 0 <= datetime.now().timestamp() - stat.st_mtime < CACHE_TTL_HOURS * 3600:
        return path, stat.st_ino, stat.st_mtime_ns, stat.st_size, CACHE_VERSION


async def get_valuation(symbol: str, exit_premium: float = 0.5,
                        reenter_premium: float = 0.1, exit_ratio: float = 1.0,
                        method: str = "premium") -> dict:
    return await asyncio.to_thread(_report, symbol, exit_premium, reenter_premium, exit_ratio, method)


def _report(symbol, exit_premium, reenter_premium, exit_ratio, method):
    with _locks[symbol]:
        stamp = _snapshot_key(symbol)
        key = (stamp, exit_premium, reenter_premium, exit_ratio, method)
        cache = _reports[symbol]
        if stamp and key in cache:
            cache.move_to_end(key)
            return cache[key]
        df = _load_df_cached(symbol)
        result = _render_report(df, symbol, exit_premium, reenter_premium, exit_ratio, method)
        # 新建数据按临时文件的身份核对。跨进程替换或过期时下次重新验证。
        source = df.attrs.get("_published", stamp)
        if source and source == _snapshot_key(symbol):
            cache[(source, *key[1:])] = result
            if len(cache) > 4:
                cache.popitem(last=False)
        return result


def _render_report(df, symbol, exit_premium, reenter_premium, exit_ratio, method):
    snap = snapshot(df)
    frame, bt, comparison = _backtests(df, method, exit_premium, reenter_premium, exit_ratio)
    # Keep actual trading dates in weekly samples and always include event dates.
    weekly = frame.groupby(frame["date"].dt.to_period("W"), sort=False).tail(1)
    event_days = {e["date"] for e in bt["event_marks"]}
    points = frame[frame.index.isin(weekly.index) | frame["date"].dt.strftime("%Y-%m-%d").isin(event_days)]
    chart = [{"date": f"{r.date:%Y-%m-%d}", "pe": round(r.pe, 2), "mean": round(r.roll_mean, 2)}
             for r in points.itertuples(index=False)]
    return {"symbol": symbol, "snapshot": snap, "backtest": bt, "comparison": comparison,
            "chart": chart, "indexes": list(PE_INDEXES),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
