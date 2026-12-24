const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

async function panel(name, ...responses) {
  const path = 'templates/research_' + name + '.html';
  const html = fs.readFileSync(path, 'utf8');
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .find(match => /\bload\(\);\s*$/.test(match[1]))[1];
  const nodes = new Map();
  const requests = [];
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      addEventListener(type, action) { this[type] = action; },
    });
    return nodes.get(id);
  }
  // The last statement, load(), returns the initial request promise.
  await vm.runInNewContext(script, {
    document: {getElementById: node, querySelectorAll: () => []},
    fetch: async url => {
      requests.push(url);
      const data = responses.shift();
      return {ok: !data.detail, json: async () => data};
    },
  }, {filename: path});
  assert.deepEqual(requests, ['/api/research/' + name]);
  assert.equal(node('refresh').disabled, false);
  return {node, requests};
}

const fetchedAt = '2026-12-23 15:05:00';
const signal = {
  code: '600001', name: '离线样本', price: 10, chg: -2, turnover_yi: 1,
  main_inflow_wan: 200, inflow_rate: 2, super_inflow_wan: 180, large_inflow_wan: null,
};

test('资金流区分未拆分的大单与零值，标明取样范围和有效行数', async () => {
  const data = {fetchedAt, universe: 300, valid_count: 289, signal_count: 1,
    signals: [signal], inflow_top: [signal], source: '新浪财经'};
  const {node, requests} = await panel('moneyflow', data, {
    ...data, stale: true, universe: 500, source_total: 5570, source: '东方财富',
    signals: [{...signal, large_inflow_wan: 0}],
  });
  assert.match(node('signals').innerHTML, /<td>180万<\/td>\s*<td>—<\/td>/);
  assert.doesNotMatch(node('signals').innerHTML, /null万|undefined万/);
  assert.match(node('meta').textContent, /已取 300 只.*仅统计返回样本/);
  assert.equal(node('k-universe').textContent, 289);
  await node('refresh').click();
  assert.equal(requests.at(-1), '/api/research/moneyflow?refresh=1');
  assert.match(node('meta').textContent, /刷新失败.*缓存.*500\/5570.*取样/);
  assert.match(node('signals').innerHTML, /<td>0万<\/td>/);
});

test('资金流读取失败后能重试，缺失数据不显示成零信号', async () => {
  const {node, requests} = await panel('moneyflow', {detail: '暂不可用'},
    {fetchedAt, universe: 40, valid_count: 40, signal_count: 0, signals: []});
  assert.equal(node('err-banner').hidden, false);
  assert.equal(node('k-signals').textContent, '—');
  await node('err-retry').click();
  assert.equal(requests.at(-1), '/api/research/moneyflow?refresh=1');
  assert.equal(node('err-banner').hidden, true);
  assert.equal(node('k-signals').textContent, 0);
  assert.match(node('signals').innerHTML, /当前无背离信号/);
});

test('组合排行分别展示上榜次数与去重后的买卖组合数，过期时标注缓存', async () => {
  const data = {fetchedAt, available: 1, top: 30, dims: [
    {label: '日收益', items: [{rank: 1, name: '组合甲', op: '卖出', stock: '电科网安'}]},
    {label: '总收益', error: '暂不可用', items: []},
  ], hot_stocks: [
    {name: '电科网安', count: 4, buy: 1, sell: 3},
    {name: '跨榜样本', count: 5, buy: 1, sell: 1},
  ]};
  const {node} = await panel('rankings', data, {...data, stale: true});
  assert.match(node('meta').textContent, /已获取 1\/2 个榜单/);
  assert.match(node('hot').innerHTML, /电科网安.*4 次上榜<br>买入 1 组 · 卖出 3 组/);
  assert.match(node('hot').innerHTML, /跨榜样本.*5 次上榜<br>买入 1 组 · 卖出 1 组/);
  assert.match(node('tbody').innerHTML, /卖出 电科网安/);
  await node('refresh').click();
  assert.match(node('meta').textContent, /刷新失败.*2026-12-23.*缓存数据/);
});
