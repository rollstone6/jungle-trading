"""上证历史日线滞后、实时补点及跨开收盘刷新，全部使用离线行情。"""
from datetime import datetime, timedelta
from types import SimpleNamespace
import json
import sys

import pandas as pd
import pytest

from app.services import market_sentiment as ms, quant_scan


TODAY = "2026-12-29"
PRIOR = "2026-12-28"


@pytest.fixture
def market(monkeypatch, tmp_path):
    class Clock(datetime):
        hour_now = 14

        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 29, cls.hour_now, 55, tzinfo=tz)

    dates = pd.bdate_range(end=PRIOR, periods=120)
    prices = [120] * 100 + [100] * 19 + [99.003]
    history = pd.DataFrame(dict(date=dates, open=prices, close=prices, low=prices, high=prices))
    feed = {"day": [[PRIOR, 99, 99, 100, 98], [TODAY, 99, 103, 104, 98]],
            "qt": {"sh000001": ["1", "上证指数", "000001", "103"] + [""] * 26 + ["20261229145459"]}}
    monkeypatch.setattr(ms, "datetime", Clock)
    monkeypatch.setattr(ms, "_HISTORY", None)
    monkeypatch.setitem(sys.modules, "akshare", SimpleNamespace(index_zh_daily_sina=lambda symbol: history))
    monkeypatch.setattr(quant_scan, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ms.requests, "get", lambda *a, **kw: SimpleNamespace(
        json=lambda: {"data": {"sh000001": feed}}, raise_for_status=lambda: None))
    flow = {PRIOR: 1}
    monkeypatch.setattr(ms, "_load_force", lambda: flow)
    monkeypatch.setattr(ms, "update_breadth", lambda ds: {
        "daily": dict.fromkeys(ds, 70), "asOf": ds[-1], "status": "ok"})
    return Clock, feed, flow, history


def test_history_retries_once_then_reuses_only_settled_rows(market, monkeypatch):
    clock, feed, _, history = market
    calls = []

    def fetch(symbol):
        calls.append(symbol)
        if len(calls) in (1, 3):
            raise ms.requests.exceptions.SSLError("connection closed")
        return history

    monkeypatch.setattr(sys.modules["akshare"], "index_zh_daily_sina", fetch)
    assert ms.compute_sentiment()["latest"]["close"] == 103
    feed["day"][-1][2] = 104
    feed["qt"]["sh000001"][3] = "104"
    assert ms.compute_sentiment()["latest"]["close"] == 104
    assert len(calls) == 2
    clock.hour_now = 15
    feed["qt"]["sh000001"][30] = "20261229150001"
    assert ms.compute_sentiment()["latest"]["close"] == 104
    assert len(calls) == 3  # 15:00 后重查新浪，瞬断时旧历史仍可接上腾讯报价。
    history.loc[len(history)] = [pd.Timestamp(TODAY), 100, 102, 98, 105]
    assert ms.compute_sentiment()["latest"]["close"] == 102
    assert len(calls) == 4


def test_live_and_confirmed_close_are_distinct(market):
    clock, feed, flow, _ = market
    live = ms.compute_sentiment()
    assert live["indexSource"] == "tencent" and live["indexTime"] == TODAY + "T14:54:59+08:00"
    assert live["asOf"] == live["breadth"]["asOf"] == ms.index_preview()["asOf"] == TODAY
    assert live["intraday"] and not live["indexPending"]
    assert live["latest"] == live["series"][-1] == live["table"][-1]
    assert live["latest"]["close"] == 103 and live["latest"]["force"] is None
    assert live["forcePending"] and live["forceAsOf"] == PRIOR
    assert live["backtest"]["sample_end"] == PRIOR
    assert live["experimental"]["markers"][-1] is None and live["latest"]["finger"] is None

    clock.hour_now = 15
    stale = ms.compute_sentiment()
    assert stale["indexPending"] and stale["intraday"] and ms.index_preview()["intraday"]
    assert stale["backtest"]["sample_end"] == PRIOR and stale["experimental"]["markers"][-1] is None

    feed["qt"]["sh000001"][30] = "20261229150001"
    closed = ms.compute_sentiment()
    assert not closed["indexPending"] and not closed["intraday"] and not ms.index_preview()["intraday"]
    assert closed["backtest"]["sample_end"] == TODAY and closed["experimental"]["markers"][-1] == "gold"
    assert closed["latest"]["finger"] is None and closed["forcePending"]
    flow[TODAY] = 2
    assert ms.compute_sentiment()["latest"]["finger"] == "gold"


@pytest.mark.parametrize("bad", ["time", "date", "price", "missing", "future"])
def test_invalid_quote_cannot_finalize_a_candle(market, bad):
    clock, feed, _, _ = market
    clock.hour_now = 15
    quote = feed["qt"]["sh000001"]
    quote[30] = {"time": "bad", "date": "20261228150501", "future": "20261229160000"}.get(
        bad, "20261229150001")
    if bad == "price":
        quote[3] = "98"
    if bad == "missing":
        feed.pop("qt")
    snap = ms.compute_sentiment()
    assert snap["intraday"] and snap["indexPending"] and snap["indexTime"] is None
    assert snap["backtest"]["sample_end"] == PRIOR


def test_bad_overlap_missing_feed_and_newer_official_history(market):
    clock, feed, _, history = market
    feed["day"][0][2] = 100
    rejected = ms.compute_sentiment()
    assert rejected["asOf"] == PRIOR and rejected["indexPending"]
    feed["day"] = []
    assert ms.compute_sentiment()["indexSource"] == "sina"
    clock.hour_now = 16
    history.loc[len(history)] = [pd.Timestamp(TODAY), 100, 102, 98, 105]
    feed["day"] = [[PRIOR, 99, 99, 100, 98], [TODAY, 99, 103, 104, 98]]
    official = ms.compute_sentiment()
    assert not official["intraday"] and not official["indexPending"]
    assert official["indexSource"] == "sina" and official["latest"]["close"] == 102
    assert len({r["date"] for r in official["series"]}) == 120


def test_older_index_never_overwrites_last_good_cache(market, tmp_path):
    _, feed, _, _ = market
    prior = ms.compute_sentiment_cached()
    feed["qt"]["sh000001"][30] = "20261229145100"
    with pytest.raises(RuntimeError, match="早于"):
        ms.compute_sentiment_cached()
    feed.clear()
    with pytest.raises(RuntimeError, match="早于"):
        ms.compute_sentiment_cached()
    disk = json.loads((tmp_path / f"quant_scan_{ms.CACHE_KEY}.json").read_text())
    assert disk == prior


@pytest.mark.parametrize("days_later", [1, 4])  # 次日盘前、周六
def test_calendar_rollover_does_not_finalize_an_unconfirmed_quote(market, monkeypatch, days_later):
    clock, feed, flow, _ = market
    later = datetime(2026, 12, 29, 8) + timedelta(days=days_later)
    monkeypatch.setattr(clock, "now", classmethod(lambda cls, tz=None: later.replace(tzinfo=tz)))
    flow[TODAY] = 2
    snap = ms.compute_sentiment()
    assert snap["asOf"] == TODAY and snap["intraday"] and snap["indexPending"]
    assert ms.index_preview()["intraday"]
    assert snap["backtest"]["sample_end"] == PRIOR
    assert snap["experimental"]["markers"][-1] is None
    assert snap["latest"]["finger"] is None
    assert ms.refresh_after_seconds(snap, later) == 300
    feed["qt"]["sh000001"][30] = "20261229150001"
    completed = ms.compute_sentiment()
    assert not completed["intraday"] and not completed["indexPending"]
    assert not ms.index_preview()["intraday"]
    assert completed["latest"]["finger"] == "gold"
    assert completed["backtest"]["sample_end"] == TODAY


@pytest.mark.parametrize("hour,minute,second,expected", [
    (9, 29, 45, 15), (9, 30, 0, 60), (11, 30, 0, 60), (11, 32, 0, 88 * 60),
    (12, 59, 50, 10), (13, 0, 0, 60), (14, 59, 51, 9), (15, 0, 0, 300), (16, 0, 0, 8 * 3600),
])
def test_refresh_deadline_follows_shanghai_market_clock(hour, minute, second, expected):
    start = datetime(2026, 12, 29, hour, minute, second, tzinfo=ms.SHANGHAI)
    payload = {"asOf": TODAY, "generatedAt": start.isoformat()}
    assert ms.refresh_after_seconds(payload, start) == expected
    assert ms.refresh_after_seconds(payload, start + timedelta(seconds=4)) == expected - 4
    assert not ms.snapshot_fresh(payload, start + timedelta(seconds=expected))
    if hour >= 15:
        assert ms.refresh_after_seconds(dict(payload, intraday=True), start) == 300
        assert ms.refresh_after_seconds(dict(payload, forcePending=True), start) == 300
    if hour >= 16:
        assert ms.refresh_after_seconds(dict(payload, indexSource="tencent"), start) == 1800


def test_gap_blocks_only_the_affected_breadth_window(market, monkeypatch):
    clock, feed, flow, _ = market
    clock.hour_now = 16
    flow[TODAY] = 1
    feed["qt"]["sh000001"][30] = "20261229150001"
    for missing, expected in [(-5, None), (-6, "gold")]:
        def breadth(days):
            daily = dict.fromkeys(days, 70)
            daily.pop(days[missing])
            return {"daily": daily, "status": "stale", "asOf": TODAY, "historyGapDays": 1}
        monkeypatch.setattr(ms, "update_breadth", breadth)
        snap = ms.compute_sentiment()
        assert snap["latest"]["finger"] == expected
        assert snap["experimental"]["markers"][-1] == "gold"
        assert snap["breadth"]["historyGapDays"] == 1
