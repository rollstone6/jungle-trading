// Offline frontend gate: node --test tests/valuation_signals.test.cjs (needs VALUATION_TEST_OUTPUT).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const root = process.env.VALUATION_TEST_OUTPUT;
const html = fs.readFileSync(path.join(root, 'valuation.html'), 'utf8');
const payloads = JSON.parse(fs.readFileSync(path.join(root, 'fixture.json')));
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
  const requests = [], rendered = [];
  vm.runInNewContext(source, {URLSearchParams, document: {getElementById: node}, window: {addEventListener() {}},
    echarts: {init: () => ({setOption: opt => rendered.push(opt), resize() {}})}, JTTheme: {colors: () => ({})},
    fetch: request => new Promise(resolve => requests.push({q: new URL(request, 'http://test.local').searchParams,
      reply: (data, ok = true) => resolve({ok, status: ok ? 200 : 502, json: async () => data})}))});
  assert.equal(requests[0].q.get('method'), 'premium');
  node('sel-method').value = 'rank_rebound';
  void node('sel-method').listeners.change();
  assert.equal(requests[1].q.get('method'), 'rank_rebound');
  requests[1].reply(payloads.rank_rebound);
  await settle();
  const candidate = payloads.rank_rebound.backtest;
  assert.equal(node('cmp-label').textContent, candidate.label);
  assert.match(node('evt-tbody').innerHTML, /站上 MA60/);
  assert.match(node('evt-tbody').innerHTML, /100% → 0%/);
  assert.equal((node('strategy-tbody').innerHTML.match(/<tr/g) || []).length, 5);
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
  assert.match(node('err-banner').textContent, /测试超时/);
  assert.equal(node('btn-run').disabled, false);
  assert.equal(rendered.length, 1);
});
