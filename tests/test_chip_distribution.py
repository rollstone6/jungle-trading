"""Synthetic daily bars only. No quote provider, database or account is needed."""

import numpy as np
import pandas as pd
import pytest

from app.quant.utils.chip_distribution import ChipDistributionAnalyzer
from app.services import quant_scan


def test_flat_and_sub_grid_sessions_each_distribute_one_unit():
    analyzer = ChipDistributionAnalyzer()
    prices = np.array([10., 10.05, 10.10, 10.15])
    rows = analyzer._triangle_distribution_matrix(
        np.array([10., 10.01, 10., 10.06, 10.]), np.array([10., 10.02, 10.05, 10.08, 10.15]), prices
    )
    np.testing.assert_allclose(rows.sum(axis=1), 1)
    np.testing.assert_array_equal(rows[:4].argmax(axis=1), [0, 0, 0, 1])
    np.testing.assert_allclose(rows[-1], [0, .5, .5, 0], atol=1e-12)


def test_narrow_day_contributes_to_turnover_and_no_trades_give_no_distribution():
    analyzer = ChipDistributionAnalyzer()
    data = pd.DataFrame({
        "low": [10.] * 9 + [10.18], "high": [10.] * 9 + [10.19],
        "volume": [100.] * 10, "turnover": [.5] * 10,
    })
    prices, dist = analyzer.calc_chip_distribution(data)
    assert np.sum(dist) == pytest.approx(1)
    assert prices[dist.argmax()] == pytest.approx(10.2)
    assert dist.max() == pytest.approx(.5 / (1 - .5 ** 10))
    assert analyzer.calc_chip_distribution(data.assign(volume=0)) == (None, None)


def test_chart_aggregates_every_price_and_compares_both_dates_on_one_grid(monkeypatch):
    dates = pd.bdate_range("2026-01-01", periods=35)
    frame = pd.DataFrame({"date": dates, "close": 10.41})
    monkeypatch.setattr(quant_scan, "_fetch_daily", lambda symbol: frame)

    def distribution(self, df):
        # The 241-point series used to lose the peak on odd indices when sampling by twos.
        prices = np.arange(241) * .01 + (10. if len(df) == 35 else 9.8)
        weights = np.zeros_like(prices)
        weights[41 if len(df) == 35 else 61] = .95
        weights[-1] = .05
        return prices, weights

    monkeypatch.setattr(ChipDistributionAnalyzer, "calc_chip_distribution", distribution)
    result = quant_scan.chip_detail("600001")
    grids = []
    for payload in (result, result["previous"]):
        points = payload["distribution"]
        assert len(points) == 120
        assert sum(point["ratio"] for point in points) == pytest.approx(100)
        peak = max(points, key=lambda point: point["ratio"])
        assert peak["ratio"] == pytest.approx(95)
        assert peak["price"] == pytest.approx(10.41, abs=.012)
        assert payload["metrics"]["peak_price"] == pytest.approx(10.41)
        grids.append([point["price"] for point in points])
    assert grids[0] == grids[1]
    assert grids[0][0] == 9.8 and grids[0][-1] == 12.4
