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
    assert re.search(r'class="alert-band" href="#pos-600001"', html)
    assert set(result.charts) == set(result.rows)
    assert set(result.charts.values()) == {None}
    assert len(result.headers) == 7


def test_ssr_keeps_financial_values_and_distinguishes_zero_from_unknown(holdings):
    seed(holdings)
    html = render(holdings)
    rows = Holdings(html).rows
    for code, pnl, day in [('600002', 1000, 1), ('600001', -1500, -3), ('600003', 0, 0)]:
        assert float(rows[code]['data-pnl']) == pnl
        assert float(rows[code]['data-change']) == day
    assert float(rows['600004']['data-weight']) == 0
    assert rows['600004']['data-pnl'] == ''
    assert all(rows['600005'][f'data-{key}'] == '' for key in ('pnl', 'weight', 'change'))
    for text in ('+1,000.00', '+100.00%', '-1,500.00', '-60.00%', '0.00%', '未收到报价', '未录入成本', '无盈亏对比'):
        assert text in html


def test_ssr_delivers_collapsed_details_and_existing_edit_entry(holdings):
    seed(holdings)
    html = render(holdings)
    assert 'aria-controls="holding-detail-600001"' in html
    assert re.search(r'id="holding-detail-600001"[^>]*\bhidden\b', html)
    for text in ('测试行业', '25.000', '补仓前需另行核实趋势与仓位依据', '离线公告', 'https://example.invalid/news', 'MA20',
                 'data-open-position-modal', 'data-position-modal', 'position-edit-data'):
        assert text in html


def test_triage_names_missing_cost_and_keeps_unknown_distinct_from_zero(holdings):
    seed(holdings)
    with closing(holdings.db.get_db()) as conn, conn:
        conn.execute("UPDATE positions SET quantity=100, cost_price=0 WHERE code='600004'")
    html = render(holdings)
    for text in ('新变化', '数据待补', '原有风险', '零股无成本（600004）',
                 '相关盈亏显示为「—」而非 0', '去补录成本'):
        assert text in html
    assert Holdings(html).rows['600004']['data-pnl'] == ''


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
