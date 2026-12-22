"""开盘买单只能使用开盘时可见的信息。"""
import pandas as pd

from app.quant.backtesting.engine import BacktestConfig, UnifiedBacktester


def simulate(close=10, low=10, fraction=0.45, **options):
    dates = pd.date_range("2025-03-03", periods=4)
    flat = pd.DataFrame(dict(date=dates, open=10., high=10., low=10., close=10.))
    first = flat.copy()
    first.loc[2, ["high", "low", "close"]] = [max(10, close), low, close]
    signals = {s: pd.DataFrame({"date": [dates[i]]})
               for i, s in enumerate(["600001", "600002"])}
    config = BacktestConfig(sizing_mode="equity", position_fraction=fraction, **options)
    return UnifiedBacktester(config).run({"600001": first, "600002": flat}, signals)


def test_close_cannot_change_open_quantity():
    def quantity(result):
        trades = result["trades"]
        return trades.loc[trades.symbol == "600002", "quantity"].item()
    flat, rising = simulate(), simulate(close=10.6)
    assert quantity(flat) == quantity(rising)
    assert rising["equity_curve"].iloc[2].equity > flat["equity_curve"].iloc[2].equity


def test_intraday_stop_cannot_free_opening_slot():
    result = simulate(low=9.5, max_positions=1)
    assert list(result["trades"].symbol) == ["600001"]
    assert result["execution_stats"]["position_cap_skips"] == 1
    assert result["equity_curve"].iloc[2].positions == 0


def test_intraday_sale_cannot_finance_opening_order():
    result = simulate(low=9.5, fraction=1.0)
    assert list(result["trades"].symbol) == ["600001"]
    assert result["execution_stats"]["cash_starved_skips"] == 1


def test_sector_budget_uses_opening_prices():
    options = dict(max_sector_exposure_pct=0.6,
                   sector_map={"600001": "A", "600002": "A"})
    flat = simulate(**options)["trades"]
    rising = simulate(close=10.6, **options)["trades"]
    assert flat.loc[flat.symbol == "600002", "quantity"].item() == (
        rising.loc[rising.symbol == "600002", "quantity"].item()
    )
