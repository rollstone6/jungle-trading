"""离线回归，校验批量取数、扫描和参数回测的结果与时序。"""
import asyncio

import numpy as np
import pandas as pd
import pytest

from app.quant import batch
from app.quant.config import StrategyConfig
from app.quant.strategies.breakout import BreakoutPullbackEngine
from app.quant.utils.chip_peaks import chip_path, _segment_ratios, _valley_segment_starts
from app.services import param_sweep


def test_sweep_batches_are_bounded_deduplicated_and_keep_order(monkeypatch):
    active = peak = 0
    calls = []

    async def daily(code, *, days, full_date):
        nonlocal active, peak
        calls.append((code, days, full_date))
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        if code == "3":
            raise TimeoutError
        return [{"code": code}]

    monkeypatch.setattr(batch, "fetch_kline_tencent", daily)
    stocks = [{"symbol": str(i), "name": str(i)} for i in range(9)]
    pool, bars = asyncio.run(batch.fetch_sweep(stocks + [{"symbol": "3", "name": "duplicate"}], "1d"))
    assert pool == stocks
    assert list(bars) == [s["symbol"] for s in stocks]
    assert calls == [(str(i), 550, True) for i in range(9)]
    assert peak == 4 and bars["3"] == [] and bars["8"] == [{"code": "8"}]


def test_minute_sweep_uses_requested_period(monkeypatch):
    async def minutes(code, *, scale):
        return [{"code": code, "scale": scale}]

    monkeypatch.setattr(batch, "fetch_kline_sina_minute", minutes)
    _, bars = asyncio.run(batch.fetch_sweep([{"symbol": "sample"}], "30m"))
    assert bars["sample"] == [{"code": "sample", "scale": 30}]


@pytest.mark.parametrize(("period", "days"), [("1d", [75, 76]), ("60m", [76])])
def test_breakout_box_excludes_breakout_bar_and_waits_for_confirmation(period, days):
    dates = pd.bdate_range("2025-01-01", periods=92)
    df = pd.DataFrame(dict(date=dates, open=10., high=10.1, low=9.9, close=10., volume=100.))
    df.loc[74, ["high", "low", "close", "volume"]] = [10.5, 10., 10.4, 1500.]
    df.loc[75:76, ["high", "low", "close"]] = [10.2, 10., 10.12]
    df.loc[77:, ["high", "low", "close"]] = [9.2, 9., 9.1]
    df.index = df.index * 3 + 100
    engine = BreakoutPullbackEngine(StrategyConfig(period))
    result = engine.scan_signals(df.copy(), "sample").df
    assert result.date.tolist() == dates[days].tolist()
    assert result.box_high.tolist() == [10.1] * len(days)
    assert result.box_low.tolist() == [9.9] * len(days)
    assert result.stop_loss.tolist() == [9.82] * len(days)
    prefix = engine.scan_signals(df.iloc[:77].copy(), "sample").df
    pd.testing.assert_frame_equal(prefix, result)


def test_chip_prefix_sums_keep_daily_peak_and_concentration_values():
    prices = np.array([10, 10.5, 11, 12, 11, 10] * 33)
    df = pd.DataFrame(dict(high=prices + .35, low=prices - .35,
                           volume=[100, 150, 300, 0, 100, 200] * 33))
    df.loc[::13, "low"] = df.loc[::13, "high"]
    result = chip_path(df, 4000)
    # 原始逐日扫描的参考值，覆盖一字板、零成交和多峰。
    days = [80, 81, 104, 145, 197]
    np.testing.assert_allclose(result["conc_90"][days], [12.91479821, 12.91479821, 13.9161463, 13.05530372, 13.99103139])
    np.testing.assert_allclose(result["peak_ratio"][days], [49.32275121, 49.32275121, 31.32121347, 44.4023347, 34.66737521])
    np.testing.assert_allclose(result["second_ratio"][days], [.5719421, .5719421, .90121048, .70413044, .85921056])
    assert _valley_segment_starts(np.arange(6., 0., -1)).tolist() == [0, 6]


def test_chip_first_bin_is_counted_once_and_single_peak_stays_at_100_percent():
    # 粗网格下第一个价格点最靠近最低一字板。连续一字板先形成单峰，随后出现次峰。
    prices = np.array([10.] * 100 + [11.] * 10)
    df = pd.DataFrame(dict(low=prices, high=prices, volume=100., turnover=.05))
    result = chip_path(df, step_frac=.02)
    assert np.all(result["peak_ratio"][80:100] == 100.)
    assert np.all(result["second_ratio"][80:100] == 0.)
    # 第 101 日，首格原有筹码衰减 5%，新价位只占当日 5% 换手。
    first = (1 - .95 ** 100) * .95
    assert result["peak_ratio"][100] == pytest.approx(100 * first / (first + .05))
    assert result["second_ratio"][100] == pytest.approx(.05 / first)
    assert np.nanmax(result["peak_ratio"]) <= 100.

    dist = np.array([.4, .1, 0., 0., .3, .2, 0.])
    ratios = _segment_ratios(np.r_[0., dist.cumsum()], _valley_segment_starts(dist))
    np.testing.assert_allclose(ratios, [50., 50.])


def test_compact_sweep_matches_backtrader_with_next_open_gaps():
    # 原版 PandasData + 全部分析器的基准结果，开收盘价不同可发现列序错误。
    rng = np.random.default_rng(42)
    n = 143
    close = np.round(20 * np.cumprod(1 + rng.normal(.001, .02, n)), 2)
    opens = np.roll(close, 1) * (1 + rng.normal(0, .007, n))
    opens[0] = 20
    df = pd.DataFrame(dict(close=close, low=np.minimum(close, opens) * .988,
                           open=opens, high=np.maximum(close, opens) * 1.012,
                           volume=rng.integers(25000, 1000000, n)),
                      index=pd.bdate_range("2022-01-01", periods=n))
    expected = {
        (3, 10): (-9.56, 21.15, 37.5, 8),
        (5, 20): (-17.32, 17.52, 0., 3),
        (10, 30): (-12.06, 12.06, 0., 1),
        (20, 60): (0., 0., 0., 0),
    }
    for params, (ret, dd, win, trades) in expected.items():
        assert param_sweep._run_bt_df(df, *params) == dict(
            total_return=ret, max_drawdown=dd, win_rate=win, total_trades=trades)
