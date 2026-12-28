"""同一价格网格上的相邻两日筹码比较。只使用逐日换手率，不能追踪真实持仓。"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.services.market import latest_completed_weekday

HISTORY = 120
MIN_HISTORY = 60
BAND = 0.02
THRESHOLD_PP = 3.0
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def unavailable(reason):
    return {"available": False, "triggered": False, "confirmed": False, "reason": reason}


def compare_chips(df, analyzer, *, now=None):
    """返回摘要和 (价格, 前日分布, 当日分布)。全市场只存摘要，详情用同一分布画图。"""
    if df is None or len(df) <= MIN_HISTORY:
        return unavailable(f"至少需要 {MIN_HISTORY + 1} 根日线"), None
    if "turnover" not in df:
        return unavailable("缺少逐日换手率"), None
    frame = df.tail(HISTORY + 1)
    rates = pd.to_numeric(frame["turnover"], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    invalid = np.flatnonzero(~np.isfinite(rates) | (rates <= 0) | (rates > 1))
    if invalid.size:
        start = invalid[-1] + 1
        if len(rates) - start <= MIN_HISTORY:
            return unavailable("近期换手率缺失或超出 (0, 100%]"), None
        frame, rates = frame.iloc[start:], rates[start:]
    days = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    if days.isna().any() or not days.is_monotonic_increasing or not days.is_unique:
        return unavailable("日线日期异常"), None
    quotes = frame[["low", "high", "close", "volume"]].to_numpy(dtype=float)
    lows, highs, closes, _ = quotes.T
    if (not np.isfinite(quotes).all() or (quotes <= 0).any()
            or (lows > closes).any() or (highs < closes).any()):
        return unavailable("日线价格或成交量异常"), None
    floor, top = lows.min(), highs.max()
    step = max(floor * analyzer.cfg.chip_price_step, 0.001)
    if top <= floor or (top - floor) / step > 2048:
        return unavailable("价格区间异常"), None
    prices = np.arange(floor, top + step, step)
    trades = analyzer._triangle_distribution_matrix(lows, highs, prices)

    # 历史成交权重 = 当日换手 × 此后至前一日的留存率。先归一，再只推进一个交易日。
    # 独立滚动两次会把旧样本移出窗口或价格网格变化也算成当日换手。
    survival = np.cumprod(1 - rates[-2:0:-1])[::-1]
    weights = rates[:-1] * np.r_[survival, 1.0]
    prior = (trades[:-1] * weights[:, None]).sum(axis=0)
    prior /= prior.sum()
    current = (1 - rates[-1]) * prior + rates[-1] * trades[-1]

    peak = float(prices[current.argmax()])
    lower, upper = peak * (1 - BAND), peak * (1 + BAND)
    band = (prices >= lower) & (prices <= upper)
    above = prices > upper
    old_high, new_high = float(prior[above].sum() * 100), float(current[above].sum() * 100)
    old_peak, new_peak = float(prior[band].sum() * 100), float(current[band].sum() * 100)
    # 只衡量两种净变化同时出现的幅度，不能识别卖方的成本和买方身份。
    strength = max(0.0, min(old_high - new_high, new_peak - old_peak))
    now = now or datetime.now(_SHANGHAI)
    day = days.iat[-1].date()
    reason = ""
    confirmed = day == latest_completed_weekday(now)
    if day > now.date():
        return unavailable("日线日期晚于当前日期"), None
    if not confirmed:
        reason = "盘中估算，收盘后请重扫" if day == now.date() else "非最近收盘工作日，仅供回看"
    elif not lower <= closes[-1] <= upper:
        reason = "收盘价不在主峰区间"
    elif strength + 1e-10 < THRESHOLD_PP:
        reason = "两项净变化未同时达到阈值"
    return {
        "available": True, "confirmed": confirmed, "triggered": not reason, "reason": reason,
        "date": day.isoformat(), "previousDate": days.iat[-2].date().isoformat(),
        "history": len(frame) - 1, "thresholdPp": THRESHOLD_PP, "turnoverPct": float(rates[-1] * 100),
        "peak": peak, "lower": lower, "upper": upper, "bandPct": BAND * 100,
        "aboveBefore": old_high, "aboveNow": new_high, "aboveChange": new_high - old_high,
        "peakBefore": old_peak, "peakNow": new_peak, "peakChange": new_peak - old_peak,
        "strengthPp": strength,
    }, (prices, prior, current)
