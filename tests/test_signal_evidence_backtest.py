"""Offline regression for signal evidence and same-rule daily backtests."""

import pandas as pd
import pytest

from app.quant.core.signal import Signal, SignalFrame
from app.services import quant_scan, signal_backtest


def bars(count=80):
    dates = pd.bdate_range("2026-01-01", periods=count)
    close = [10 + i / 10 for i in range(count)]
    return [{"date": d.strftime("%Y-%m-%d"), "open": c - 0.05,
             "high": c + 0.2, "low": c - 0.2, "close": c, "volume": 10000}
            for d, c in zip(dates, close)]


def test_historical_samples_filters_direction_and_excludes_current():
    frame = pd.DataFrame([
        {"date": pd.Timestamp("2026-01-01"), "side": "买入"},
        {"date": pd.Timestamp("2026-01-02"), "side": "卖出"},
        {"date": pd.Timestamp("2026-01-03"), "side": "买入"},
        {"date": pd.Timestamp("2026-01-04"), "side": "买入"},
    ])
    result = quant_scan._historical_samples(frame, pd.Timestamp("2026-01-04"), "买入")
    assert result["count"] == 2
    assert result["start"] == "2026-01-01"
    assert result["end"] == "2026-01-03"
    assert "不代表收益统计" in result["note"]
    assert "少于 10 次" in result["note"]


def test_ma_evidence_uses_real_trigger_values():
    row = {"ma": "MA8/MA24", "fast_value": 12.34, "slow_value": 12.2,
           "prev_fast": 12.0, "prev_slow": 12.1, "vol60": 40, "er120": .2}
    evidence = quant_scan._signal_evidence("ma_cross", row, 12.5, quant_scan.StrategyConfig("1d"))
    assert any(e["value"] == "12.34 / 12.2" for e in evidence)
    assert any(e["value"] == "12.0 / 12.1" for e in evidence)


def test_same_rule_backtest_reports_samples_benchmark_fees_and_no_oos(monkeypatch):
    signal_index = 10

    class FakeEngine:
        def __init__(self, config):
            assert config.signal_timeframe == "1d"

        def scan_signals(self, frame, symbol=""):
            return SignalFrame([Signal(date=pd.Timestamp(frame.iloc[signal_index]["date"]),
                                       symbol=symbol, close=11,
                                       strategy_name="fake")])

    monkeypatch.setitem(signal_backtest.STRATEGY_REGISTRY, "breakout", FakeEngine)
    result = signal_backtest.run_signal_backtest(bars(), "600001", "breakout", 100000, 0.0003)
    assert result["success"] is True
    assert result["total_days"] == 80
    assert result["sample_signals"] == 1
    assert result["benchmark_return"] > 0
    assert result["commission_rate"] == 0.0003
    assert "最低 5 元" in result["fee_model"]
    assert result["out_of_sample"] is None
    assert "未执行样本外验证" in result["validation_note"]
    assert len(result["chart"]["equity"]) == 80
    chart = result["chart"]
    assert len(chart["benchmark"]) == len(chart["ohlc"]) == len(chart["dates"]) == 80
    assert chart["ohlc"][11] == [11.05, 11.1, 10.9, 11.3]
    assert chart["signals"][0] == {"dt": bars()[11]["date"], "type": "buy",
                                   "price": round(bars()[11]["open"] * 1.0005, 4)}
    assert chart["signals"][1]["type"] == "sell"
    assert chart["signals"][1]["dt"] > chart["signals"][0]["dt"]
    assert not chart["signals"][1]["settlement"]

    # 临近窗口末尾时只能在最后一根 K 入场。收盘结算与正常卖点分别显示。
    signal_index = -2
    last = signal_backtest.run_signal_backtest(bars(), "600001", "breakout")["chart"]["signals"]
    assert last[0]["dt"] == last[1]["dt"] == bars()[-1]["date"]
    assert last[1]["settlement"]


def test_signal_chart_has_candles_but_no_fills_when_no_trade_is_executed(monkeypatch):
    class NoOrders:
        def __init__(self, config):
            pass

        def scan_signals(self, frame, symbol=""):
            return SignalFrame([])

    monkeypatch.setitem(signal_backtest.STRATEGY_REGISTRY, "ma_cross", NoOrders)
    chart = signal_backtest.run_signal_backtest(bars(), "600001", "ma_cross")["chart"]
    assert chart["signals"] == []
    assert len(chart["ohlc"]) == len(chart["equity"]) == 80
    assert [candle[1] for candle in chart["ohlc"]] == chart["values"]


def test_accumulation_is_not_silently_mapped_to_daily_backtest():
    with pytest.raises(ValueError, match="没有同规则日线回测"):
        signal_backtest.run_signal_backtest(bars(), "600001", "accumulation")


def test_chip_detail_uses_actual_dates_and_previous_trade_day(monkeypatch):
    dates = pd.bdate_range("2026-01-01", periods=35)
    frame = pd.DataFrame({"date": dates, "close": range(35), "open": range(35),
                          "high": range(35), "low": range(35), "volume": [1000] * 35})
    monkeypatch.setattr(quant_scan, "_fetch_daily", lambda symbol: frame)

    class FakeAnalyzer:
        def __init__(self, config): pass
        def calc_chip_distribution(self, df):
            return list(df["close"]), [1 / len(df)] * len(df)
        def calc_concentration(self, prices, dist):
            return {"peak": prices[-1]}
        def _check_filter(self, metrics): return False

    monkeypatch.setattr(quant_scan, "ChipDistributionAnalyzer", FakeAnalyzer)
    result = quant_scan.chip_detail("600001")
    assert result["asOf"] == str(dates[-1].date())
    assert result["previous"]["date"] == str(dates[-2].date())
    assert result["previous"]["close"] == 33
    assert result["previous"]["distribution"]
