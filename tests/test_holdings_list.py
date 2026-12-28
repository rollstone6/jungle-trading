"""Offline holdings SSR: real router, templates and guarded temporary SQLite."""
import asyncio
import json
import re
import socket
from contextlib import closing
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from session_helper import sign_in
import httpx
import pytest

from test_home_daily_kline import home  # noqa: F401 (shared guarded ASGI fixture)


class Holdings(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.rows = {}
        self.charts = {}
        self.headers = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id', '').startswith('pos-'):
            self.rows[attrs['id'][4:]] = attrs
        if tag == 'th' and attrs.get('scope') == 'col':
            self.headers.append(attrs.get('id'))
        if tag == 'a' and attrs.get('class') == 'position-chart-link':
            url = urlsplit(attrs['href'])
            params = parse_qs(url.query)
            assert url.path == '/charts'
            self.charts[params['code'][0]] = params.get('pwd')


@pytest.fixture
def holdings(home, monkeypatch):
    # MockTransport/ASGITransport don't need sockets; a bypass must fail the test.
    attempts = []

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def no_network(sock, address, *args, **kwargs):
        # Windows asyncio creates a loopback socketpair after fixture setup.
        if address and address[0] in ('127.0.0.1', '::1', 'localhost'):
            return original_connect(sock, address, *args, **kwargs)
        attempts.append(True)
        pytest.fail('Unexpected real network access')

    def no_network_ex(sock, address, *args, **kwargs):
        if address and address[0] in ('127.0.0.1', '::1', 'localhost'):
            return original_connect_ex(sock, address, *args, **kwargs)
        attempts.append(True)
        pytest.fail('Unexpected real network access')

    monkeypatch.setattr(socket.socket, 'connect', no_network)
    monkeypatch.setattr(socket.socket, 'connect_ex', no_network_ex)
    yield home
    assert not attempts


def render(home):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=home.main.app),
                                     base_url='http://127.0.0.1', trust_env=False) as client:
            await sign_in(client, home.main)
            r = await client.get('/')
            assert r.status_code == 200
            return r.text
    return asyncio.run(run())


def seed(home):
    # Insert out of order. 600006/7 both render 24.x% alike (same tenth),
    # but 600007 has a slightly larger actual position. 600002/3 tie exactly.
    news = json.dumps([{'title': '离线公告', 'date': '2026-12-03', 'url': 'https://example.invalid/news'}])
    with closing(home.db.get_db()) as conn, conn:
        conn.executemany('''INSERT INTO positions
            (code, name, sector, quantity, cost_price, latest_price, change_pct,
             quote_time, regime_label, ma20, news)
            VALUES (?, ?, '测试行业', ?, ?, ?, ?, ?, ?, 8, ?)''', [
            (code, name, quantity, cost, price, day, '2026-12-03 15:00:00' if price else '', regime, news)
            for code, name, quantity, cost, price, day, regime in [
                ('600003', '平盘样本', 200, 10, 10, 0, '区间型'),
                ('600001', '低仓高风险', 100, 25, 10, -3, '趋势型'),
                ('600006', '大仓甲', 230, 9, 10, 2, '中性'),
                ('600007', '大仓乙', 230, 9, 10.001, 4, '中性'),
                ('600002', '同仓盈利', 100, 10, 20, 1, '趋势型'),
                ('600005', '暂无报价', 100, 10, 0, 0, '中性'),
                ('600004', '零股无成本', 0, 0, 12, 0, '中性'),
            ]
        ])


def test_ssr_orders_by_numeric_weight_without_prioritizing_risk(holdings):
    seed(holdings)
    html = render(holdings)
    result = Holdings(html)
    assert list(result.rows) == ['600007', '600006', '600002', '600003', '600001', '600004', '600005']
    assert set(result.charts) == set(result.rows)
    assert set(result.charts.values()) == {None}
    assert len(result.headers) == 6


def test_header_and_compact_sort_controls_have_matching_fields(holdings):
    seed(holdings)
    html = render(holdings)
    rows = Holdings(html).rows
    options = html.split('id="holdings-sort"', 1)[1].split('</select>', 1)[0]
    fields = {'name', 'code', 'weight', 'price', 'change', 'risk'}
    assert set(re.findall(r'<option value="(\w+)"', options)) == fields
    assert set(re.findall(r'data-holdings-order="(\w+)"', html)) == fields
    assert 'data-holdings-direction' in html
    assert all({f'data-{key}' for key in fields} <= row.keys() for row in rows.values())
    assert rows['600001']['data-risk'] == '高'
    assert rows['600007']['data-price'] == '10.001'
    assert rows['600005']['data-price'] == ''


def test_home_omits_amounts_and_returns_even_from_attributes(holdings):
    seed(holdings)
    html = render(holdings)
    rows = Holdings(html).rows
    for code, day in [('600002', 1), ('600001', -3), ('600003', 0)]:
        assert float(rows[code]['data-change']) == day
    assert float(rows['600004']['data-weight']) == 0
    assert rows['600002']['data-weight'] == rows['600003']['data-weight']
    assert all(rows['600005'][f'data-{key}'] == '' for key in ('weight', 'change'))
    assert all('data-pnl' not in r for r in rows.values())
    assert all(int(r['data-weight'] or 0) <= len(rows) for r in rows.values())
    for text in ('+1,000.00', '+100.00%', '-1,500.00', '-60.00%', '25.000',
                 '持仓盈亏', '总市值', '总盈亏', '浮亏', 'data-pnl', 'position-edit-data',
                 '"cost_price":', '"principal":', '"quantity":'):
        assert text not in html
    for text in ('0.00%', '未收到报价', '日涨跌', '仓位'):
        assert text in html


def test_edit_only_loads_financial_values_with_valid_session(holdings):
    seed(holdings)
    async def run():
        path = '/api/positions/edit-data'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=holdings.main.app),
                                     base_url='https://testserver') as client:
            assert (await client.get(path)).status_code == 403
            await sign_in(client, holdings.main)
            r = await client.get(path)
            assert 'no-store' in r.headers['cache-control']
            assert r.json()['account']['principal'] == 300000
            positions = {p['code']:p for p in r.json()['positions']}
            assert positions['600001']['quantity'] == 100
            assert positions['600001']['cost_price'] == 25
            assert not any('pnl' in p for p in positions.values())
            bad = {'positions': [positions['600001']] * 2}
            assert (await client.post('/api/positions/manual', json=bad)).status_code == 400
            assert (await client.get(path)).json() == r.json()
            old = await client.get('/?pwd=deprecated&update=1')
            assert old.status_code == 303 and old.headers['location'] == '/?update=1'
            assert old.headers['referrer-policy'] == 'no-referrer'
            assert 'no-store' in (await client.get('/')).headers['cache-control']
    asyncio.run(run())


def test_quote_failure_and_zero_quantity_do_not_break_the_list(holdings, monkeypatch):
    seed(holdings)
    with closing(holdings.db.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET cost_price=10 WHERE code='600004'")

    async def timeout(codes):
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(holdings.main, 'fetch_realtime_tencent', timeout)
    html = render(holdings)
    assert '显示上次行情' in html and len(Holdings(html).rows) == 7
    assert holdings.row('600001')['latest_price'] == 10
    assert '日涨跌达到 ±3% 复查线' not in html


def test_new_changes_require_a_quote_from_today(holdings, monkeypatch):
    seed(holdings)
    today = holdings.main.datetime.now(holdings.main.SHANGHAI).strftime('%Y%m%d')

    async def quotes(codes):
        return {
            '600001': {'latest_price': 10, 'change_pct': -3, 'quote_time': today + '150100'},
            '600007': {'latest_price': 10, 'change_pct': 4, 'quote_time': '20010102150000'},
        }

    monkeypatch.setattr(holdings.main, 'fetch_realtime_tencent', quotes)
    html = render(holdings)
    section = html.split('id="triage-changes-title"', 1)[1].split('</section>', 1)[0]
    assert '低仓高风险' in section and '大仓乙' not in section
    assert holdings.row("600007")["latest_price"] == 10.001
    assert holdings.row("600007")["quote_time"] == "2026-12-03 15:00:00"


def test_ssr_delivers_collapsed_details_and_existing_edit_entry(holdings):
    seed(holdings)
    html = render(holdings)
    assert 'aria-controls="holding-detail-600001"' in html
    assert re.search(r'id="holding-detail-600001"[^>]*\bhidden\b', html)
    for text in ('测试行业', '补仓前需另行核实趋势与仓位依据', '离线公告', 'https://example.invalid/news', 'MA20',
                 'data-open-position-modal', 'data-position-modal'):
        assert text in html


def test_triage_names_missing_cost_and_keeps_unknown_distinct_from_zero(holdings):
    seed(holdings)
    with closing(holdings.db.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET quantity=100, cost_price=0 WHERE code='600004'")
    html = render(holdings)
    for text in ('新变化', '数据待补', '原有风险', '零股无成本（600004）',
                 '尚未录入成本', '去补录成本'):
        assert text in html
    assert 'data-pnl' not in Holdings(html).rows['600004']


def test_nonholding_chart_uses_requested_symbol_and_same_rule_link(holdings, monkeypatch):
    seed(holdings)
    calls = []

    async def offline_klines(code, period):
        calls.append((code, period))
        return [{'date': f'2026-01-{day:02d}', 'open': 10, 'high': 11,
                 'low': 9, 'close': 10, 'volume': 1000} for day in range(1, 31)]

    monkeypatch.setattr(holdings.main, '_fetch_backtest_klines', offline_klines)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=holdings.main.app),
                                     base_url='http://127.0.0.1', trust_env=False) as client:
            await sign_in(client, holdings.main)
            response = await client.get('/charts', params={
                'code': '600099', 'name': '池外样本',
                'strategy': 'breakout', 'date': '2026-01-30'})
            assert response.status_code == 200
            return response.text

    html = asyncio.run(run())
    assert calls == [('600099', '1d')]
    assert '池外样本' in html
    assert '来自信号：突破回踩' in html
    assert 'code=600099' in html and 'strategy=breakout' in html


def test_empty_portfolio_has_edit_entry_not_no_match_state(holdings):
    html = render(holdings)
    assert '暂无持仓' in html
    assert 'data-open-position-modal' in html
    assert 'data-holdings-no-match' not in html
    assert not Holdings(html).rows


def test_home_serves_versioned_holdings_assets(holdings):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=holdings.main.app),
                                     base_url='http://127.0.0.1', trust_env=False) as client:
            await sign_in(client, holdings.main)
            home = await client.get('/')
            assert home.status_code == 200
            scripts = re.findall(r'src="(/static/(?:holdings|app)\.js\?v=[^"<]+)"', home.text)
            assert [urlsplit(url).path for url in scripts] == ['/static/holdings.js', '/static/app.js']
            css = re.search(r'href="(/static/holdings\.css\?v=[^"<]+)"', home.text)
            assert css
            for url in [*scripts, css[1]]:
                asset = await client.get(url)
                assert asset.status_code == 200
                assert asset.content

    asyncio.run(run())


def test_regime_rechecks_close_weekend_and_current_pool(holdings, monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from app.services import market
    from test_home_daily_kline import bars_ending, LATEST

    m = holdings.main
    monkeypatch.setattr(m, 'REGIME_CACHE_FILE', tmp_path / 'scan.json')
    monkeypatch.setattr(m, 'STOCK_LIST', [{'symbol': '600099', 'name': '样本'}])
    calls = []
    async def daily(code, **kwargs):
        calls.append(code)
        return bars_ending(LATEST)
    async def minute(*args, **kwargs):
        raise httpx.ReadTimeout('offline')
    monkeypatch.setattr(market, 'fetch_kline_tencent', daily)
    monkeypatch.setattr(market, 'fetch_kline_sina_minute', minute)

    def snapshot(day, hour, force=0):
        holdings.now = datetime(2026, 12, day, hour - 8, tzinfo=timezone.utc)
        return asyncio.run(m.regime_latest(None, refresh=force))

    assert snapshot(3, 14)['stocks'][0]['label_30m'] == '无数据'
    snapshot(3, 14)
    assert len(calls) == 1
    snapshot(3, 15)
    assert len(calls) == 2
    # Friday close can be reused on a Saturday when the daily bar is current.
    from datetime import date
    async def friday(code, **kwargs):
        calls.append(code)
        return bars_ending(date(2026, 12, 4))
    monkeypatch.setattr(market, 'fetch_kline_tencent', friday)
    snapshot(4, 16)
    snapshot(5, 16)
    assert len(calls) == 3
    holdings.seed('600010')
    assert len(snapshot(5, 16)['stocks']) == 2
    with closing(holdings.db.get_db()) as conn, conn:
        conn.execute("DELETE FROM positions WHERE code='600010'")
    assert len(snapshot(5, 16)['stocks']) == 1
    monkeypatch.setattr(market, 'fetch_kline_tencent', minute)
    assert snapshot(5, 16, 1)['stale']


def test_home_shows_actual_risk_reason_without_turning_ma20_into_a_task(holdings):
    seed(holdings)
    with closing(holdings.db.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET ma20=16.276 WHERE code IN ('600001', '600003')")
    html = render(holdings)
    assert 'alert-band' not in html and '项待处理' not in html and '趋势需要防守' not in html
    section = html.split('id="triage-risk-title"', 1)[1].split('</section>', 1)[0]
    assert 'href="#pos-600001"' in section and '触及持仓风控线' in section
    assert '600003' not in section and '20 日线' not in section
    detail = html.split('id="holding-detail-600001"', 1)[1].split('</tr>', 1)[0]
    assert '现价低于 20 日线 16.276' in detail


def test_review_summary_only_uses_conditions_that_set_high_risk():
    from app.services.portfolio import calc_risk

    position = dict(weight=40, pnl_pct=-10, latest_price=10, ma20=12, resistance=11, support=9)
    normal, concentrated, upper, lower = calc_risk([
        position, {**position, "weight": 40.1},
        {**position, "latest_price": 11}, {**position, "latest_price": 9},
    ])
    assert normal["risk_level"] == "中" and not normal["risk_summary"]
    assert all(item["risk_level"] == "高" for item in (concentrated, upper, lower))
    assert "仓位超过 40%" in concentrated["risk_summary"]
    assert "前高 11" in upper["risk_summary"] and "前低 9" in lower["risk_summary"]
