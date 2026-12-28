"""综合扫描只用传入的行情，按代码独立给出信号、趋势和箱体。"""
import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import pytest

from app.quant.core.signal import Signal, SignalFrame
from app.services import quant_scan as qs


STOCK = {"name": "样本甲", "symbol": "000001"}


def bars(count=80):
    end = pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None).normalize() - pd.Timedelta(days=1)
    price = np.linspace(10., 11., count)
    return pd.DataFrame(dict(date=pd.bdate_range(end=end, periods=count), open=price,
                             high=price + .1, low=price - .1, close=price, volume=10_000))


def test_overview_shares_daily_input_without_fetches_or_mutating_its_source(monkeypatch):
    monkeypatch.setattr(qs, "load_real_data", lambda **kw: pytest.fail("重复拉取行情"))
    raw = bars()
    original = raw.copy()
    review = qs.OverviewEvaluator("breakout", "strong")
    row = review.evaluate(STOCK, raw)
    assert not row["errors"] and row["signal"] is None
    assert row["date"] == raw.date.iloc[-1].date().isoformat()
    assert row["price"] == 11 and row["trend"]["pass"] is True
    assert row["trend"]["detail"]["close"] == row["box"]["current_price"] == 11
    assert row["box"]["box_end_date"] == row["date"]
    assert row["box"]["symbol"] == row["trend"]["symbol"] == row["symbol"]
    assert json.dumps(row, allow_nan=False)
    pd.testing.assert_frame_equal(original, raw)
    # 同一个 evaluator 可被多个工作线程复用，日期倒序及重复行情不能改变计算。
    frame = pd.concat([raw.iloc[::-1], raw.iloc[:1]])
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(lambda _: review.evaluate(STOCK, frame), range(8))) == [row] * 8
    future = raw.tail(1).assign(date=review.end, close=99., high=99.)
    assert review.evaluate(STOCK, pd.concat([raw, future])) == row


@pytest.mark.parametrize("count", [40, 80, 119])
def test_ma_falls_back_without_vol_or_efficiency_and_preserves_its_first_signal(count):
    raw = bars(count)
    if count != 40:
        raw.loc[count - 8:, "close"] = 9.
        raw.loc[count - 8:, "low"] = 8.9
    result = qs.OverviewEvaluator("ma_cross", "strong").evaluate(STOCK, raw)
    signal = result["signal"]
    assert signal["backtestEligible"]
    assert signal["metadata"]["ma"] == "MA10/MA30"
    assert signal["metadata"]["er120"] is None
    if count == 40:
        assert signal["date"] == str(raw.date.iloc[29].date())
        assert signal["metadata"]["prev_slow"] is None
        assert signal["metadata"]["vol60"] is None
        assert result["errors"].keys() == {"box"}
    else:
        assert signal["metadata"]["side"] == "卖出"
        assert signal["historicalSamples"]["count"] == 0
    assert "None" not in str(signal["evidence"])
    json.dumps(result, allow_nan=False)


def test_accumulation_uses_intraday_for_signal_only_and_selects_latest_local_time(monkeypatch):
    review = qs.OverviewEvaluator("accumulation", "oversold")
    daily = bars()
    for missing in (None, daily):
        row = review.evaluate(STOCK, daily, missing)
        assert row["signal"] is None and row["errors"].keys() == {"signal"}
        assert not row["trend"]["pass"] and row["box"]["has_box"]

    intraday = bars(60)
    local = [day + pd.Timedelta(hours=h) for day in daily.date.tail(15) for h in (10, 11, 14, 15)]
    intraday["date"] = pd.DatetimeIndex(local).tz_localize("Asia/Shanghai").tz_convert("UTC")

    def trigger(self, df, symbol, debug):
        assert df.date.tolist() == local
        return SignalFrame([Signal(d, symbol, 10., "吸筹", metadata={"score": 75}) for d in local[-1:-4:-1]])

    monkeypatch.setattr(qs.STRATEGY_REGISTRY["accumulation"], "scan_signals", trigger)
    result = review.evaluate(STOCK, daily, intraday)
    assert not result["errors"] and result["price"] == 11
    signal = result["signal"]
    assert signal["time"] == "15:00" and signal["date"] == result["date"]
    assert signal["historicalSamples"]["count"] == 2 and not signal["backtestEligible"]
    assert signal["evidence"][0]["value"] == 75
    result = review.evaluate(STOCK, None, intraday)
    assert result["signal"] == signal and result["errors"].keys() == {"trend", "box"}


def test_unverified_accumulation_signal_preserves_evidence_and_marks_failure(monkeypatch):
    review = qs.OverviewEvaluator("accumulation", "strong")
    daily = bars()
    minutes = daily.assign(date=[day + pd.Timedelta(hours=h) for day in daily.date.tail(20)
                                 for h in (10, 11, 14, 15)])

    def trigger(self, df, symbol, debug):
        return SignalFrame([Signal(df.date.iloc[-1], symbol, 10., "吸筹",
                                   metadata={"score": 88, "data_error": True})])

    monkeypatch.setattr(qs.STRATEGY_REGISTRY["accumulation"], "scan_signals", trigger)
    row = review.evaluate(STOCK, daily, minutes)
    assert row["signal"]["metadata"]["data_error"] is True
    assert "筹码" in row["errors"]["signal"] and row["signal"]["evidence"]
    assert row["trend"]["pass"] is True and row["box"]["has_box"] is True


def test_missing_short_invalid_and_failed_modules_are_distinct_from_no_match(monkeypatch):
    review = qs.OverviewEvaluator("mean_reversion", "oversold")
    broken = bars()
    broken.loc[0, "close"] = np.nan
    for raw in (None, broken, bars(5)):
        obj = review.evaluate(STOCK, raw)
        assert obj["errors"].keys() == {"trend", "box", "signal"}
        assert all(obj[k] is None for k in obj["errors"])
        json.dumps(obj, allow_nan=False)
    row = review.evaluate(STOCK, bars())
    assert row["errors"].keys() == {"signal"} and "251" in row["errors"]["signal"]

    def fail(frame):
        raise RuntimeError("测试计算失败")

    monkeypatch.setattr(review.box, "detect_box", fail)
    row = review.evaluate(STOCK, bars(251))
    assert row["errors"].keys() == {"box"} and row["trend"]["pass"] is False


def test_recent_signals_use_one_shanghai_calendar_window(monkeypatch):
    review = qs.OverviewEvaluator("breakout", "strong")

    def trigger(self, df, symbol, debug):
        return SignalFrame([Signal(when, symbol, 12., "样本") for when in times])

    monkeypatch.setattr(qs.STRATEGY_REGISTRY["breakout"], "scan_signals", trigger)
    times = [review.cutoff - pd.Timedelta(days=1), review.end]
    raw = bars()
    row = review.evaluate(STOCK, raw)
    assert row["signal"] is None and not row["errors"]
    times.append(review.cutoff)
    signal = review.evaluate(STOCK, raw)["signal"]
    assert signal["date"] == str(review.cutoff.date())
    assert signal["historicalSamples"]["count"] == 1
