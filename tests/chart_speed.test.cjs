const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

function functions(file, from, to, names, scope) {
  const source = fs.readFileSync('static/' + file, 'utf8');
  const start = source.indexOf(from);
  const end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start);
  return vm.runInNewContext(source.slice(start, end) + '\n({' + names + '})', scope);
}

test('绘图库按需加载，多图共用一次下载，失败可重新下载', async () => {
  const scripts = [];
  const window = {};
  const document = {
    head: { appendChild(script) { scripts.push(script); } },
    createElement() { return { remove() { this.removed = true; } }; },
  };
  vm.runInNewContext(fs.readFileSync('static/chart-loader.js', 'utf8'), { window, document });
  assert.equal(scripts.length, 0);
  const { load } = window.JTCharts;
  const first = load('echarts');
  assert.equal(load('echarts'), first);
  assert.equal(scripts.length, 1);
  scripts[0].onerror();
  await assert.rejects(first, /重试/);
  assert.ok(scripts[0].removed);
  const retry = load('echarts');
  const other = load('lightweight');
  assert.equal(scripts.length, 3);
  window.echarts = {};
  window.LightweightCharts = {};
  scripts[1].onload();
  scripts[2].onload();
  assert.equal(await retry, window.echarts);
  assert.equal(await other, window.LightweightCharts);
  assert.equal(await load('echarts'), window.echarts);
  assert.equal(scripts.length, 3);
});

function runner(scope) {
  return functions('backtest-page.js', 'async function runBatches(', 'async function runJobs(',
    'runBatches', scope).runBatches;
}
const jobs = Array.from({ length: 14 }, (_, id) => ({
  it: { name: 'ma' }, st: { code: String(600001 + id) }, pd: '1d', body: { id },
}));

test('14 个组合只发 4 个请求，同时最多 2 个，任一批先到可展示，结果顺序保持不变', async () => {
  const pending = [], displayed = [];
  const run = runner({
    fetch(url, { body }) {
      const params = JSON.parse(body);
      return new Promise(resolve => pending.push({ url, params, async finish() {
        resolve({ ok: true, json: async () => params });
        await new Promise(done => setImmediate(done));
      }}));
    },
  });
  const final = run(jobs, batch => displayed.push(...batch.map(r => r.result.id)));
  assert.equal(pending.length, 2);
  assert.equal(pending[0].url, '/api/backtest/run');
  assert.deepEqual(pending[0].params, { id: 0 });
  assert.equal(pending[1].url, '/api/backtest/batch');
  assert.equal(pending[1].params.length, 6);
  await pending[1].finish();
  assert.deepEqual(displayed, [1, 2, 3, 4, 5, 6]);
  assert.equal(pending.length, 3);
  assert.equal(pending[2].params.length, 6);
  await pending[0].finish();
  assert.equal(pending[3].url, '/api/backtest/run');
  await pending[3].finish();
  await pending[2].finish();
  assert.deepEqual(Array.from(await final, r => r.result), jobs.map(j => j.body));
  assert.equal(pending.length, 4);
});

test('回测按限流提示重试，网络异常只标记当前批次', async () => {
  const delays = [];
  let attempts = 0;
  const run = runner({
    setTimeout(fn, delay) { delays.push(delay); fn(); },
    async fetch(url) {
      if (url.endsWith('batch')) throw new Error('连接断开');
      if (!attempts++) return { status: 429, headers: { get: () => '2' } };
      return { ok: true, json: async () => ({ success: true }) };
    },
  });
  const results = await run(jobs.slice(0, 3), () => {});
  assert.deepEqual(delays, [2000]);
  assert.equal(results[0].result.success, true);
  assert.ok(results.slice(1).every(r => !r.result.success && r.result.error === '连接断开'));
});

test('日 K 选点只更新读数，连续缩放每帧只绘制一次，换股后放弃过期帧', () => {
  const frames = [], nodes = {};
  const { renderKlineChart, selectKlineAt, setKlineVisibleAround } = functions(
    'app.js', 'function priceY(', 'function renderChartRegime(',
    'renderKlineChart, selectKlineAt, setKlineVisibleAround', {
      PALETTE: {}, localStorage: { getItem() { return null; } },
      requestAnimationFrame(fn) { frames.push(fn); },
    });
  const bars = Array.from({ length: 550 }, (_, i) => ({
    date: new Date(Date.UTC(2024, 0, 1 + i)).toISOString().slice(0, 10), open: 20, close: 20 + i % 6, high: 29, low: 17, volume: 100 + i,
  }));
  let renders = 0;
  const el = {
    clientWidth: 760, dataset: { kline: JSON.stringify(bars) },
    getBoundingClientRect() { return { left: 0 }; },
    set innerHTML(html) { ++renders; this.html = html; },
    querySelector(key) {
      if (key === '.k-legend' && !this.html.includes('class="k-legend"')) return null;
      return nodes[key] ||= { setAttribute(key, value) { this[key] = value; } };
    },
  };
  renderKlineChart(el);
  const state = el._klineState, lines = state.lines;
  selectKlineAt(el, 37);
  assert.equal(renders, 1);
  assert.equal(state.selected, 490);
  assert.ok(nodes['.kline-tip'].innerHTML.includes(bars[490].date));
  assert.equal(nodes['.k-select'].x1, nodes['.k-selected-dot'].cx);
  setKlineVisibleAround(el, 45, 0.5);
  setKlineVisibleAround(el, 40, 0.5);
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.equal(renders, 2);
  assert.equal(state.visible, 40);
  assert.equal(state.lines, lines);
  setKlineVisibleAround(el, 20, 0.5);
  delete el._klineState;
  frames.shift()();
  assert.equal(renders, 2);
});

test('同源回测末日结算与正常卖点分别显示', () => {
  const {buildBtChartOption} = functions('backtest-page.js', 'function buildBtChartOption(',
    'let drawnChart', 'buildBtChartOption', { JTTheme: { colors: () => ({}) } });
  const option = buildBtChartOption({
    dates: ['2026-12-24', '2026-12-25'], equity: [100, 102],
    ohlc: [[10, 10, 9, 11], [10, 11, 9, 12]],
    signals: [{dt: '2026-12-24', type: 'sell', price: 10},
              {dt: '2026-12-25', type: 'sell', price: 11, settlement: true}],
  });
  assert.match(option.tooltip.formatter([{dataIndex: 0}]), /卖出/);
  assert.match(option.tooltip.formatter([{dataIndex: 1}]), /期末结算/);
  assert.equal(option.series.find(s => s.name === '卖出').data[1].symbol, 'diamond');
});

test('日 K 筹码逐日归一化，宽窄振幅与一字板不改变各自成交量', () => {
  const { calcChipDistribution } = functions('app.js', 'function priceY(', 'function renderChartRegime(',
    'calcChipDistribution', { PALETTE: {}, localStorage: { getItem() { return null; } } });
  const bar = (low, high, volume) => ({ low, high, close: (low + high) / 2, volume });
  const bars = [bar(10, 12, 100), bar(13.9, 14.1, 100), bar(15, 15, 100),
    bar(1, 50, 0), bar(1, 60, -2)];
  const sum = values => values.reduce((a, b) => a + b, 0);
  const { dist, lo, hi } = calcChipDistribution(bars, 40);
  assert.equal(lo, 10);
  assert.equal(hi, 15);
  assert.ok(Math.abs(sum(dist.slice(0, 16)) - 100) < 1e-8);
  assert.ok(Math.abs(sum(dist.slice(31, 33)) - 100) < 1e-8);
  assert.equal(dist[39], 100);
  assert.ok(Math.abs(sum(dist) - 300) < 1e-8);
  const flat = calcChipDistribution(Array(5).fill(bar(10, 10, 25)), 40);
  assert.equal(flat.avgCost, 10);
  assert.equal(flat.max, 125);
  assert.equal(calcChipDistribution(Array(5).fill(bar(10, 10, 0)), 40).max, 0);
});

test('日 K 缺失报价不会变成零价，三位报价保留精度，首日无前收不显示零涨幅', () => {
  const { renderKlineChart } = functions('app.js', 'function priceY(', 'function renderChartRegime(',
    'renderKlineChart', { PALETTE: {}, localStorage: { getItem() { return null; } } });
  const valid = { date: '2026-12-24', open: .360, close: .361, high: .365, low: .358, volume: 100 };
  const el = { clientWidth: 760, dataset: { kline: JSON.stringify([null, { ...valid, low: null }, valid]) } };
  renderKlineChart(el);
  assert.equal(el._klineState.points.length, 1);
  assert.match(el.innerHTML, /涨幅 --/);
  assert.match(el.innerHTML, /开 0\.360/);
  assert.match(el.innerHTML, /收 0\.361/);
  assert.match(el.innerHTML, /class="k-last-label">0\.361/);
  assert.doesNotMatch(el.innerHTML, /NaN|Infinity/);
});

test('分钟 K 线保留时分，按根计算均线，末根以行情收线标记决定暂定状态', () => {
  const { renderKlineChart } = functions('app.js', 'function priceY(', 'function renderChartRegime(',
    'renderKlineChart', { PALETTE: {}, localStorage: { getItem() { return null; } } });
  const slider = {setAttribute(k, v) { this[k] = v; }}, range = {};
  const controls = {querySelector: selector => selector === '#chart-range' ? range : slider};
  const bars = Array.from({length:13}, (_, i) => ({
    date: '2026-12-' + (10 + Math.floor(i / 2)) + (i % 2 ? ' 15:00' : ' 11:30'),
    open:10+i, high:12+i, low:9+i, close:11+i, volume:100,
  }));
  const el = { clientWidth:260, ownerDocument:{getElementById:()=>controls}, dataset: {
    period:'120m', intraday:'true', kline:JSON.stringify([
      {...bars[0], date:'2026-12-10'}, {...bars[0], date:'2026-12-10 25:00'}, ...bars,
    ]),
  }};
  renderKlineChart(el);
  assert.equal(slider.max, 12);
  assert.match(el.innerHTML, /class="k-date">12-10 11:30/);
  assert.match(el.innerHTML, /class="k-date">12-16 11:30/);
  assert.match(el.innerHTML, /k-nine-high">9暂/);
  assert.match(slider['aria-valuetext'], /2026-12-16 11:30.*未收线.*现 23.00.*MA5:21.00/);
  assert.equal(range.textContent, '显示 13 根 · 2026-12-16 11:30');
  el.dataset.intraday = 'false';
  delete el._klineState;
  renderKlineChart(el);
  assert.doesNotMatch(el.innerHTML, /9暂|未收线/);
  assert.match(slider['aria-valuetext'], /收 23.00/);
});
