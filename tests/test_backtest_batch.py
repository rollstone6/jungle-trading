"""Single and batched requests exercise the real router and Backtrader offline."""
import asyncio
import math
import threading

import httpx
import pytest

from app.services import backtest
from session_helper import sign_in
from test_home_daily_kline import LATEST, STOCK, bars_ending, home  # noqa: F401
from test_invitations import invite, register, site  # noqa: F401


BATCH = "/api/backtest/batch"
MA = {"code": STOCK, "strategy": "ma", "engine": "backtrader", "period": "1d",
      "initial_cash": 125000, "commission": .0003, "params": {"fast_period": 4, "slow_period": 16}}


def test_batch_requires_owner_and_rejects_empty_or_oversized_batches(site, monkeypatch):
    from app import main

    async def unexpected(*args):
        pytest.fail("invalid or unauthorized request started a backtest")

    monkeypatch.setattr(main, "_backtest_one", unexpected)
    visitor = site.browser()
    assert visitor.post(BATCH, json=[MA]).status_code == 403
    assert register(visitor, invite(site.admin))[0] == 303
    assert visitor.post(BATCH, json=[MA]).status_code == 403
    assert site.admin.post(BATCH, json=[MA], headers={"Origin": "https://elsewhere.invalid"}).status_code == 403
    for payload in ([], [MA] * 7, MA):
        assert site.admin.post(BATCH, json=payload).status_code == 422


def test_batch_preserves_single_outputs_and_isolates_item_failures_off_loop(home, monkeypatch):
    monkeypatch.setattr(home.main, "_KLINE_CACHE", {})
    monkeypatch.setattr(home.main, "_chart_requests", {})
    daily = bars_ending(LATEST, count=120)
    for i, bar in enumerate(daily):
        price = round(20 + 2 * math.sin(i / 6), 3)
        bar.update(open=price, high=price + 1, low=price - 1, close=price, volume=100000)
    home.upstream[STOCK] = daily
    macd = {"code": STOCK, "strategy": "macd"}
    engine = backtest.run_backtest
    workers = []

    def observe(bars, strategy, *args, **kwargs):
        workers.append(threading.get_ident())
        if strategy == "broken":
            raise RuntimeError("internal engine detail")
        return engine(bars, strategy, *args, **kwargs)

    monkeypatch.setattr(backtest, "run_backtest", observe)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=home.main.app),
                                     base_url="http://127.0.0.1", trust_env=False) as client:
            await sign_in(client, home.main)
            expected = []
            for item in (MA, macd):
                response = await client.post("/api/backtest/run", json=item)
                assert response.status_code == 200
                result = response.json()
                assert result["success"] and result["strategy"] == item["strategy"]
                assert result["total_trades"] > 0 and result["chart"]["signals"]
                assert result["chart"]["dates"] == [bar["date"] for bar in daily]
                expected.append(result)
            assert expected[0]["commission_rate"] == MA["commission"]
            assert (await client.post(BATCH, json=[MA])).json() == [expected[0]]
            response = await client.post(BATCH, json=[
                MA, {}, dict(MA, engine="unknown"), dict(MA, strategy="invalid"),
                dict(MA, strategy="broken"), macd,
            ])
            assert response.status_code == 200
            assert "internal engine detail" not in response.text
            results = response.json()
            assert len(results) == 6
            assert [results[0], results[-1]] == expected
            assert all(row["success"] is False and row["error"] for row in results[1:-1])
            assert len(workers) == 7 and threading.get_ident() not in workers

    asyncio.run(run())
    assert home.daily_calls == {STOCK: 1}
