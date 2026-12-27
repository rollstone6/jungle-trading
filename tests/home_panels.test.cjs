const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync('static/app.js', 'utf8');

function section(start, end) {
  const i = source.indexOf(start), j = source.indexOf(end, i);
  assert.ok(i >= 0 && j > i);
  return source.slice(i, j);
}

function fixture() {
  const requests = [], nodes = new Map();
  function node(id) {
    if (!nodes.has(id)) {
      const handlers = {};
      nodes.set(id, {
        style: {}, dataset: {}, hidden: false,
        classList: {add() {}, remove() {}},
        setAttribute(key, value) { this[key] = value; },
        addEventListener(key, fn) { handlers[key] = fn; },
        click(target = {}) {
          return handlers.click({target, preventDefault() {}, stopPropagation() {}});
        },
      });
    }
    return nodes.get(id);
  }
  const report = id => node('[data-' + id + ']');
  report('report-date-control').dataset = {
    currentDate: '2026-10-13', availableDates: '2026-10-13,2026-10-12',
  };
  const held = [{value: '600001'}];
  node('regime-pool').hidden = true;
  const ctx = vm.createContext({
    document: {
      getElementById: node, querySelector: node, createElement: () => ({
        get innerHTML() { return this.textContent; },
      }),
      querySelectorAll: s => s === '#chart-stock option[data-held]' ? held : [],
      dispatchEvent() {}, addEventListener() {},
    },
    Event: class {}, PALETTE: {regimeGrad: {}}, showToast() {}, console: {error() {}},
    window: {addEventListener() {}, location: {origin: 'https://example.com'}},
    URL,
    fetch: url => new Promise(resolve => {
      requests.push({url, respond: (data, ok = true) => resolve({ok, json: async () => data})});
    }),
  });
  vm.runInContext(
    section('function apiUrl(', '\n}') + '\n}\n' +
    section('function pad(', '\n}') + '\n}\n' +
    section('function bindReportDatePicker()', '\nbindReportDatePicker();') +
    section('async function loadPositionRegime(', '\nbindRegimeScan();'), ctx);
  return {ctx, node, held, report, requests};
}

function scan(label, second, stale = false) {
  return {fetchedAt:'2026-10-13 15:01:00', stale, stocks:[label, second].map((name, i) => ({
    code: i ? '600002' : '600001', name, label:name, regime:'neutral', ma_dev_pct:0,
    bandwidth_pct:0, outside_ratio:0,
  }))};
}

test('日 K 页仅在展开扫描或从旧链接进入时请求全池，空仓可直接浏览股票池', async () => {
  const {ctx, node, held, requests} = fixture();
  ctx.bindRegimeScan();
  assert.equal(requests.length, 0);
  held.length = 0;
  ctx.window.location.hash = '#position-regime';
  node('regime-pool').hidden = false;
  ctx.bindRegimeScan();
  assert.equal(node('position-regime').open, true);
  assert.equal(requests.length, 1);
  requests[0].respond(scan('甲', '乙'));
  await new Promise(resolve => setImmediate(resolve));
  assert.match(node('regime-panel-list').innerHTML, /暂无持仓/);
  assert.match(node('regime-pool').innerHTML, /甲.*乙/s);
  assert.doesNotMatch(node('regime-pool').innerHTML, /看持仓/);
});

test('重新扫描使用正确参数，刷新展开和收起的股票池并阻止并发重入', async () => {
  const {ctx, node, requests} = fixture();
  const start = ctx.loadPositionRegime();
  assert.equal(requests[0].url, 'https://example.com/api/regime/latest');
  requests[0].respond(scan('中性', '甲'));
  await start;
  node('regime-pool-btn').click();
  const pool = node('regime-pool');
  assert.match(pool.innerHTML, /甲/);
  const next = node('regime-rescan-btn').click();
  ctx.loadPositionRegime();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].url, 'https://example.com/api/regime/latest?refresh=1');
  requests[1].respond(scan('区间型', '乙'));
  await next;
  const list = node('regime-panel-list').innerHTML;
  assert.match(list, /区间型/);
  assert.match(list, /href="\/#pos-600001"/);
  assert.match(pool.innerHTML, /href="\/charts\?code=600002"/);
  assert.doesNotMatch(pool.innerHTML, /看持仓/);
  assert.match(pool.innerHTML, /乙/);
  assert.doesNotMatch(pool.innerHTML, /甲/);
  node('regime-pool-btn').click();
  assert.ok(pool.hidden);
  const third = ctx.loadPositionRegime(true);
  requests[2].respond(scan('趋势型', '丙', true));
  await third;
  assert.match(node('regime-panel-time').textContent, /缓存/);
  node('regime-pool-btn').click();
  assert.match(pool.innerHTML, /丙/);
});

test('扫描失败提供重试，空结果不覆盖有效缓存', async () => {
  const {ctx, node, requests} = fixture();
  const first = ctx.loadPositionRegime();
  requests[0].respond({detail:'error'}, false);
  await first;
  assert.match(node('regime-countbar').innerHTML, /重试/);
  const retry = node('regime-rescan-btn').click();
  requests[1].respond(scan('趋势型', '股票池'));
  await retry;
  const bad = ctx.loadPositionRegime(true);
  requests[2].respond({stocks:[]});
  await bad;
  assert.match(node('regime-panel-time').textContent, /保留上次/);
  assert.match(node('regime-panel-list').innerHTML, /趋势型/);
  assert.equal(node('regime-rescan-btn').disabled, false);
});

test('首屏加载最新报告，快速换日不被旧响应覆盖，切换失败保留上次报告', async () => {
  const template = fs.readFileSync('templates/index.html', 'utf8');
  for (const attribute of ['data-report-date-control', 'data-report-calendar', 'data-open-report-date',
      'data-current-date="{{ current_date }}"', 'data-available-dates="{{ available_dates }}"']) {
    assert.ok(template.includes(attribute), attribute);
  }
  const {ctx, report, requests} = fixture();
  ctx.bindReportDatePicker();
  const choose = date => report('report-calendar').click({
    closest: selector => selector === '[data-report-day]' ? {dataset:{reportDay:date}} : null,
  });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  assert.match(requests[0].url, /strategies\?date=2026-10-13$/);
  choose('2026-10-12');
  requests[1].respond({combined:'选中日期的报告', updated_at:'2026-10-12 15:00:00'});
  await flush();
  requests[0].respond({combined:'旧响应'});
  await flush();
  assert.equal(report('ai-report-content').innerHTML, '选中日期的报告');
  assert.match(report('open-report-date').textContent, /2026-10-12/);
  assert.match(report('ai-report-time').textContent, /15:00:00/);
  choose('2026-10-13');
  requests[2].respond({}, false);
  await flush();
  assert.equal(report('ai-report-content').innerHTML, '选中日期的报告');
  assert.match(report('ai-report-time').textContent, /失败/);
});

test('ETF 切换标签保留页面读取时间，空结果和失败清除加载提示', async () => {
  const {ctx, node, requests} = fixture();
  let reads = 0;
  ctx.Date = class {
    toLocaleString(_, options) {
      assert.equal(options.timeZone, 'Asia/Shanghai');
      return '12/23 10:0' + ++reads;
    }
  };
  vm.runInContext(section('let _etfData =', '\nbindETFTabs();'), ctx);
  const time = node('etf-update-time');
  const load = ctx.loadETFFlow();
  requests[0].respond({items: [{code:'513310', name:'样本', main_net_inflow:20}]});
  await load;
  assert.match(time.textContent, /页面读取于 12\/23 10:01/);
  vm.runInContext("_etfTab = 'apply'; renderETFTab()", ctx);
  assert.equal(time.textContent, '暂无申购数据');
  vm.runInContext("_etfTab = 'realtime'; renderETFTab()", ctx);
  assert.match(time.textContent, /页面读取于 12\/23 10:01/);
  const empty = ctx.loadETFFlow();
  requests[1].respond({items:[]});
  await empty;
  assert.equal(time.textContent, '暂无主力净流入数据');
  const failure = ctx.loadETFFlow();
  requests[2].respond({}, false);
  await failure;
  assert.equal(time.textContent, '读取失败');
});
