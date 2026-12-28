"""用可手算的单价交易日验证上方筹码和主峰区间，不依赖在线行情。"""
from datetime import datetime
import json

import numpy as np
import pandas as pd
import pytest

from app.quant.utils import ChipDistributionAnalyzer
from app.services import quant_scan
from app.services.chip_shift import compare_chips


CLOSE = datetime(2026, 12, 28, 15)
ANALYZER = ChipDistributionAnalyzer()


def sample(upper=12., last=10.):
    p = [upper] * 110 + [10.] * 10 + [last]
    return pd.DataFrame({"date": pd.bdate_range(end=CLOSE.date(), periods=len(p)),
                         "open": p, "low": p, "high": p, "close": p, "turnover": .10, "volume": 1000})


def test_shift_matches_manual_survival_weights_and_one_session_change():
    df = sample()
    shift, (prices, prior, new) = compare_chips(df, ANALYZER, now=CLOSE)
    assert shift["triggered"] and shift["confirmed"]
    assert (shift["previousDate"], shift["date"]) == ("2026-12-25", "2026-12-28")
    high = .9 ** 10 * (1 - .9 ** 110) / (1 - .9 ** 120)
    np.testing.assert_allclose([prior.sum(), new.sum()], [1, 1])
    assert shift["aboveBefore"] == pytest.approx(100 * high)
    assert shift["aboveNow"] == pytest.approx(90 * high)
    assert shift["strengthPp"] == pytest.approx(10 * high)
    assert shift["aboveChange"] == pytest.approx(-shift["peakChange"])
    assert shift["peak"] == pytest.approx(10)
    assert prices[new.argmax()] == shift["peak"]
    # Today can turn over more than 50%. It should not be capped at 50% or entered as percent.
    df.loc[120, "turnover"] = .8
    stronger, _ = compare_chips(df, ANALYZER, now=CLOSE)
    assert stronger["strengthPp"] == pytest.approx(80 * high)
    json.dumps(stronger, allow_nan=False)


def test_threshold_requires_both_changes_and_a_close_in_the_band():
    lower_only, _ = compare_chips(sample(8.), ANALYZER, now=CLOSE)
    assert lower_only["peakChange"] > 3 and lower_only["strengthPp"] == 0
    away, _ = compare_chips(sample(last=9.), ANALYZER, now=CLOSE)
    assert away["aboveChange"] < -3 and away["peakChange"] < 0
    df = sample()
    df.loc[120, ["low", "high", "close", "turnover"]] = [9.6, 10.4, 10.4, .4]
    outside, _ = compare_chips(df, ANALYZER, now=CLOSE)
    assert outside["strengthPp"] > 3 and "收盘价" in outside["reason"]
    df = sample()
    df.loc[120, "turnover"] = .01
    small, _ = compare_chips(df, ANALYZER, now=CLOSE)
    assert 0 < small["strengthPp"] < 3
    for x in [lower_only, away, outside, small]:
        assert x["available"] and not x["triggered"]


@pytest.mark.parametrize("invalid", [0., 1.01, np.nan, np.inf, -1])
def test_missing_turnover_never_imputed(invalid):
    df = sample()
    df.loc[60, "turnover"] = invalid
    unavailable, pair = compare_chips(df, ANALYZER, now=CLOSE)
    assert not unavailable["available"] and not unavailable["triggered"] and pair is None
    df = sample()
    df.loc[59, "turnover"] = invalid
    assert compare_chips(df, ANALYZER, now=CLOSE)[0]["history"] == 60
    df.loc[120, "turnover"] = invalid
    assert not compare_chips(df, ANALYZER, now=CLOSE)[0]["available"]
    assert not compare_chips(df.drop(columns="turnover"), ANALYZER, now=CLOSE)[0]["available"]


def test_time_and_data_quality_gates():
    df = sample()
    for now in (CLOSE.replace(hour=14), CLOSE.replace(day=29), CLOSE.replace(day=27)):
        shift, _ = compare_chips(df, ANALYZER, now=now)
        assert not shift["confirmed"] and not shift["triggered"]
    assert compare_chips(df, ANALYZER, now=CLOSE.replace(day=29, hour=8))[0]["triggered"]
    for field, value in (("low", 11.), ("date", df.date.iat[-2]), ("volume", 0.), ("close", np.nan)):
        broken = df.copy()
        broken.loc[120, field] = value
        assert not compare_chips(broken, ANALYZER, now=CLOSE)[0]["available"]


def test_scan_and_detail_use_identical_shift_and_distribution(monkeypatch, tmp_path):
    df = sample()
    monkeypatch.setattr(quant_scan, "compare_chips", lambda df, a: compare_chips(df, a, now=CLOSE))
    monkeypatch.setattr(quant_scan, "DATA_DIR", tmp_path)
    stock = {"symbol": "600001", "name": "样本"}
    monkeypatch.setattr(quant_scan, "_pool", lambda: [stock])
    monkeypatch.setattr(quant_scan.overview_market, "load_bars", lambda *_: df)
    detail = quant_scan.live_chip_detail(stock["symbol"])
    result = quant_scan.scan_chip()["stocks"][0]
    evaluator = quant_scan.OverviewEvaluator("breakout", "strong")
    evaluator.end = pd.Timestamp("2026-12-29")
    row = evaluator.evaluate(stock, df)
    shift = detail["chipShift"]
    assert shift["triggered"] and shift == result["chipShift"] == row["chipShift"]
    assert detail["metrics"] == result["metrics"]
    for key, chart in (("peakBefore", detail["previous"]), ("peakNow", detail)):
        ratio = sum(r["ratio"] for r in chart["distribution"] if shift["lower"] <= r["price"] <= shift["upper"])
        assert ratio == pytest.approx(shift[key], abs=1e-5)
