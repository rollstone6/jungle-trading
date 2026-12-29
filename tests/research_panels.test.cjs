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
  assert.match(node('flow-basis').textContent, /新浪净流入额 ÷ 该股当日成交额 × 100%。.*流入额减去流出额/);
  assert.doesNotMatch(node('flow-basis').textContent, /主力/);
  for (const id of ['signals-net', 'top-net']) assert.equal(node(id).textContent, '新浪净流入');
  for (const id of ['signals', 'top']) assert.match(node(id).innerHTML, /<td>2%<\/td>/);
  await node('refresh').click();
  assert.equal(requests.at(-1), '/api/research/moneyflow?refresh=1');
  assert.match(node('meta').textContent, /刷新失败.*缓存.*500\/5570.*取样/);
  assert.match(node('flow-basis').textContent, /主力净流入额 ÷ 该股当日成交额 × 100%。.*超大单和大单/);
  for (const id of ['signals-net', 'top-net']) assert.equal(node(id).textContent, '主力净流入');
  assert.match(node('signals').innerHTML, /<td>0万<\/td>/);
});

test('资金流读取失败后能重试，缺失数据不显示成零信号', async () => {
  const {node, requests} = await panel('moneyflow', {detail: '暂不可用'},
    {fetchedAt, universe: 40, valid_count: 40, signal_count: 0, signals: []});
  assert.equal(node('err-banner').hidden, false);
  assert.equal(node('k-signals').textContent, '—');
  await Promise.all([node('err-retry').click(), node('err-retry').click()]);
  assert.equal(requests.length, 2);
  assert.equal(requests.at(-1), '/api/research/moneyflow?refresh=1');
  assert.equal(node('err-banner').hidden, true);
  assert.equal(node('k-signals').textContent, 0);
  assert.match(node('signals').innerHTML, /当前无背离信号/);
  assert.doesNotMatch(node('flow-basis').textContent, /主力|新浪/);
  assert.match(node('meta').textContent, /数据源 未标明/);
});

test('资金流缺报不伪装成零，刷新失败保留上次完整快照及其时间', async () => {
  const data = {fetchedAt, source: '新浪财经', universe: 3, valid_count: 2, signal_count: 1, signals: [
    {...signal, price: null, super_inflow_wan: 0, super_inflow_known: false,
      large_inflow_wan: 0, large_inflow_known: true},
  ], inflow_top: [signal]};
  const {node} = await panel('moneyflow', {}, data, {detail: '网络中断'},
    {...data, source: '东方财富', inflow_top: [null]});
  assert.equal(node('k-signals').textContent, '—');
  await node('err-retry').click();
  const previous = node('signals').innerHTML;
  assert.match(previous, /<td>—<\/td>\s*<td>0万<\/td>/);
  for (let i = 0; i < 2; i++) {
    await node('refresh').click();
    assert.equal(node('signals').innerHTML, previous);
    assert.match(node('meta').textContent, /刷新失败.*保留.*2026-12-23 15:05:00.*新浪财经/);
    assert.match(node('flow-basis').textContent, /新浪净流入额/);
    for (const id of ['signals-net', 'top-net']) assert.equal(node(id).textContent, '新浪净流入');
    assert.equal(node('k-signals').textContent, 1);
    assert.equal(node('refresh').disabled, false);
  }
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
  const tabs = node('tabs');
  const tab = {dataset: {i: '1'}, classList: new Set()};
  const previous = {classList: {remove() { this.removed = true; }}};
  tabs.querySelector = () => previous;
  const before = tabs.innerHTML;
  tabs.click({target: {closest: () => tab}, currentTarget: tabs});
  assert.equal(tabs.innerHTML, before);
  assert.ok(tab.classList.has('active') && previous.classList.removed);
  assert.match(node('tbody').innerHTML, /暂不可用/);
  await node('refresh').click();
  assert.match(node('meta').textContent, /刷新失败.*2026-12-23.*缓存数据/);
});

test('组合排序切换支持当前状态，榜单重排按维度保留，响应无效时不丢已读内容', async () => {
  const daily = {label:'日排行', dim:'daily', items:[{rank:1,name:'组合 A'}]};
  const total = {label:'总排行', dim:'total', items:[{rank:1,name:'组合 B'}]};
  const data = {dims:[daily,total], fetchedAt, available:2, top:30};
  const {node} = await panel('rankings', data, {...data, dims:[total,daily]}, {dims:[null]});
  assert.match(node('meta').textContent, /2\/2/);
  assert.match(node('tabs').innerHTML, /aria-pressed="true">日排行/);
  const makeButton = index => ({
    dataset:{i:index}, classList:{add(){}, remove(){}},
    setAttribute(key, value) { this[key] = value; },
  });
  const a = makeButton(0), b = makeButton(1), tabs = node('tabs');
  tabs.querySelector = () => a;
  tabs.click({target:{closest:()=>b},currentTarget:tabs});
  assert.equal(a['aria-pressed'], 'false');
  assert.equal(b['aria-pressed'], 'true');
  assert.match(node('rank-caption').textContent,/总排行 · 1 个组合/);
  await node('refresh').click();
  assert.match(node('tbody').innerHTML,/组合 B/);
  assert.match(tabs.innerHTML, /aria-pressed="true">总排行/);
  await node('refresh').click();
  assert.match(node('tbody').innerHTML,/组合 B/);
  assert.match(node('meta').textContent,/刷新失败.*保留.*2026-12-23/);
});

test('资金流的零值、负值与缺失值分开显示', async () => {
  const {node} = await panel('moneyflow', {fetchedAt, universe:3, valid_count:3, signal_count:0,
    signals:[], inflow_top:[{...signal,main_inflow_wan:0}, {...signal,main_inflow_wan:-200},
      {...signal,main_inflow_wan:null,chg:null,inflow_rate:null}]});
  const table = node('top').innerHTML;
  assert.doesNotMatch(table,/\+-|null|undefined|\+0万/);
  assert.match(table,/>0万</);
  assert.match(table,/>-200万</);
  assert.match(table,/>—</);
});

test('快速折叠再展开同一基金沿用请求，可在失败后重试', async () => {
  const html = fs.readFileSync('templates/research_funds.html', 'utf8');
  const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .find(match => match[1].includes('async function toggleDetail'))[1];
  const nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      dataset: {}, addEventListener(type, action) { this[type] = action; },
      classList: {add() { this.open = true; }, remove() { this.open = false; }},
      querySelector() { return null; }, prepend(loader) { this.loader = loader; },
    });
    return nodes.get(id);
  }
  const calls = [];
  const detail = node('detail-0');
  const button = {setAttribute(key, value) { this[key] = value; }};
  detail.previousElementSibling = {querySelector: () => button};
  const fund = {code: '161005', ok: true, name: '基金样本'};
  const holdings = {holdings: [{rank: 1, ratio: 2, name: '样本股票'}]};
  await vm.runInNewContext(script, {
    document: {getElementById: node, createElement: () => ({isConnected: true}),
      querySelector: () => detail.classList.open ? detail : null},
    fetch: async url => {
      calls.push(url);
      const data = [{funds: [fund]}, {}, holdings][calls.length - 1];
      return {ok: true, json: async () => data};
    },
  });
  const body = node('tbody');
  const toggle = () => body.click({target: {closest: () => ({dataset: {code: fund.code, idx: '0'}})}});
  toggle();
  toggle();
  assert.equal(button['aria-expanded'], 'false');
  toggle();
  assert.equal(button['aria-expanded'], 'true');
  assert.deepEqual(calls, ['/api/research/funds', '/api/research/funds/holdings?fund_code=161005']);
  await new Promise(resolve => setImmediate(resolve));
  const container = node('detail-content-0');
  assert.match(container.loader.textContent, /加载失败/);
  toggle();
  toggle();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 3);
  assert.match(container.innerHTML, /样本股票/);
});
