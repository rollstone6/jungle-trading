"""索引优化后，未买入的股票仍参与交易日历。"""
import pandas as pd

from app.quant.backtesting.engine import BacktestConfig, UnifiedBacktester


def test_suspended_order_uses_full_calendar_and_best_score():
    days = pd.bdate_range("2025-01-06", periods=5)
    bars = pd.DataFrame(dict(date=days, open=10., high=10., low=10., close=10.))
    prices = {"600001": bars.drop(index=1), "600002": bars, "600003": bars}
    signals = {
        "600001": pd.DataFrame({"date": [days[0]] * 2, "score": [9, 1]}),
        "600002": pd.DataFrame({"date": [days[1]], "score": [5]}),
    }
    result = UnifiedBacktester(BacktestConfig(max_positions=1)).run(prices, signals)
    assert result["execution_stats"]["suspension_defers"] == 1
    assert list(result["trades"].symbol) == ["600001"]
    assert result["trades"].iloc[0].entry_date == days[2]
    assert list(result["dropped_signals"].symbol) == ["600002"]


def test_no_signal_symbol_supplies_missing_day_and_window_boundary():
    days = pd.bdate_range("2025-01-06", periods=6)
    bars = pd.DataFrame(dict(date=days, open=10., high=10., low=10., close=10.))
    prices = {"600001": bars.drop(index=2), "600002": bars}
    signals = {"600001": pd.DataFrame({"date": days[[0, 1, 4]]})}
    result = UnifiedBacktester().run(prices, signals, days[1], days[4])
    assert list(result["equity_curve"].date) == list(days[1:5])
    assert result["execution_stats"]["suspension_defers"] == 1
    assert result["trades"].iloc[0].entry_date == days[3]
    assert result["execution_stats"]["suspension_expired"] == 0
