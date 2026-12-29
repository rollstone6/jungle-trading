"""Offline checks for the research feed contracts and cache handoff."""
import asyncio
import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx

from app.services import research as rs


def mock_feed(monkeypatch, responder):
    factory = httpx.AsyncClient
    monkeypatch.setattr(rs.httpx, 'AsyncClient', lambda **kw: factory(
        transport=httpx.MockTransport(responder), **kw))


def test_eastmoney_fields_and_pagination(monkeypatch):
    pages = []
    def handler(req):
        fields = req.url.params['fields'].split(',')
        assert {'f6', 'f66', 'f72', 'f62'} <= set(fields)
        assert not {'f115', 'f128', 'f136'} & set(fields)
        pn = req.url.params['pn']
        pages.append(pn)
        common = dict(f3=-2, f2=10, f14='样本', f6=100_000_000, f115=-117.66)
        rows = {
            '1': [dict(common, f12='600101', f62=4_000_000, f66=6_000_000, f72=-2_000_000)],
            '2': [dict(common, f12='600102', f62=2_000_000, f66=1_500_000, f72=500_000)],
            '3': [dict(common, f12='600103', f62=-1_000_000)],
        }
        return httpx.Response(200, json={'data': {'diff': rows[pn], 'total': 5}})

    mock_feed(monkeypatch, handler)
    monkeypatch.setattr(rs, '_push2_breaker_until', 0.)
    data = asyncio.run(rs.fetch_money_flow())
    assert pages == ['1', '2', '3']
    assert data['source'] == '东方财富'
    assert (data['valid_count'], data['source_total']) == (3, 5)
    assert [r['code'] for r in data['signals']] == ['600101','600102']
    first = data['signals'][0]
    assert first['inflow_rate'] == 4 and first['turnover_yi'] == 1
    assert (first['super_inflow_wan'], first['large_inflow_wan']) == (600, -200)


def test_sina_uses_decliners_and_does_not_invent_a_large_order_value(monkeypatch):
    directions = []
    def handler(req):
        directions.append((req.url.params['sort'], req.url.params['asc']))
        return httpx.Response(200, json=[dict(symbol='sh600100', name='样本', trade=20,
            amount=100000000, netamount=2000000, changeratio=-.02, r0_net=1500000)])

    mock_feed(monkeypatch, handler)
    monkeypatch.setattr(rs, '_push2_breaker_until', float('inf'))
    data = asyncio.run(rs.fetch_money_flow())
    assert directions == [('netamount','0'), ('netamount','0'), ('changeratio','1')]
    assert data['universe'] == data['signal_count'] == 1
    assert data['source'] == '新浪财经' and data['signals'][0]['large_inflow_wan'] is None
    assert data['signals'][0]['chg'] == -2
    for row in (data['signals'][0], data['inflow_top'][0]):
        assert row['main_inflow_wan'] == 200 and row['inflow_rate'] == 2
        assert row['super_inflow_wan'] == 150


def test_flow_keeps_finite_data_and_distinguishes_zero_from_missing(monkeypatch):
    common = dict(f14='样本', f3=-2, f6=100_000_000, f62=2_000_000)
    rows = [None, dict(common, f12='600101', f2='NaN', f66='NaN', f72='Infinity'),
            dict(common, f12='600102', f2=10, f66=0, f72='0'),
            dict(common, f12='600103', f3='NaN'),
            dict(common, f12='600104', f62=1e308, f6=1e-9)]
    mock_feed(monkeypatch, lambda _: httpx.Response(200, json={'data': {'diff': rows}}))
    monkeypatch.setattr(rs, '_push2_breaker_until', 0.)
    data = asyncio.run(rs.fetch_money_flow())
    json.dumps(data, allow_nan=False)
    assert data['valid_count'] == data['signal_count'] == 2
    missing, zero = data['signals']
    assert missing['price'] is None
    assert not missing['super_inflow_known'] and not missing['large_inflow_known']
    assert zero['super_inflow_known'] and zero['large_inflow_known']
    assert zero['super_inflow_wan'] == zero['large_inflow_wan'] == 0


def test_sina_missing_required_values_do_not_mask_valid_duplicates(monkeypatch):
    def handler(req):
        sample = dict(amount=100_000_000, name='样本')
        rows = [None, dict(sample, symbol='sh600101', netamount=2_000_000),
                dict(sample, symbol='sh600102', changeratio=-.02)]
        if req.url.params['sort'] == 'changeratio':
            rows.append(dict(sample, symbol='sh600101', netamount=2_000_000,
                             changeratio=-.02, r0_net='-'))
        return httpx.Response(200, json=rows)

    mock_feed(monkeypatch, handler)
    monkeypatch.setattr(rs, '_push2_breaker_until', float('inf'))
    data = asyncio.run(rs.fetch_money_flow())
    assert data['valid_count'] == data['signal_count'] == 1
    assert data['signals'][0]['code'] == '600101'
    assert data['signals'][0]['chg'] == -2
    assert data['signals'][0]['super_inflow_known'] is False


def test_ranking_distinguishes_trades_from_appearances(monkeypatch):
    rows = [dict(stkCode='600101', stkName='样本', mmbz=side, zjzh=acct)
            for side, acct in [('卖出', 'A'), ('买入','B'), ('卖出','A'), ('卖出','C')]]
    def handler(req):
        key = parse_qs(urlsplit(str(req.url)).query)['sylType'][0]
        i = [x[0] for x in rs.RANK_DIMS].index(key)
        return httpx.Response(200, json={'data': rows[i:i+1]})

    mock_feed(monkeypatch, handler)
    d = asyncio.run(rs.fetch_em_rankings())
    assert d['available'] == 4
    hot = d['hot_stocks'][0]
    assert (hot['count'], hot['buy'], hot['sell']) == (4, 1, 2)
    assert all('_portfolio' not in item for dim in d['dims'] for item in dim['items'])


def test_empty_ranking_preserves_last_good_snapshot(monkeypatch, tmp_path):
    monkeypatch.setenv('SITE_PASSWORD', 'offline-fixture')
    import app.main as m
    monkeypatch.setattr(m, 'RESEARCH_CACHE_DIR', tmp_path)
    mock_feed(monkeypatch, lambda _: httpx.Response(200, json={'data': []}))
    async def initial():
        return {'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'dims': [1]}
    asyncio.run(m._research_produce('rankings', 30, 0, initial))
    path = tmp_path / 'research_rankings.json'
    original = path.read_bytes()
    stale = asyncio.run(m._research_produce('rankings', 30, 1, rs.fetch_em_rankings))
    assert path.read_bytes() == original and stale['stale'] and stale['dims'] == [1]


def test_pboc_crossing_shanghai_midnight_bypasses_ttl(monkeypatch, tmp_path):
    monkeypatch.setenv('SITE_PASSWORD', 'offline-fixture')
    import app.main as m
    monkeypatch.setattr(m, 'RESEARCH_CACHE_DIR', tmp_path)
    today = datetime.now(m.SHANGHAI).date()
    days = iter([today - timedelta(days=1), today])
    async def produce():
        return {'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                'today': {'date': next(days).isoformat()}}

    def load():
        return asyncio.run(m._research_produce('pboc', 360, 0, produce, cache_version=m.PBOC_CACHE_VERSION))
    assert load()['today']['date'] != today.isoformat()
    assert load()['today']['date'] == today.isoformat()
    assert not load().get('stale')
