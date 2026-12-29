"""Offline regressions for the index preview, feed compatibility and background wait."""
import asyncio
import json
import sys
import threading
from types import SimpleNamespace

import pandas as pd
import pytest

from app.services import market_sentiment as ms, quant_jobs as jobs


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs.qs, "DATA_DIR", tmp_path)
    for name, value in [("_JOBS", {}), ("_RESULTS", {}), ("_TASKS", set()), ("_GATE", None)]:
        monkeypatch.setattr(jobs, name, value)


def test_index_preview_is_dated_ohlc_only_and_does_not_prime_snapshot(monkeypatch, isolated):
    def get(url, *, params, timeout):
        assert params["param"] == "sh000001,day,,,90,qfq" and timeout == (2, 4)
        data = {"data": {"sh000001": {"day": [
            ["2024-01-03", 10, 12, 13, 9],
            ["2024-01-02", 10, 12, 13, 9],
            ["2024-01-03", 10, 11, 13, 9],
            ["2024-01-04", 10, 11, 9, 13],
            ["2024-01-05", 10, 11, "inf", 9],
            ["2024-01-06", 10, "-", 13, 9],
            ["2999-01-06", 10, 11, 13, 9],
        ]}}}
        return SimpleNamespace(json=lambda: data, raise_for_status=lambda: None)

    monkeypatch.setattr(ms.requests, "get", get)
    sketch = ms.index_preview()
    assert set(sketch) == {"status", "series", "asOf", "intraday"}
    assert sketch["status"] == "index" and sketch["asOf"] == "2024-01-03"
    assert [r["close"] for r in sketch["series"]] == [12, 11]
    assert set(sketch["series"][0]) == {"date", "open", "close", "low", "high"}
    assert jobs._RESULTS == {} and not list(jobs.qs.DATA_DIR.iterdir())


def test_force_uses_main_net_ratio_f57_only_and_skips_invalid_data(monkeypatch):
    def get(url, *, params, timeout, **kwargs):
        assert timeout == (2, 6)
        assert params["secid"] == "1.000001" and params["secid2"] == "0.399001"
        assert params["fields2"].split(",")[6] == "f57"
        rows = [
            f"2024-01-0{i},193,2,3,4,5,{value},7,8,9,10,11,12,13,14"
            for i, value in enumerate(["-3.2", "-", "nan", "101", "0"], start=1)
        ] + ["2024-01-06,1,2,3,4,5,6"]
        return SimpleNamespace(json=lambda: {"data": {"klines": rows}}, raise_for_status=lambda: None)

    monkeypatch.setattr(ms.requests, "get", get)
    assert ms._load_force() == {"2024-01-01": -3.2, "2024-01-05": 0}


def test_preview_timeout_and_force_timeout_degrade_independently(monkeypatch):
    def timeout(*args, **kwargs):
        raise ms.requests.Timeout

    monkeypatch.setattr(ms.requests, "get", timeout)
    assert ms.index_preview() == {"status": "unavailable"}
    assert ms._load_force() == {}


@pytest.mark.parametrize("modern", [True, False])
def test_index_and_breadth_akshare_compatibility(monkeypatch, modern):
    frame = pd.DataFrame({"date": pd.bdate_range("2024-01-01", periods=121),
                          "close": range(1, 122), "open": 1, "low": 1, "high": 122})

    def index(symbol):
        assert symbol == "sh000001"
        return frame

    def stock(symbol, start_date, end_date, adjust):
        assert symbol == "sz000001" and adjust == ""
        return frame

    ak = SimpleNamespace(**{
        "index_zh_daily_sina" if modern else "stock_zh_index_daily": index,
        "stock_zh_a_hist_sina" if modern else "stock_zh_a_daily": stock,
    })
    monkeypatch.setitem(sys.modules, "akshare", ak)
    monkeypatch.setattr(ms, "_index_tail", lambda: ([], None))
    last = frame["date"].iloc[-1].date().isoformat()
    monkeypatch.setattr(ms, "update_breadth", lambda _: {"daily": {last: 0}})
    monkeypatch.setattr(ms, "_load_force", lambda: {last: -1.28})
    monkeypatch.setattr(ms, "MIN_VALID_STOCKS", 1)
    assert ms._backfill_days(["000001"], ["2024-01-02"]) == {"2024-01-02": 100}
    result = ms.compute_sentiment()
    assert result["asOf"] == last
    assert result["backtest"]["coverage"]["breadthDays"] == 1
    assert result["backtest"]["long"]["coverage"]["forceDays"] == 1


def test_out_of_range_breadth_gap_skips_network(monkeypatch):
    days = pd.bdate_range("2024-01-01", periods=ms.BACKFILL_MAX_DAYS + 2).strftime("%Y-%m-%d").tolist()
    monkeypatch.setattr(ms, "_load_breadth", lambda: {"daily": {days[0]: 67}})
    monkeypatch.setattr(ms, "_ensure_cons", lambda _: pytest.fail("should not request constituents"))
    result = ms.update_breadth(days)
    assert result["status"] == "stale" and result["asOf"] == days[0]


def test_wait_for_snapshot_is_singleflight_and_disconnected_poll_does_not_cancel_it(isolated):
    async def check():
        jobs._GATE = asyncio.Semaphore(0)  # Both general scans occupy the queue.
        release = threading.Event()
        call_count = 0

        def compute():
            nonlocal call_count
            call_count += 1
            assert release.wait(3)
            return {"asOf": "2024-01-02"}

        async def request(**kwargs):
            return await jobs.run_snapshot(ms.CACHE_KEY, compute, lambda _: True, **kwargs)

        try:
            first = await request()
            assert first["status"] == "scanning" and not first["queued"]
            json.dumps(jobs.status_of(ms.CACHE_KEY))
            disconnected = asyncio.create_task(request(poll=True, wait=1))
            await asyncio.sleep(0)
            disconnected.cancel()
            with pytest.raises(asyncio.CancelledError):
                await disconnected
            assert (await request(poll=True, wait=.01))["status"] == "scanning"
            asyncio.get_running_loop().call_soon(release.set)
            results = await asyncio.gather(request(poll=True, wait=1), request(poll=True, wait=1))
            assert results == [{"status": "ready", "asOf": "2024-01-02"}] * 2
            assert call_count == 1
        finally:
            release.set()
            jobs._GATE.release()
            await asyncio.gather(*jobs._TASKS)

    asyncio.run(check())
