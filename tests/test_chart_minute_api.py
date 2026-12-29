"""持仓、股票池分钟图走真实鉴权和临时 SQLite。仅模拟上游行情。"""
import asyncio
from datetime import datetime

import httpx
import pytest

from app.services import market
from session_helper import sign_in
from test_home_daily_kline import ETF, LATEST, STOCK, home  # noqa: F401
from test_invitations import invite, register, site  # noqa: F401


def hours():
    return [
        dict(date=f"{LATEST} {end}:00", open=px, high=px + 1, low=px - 1,
             close=px + .5, volume=100 * px)
        for px, end in enumerate(("10:30", "11:30", "14:00", "15:00"), 10)
    ]


@pytest.fixture
def charts(home, monkeypatch):
    home.seed(last=LATEST, short=False)
    monkeypatch.setattr(home.main, "_MINUTE_CHARTS", {})
    monkeypatch.setattr(home.main, "_chart_requests", {})
    monkeypatch.setattr(home.main, "_fetch_backtest_klines",
                        lambda *_: pytest.fail("分钟图误用了回测或日线缓存"))
    return home.main


def client_for(main):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="https://testserver")


def test_period_pages_and_read_only_api(charts, home, monkeypatch):
    calls = []

    async def fetch(code, scale):
        calls.append((code, scale))
        return hours()

    monkeypatch.setattr(market, "fetch_kline_sina_minute", fetch)
    before = home.row()

    async def check():
        async with client_for(charts) as client:
            holding = f"/api/positions/{STOCK}/kline"
            pool = f"/api/charts/{ETF}/kline"
            for path in (holding, pool):
                assert (await client.get(path, params={"period": "60m"})).status_code == 403
            await sign_in(client, charts)
            for path in ("/charts", holding, pool):
                assert (await client.get(path, params={"period": "5m"})).status_code == 400
            assert (await client.head("/charts?period=5m")).status_code == 400
            assert (await client.get("/api/charts/abc/kline?period=60m")).status_code == 400
            assert (await client.get(f"/api/positions/{ETF}/kline?period=120m")).status_code == 404
            for code, period in ((STOCK, "60m"), (ETF, "120m")):
                url = f"/charts?code={code}&period={period}&strategy=breakout"
                assert (await client.head(url)).status_code == 200
                page = await client.get(url)
                assert page.status_code == 200
                assert f'data-period="{period}" aria-pressed="true"' in page.text
                assert 'id="position-kline-data" type="application/json">null</script>' in page.text
            assert not calls and not home.daily_calls
            daily = (await client.get(holding)).json()
            assert daily == (await client.get(holding + "?period=1d")).json()
            assert daily["analysis"] and len(daily["kline"]) == 251
            result = await client.get(holding + "?period=60m")
            assert "no-store" in result.headers["cache-control"]
            one = result.json()
            assert one["period"] == "60m" and len(one["kline"]) == 4
            assert one["analysis"] is None and not one["intraday"] and not one["needs_refresh"]
            two = (await client.get(holding + "?period=120m")).json()
            assert two["period"] == "120m" and len(two["kline"]) == 2
            assert two["latest_date"] == one["latest_date"] == f"{LATEST} 15:00"
            assert two["kline"][-1]["volume"] == 2500
            assert calls == [(STOCK, 60)]
            assert (await client.get(pool + "?period=120m")).json() == two
            assert calls[-1] == (ETF, 60)
            await client.get(holding + "?period=60m&refresh=1")
            assert calls == [(STOCK, 60), (ETF, 60), (STOCK, 60)]
            assert (await client.get(holding)).json() == daily

    asyncio.run(check())
    assert home.row() == before and not home.writes()


def test_two_periods_share_request_then_refetch_at_close(charts, home, monkeypatch):
    async def check():
        calls = []
        started, release = asyncio.Event(), asyncio.Event()

        async def fetch(code, scale):
            calls.append((code, scale))
            started.set()
            await release.wait()
            rows = hours()
            if len(calls) == 1:
                rows[-1]["close"] = 13.25
            return rows

        monkeypatch.setattr(market, "fetch_kline_sina_minute", fetch)
        home.now = datetime(2026, 12, 3, 14, 59, 58, tzinfo=charts.SHANGHAI)
        async with client_for(charts) as client:
            await sign_in(client, charts)
            path = f"/api/positions/{STOCK}/kline?period="
            first = asyncio.create_task(client.get(path + "60m"))
            await asyncio.wait_for(started.wait(), timeout=2)
            second = asyncio.create_task(client.get(path + "120m"))
            await asyncio.sleep(.01)
            release.set()
            hour, half = (r.json() for r in await asyncio.gather(first, second))
            assert hour["intraday"] and half["intraday"]
            assert hour["kline"][-1]["close"] == half["kline"][-1]["close"] == 13.25
            assert len(calls) == 1 and not charts._chart_requests
            home.now = home.now.replace(hour=15, minute=0)
            closed = (await client.get(path + "120m")).json()
            assert not closed["intraday"] and closed["kline"][-1]["close"] == 13.5
            assert calls == [(STOCK, 60), (STOCK, 60)]

    asyncio.run(check())


def test_unavailable_or_partial_hourly_data_never_falls_back_to_daily(charts, monkeypatch):
    attempts = iter([[], [hours()[1]], hours()])

    async def fetch(code, scale):
        return next(attempts)

    monkeypatch.setattr(market, "fetch_kline_sina_minute", fetch)

    async def check():
        async with client_for(charts) as client:
            await sign_in(client, charts)
            path = f"/api/charts/{STOCK}/kline?period="
            assert (await client.get(path + "120m")).status_code == 503
            assert (await client.get(path + "120m")).status_code == 404
            assert len((await client.get(path + "60m")).json()["kline"]) == 1
            assert len((await client.get(path + "120m&refresh=1")).json()["kline"]) == 2

    asyncio.run(check())


def test_member_cannot_load_minutes(site, monkeypatch):
    monkeypatch.setattr(market, "fetch_kline_sina_minute", lambda *_: pytest.fail("unauthorized fetch"))
    member = site.browser()
    assert register(member, invite(site.admin))[0] == 303
    for namespace in ("charts", "positions"):
        assert member.get(f"/api/{namespace}/{STOCK}/kline?period=120m").status_code == 403


def test_sina_uses_the_correct_exchange_for_minute_bars(home):
    expected = iter(("sh513310", "sz300251", "bj920000"))

    async def transport(request):
        assert request.url.params["symbol"] == next(expected)
        assert request.url.params["scale"] == "60"
        return httpx.Response(200, text='var _=([{"open":"-"},null,{"day":"2026-12-03 10:30:00","open":"8",'
                                        '"high":"9","low":"7","close":"8.5","volume":"123"}]);')

    home.transport = transport
    for code in (ETF, STOCK, "920000"):
        assert asyncio.run(market.fetch_kline_sina_minute(code))[0]["close"] == 8.5
