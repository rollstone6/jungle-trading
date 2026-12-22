"""指数估值均值回归 — 数据服务 + 策略复刻回测

数据：乐咕乐股 PE 序列（akshare stock_index_pe_lg，月频快照，2005 至今）
    + 新浪指数日线收盘（stock_zh_index_daily），PE 前向填充到日频。
指标：当前 PE、滚动 10 年均值、溢价 %、历史分位、理论均值回归回撤 = 均值/当前 - 1。
策略复刻：PE 高于滚动均值 X% → 减仓；溢价回落到 Y% 以内 → 再进入。对比一直持有。
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

import pandas as pd

from app.services.valuation_signals import METHODS, features, simulate, summarize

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
    out["date"] = pd.to_datetime(out["date"])
    out = out.dropna(subset=["pe"]).sort_values("date").reset_index(drop=True)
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
    return out.sort_values("date").reset_index(drop=True)


def build_daily(symbol: str) -> pd.DataFrame:
    """在 to_thread 中调用（纯同步）。
    合成日频表：date / close / pe / roll_mean / premium / percentile"""
    pe_m = _fetch_pe_monthly(symbol)
    code = PE_INDEXES.get(symbol, "000300")
    px = _fetch_index_daily(code)
    df = px.copy()
    # PE 序列前向填充到日频
    df = pd.merge_asof(df, pe_m.sort_values("date"), on="date", direction="backward")
    df = df.dropna(subset=["pe", "close"]).reset_index(drop=True)
    # 滚动 10 年（约 2440 交易日）PE 均值
    df["roll_mean"] = df["pe"].rolling(2440, min_periods=600).mean()
    # 当前 PE 在全部历史中的分位
    df["percentile"] = df["pe"].expanding(min_periods=120).apply(
        lambda x: float((x <= x.iloc[-1]).mean()))
    df["premium"] = df["pe"] / df["roll_mean"] - 1.0
    return df


def snapshot(df: pd.DataFrame) -> dict:
    """最新一行的均值回归体检"""
    last = df.dropna(subset=["roll_mean"]).iloc[-1]
    cur_pe = float(last["pe"])
    mean_pe = float(last["roll_mean"])
    reversion_dd = mean_pe / cur_pe - 1.0 if cur_pe > 0 else 0.0
    return {
        "date": last["date"].strftime("%Y-%m-%d"),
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


def _load_df_cached(symbol: str) -> pd.DataFrame:
    """6 小时内用磁盘缓存的日频合成表，避免反复打 akshare"""
    cp = _cache_path(symbol)
    if cp.exists() and (datetime.now().timestamp() - cp.stat().st_mtime) < CACHE_TTL_HOURS * 3600:
        return pd.read_pickle(cp)
    df = build_daily(symbol)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    df.to_pickle(cp)
    return df


async def get_valuation(symbol: str, exit_premium: float = 0.5,
                        reenter_premium: float = 0.1, exit_ratio: float = 1.0,
                        method: str = "premium") -> dict:
    df = await asyncio.to_thread(_load_df_cached, symbol)
    snap = snapshot(df)
    frame, bt, comparison = await asyncio.to_thread(
        _backtests, df, method, exit_premium, reenter_premium, exit_ratio)
    # Keep actual trading dates in weekly samples and always include event dates.
    weekly = frame.groupby(frame["date"].dt.to_period("W"), sort=False).tail(1)
    event_days = {e["date"] for e in bt["event_marks"]}
    points = frame[frame.index.isin(weekly.index) | frame["date"].dt.strftime("%Y-%m-%d").isin(event_days)]
    chart = [{"date": f"{r.date:%Y-%m-%d}", "pe": round(r.pe, 2), "mean": round(r.roll_mean, 2)}
             for r in points.itertuples(index=False)]
    return {"symbol": symbol, "snapshot": snap, "backtest": bt, "comparison": comparison,
            "chart": chart, "indexes": list(PE_INDEXES),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
