"""将信号中心的日线策略原样接入统一回测器。"""
from __future__ import annotations

import math

import pandas as pd

from app.quant.backtesting.engine import BacktestConfig, UnifiedBacktester
from app.quant.config import StrategyConfig
from app.quant.strategies import STRATEGY_REGISTRY

SUPPORTED_STRATEGIES = ("breakout", "mean_reversion", "ma_cross")
STRATEGY_LABELS = {
    "breakout": "突破回踩（信号同源）",
    "mean_reversion": "均值回归（信号同源）",
    "ma_cross": "双均线交叉（信号同源）",
}


def _finite(value: float, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}需为数字") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label}需为有限数字")
    return number


def run_signal_backtest(klines, code: str, strategy: str,
                        initial_cash=100000, commission=0.001):
    """使用与扫描完全相同的策略生成信号，再按次日开盘规则成交。"""
    if strategy not in SUPPORTED_STRATEGIES:
        raise ValueError("该信号没有同规则日线回测；请勿用其他策略代替")
    initial_cash = _finite(initial_cash, "初始资金")
    commission = _finite(commission, "手续费率")
    if initial_cash <= 0:
        raise ValueError("初始资金需大于 0")
    if not 0 <= commission <= 0.01:
        raise ValueError("手续费率需在 0 到 0.01 之间")
    if not klines or len(klines) < 30:
        raise ValueError("K线数据不足，至少需要30根")

    frame = pd.DataFrame(klines).copy()
    required = {"date", "open", "high", "low", "close", "volume"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"行情缺少字段：{sorted(missing)}")
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.normalize()
    for column in required - {"date"}:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = (frame.dropna(subset=list(required))
             .sort_values("date").drop_duplicates("date").reset_index(drop=True))
    if len(frame) < 30:
        raise ValueError("有效 K 线不足，至少需要30根")

    engine = STRATEGY_REGISTRY[strategy](StrategyConfig(signal_timeframe="1d"))
    signal_frame = engine.scan_signals(frame.copy(), symbol=code)
    signals = signal_frame.to_backtest_format(code)
    config = BacktestConfig(
        initial_cash=initial_cash,
        position_fraction=1.0,
        max_positions=1,
        commission_rate=commission,
    )
    result = UnifiedBacktester(config).run({code: frame}, {code: signals})
    metrics = result["metrics"]
    equity = result["equity_curve"]
    dates = frame["date"].dt.strftime("%Y-%m-%d").tolist()
    first_close = float(frame["close"].iloc[0])
    last_close = float(frame["close"].iloc[-1])
    benchmark_return = (last_close / first_close - 1) * 100 if first_close else 0.0
    # 与统一回测图保持相同的蜡烛序和成交标记。信号日可能早于成交日，
    # 未成交信号不应出现在图中。保留旧接口的收盘价和基准曲线。
    fills = []
    for trade in result["trades"].itertuples(index=False):
        fills.append({"dt": trade.entry_date.strftime("%Y-%m-%d"),
                      "type": "buy", "price": trade.entry_price})
        fills.append({"dt": trade.exit_date.strftime("%Y-%m-%d"),
                      "type": "sell", "price": trade.exit_price,
                      "settlement": trade.exit_reason == "回测结束"})
    chart = {
        "dates": dates,
        "ohlc": frame[["open", "close", "low", "high"]].to_numpy(dtype=float).round(4).tolist(),
        "signals": fills,
        "values": frame["close"].astype(float).round(4).tolist(),
        "equity": equity["equity"].astype(float).round(2).tolist(),
        "benchmark": (frame["close"] / first_close * initial_cash).round(2).tolist(),
    }
    return {
        "success": True,
        "initial_cash": initial_cash,
        "final_value": round(float(equity["equity"].iloc[-1]), 2),
        "total_return": round(float(metrics["total_return"]) * 100, 2),
        "annual_return": round(float(metrics["annual_return"]) * 100, 2),
        "sharpe_ratio": metrics["sharpe"],
        "max_drawdown": round(abs(float(metrics["max_drawdown"])) * 100, 2),
        "total_trades": metrics["trade_count"],
        "win_rate": round(float(metrics["win_rate"]) * 100, 2),
        "start_date": dates[0],
        "end_date": dates[-1],
        "total_days": len(frame),
        "sample_signals": len(signals),
        "benchmark_return": round(benchmark_return, 2),
        "commission_rate": commission,
        "fee_model": (
            f"单边佣金 {commission:.4%}，最低 {config.minimum_commission:g} 元；"
            f"卖出印花税 {config.sell_stamp_duty:.4%}；"
            f"双边滑点 {config.slippage_rate:.4%}"
        ),
        "out_of_sample": None,
        "validation_note": "未执行样本外验证（当前为全样本回测）",
        "execution_stats": result["execution_stats"],
        "chart": chart,
    }
