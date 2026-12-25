import asyncio
import json
import os
from pathlib import Path

from session_helper import sign_in
import httpx
import numpy as np
import pandas as pd
import pytest

from app.services import valuation as val
from app.services.valuation_signals import METHODS, features, simulate, summarize


def frame(prem, price=None, rank=None):
    n = len(prem)
    return pd.DataFrame(dict(date=pd.bdate_range('2025-01-03', periods=n),
                             close=price if price is not None else [100] * n,
                             premium=prem, pe=[16] * n,
                             rank=rank if rank is not None else [.6] * n, ma60=[100] * n))


def test_next_close_and_first_trade_fee():
    d = frame([.7, .7, .05, .05, .7], [100, 110, 88, 110, 121])
    run = simulate(d, 'premium')
    assert run['exposure'] == pytest.approx([1, 0, 0, 1, 1])
    assert run['returns'] == pytest.approx([0, 1.1 * .999 - 1, 0, -.001, .1])
    assert run['moves'] == pytest.approx([0, 1, 0, 1, 0])
    assert [e['effective_date'] for e in run['events']] == ['2025-01-06', '2025-01-08', None]
    assert summarize(d, run)['signals']['再进入']['samples'] == 0


def test_staged_targets_and_trend_gates():
    d = frame([.51, .8, .3, .05, .05], [105, 90, 95, 99, 101], [.86, .85, .56, .55, .50])
    s = simulate(d, 'staged', exit_ratio=.6)
    assert [e['after'] for e in s['events']] == [70, 40, 70, 100]
    assert [e['index'] for e in simulate(d, 'trend')['events']] == [1, 4]
    assert [e['index'] for e in simulate(d, 'percentile')['events']] == [0, 3]
    assert [e['index'] for e in simulate(d, 'rank_rebound')['events']] == [0, 4]


def test_forward_outcome_starts_after_execution_and_does_not_cross_window():
    d = frame([.7, .7, .3, .05, .05, .05], [100, 120, 100, 82, 73, 80])
    run = simulate(d, 'premium')
    first = summarize(d, run, stop=5, horizon=1)['signals']
    assert first['减仓']['samples'] == first['减仓']['hits'] == 1
    assert first['再进入']['samples'] == 0
    assert summarize(d, run, horizon=1)['signals']['再进入']['hits'] == 1
    down = frame([.05, .05], [100, 80])
    assert summarize(down, simulate(down, 'premium'))['strategy']['max_drawdown_pct'] == -20


def test_features_and_signals_identical_on_same_prefix():
    rng = np.random.default_rng(123)
    n = 2700
    raw = pd.DataFrame(dict(date=pd.bdate_range('2010-01-01', periods=n),
                            close=100 * np.exp(rng.normal(0, .02, n).cumsum()),
                            pe=15 + rng.uniform(0, 20, n)))
    for delay in (0, 1):
        cut = features(raw.iloc[:2530], delay)
        full = features(raw, delay)
        pd.testing.assert_frame_equal(full.iloc[:len(cut)], cut)
        for method in METHODS:
            partial = simulate(cut, method)
            expanded = simulate(full, method)
            assert expanded['returns'][:len(cut)] == pytest.approx(partial['returns'])
            assert [e['index'] for e in expanded['events'] if e['index'] < len(cut)] == [e['index'] for e in partial['events']]
    assert features(raw, 1).pe.iloc[0] == raw.pe.iloc[599]


def test_valuation_api_and_chart_same_signal_day(monkeypatch, tmp_path):
    n = 850
    pe = np.r_[[10.] * 620, [25.] * 35, [9.] * 195]
    raw = pd.DataFrame(dict(date=pd.bdate_range('2018-01-01', periods=n), close=np.arange(n) + 100., pe=pe))
    raw['roll_mean'] = raw.pe.rolling(2440, min_periods=600).mean()
    raw['premium'] = raw.pe / raw.roll_mean - 1
    raw['percentile'] = .5
    raw['pe_date'] = raw.date
    monkeypatch.setattr(val, '_load_df_cached', lambda _: raw)
    monkeypatch.setenv('SITE_PASSWORD', 'fixture')
    from app.models import database
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "login.db")
    database.init_db()
    import app.main as main
    monkeypatch.setattr(main, 'SITE_PASSWORD', 'fixture')

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://test.local') as c:
            path = '/api/research/valuation'
            assert (await c.get(path)).status_code == 403
            await sign_in(c, main)
            assert (await c.get(path, params={'method':'not-a-method'})).status_code == 400
            assert (await c.get(path, params={'exit_ratio':'nan'})).status_code == 400
            page = await c.get('/research/valuation')
            assert page.status_code == 200 and 'id="sel-method"' in page.text
            capture = {}
            for method in ('premium', 'rank_rebound'):
                r = await c.get(path, params={'method':method})
                assert r.status_code == 200, r.text
                data = r.json()
                bt = data['backtest']
                assert bt['method'] == method and len(data['comparison']) == len(METHODS)
                assert len({t['period'] for t in data['comparison']}) == 1
                assert bt['event_count'] == len(bt['event_marks']) >= 2
                chart = {p['date']: p['pe'] for p in data['chart']}
                for event in bt['event_marks']:
                    assert chart[event['date']] == event['pe']
                    assert event['effective_date'] > event['date']
                capture[method] = data
            if output := os.environ.get('VALUATION_TEST_OUTPUT'):
                p = Path(output)
                p.mkdir(parents=True, exist_ok=True)
                (p / 'valuation.html').write_text(page.text, encoding='utf-8')
                (p / 'fixture.json').write_text(json.dumps(capture, ensure_ascii=False), encoding='utf-8')
    asyncio.run(run())


def _sources(monkeypatch, prices, pe):
    monkeypatch.setattr(val, '_fetch_index_daily', lambda _: prices.copy())
    monkeypatch.setattr(val, '_fetch_pe_monthly', lambda _: pe.copy())


def test_observation_age_and_no_lookahead(monkeypatch):
    dates = pd.bdate_range('2018-01-01', periods=850)
    prices = pd.DataFrame(dict(date=dates, close=100.))
    cutoff = dates[-1] - pd.Timedelta(days=45)
    pe = pd.DataFrame(dict(date=dates[dates < cutoff][::21], pe=12.))
    pe.loc[len(pe)] = [cutoff, 19.]
    pe.loc[len(pe)] = [dates[-1] + pd.Timedelta(days=1), 99.]
    _sources(monkeypatch, prices, pe)
    d = val.build_daily('沪深300')
    assert d.pe.iloc[-1] == 19
    assert d[d.date < cutoff].pe.eq(12).all()
    snap = val.snapshot(d)
    assert snap["pe_date"] == cutoff.strftime('%Y-%m-%d')
    assert not snap['truncated'] and snap['max_pe_age_days'] == 45
    pe.loc[len(pe)-2, 'date'] -= pd.Timedelta(days=1)
    with pytest.raises(ValueError, match="超过 45 天"):
        val.build_daily('沪深300')
    _sources(monkeypatch, prices, pe.iloc[:1])
    with pytest.raises(ValueError, match="超过 45 天"):
        val.build_daily('沪深300')


def test_internal_gap_restarts_warmup_and_never_splices_days(monkeypatch):
    dates = pd.bdate_range('2016-01-01', periods=1500)
    prices = pd.DataFrame(dict(date=dates, close=100.))
    historical = pd.DataFrame(dict(date=dates[:700:21], pe=30.))
    recent = pd.DataFrame(dict(date=dates[800::21], pe=12.))
    _sources(monkeypatch, prices, pd.concat([historical, recent]))
    d = val.build_daily('沪深300')
    assert d.date.iloc[0] == dates[800]
    assert val.snapshot(d)['truncated']
    assert features(d).date.iloc[0] == dates[1399]
    assert features(d).roll_mean.eq(12).all()
    _sources(monkeypatch, prices, pd.concat([historical, recent.iloc[6:]]))
    with pytest.raises(ValueError, match='600 日预热'):
        val.build_daily('沪深300')


def test_unique_sessions_and_reentry_at_exact_premium(monkeypatch):
    dates = pd.bdate_range('2018-01-01', periods=602)
    prices = pd.DataFrame(dict(date=dates, close=100.))
    pe = pd.DataFrame(dict(date=dates, pe=[10.]*598 + [3., 16., 11., 11.]))
    prices.loc[len(prices)] = [dates[599] + pd.Timedelta(hours=15), 90.]
    pe.loc[len(pe)] = [dates[600], 11.]
    _sources(monkeypatch, prices, pe)
    d = features(val.build_daily('沪深300'))
    assert d.close.tolist() == [90, 100, 100]
    for method in ['premium', 'trend', 'staged']:
        events = simulate(d, method)['events']
        assert [e['index'] for e in events] == [0, 1]
        assert all(e['date'] < e['effective_date'] for e in events)
    with pytest.raises(ValueError, match='每日只允许一条'):
        simulate(d.iloc[[0, 0]], 'premium')


def test_premium_equality_does_not_round_meaningful_differences():
    d = frame([.5+1e-16, .5+1e-8, .1+1e-8, .1+1e-16, .1])
    assert [e['index'] for e in simulate(d, 'premium')['events']] == [1, 3]
    staged = simulate(frame([.65+1e-16, .65+1e-8, .30+1e-16, .1]), 'staged')
    assert [e['after'] for e in staged['events']] == [50, 0, 50, 100]


def test_bad_cache_rebuilt_and_good_cache_reused(monkeypatch, tmp_path):
    monkeypatch.setattr(val, 'CACHE_DIR', tmp_path)
    days = pd.bdate_range('2016-01-01', periods=850)
    prices = pd.DataFrame(dict(date=days, close=100.))
    pe = pd.DataFrame(dict(date=days[::21], pe=10.))
    _sources(monkeypatch, prices, pe)
    symbol = '沪深300'
    path = val._cache_path(symbol)
    path.write_bytes(b'interrupted')
    d = val._load_df_cached(symbol)
    assert val._usable_cache(d)
    for kind in ('legacy', 'stale', 'duplicate'):
        broken = d.copy()
        if kind == 'legacy':
            broken.attrs.clear()
        elif kind == 'stale':
            broken.loc[849, 'pe_date'] = days[0]
        else:
            broken.loc[849, 'date'] = days[848]
        broken.to_pickle(path)
        assert val._usable_cache(val._load_df_cached(symbol))
        assert val._usable_cache(pd.read_pickle(path))
    monkeypatch.setattr(val, 'build_daily', lambda _: pytest.fail('cache was not reused'))
    pd.testing.assert_frame_equal(val._load_df_cached(symbol), d)
