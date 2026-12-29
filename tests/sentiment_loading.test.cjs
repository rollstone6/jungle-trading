const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('templates/quant.html', 'utf8');
const source = fs.readFileSync('static/quant-page.js', 'utf8');
assert.match(html, /<script defer src="\/static\/quant-page\.js\?v=[^"]+"><\/script>/);
new vm.Script(source); // Check the full page script even though the scheduler is tested in isolation.
function section(start, end) {
  const i = source.indexOf(start), j = source.indexOf(end, i);
  assert.ok(i >= 0 && j > i, start);
  return source.slice(i, j);
}
function fixture() {
  const nodes = new Map();
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, {hidden: true, disabled: false,
      classList: {contains: cls => cls === 'active' && ctx.active}});
    return nodes.get(id);
  };
  const requests = [], timers = [], frames = [], rendered = [], charts = [];
  let now = Date.parse('2026-10-13T14:59:00+08:00');
  const listeners = {};
  const addEventListener = (name, fn) => { listeners[name] = fn; };
  const ctx = {
    Date: class extends Date { static now() { return now; } },
    window: {echarts:{}, addEventListener}, prepareSentChart() {},
    document: {getElementById: node, addEventListener}, active: true, console,
    setTimeout(fn, ms) { timers.push({fn, ms}); return fn; },
    clearTimeout(fn) { const i = timers.findIndex(t => t.fn === fn); if (i >= 0) timers.splice(i, 1); },
    requestAnimationFrame(fn) { frames.push(fn); },
    fetchJSON(url, options) { return new Promise((resolve, reject) => requests.push({url, options, resolve, reject})); },
    renderSentChart(d) { charts.push(d.asOf); },
    record(d) { rendered.push(d.asOf); node('sent-meta').textContent = d.asOf; },
  };
  vm.runInNewContext(section('const scanState =', '// ---------- 全市场开关') +
    section('let sentChart =', 'function renderSentiment(') +
    'function renderSentiment(d) { sentSnapshot = sentData = d; record(d); scheduleSentChart(); }', ctx);
  return {ctx, node, requests, timers, frames, rendered, charts, listeners, advance(ms) { now += ms; }};
}
const cached = {asOf: '2026-10-12'};
const ready = {status: 'ready', asOf: '2026-10-13'};
const scanning = {status: 'scanning', preview: cached};
const sketch = {status:'index', asOf:'2026-10-13', intraday:true, series:[
  {date:'2026-10-12', low:9, open:12, close:10, high:15},
  {date:'2026-10-13', low:10, open:11, close:13, high:16},
]};

test('冷启动先展示带日期的指数 K 线，确认结果到达再展示统计与交互图', async () => {
  const {ctx, requests, timers, frames, rendered, charts, node} = fixture();
  const init = ctx.initSentIfNeeded();
  requests[0].resolve({status:'scanning', indexPreview:true, waiting:true});
  await init;
  assert.equal(requests[1].url, '/api/quant/sentiment?preview=1');
  requests[1].resolve(sketch);
  await Promise.resolve();
  assert.equal(node('sent-sketch').hidden, false);
  assert.match(node('sent-sketch-title').textContent, /暂不含信号.*2026-10-13.*盘中.*13\.00/);
  assert.equal(node('sent-sketch-svg').innerHTML.match(/<path/g).length, 4);
  assert.match(node('sent-bt').textContent, /正在更新/);
  assert.deepEqual(rendered, []);
  assert.equal(timers[0].ms, 300);
  const poll = timers.shift().fn();
  requests[2].resolve({status:'scanning',waiting:true});
  await poll;
  assert.equal(timers[0].ms, 150);
  const poll2 = timers.shift().fn();
  requests[3].resolve(ready);
  await poll2;
  frames.shift()();
  assert.equal(node('sent-sketch').hidden, true);
  assert.deepEqual(charts, [ready.asOf]);
});

test('迟到的指数预览不覆盖完整结果，也不复用到下一个请求', async () => {
  const {ctx, requests, timers, node, rendered} = fixture();
  const init = ctx.initSentIfNeeded();
  requests[0].resolve({status:'scanning', indexPreview:true, waiting:true});
  await init;
  const poll = timers.shift().fn();
  requests[2].resolve(ready);
  await poll;
  requests[1].resolve(sketch);
  await Promise.resolve();
  assert.equal(node('sent-sketch').hidden, true);
  assert.deepEqual(rendered, [ready.asOf]);
});

test('首次激活才请求，重入复用，预览保留日期并按 300ms 起步轮询', async () => {
  const {ctx, requests, timers, frames, rendered, charts, node} = fixture();
  assert.ok(source.indexOf('restoreQuantView();') > source.indexOf('let sentChart ='));
  assert.equal(requests.length, 0);
  const init = ctx.initSentIfNeeded();
  ctx.initSentIfNeeded();
  ctx.loadSentiment(true);
  assert.equal(requests.length, 1);
  requests[0].resolve(scanning);
  await init;
  assert.deepEqual(rendered, [cached.asOf]);
  assert.equal(node('sent-refresh').disabled, true);
  assert.equal(node('sent-preview').hidden, false);
  assert.match(node('sent-preview').textContent, /缓存预览.*2026-10-12.*正在更新/);
  frames.shift()();
  assert.deepEqual(charts, [cached.asOf]);
  for (const delay of [300, 600, 1200, 2400, 3000, 3000]) {
    const timer = timers.shift();
    assert.equal(timer.ms, delay);
    const response = timer.fn();
    assert.equal(requests.at(-1).url, '/api/quant/sentiment?refresh=0&poll=1');
    requests.at(-1).resolve(requests.length === 7 ? ready : scanning);
    await response;
  }
  assert.deepEqual(rendered, [cached.asOf, ready.asOf]);
  assert.equal(node('sent-refresh').disabled, false);
  assert.equal(node('sent-preview').hidden, true);
  assert.deepEqual(timers.map(t => t.ms), [300000]); // 只保留下次刷新，停止轮询
  frames.shift()();
  assert.deepEqual(charts, rendered);
});

test('主动刷新只提交一次，失败保留缓存警告，重试成功后清除，合并同帧绘制', async () => {
  const {ctx, requests, timers, node, frames, charts} = fixture();
  const first = ctx.initSentIfNeeded();
  requests[0].resolve({...cached, status:'ready'});
  await first;
  const refresh = ctx.loadSentiment(true);
  assert.equal(requests[1].url, '/api/quant/sentiment?refresh=1');
  requests[1].resolve({status:'scanning'});
  await refresh;
  const step = timers.shift().fn();
  assert.equal(requests[2].url, '/api/quant/sentiment?refresh=0&poll=1');
  requests[2].resolve({status:'error', error:'数据源超时'});
  await step;
  assert.match(node('sent-preview').textContent, /缓存预览.*2026-10-12.*失败/);
  assert.equal(node('sent-err').hidden, false);
  assert.match(node('sent-err-text').textContent, /超时/);
  assert.equal(node('sent-refresh').disabled, false);
  const retry = ctx.loadSentiment(true);
  requests[3].resolve(ready);
  await retry;
  assert.equal(node('sent-preview').hidden, true);
  assert.equal(node('sent-err').hidden, true);
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.deepEqual(charts, [ready.asOf]);
});

test('隐藏时不初始化图表，返回后绘制最新数据，旧请求不能覆盖', async () => {
  const {ctx, requests, node, frames, charts, rendered} = fixture();
  const old = ctx.initSentIfNeeded();
  const next = ctx.pollScan('sentiment', '/api/quant/sentiment', ctx.renderSentiment,
    node('sent-meta'), node('sent-refresh'));
  ctx.active = false;
  requests[1].resolve(ready);
  await next;
  requests[0].resolve(scanning);
  await old;
  assert.deepEqual(rendered, [ready.asOf]);
  assert.equal(frames.length, 0);
  ctx.active = true;
  ctx.initSentIfNeeded();
  frames.shift()();
  assert.deepEqual(charts, [ready.asOf]);
  assert.equal(requests.length, 2);
});

test('冷启动请求异常可重试，其他扫描保持原三秒间隔', async () => {
  const {ctx, requests, timers, node} = fixture();
  const first = ctx.initSentIfNeeded();
  requests[0].reject(new Error('网络中断'));
  await first;
  assert.equal(node('sent-preview').hidden, true);
  assert.match(node('sent-err-text').textContent, /网络中断/);
  assert.equal(node('sent-refresh').disabled, false);
  const other = ctx.pollScan('box', '/api/quant/box?refresh=1', () => {}, node('meta'), node('btn'), '测试');
  requests[1].resolve(scanning);
  await other;
  assert.deepEqual(timers.map(t => t.ms), [30000, 3000]);
  const step = timers[1].fn();
  assert.equal(requests[2].url, '/api/quant/box?refresh=0');
  requests[2].resolve(ready);
  await step;
  assert.equal(node('btn').disabled, false);
});

test('切换实验规则时同步替换信号和图表，原始快照不受影响', () => {
  const ctx = {};
  vm.runInNewContext(section('function sentimentView(', "document.getElementById('sent-rule').addEventListener"), ctx);
  const raw = {
    series: [{date:'day1',finger:'gold'}, {date:'day2',finger:null}],
    signals: [{date:'day1'}],
    experimental: {markers: [null,'silver'], signals:[{date:'day2'}]},
  };
  const view = ctx.sentimentView(raw, true);
  assert.equal(view.series[0].finger, null);
  assert.equal(view.series[1].finger, 'silver');
  assert.equal(view.signals[0].date, view.series[1].date);
  assert.equal(ctx.sentimentView(raw, false), raw);
  assert.equal(raw.series[0].finger, 'gold');
  assert.equal(raw.signals[0].date, 'day1');
});

test('14:59 之后跨收盘重新进入时，即使未满五分钟也请求定稿', async () => {
  const {ctx, requests, advance, timers} = fixture();
  const initial = ctx.initSentIfNeeded();
  const intraday = {...ready, intraday: true, generatedAt: ready.asOf + 'T14:59:00+08:00'};
  requests[0].resolve(intraday);
  await initial;
  assert.deepEqual(timers.map(t => t.ms), [60000]);
  advance(120000);
  const next = ctx.initSentIfNeeded();
  assert.equal(requests.length, 2);
  requests[1].resolve(ready);
  await next;
});

test('停留时按服务端剩余有效期自动刷新，切回、聚焦、恢复事件不重复计算', async () => {
  const {ctx, requests, rendered, advance, timers, listeners} = fixture();
  const first = ctx.initSentIfNeeded();
  const snapshot = {...ready, generatedAt: ready.asOf + 'T14:58:19+08:00', refreshAfterSeconds: 19};
  requests[0].resolve(snapshot);
  await first;
  assert.deepEqual(timers.map(t => t.ms), [19000]);
  advance(19000);
  const update = timers.shift().fn();
  listeners.focus(); listeners.pageshow(); listeners.visibilitychange(); ctx.initSentIfNeeded();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].url, '/api/quant/sentiment');
  assert.equal(requests[1].options.cache, 'no-store');
  requests[1].resolve({...snapshot, refreshAfterSeconds: 3600});
  await update;
  assert.deepEqual(rendered, [ready.asOf]);
  assert.deepEqual(timers.map(t => t.ms), [3600000]);
  ctx.document.hidden = true;
  listeners.visibilitychange();
  advance(3600001);
  assert.equal(timers.length, 0);
  listeners.focus();
  assert.equal(requests.length, 2);
  ctx.document.hidden = false;
  const resume = listeners.visibilitychange();
  listeners.pageshow();
  assert.equal(requests.length, 3);
  requests[2].resolve({...snapshot, generatedAt: ready.asOf + 'T16:00:00+08:00'});
  await resume;
  assert.equal(rendered.length, 2);
});

test('隐藏面板暂停未完成的轮询，返回时接续普通查询，过期结果与失败会延迟重试', async () => {
  const {ctx, requests, advance, timers, node} = fixture();
  const init = ctx.initSentIfNeeded();
  requests[0].resolve(scanning);
  await init;
  ctx.active = false;
  await timers.shift().fn();
  assert.equal(requests.length, 1);
  assert.equal(timers.length, 0);
  ctx.active = true;
  const resume = ctx.initSentIfNeeded();
  assert.equal(requests[1].url, '/api/quant/sentiment');
  requests[1].resolve({...ready, expired: true, refreshAfterSeconds: 1});
  await resume;
  assert.match(node('sent-preview').textContent, /有效期/);
  for (const response of [{status:'error', error:'超时'}, ready]) {
    assert.deepEqual(timers.map(t => t.ms), [30000]);
    advance(30000);
    const next = timers.shift().fn();
    assert.equal(requests.at(-1).url, '/api/quant/sentiment');
    requests.at(-1).resolve(response);
    await next;
  }
  assert.equal(node('sent-err').hidden, true);
  assert.equal(node('sent-preview').hidden, true);
});

test('缓存预览、正式结果均不可覆盖更晚的行情，休市及收盘待确认需明确标注', async () => {
  const {ctx, node, requests, timers, rendered} = fixture();
  const init = ctx.initSentIfNeeded();
  requests[0].resolve({...cached, status:'ready', indexPending:true});
  await init;
  assert.match(node('sent-preview').textContent, /休市/);
  const update = ctx.loadSentiment(true);
  const intraday = {...ready, intraday:true, indexPending:true, indexTime:'2026-10-13T14:59:00+08:00'};
  requests[1].resolve(intraday);
  await update;
  assert.match(node('sent-preview').textContent, /盘中快照/);
  const refresh = ctx.loadSentiment(true);
  requests[2].resolve(scanning);
  await refresh;
  const step = timers.shift().fn();
  requests[3].resolve({...intraday, indexTime:'2026-10-13T14:57:00+08:00'});
  await step;
  assert.match(node('sent-err-text').textContent, /更早的行情/);
  assert.deepEqual(rendered, [cached.asOf, ready.asOf]);
});

test('尚未初始化的策略页不覆盖已保存的选择', () => {
  let saved;
  const ctx = {
    localStorage: {
      getItem() { return JSON.stringify({tab:'sentiment', strategy:'ma_cross'}); },
      setItem(_, value) { saved = JSON.parse(value); },
    },
    document: {
      querySelector() { return {dataset:{tab:'chip', scan:'signal'}}; },
      getElementById() { return {value:''}; },
    },
  };
  vm.runInNewContext(section('const QUANT_VIEW_KEY', "document.getElementById('tab-row').addEventListener"), ctx);
  ctx.saveQuantView();
  assert.equal(saved.tab, 'chip');
  assert.equal(saved.strategy, 'ma_cross');
});

test('休市时服务端确认旧快照仍有效，切回不重复请求或绘制', async () => {
  const {ctx, requests, rendered} = fixture();
  const init = ctx.initSentIfNeeded();
  requests[0].resolve({...ready, generatedAt:'2024-01-01T16:00:00+08:00'});
  await init;
  await ctx.initSentIfNeeded();
  assert.equal(requests.length, 1);
  assert.deepEqual(rendered, [ready.asOf]);
});

test('回测列出实际命中分母、广度降级和有效天数，未到期样本不报零命中', () => {
  const ctx = {};
  vm.runInNewContext(section('function segBtHTML(', 'function renderSentChart('), ctx);
  const data = {
    yangSource:'index_self',
    backtest:{gold:{count:9,hits:7,hit_prob:77.8,ci:'[45,94]',avg:1}, silver:{count:0},
      years:3, sample_end:'2026-12-28',coverage:{days:726,breadthDays:0,forceDays:120}},
    experimental:{},randomBaseline:{days:706,up_prob:51,down_prob:49},
  };
  const table = ctx.segBtHTML(data);
  assert.match(table, /指数自身（降级）.*已收盘 726 日，广度有效 0 日，力道有效 120 日/);
  assert.match(table, /7\/9/);
  assert.match(table, /暂无满 20 个交易日的样本/);
  assert.match(html, /非实盘记录.*最近 20 个交易日尚未到期的信号不计入样本/);
});
