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
    monkeypatch.setattr(val, '_load_df_cached', lambda _: raw)
    monkeypatch.setenv('SITE_PASSWORD', 'fixture')
    from app.models import database
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "login.db")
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
