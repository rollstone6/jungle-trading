"""Offline checks for concurrent chart loading and valuation report reuse."""
import asyncio
import os
import time
from collections import OrderedDict
from contextlib import closing
from unittest.mock import Mock

import httpx
import numpy as np
import pandas as pd
import pytest

from app.services import market, valuation
from session_helper import sign_in
from test_home_daily_kline import ETF, LATEST, STOCK, bars_ending, home  # noqa: F401
from test_invitations import invite, register, site  # noqa: F401


@pytest.fixture
def charts(home, monkeypatch):
    monkeypatch.setattr(home.main, "_KLINE_CACHE", {})
    monkeypatch.setattr(home.main, "_chart_requests", {})
    return home.main


def test_cancelled_and_timed_out_waiters_leave_one_shared_request(charts, monkeypatch):
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        bars = bars_ending(LATEST)

        async def fetch(code, **kwargs):
            calls.append(code)
            started.set()
            await release.wait()
            return bars

        monkeypatch.setattr(market, "fetch_kline_tencent", fetch)
        get = charts._fetch_backtest_klines
        first = asyncio.create_task(get("sz" + STOCK, "1d"))
        await asyncio.wait_for(started.wait(), timeout=2)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(get(STOCK, "1d"), timeout=0.01)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        waiters = asyncio.gather(*(get(STOCK, "1d") for _ in range(4)))
        release.set()
        assert await waiters == [bars] * 4
        assert calls == [STOCK]
        assert not charts._chart_requests

    asyncio.run(run())


def test_failure_can_retry_and_bounded_cache_separates_periods(charts, home, monkeypatch):
    monkeypatch.setattr(charts, "_KLINE_LIMIT", 2)
    bars = bars_ending(LATEST)
    home.upstream[STOCK] = home.upstream[ETF] = bars
    attempts = []

    async def minute(code, scale):
        attempts.append((code, scale))
        await asyncio.sleep(0)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("offline")
        return bars[:-1]

    monkeypatch.setattr(market, "fetch_kline_sina_minute", minute)

    async def run():
        get = charts._fetch_backtest_klines
        failed = await asyncio.gather(*(get(STOCK, "30m") for _ in range(3)), return_exceptions=True)
        assert all(isinstance(e, httpx.ReadTimeout) for e in failed)
        assert not charts._chart_requests and not charts._KLINE_CACHE
        assert await get(STOCK, "30m") == bars[:-1]
        assert await get(STOCK, "1d") == await get("sz" + STOCK, "1d") == bars
        assert home.daily_calls == {STOCK: 1}
        assert await get(ETF, "1d") == bars
        assert set(charts._KLINE_CACHE) == {(STOCK, "1d"), (ETF, "1d")}
        assert await get(STOCK, "30m") == bars[:-1]
        assert attempts == [(STOCK, 30)] * 3

    asyncio.run(run())


def test_nonholding_ssr_returns_before_quote_and_api_joins_without_writing(charts, home, monkeypatch):
    home.seed(last=LATEST, short=False)
    before = home.row()
    bars = bars_ending(LATEST, price=30)

    async def run():
        release, joined = asyncio.Event(), asyncio.Event()
        calls = []
        get = charts._fetch_backtest_klines

        async def observe(code, period):
            if calls:
                joined.set()
            return await get(code, period)

        async def delayed(code, **kwargs):
            calls.append(code)
            await release.wait()
            return bars

        monkeypatch.setattr(charts, "_fetch_backtest_klines", observe)
        monkeypatch.setattr(market, "fetch_kline_tencent", delayed)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=charts.app),
                                     base_url="http://127.0.0.1", trust_env=False) as client:
            path = f"/api/charts/{ETF}/kline"
            assert (await client.get(path)).status_code == 403
            await sign_in(client, charts)
            assert (await client.get("/api/charts/123/kline")).status_code == 400
            assert not calls
            # The upstream cannot finish until both the HTML and the subsequent API call arrive.
            page = await asyncio.wait_for(client.get("/charts", params={"code": ETF}), timeout=2)
            assert page.status_code == 200 and f'value="{ETF}" selected' in page.text
            assert 'id="position-kline-data" type="application/json">null</script>' in page.text
            assert calls == [ETF]
            followup = asyncio.create_task(client.get(path))
            await asyncio.wait_for(joined.wait(), timeout=2)
            release.set()
            response = await followup
            assert response.status_code == 200 and response.json()["kline"] == bars
            assert (await client.get(f"/api/positions/{ETF}/kline")).status_code == 404
            assert calls == [ETF] and not charts._chart_requests

    asyncio.run(run())
    assert home.row() == before and not home.writes()
    with closing(home.db.get_db()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 1


def test_research_only_member_cannot_read_chart_data(site, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "_fetch_backtest_klines", lambda *_: pytest.fail("unauthorized fetch"))
    member = site.browser()
    assert register(member, invite(site.admin))[0] == 303
    assert member.get(f"/api/charts/{ETF}/kline").status_code == 403


INDEX = "沪深300"


@pytest.fixture
def valuation_sources(monkeypatch, tmp_path):
    monkeypatch.setattr(valuation, "CACHE_DIR", tmp_path)
    monkeypatch.setitem(valuation._reports, INDEX, OrderedDict())
    days = pd.bdate_range("2018-01-01", periods=760)
    pe = pd.DataFrame(dict(date=days[::20], pe=np.resize([12., 15., 15., 10., 25.], 38)))
    daily = pd.DataFrame(dict(date=days, close=np.arange(len(days)) + 100.))
    monkeypatch.setattr(valuation, "_fetch_pe_monthly", lambda _: pe.copy())
    monkeypatch.setattr(valuation, "_fetch_index_daily", lambda _: daily.copy())


def test_expanding_percentile_counts_all_ties_without_lookahead(valuation_sources):
    valuation_data = valuation.build_daily(INDEX)
    values = valuation_data.pe
    expected = values.expanding(min_periods=120).apply(lambda x: (x <= x.iloc[-1]).mean())
    pd.testing.assert_series_equal(valuation_data.percentile, expected, check_names=False, check_exact=True)


def test_valuation_reuses_identical_queries_until_parameters_or_file_change(valuation_sources, monkeypatch):
    run = Mock(wraps=valuation._backtests)
    monkeypatch.setattr(valuation, "_backtests", run)
    path = valuation._cache_path(INDEX)

    async def check():
        assert not path.exists()
        first, second = await asyncio.gather(*(valuation.get_valuation(INDEX) for _ in range(2)))
        assert first == second and run.call_count == 1
        assert await valuation.get_valuation(INDEX, exit_premium=.5) == first
        assert run.call_count == 1
        result = await valuation.get_valuation(INDEX, exit_premium=.6)
        assert result["backtest"]["params"]["exit_premium_pct"] == 60 and run.call_count == 2
        other = await valuation.get_valuation(INDEX, method="trend")
        assert other["backtest"]["method"] == "trend" and run.call_count == 3

        replacement = path.with_suffix(".new")
        updated = pd.read_pickle(path)
        assert "_published" not in updated.attrs
        updated.loc[updated.index[-1], "close"] = 920.
        updated.to_pickle(replacement)
        replacement.replace(path)
        assert (await valuation.get_valuation(INDEX))["snapshot"]["close"] == 920.
        assert run.call_count == 4
        old = time.time() - valuation.CACHE_TTL_HOURS * 3600 - 1
        os.utime(path, (old, old))
        refreshed = await valuation.get_valuation(INDEX)
        assert refreshed["snapshot"] == first["snapshot"]
        assert await valuation.get_valuation(INDEX) == refreshed and run.call_count == 5
        monkeypatch.setattr(valuation, "CACHE_VERSION", valuation.CACHE_VERSION + 1)
        assert (await valuation.get_valuation(INDEX))["snapshot"] == first["snapshot"]
        assert run.call_count == 6

    asyncio.run(check())
