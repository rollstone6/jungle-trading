const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync('templates/quant.html', 'utf8');
const page = fs.readFileSync('static/quant-page.js', 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

// 运行完整的页面脚本，独立推进数据、图表库及绘制帧，包含已经取消的迟到响应。
function fixture(tab) {
  const nodes = new Map(), requests = [], engines = [], frames = [];
  const options = [], series = [], fills = [];
  const node = id => {
    assert.ok(html.includes(`id="${id}"`), id);
    if (!nodes.has(id)) nodes.set(id, {
      style: {}, dataset: {}, hidden: false, disabled: false, clientWidth: 800, clientHeight: 560,
      classList: { add() {}, remove() {}, toggle() {}, contains: key => key === 'active' && id === 'panel-' + tab },
      addEventListener(key, fn) { this[key] = fn; }, setAttribute() {}, scrollIntoView() {},
      querySelectorAll() { return []; }, insertAdjacentHTML(_, markup) { this.innerHTML += markup; },
    });
    return nodes.get(id);
  };
  const makeSeries = () => ({
    setData(rows) { series.push(rows); }, setMarkers() {}, applyOptions() {},
  });
  const libraries = {
    echarts: { init: () => ({ setOption(data) { options.push(data); } }) },
    LightweightCharts: { createChart: () => ({
      addCandlestickSeries: makeSeries, addAreaSeries: makeSeries,
      applyOptions() {}, timeScale: () => ({fitContent() {}}),
    }) },
  };
  const ctx = {
    console, AbortController, addEventListener() {},
    requestAnimationFrame(fn) { frames.push(fn); },
    document: {
      getElementById: node, addEventListener() {}, querySelectorAll() { return []; },
      querySelector(s) {
        if (s.includes('#tab-row')) return {dataset: {tab}};
        if (s.includes('#scan-subtabs')) return {dataset: {scan: 'signal'}};
      },
    },
    JTTheme: { colors: () => ({red:'up', green:'down'}), toRgba: c => c, onTheme(fn) { ctx.changeTheme = fn; } },
    JTCharts: { load(name) {
      const key = name === 'echarts' ? name : 'LightweightCharts';
      return new Promise((resolve, reject) => engines.push({
        name, reject, ready() { ctx[key] = libraries[key]; resolve(ctx[key]); },
      }));
    }},
    fetch(url, opts) {
      return new Promise((resolve, reject) => requests.push({
        url, body: opts?.body, signal: opts?.signal, reject, reply(data) { resolve({ok:true, json: async () => data}); },
      }));
    },
  };
  node('chip-canvas').getContext = () => new Proxy({
    fillRect(...args) { fills.push(args); }, measureText: () => ({width: 1}),
  }, {get: (self, key) => self[key] || (() => {})});
  ctx.window = ctx;
  vm.runInNewContext(page, ctx);
  return {ctx, node, requests, engines, options, series, fills, flush() { frames.splice(0).forEach(fn => fn()); }};
}

test('信号页无阻塞脚本，默认页不请求图表库', () => {
  assert.doesNotMatch(html, /<script src=|echarts\.min\.js|lightweight-charts\.standalone/);
  const {requests, engines} = fixture('signals');
  assert.deepEqual(requests.map(r => r.url), ['/api/quant/strategies']);
  assert.equal(engines.length, 0);
});

test('大盘行情与组件并行，库失败仍有表格，单独重试不重复扫描', async () => {
  const {node, requests, engines, options, flush} = fixture('sentiment');
  assert.deepEqual(engines.map(e => e.name), ['echarts']);
  assert.equal(requests[0].url, '/api/quant/sentiment');
  const row = {date: '2026-10-14', close: 10, yang: 60, yin: 40, force: 1, finger: 'gold', trendRed: true};
  requests[0].reply({status:'ready', latest:row, series:[row], table:[row], signals:[],
    backtest:{gold:{}, silver:{}}, experimental:{}, asOf:row.date});
  engines[0].reject(new Error('offline'));
  await tick();
  assert.match(node('sent-table').innerHTML, /60%/);
  assert.equal(node('sent-engine-retry').hidden, false);
  assert.equal(options.length, 0);
  const retry = node('sent-engine-retry').click();
  engines[1].ready();
  await retry;
  flush();
  assert.equal(options.length, 1);
  assert.equal(options[0].series[0].markPoint.data[0].value, '▲');
  assert.equal(options[0].series[4].data[0].itemStyle.color, 'up');
  assert.equal(requests.length, 1);
});

test('筹码先渲染 10 行，其余只追加一次，重复点击合并，切股丢弃旧行情', async () => {
  const {ctx, node, requests, engines, fills, flush} = fixture('chip');
  assert.equal(engines.length, 0);
  const stocks = Array.from({length: 200}, (_, i) => ({name:'样本', symbol:String(600000+i), metrics:{}}));
  requests[0].reply({stocks});
  await tick();
  const rows = () => node('chip-body').innerHTML.match(/<tr /g).length;
  assert.equal(rows(), 10);
  for (let i = 0; i < 3; i++) node('chip-more').click();
  assert.equal(rows(), 200);
  assert.match(node('chip-body').innerHTML, /data-chip-row="199"/);
  const first = ctx.showChipDetail('600001', '甲');
  ctx.showChipDetail('600001', '甲');
  const next = ctx.showChipDetail('600002', '乙');
  assert.equal(requests.length, 3);
  assert.equal(requests[1].signal.aborted, true);
  const payload = {metrics:{peak_price:11}, distribution:[{price:11,ratio:5}], close: 12};
  requests[2].reply(payload);
  await next;
  requests[1].reply({...payload, close: 22});
  await first;
  flush();
  assert.match(node('chip-detail-sub').innerHTML, /现价 12/);
  assert.equal(fills.length, 1);
  const stale = ctx.showChipDetail('600003', '丙');
  node('chip-detail-close').click();
  requests[3].reply(payload);
  await stale;
  flush();
  assert.equal(fills.length, 1);
});

test('实验室图表不等待行情库，隐藏时暂缓绘制，同一股票的新结果会替换旧曲线', async () => {
  const {ctx, node, engines, requests, series} = fixture('lab');
  assert.deepEqual(engines.map(e => e.name), ['lightweight']);
  assert.deepEqual(requests.map(r => r.url), ['/api/lab/result','/api/lab/db']);
  const data = value => ({ready:true, stocks:[{
    code:'600001', name:'样本', metrics:{}, range:[], trades:[], candles:[{c:value}], equity:[{v:value}],
  }]});
  node('lab-kline-chart').clientWidth = 0;
  requests[0].reply(data(11));
  engines[0].ready();
  await tick();
  assert.match(node('lab-bt-tbody').innerHTML, /样本/);
  assert.equal(series.length, 0);
  node('lab-kline-chart').clientWidth = 550;
  ctx.initLabIfNeeded();
  ctx.initLabIfNeeded();
  ctx.changeTheme();
  assert.equal(series.length, 2);
  assert.equal(series[0][0].close, 11);
  assert.equal(series[1][0].value, 11);
  assert.equal(requests.length, 2);
  ctx.loadLab();
  requests[2].reply(data(22));
  requests[1].reject(new Error('outdated'));
  await tick();
  assert.equal(series.length, 4);
  assert.equal(series[3][0].value, 22);
  assert.ok(!node('lab-err-text').textContent);
});

test('实验室固定模式拒绝小数周期，自适应忽略手动输入并显示失败数量', async () => {
  const {node, requests} = fixture('lab');
  node('lab-inp-fast').value = '2.8';
  node('lab-inp-slow').value = '20';
  await node('lab-btn-run').click();
  assert.equal(requests.length, 2);
  assert.match(node('lab-err-text').textContent, /整数/);
  node('lab-inp-adaptive').checked = true;
  const pending = node('lab-btn-run').click();
  assert.equal(requests[2].url, '/api/lab/run');
  assert.deepEqual(JSON.parse(requests[2].body), {mode:'adaptive'});
  requests[2].reply({run_id:2, stocks:1, failed:['600001']});
  await tick();
  assert.match(node('lab-run-hint').textContent, /1 只失败/);
  requests[3].reply({ready:false});
  requests[4].reject(new Error('offline'));
  await pending;
  assert.equal(node('lab-btn-run').disabled, false);
});
