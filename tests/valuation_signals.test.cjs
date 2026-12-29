// Runs without setup; VALUATION_TEST_OUTPUT optionally uses the ASGI-rendered evidence.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const root = process.env.VALUATION_TEST_OUTPUT;
const html = root ? fs.readFileSync(path.join(root, 'valuation.html'), 'utf8')
  : fs.readFileSync(path.join(__dirname, '../templates/research_valuation.html'), 'utf8');
const payloads = root ? JSON.parse(fs.readFileSync(path.join(root, 'fixture.json'))) : (() => {
  const performance = {total_return_pct: 0, cagr_pct: 0, max_drawdown_pct: 0, sharpe: 0};
  const events = [
    {date: '2024-01-05', effective_date: '2024-01-08', act: '减仓', before: 100, after: 0, pe: 20, reason: '滚动 PE 分位达到 85%'},
    {date: '2024-02-02', effective_date: '2024-02-05', act: '再进入', before: 0, after: 100, pe: 15, reason: '滚动 PE 分位回到 55% 以内且收盘站上 MA60'},
  ];
  const comparison = Object.entries({premium: '原溢价规则', percentile: '滚动分位', trend: '溢价 + 趋势确认',
    staged: '分档减仓与回补', rank_rebound: '分位减仓 + 趋势回补'}).map(([method, label]) => ({method, label,
      strategy: performance, event_count: 2, signals: {'减仓': {samples: 1, hits: 1}, '再进入': {samples: 0, hits: 0}}}));
  const response = (i) => ({snapshot: {premium_pct: 5, percentile: 50, pe: 15, pe_10y_mean: 14, date: '2024-02-05', reversion_drawdown_pct: -6},
    chart: events.map(e => ({date: e.date, pe: e.pe, mean: 14})), comparison, backtest: {...comparison[i],
      buy_hold: performance, avg_exposure_pct: 80, period: '2024-01-01 ~ 2024-02-05', events, event_marks: events}});
  return {premium: response(0), rank_rebound: response(4)};
})();
const source = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].find(m => m[1].includes('function renderCmp'))[1];
const settle = () => new Promise(resolve => setImmediate(resolve));

test('real inline script switches method, rejects late responses, shows exact marks and retry error', async () => {
  const fields = {'sel-index': '沪深300', 'sel-method': 'premium', 'inp-exit': '50', 'inp-reenter': '10', 'inp-ratio': '100'};
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {value: fields[id], style: {}, listeners: {},
      addEventListener(type, cb) { this.listeners[type] = cb; }});
    return nodes.get(id);
  }
  const requests = [], rendered = [], frames = [];
  const callbacks = {};
  const listen = (type, fn) => { callbacks[type] = fn; };
  let resizes = 0;
  node('pe-chart').clientWidth = 880;
  assert.match(html, /<script defer src="\/static\/echarts\.min\.js/);
  vm.runInNewContext(source, {URLSearchParams, AbortController,
    document: {getElementById: node, readyState: 'loading', addEventListener: listen},
    window: {addEventListener: listen}, requestAnimationFrame: cb => frames.push(cb),
    echarts: {init: () => ({setOption: opt => rendered.push(opt), getWidth: () => 880,
      getHeight: () => 450, resize() { resizes++; }})}, JTTheme: {colors: () => ({})},
    fetch: (request, {signal}) => new Promise(resolve => requests.push({signal, q: new URL(request, 'http://test.local').searchParams,
      reply: (data, ok = true) => resolve({ok, status: ok ? 200 : 502, json: async () => data})}))});
  assert.equal(requests[0].q.get('method'), 'premium');
  node('sel-method').value = 'rank_rebound';
  void node('sel-method').listeners.change();
  assert.ok(requests[0].signal.aborted);
  assert.equal(requests[1].q.get('method'), 'rank_rebound');
  void node('sel-method').listeners.change();
  assert.equal(requests.length, 2, '相同的进行中请求只发一次');
  const snapshot = {...payloads.rank_rebound.snapshot, pe_date: '2024-01-31',
    coverage_start: '2011-06-01', max_pe_age_days: 45, truncated: true};
  requests[1].reply({...payloads.rank_rebound, snapshot});
  await settle();
  const candidate = payloads.rank_rebound.backtest;
  assert.equal(node('cmp-label').textContent, candidate.label);
  assert.match(node('kpi-row').innerHTML, /PE 观测 · 2024-01-31/);
  assert.match(node('valuation-coverage').textContent, /45 个自然日.*缺口.*2011-06-01/);
  assert.match(node('evt-tbody').innerHTML, /站上 MA60/);
  assert.match(node('evt-tbody').innerHTML, /100% → 0%/);
  assert.equal((node('strategy-tbody').innerHTML.match(/<tr/g) || []).length, 5);
  assert.equal(rendered.length, 0);
  callbacks.DOMContentLoaded();
  assert.equal(resizes, 0);
  assert.equal(rendered[0].xAxis.splitNumber, 8);
  const marks = rendered[0].series.filter(s => s.type === 'scatter').flatMap(s => s.data);
  assert.equal(marks.length, candidate.event_marks.length);
  for (const m of marks) {
    assert.equal(m.value[0], m.event.date);
    assert.equal(m.value[1], m.event.pe);
    assert.ok(m.event.effective_date > m.event.date);
  }
  requests[0].reply(payloads.premium);
  await settle();
  assert.equal(rendered.length, 1);
  const retry = node('btn-run').listeners.click();
  requests[2].reply({detail: '测试超时'}, false);
  await retry;
  assert.match(node('err-banner').textContent, /测试超时.*保留上次结果/);
  assert.equal(node('btn-run').disabled, false);
  assert.equal(rendered.length, 1);
  node('pe-chart').clientWidth = 380;
  for (let i = 0; i < 15; i++) callbacks.resize();
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.equal(resizes, 1);
  assert.equal(rendered[1].xAxis.splitNumber, 4);
  assert.equal(rendered[1].series, undefined);
  callbacks['jt-theme-change']();
  assert.equal(rendered[2].series.length, 4);
  assert.equal(requests.length, 3);
  node('sel-index').value = '中证500';
  const switching = node('sel-index').listeners.change();
  assert.match(node('valuation-coverage').textContent, /正在加载 中证500.*仍显示 沪深300/);
  requests[3].reply({...payloads.rank_rebound, symbol: '上证50'});
  await switching;
  assert.match(node('err-banner').textContent, /不匹配.*保留上次结果/);
  assert.match(node('valuation-coverage').textContent, /沪深300.*45 个自然日/);
  assert.equal(rendered.length, 3);
  const updated = node('btn-run').listeners.click();
  requests[4].reply({...payloads.rank_rebound, symbol: '中证500'});
  await updated;
  assert.match(node('valuation-coverage').textContent, /^中证500 收盘截至/);
  assert.equal(rendered.length, 4);

  node('pe-series').open = true;
  node('pe-series').listeners.toggle();
  assert.match(node('pe-series-rows').innerHTML, /站上 MA60/);
  const pending = node('btn-run').listeners.click();
  const input = node('inp-exit');
  let focused = false;
  input.focus = () => { focused = true; };
  input.setAttribute = (key, value) => { input[key] = value; };
  input.value = '';
  input.listeners.input();
  assert.equal(requests[5].signal.aborted, true);
  await node('btn-run').listeners.click();
  assert.equal(requests.length, 6);
  assert.ok(focused);
  assert.equal(input['aria-invalid'], 'true');
  assert.match(node('err-banner').textContent, /减仓溢价/);
  requests[5].reply(payloads.premium);
  await pending;
  assert.equal(rendered.length, 4);
  assert.equal(node('cmp-label').textContent, candidate.label);
  input.value = '50';
  node('inp-reenter').value = '50';
  await node('btn-run').listeners.click();
  assert.match(node('err-banner').textContent, /低于减仓溢价/);
  node('inp-reenter').value = '0';
  node('inp-ratio').value = '101';
  await node('btn-run').listeners.click();
  assert.match(node('err-banner').textContent, /减仓比例/);
  assert.equal(requests.length, 6);
});
