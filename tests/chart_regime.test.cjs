const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('static/app.js', 'utf8');
const template = fs.readFileSync('templates/index.html', 'utf8');
const daily = {
  regime: 'ranging', label: '区间型', label_daily: '区间型', label_30m: '无数据',
  outside_ratio: 0, bandwidth_pct: 0.21, ma_dev_pct: 1.2,
  vol: { hv20: 24, hv60: 25, state: '平稳', pctile: 50, atr_pct: 2 },
};
const dual = { ...daily, regime: 'neutral', label: '中性', label_30m: '趋势型', bandwidth_pct_30m: 0.78 };
const initial = { kline: [{ close: 10 }], latest_date: '2026-12-24', analysis: daily };

function fixture(data = initial, held = true, period = '1d') {
  const requests = [], nodes = new Map();
  function node() {
    return { dataset: {}, style: {}, addEventListener(type, fn) { this[type] = fn; },
      getAttribute(key) { return this[key]; }, setAttribute(key, value) { this[key] = value; } };
  }
  const periods = ['1d','60m','120m'].map((key,i) => ({...node(), dataset:{period:key},
    textContent:['日 K','60 分钟','120 分钟'][i], 'aria-pressed':String(key===period)}));
  for (const [, id] of template.matchAll(/id="((?:chart-|position-kline|position-charts-title)[\w-]*)"/g)) {
    nodes.set(id, node());
  }
  const field = id => nodes.get('chart-' + id);
  const stock = field('stock');
  stock.options = ['600001', '600002'].map((value, i) => ({
    value, defaultSelected: !i, textContent: '样本 · ' + value, dataset: { name: '样本' },
    hasAttribute: key => key === 'data-held' && (held || i === 1),
  }));
  stock.value = '600001';
  Object.defineProperty(stock, 'selectedOptions', { get: () => stock.options.filter(o => o.value === stock.value) });
  nodes.get('position-kline-data').textContent = JSON.stringify(data);
  const clock = { now: 0, open: true };
  const storage = new Map();
  const win = {
    setInterval(fn, ms) { assert.equal(ms, 60000); this.tick = fn; },
    location: new URL('https://example.com/charts?code=600001&name=A&strategy=breakout&date=2026-12-24#origin'),
    history: { replaceState(_, unused, url) { win.location = url; } }, addEventListener() {},
  };
  if (period !== '1d') win.location.searchParams.set('period', period);
  const signal = { remove() { this.removed = true; } };
  const start = source.indexOf('function renderChartRegime(');
  const end = source.indexOf('\nbindPositionChart();', start);
  assert.ok(start >= 0 && end > start);
  const doc = {
      addEventListener(type, fn) { this[type] = fn; },
      getElementById: id => nodes.get(id), querySelector: selector => selector === '.signal-context' ? signal : null,
      querySelectorAll: selector => selector === '#chart-periods [data-period]' ? periods : [],
  };
  vm.runInNewContext(source.slice(start, end) + '\nbindPositionChart();', {
    window: win, document: doc, Date: { now: () => clock.now },
    localStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v) },
    isCnTradingRefreshWindow: () => clock.open,
    ensureKlineState(el) {
      el._klineState = {points: JSON.parse(el.dataset.kline), pointers:new Map()};
      return el._klineState;
    },
    URL, AbortController, PALETTE: { regimeGrad: {} }, apiUrl: path => path,
    renderKlineChart() {}, bindKlineInteraction() {}, openKlineSettings() {},
    // Deliberately complete aborted requests to exercise the late-response guard.
    fetch: (path, { signal }) => new Promise(resolve => requests.push({
      path, signal, async respond(body, status = body ? 200 : 503) {
        resolve({ ok: status === 200, status, json: async () => body });
        await new Promise(done => setImmediate(done));
      },
    })),
  });
  return { requests, field, win, doc, clock, storage, signal, chart: nodes.get('position-kline'),
    period(key) { periods.find(btn => btn.dataset.period === key).click(); },
    active() { return periods.filter(btn => btn['aria-pressed']==='true').map(btn=>btn.dataset.period); },
    select(value) { stock.value = value; stock.change(); } };
}

function minuteData(period, intraday = true) {
  const date = period === '60m' ? '2026-12-29 10:30' : '2026-12-29 11:30';
  return { period, intraday, latest_date:date, analysis:null, kline:[{date, close:21}] };
}

test('持仓日线在前台检查更新，隐藏、休市、关闭刷新和请求进行中均不重复加载', async () => {
  const {win, doc, field, chart, requests, clock, storage} = fixture();
  await requests[0].respond({analysis:dual});
  clock.now = 14 * 60000;
  win.tick();
  clock.now += 60000;
  doc.hidden = true;
  win.tick();
  doc.visibilitychange();
  doc.hidden = false;
  clock.open = false;
  win.tick();
  assert.equal(requests.length,1);
  doc.visibilitychange();
  assert.equal(requests[1].path,'/api/positions/600001/kline?refresh=1');
  clock.open = true;
  clock.now += 15 * 60000;
  win.tick();
  assert.equal(requests.length,2);
  await requests[1].respond({latest_date:'2026-12-29', kline:[{close:30}]});
  assert.equal(chart.dataset.kline,'[{"close":30}]');
  field('auto').checked = false;
  field('auto').change();
  assert.equal(storage.get('jungle-chart-auto-refresh'), 'off');
  win.tick();
  assert.equal(requests.length,2);
});

test('分钟图回看、拖动和请求中转到历史均保持原图，回到最新后保留缩放并重算', async () => {
  const {win, chart, requests, clock} = fixture(null, true, '120m');
  const first = minuteData('120m');
  await requests[0].respond(first);
  const state = chart._klineState = {points:[{},{}], selected:0, pointers:new Map(), start:1, visible:1};
  clock.now = 15 * 60000;
  win.tick();
  state.selected = 1;
  state.pointers.set(5,{});
  win.tick();
  assert.equal(requests.length,1);
  state.pointers.clear();
  win.tick();
  assert.equal(requests[1].path,'/api/positions/600001/kline?period=120m&refresh=1');
  state.selected = 0;
  const updated = {...first,kline:[...first.kline,{date:'2026-12-29 15:00',close:28}]};
  await requests[1].respond(updated);
  assert.equal(chart.dataset.kline,JSON.stringify(first.kline));
  state.selected = 1;
  clock.now += 15 * 60000;
  win.tick();
  await requests[2].respond(updated);
  assert.equal(chart.dataset.kline,JSON.stringify(updated.kline));
  assert.equal(chart._klineState.visible,1);
  assert.equal(chart._klineState.start,1);
});

test('切换周期保留信号与股票，拒绝迟到的日线分析和 60 分钟请求', async () => {
  const {period, active, field, win, signal, requests, chart} = fixture();
  period('60m');
  assert.equal(requests[1].path, '/api/positions/600001/kline?period=60m');
  assert.equal(chart.dataset.kline, '[]');
  assert.equal(field('regime-data').hidden, true);
  period('120m');
  period('120m');
  assert.deepEqual(active(), ['120m']);
  assert.equal(requests.length, 3);
  assert.equal(requests[2].path, '/api/positions/600001/kline?period=120m');
  assert.ok(requests[0].signal.aborted && requests[1].signal.aborted);
  await requests[2].respond(minuteData('120m'));
  await requests[1].respond(minuteData('60m'));
  await requests[0].respond({ code:'600001', latest_date:initial.latest_date, analysis:dual });
  assert.equal(win.location.searchParams.get('period'), '120m');
  assert.equal(win.location.searchParams.get('strategy'), 'breakout');
  assert.ok(!signal.removed);
  assert.equal(chart.dataset.period, '120m');
  assert.equal(chart.dataset.intraday, 'true');
  assert.match(field('status').textContent, /120 分钟.*11:30.*未收线/);
  assert.equal(field('regime-data').hidden, true);
  assert.match(field('regime-status').textContent, /新浪原始行情.*未另做复权.*切换到日 K/);
  period('1d');
  assert.equal(win.location.searchParams.has('period'), false);
  assert.equal(requests.at(-1).path, '/api/positions/600001/kline');
  assert.equal(chart.dataset.kline, JSON.stringify(initial.kline));
  assert.equal(field('regime-data').hidden, false);
});

test('股票池直达分钟图，换股、失败重试和主动刷新均沿用所选周期', async () => {
  const {period, field, select, win, requests, chart} = fixture(null, false, '60m');
  assert.equal(requests[0].path, '/api/charts/600001/kline?period=60m');
  await requests[0].respond(minuteData('60m'));
  assert.equal(field('retry').textContent, '刷新行情');
  select('600002');
  assert.equal(win.location.searchParams.get('period'), '60m');
  assert.equal(requests[1].path, '/api/positions/600002/kline?period=60m');
  await requests[1].respond(initial);
  assert.equal(chart.dataset.kline, '[]');
  assert.equal(field('retry').textContent, '重试加载');
  field('retry').click();
  assert.equal(requests[2].path, '/api/positions/600002/kline?period=60m&refresh=1');
  await requests[2].respond({...minuteData('60m'), needs_refresh:true});
  assert.match(field('status').textContent, /可能滞后/);
  assert.equal(requests.length, 3);
  field('retry').click();
  await requests[3].respond(minuteData('60m', false));
  assert.equal(chart.dataset.intraday, 'false');
  assert.doesNotMatch(field('status').textContent, /未收线|滞后/);
  period('120m');
  assert.equal(chart.dataset.kline, '[]');
  await requests[4].respond({detail:'暂无可合成的 120 分钟行情，请切换到 60 分钟查看。'}, 404);
  assert.match(field('status').textContent, /切换到 60 分钟/);
  assert.equal(chart.dataset.kline, '[]');
  period('60m');
  assert.equal(chart.dataset.kline, JSON.stringify(minuteData('60m').kline));
  await requests[5].respond({detail:'暂未取得有效的分钟行情，请稍后重试。'}, 503);
  assert.match(field('status').textContent, /暂未取得有效的分钟行情.*保留上次行情/);
  assert.equal(field('retry').disabled, false);
});

test('切换股票时清除旧预警，迟到的分钟行情不能覆盖新图', async () => {
  const { requests, select, field } = fixture({ ...initial, analysis: {
    ...daily, alert: ['squeeze_break_up', '突破上轨'], vol: { ...daily.vol, alert_text: '高波动' },
    combined: { label: '变盘窗口', title: '波动放大' },
  } });
  assert.equal(field('alert').textContent, '突破上轨 · 高波动');
  assert.match(field('combined').textContent, /变盘窗口/);
  select('600002');
  assert.ok(requests[0].signal.aborted);
  assert.ok(field('regime-data').hidden);
  assert.equal(requests[1].path, '/api/positions/600002/kline');
  await requests[1].respond(initial);
  assert.equal(requests[2].path, '/api/charts/600002/regime');
  await requests[2].respond({ code: '600002', latest_date: initial.latest_date, analysis: dual });
  await requests[0].respond({ code: '600001', latest_date: initial.latest_date, analysis: daily });
  assert.match(field('regime-symbol').textContent, /600002/);
  assert.equal(field('regime-label').textContent, '中性');
  assert.equal(field('bandwidth-30m').textContent, '78%');
  assert.ok(field('alert').hidden && field('combined').hidden);
});

test('日 K 刷新后只接收同一交易日的分析，旧结果不会回滚图表', async () => {
  const { requests, field, chart } = fixture({ ...initial, needs_refresh: true });
  assert.equal(requests[0].path, '/api/positions/600001/kline?refresh=1');
  assert.equal(field('hv20').textContent, '24%');
  const updated = { latest_date: '2026-12-25', kline: [{ close: 12 }], checked: true,
    analysis: { ...daily, vol: { ...daily.vol, hv20: 26 } } };
  await requests[0].respond(updated);
  assert.equal(requests[1].path, '/api/charts/600001/regime');
  await requests[1].respond({ code: '600001', latest_date: initial.latest_date, analysis: dual });
  assert.equal(chart.dataset.kline, JSON.stringify(updated.kline));
  assert.match(field('regime-status').textContent, /无数据.*2026-12-25/);
  assert.equal(field('hv20').textContent, '26%');
  assert.equal(field('bandwidth-30m').textContent, '—');
});

test('分钟请求失败时保留日线，零值与缺失值分别显示', async () => {
  const { requests, field } = fixture();
  await requests[0].respond(null);
  assert.match(field('regime-status').textContent, /日 K 区间型.*30 分钟 无数据/);
  assert.equal(field('outside').textContent, '0%');
  assert.equal(field('bandwidth-30m').textContent, '—');
  assert.equal(field('ma-dev').textContent, '+1.2%');
});

test('从信号进入的非持仓股票可重新选择，不访问持仓刷新接口或沿用旧信号', () => {
  const { select, requests, win, signal, chart } = fixture({ ...initial, needs_refresh: true }, false);
  select('600002');
  assert.equal(win.location.search, '?code=600002');
  assert.equal(win.location.hash, '');
  assert.ok(signal.removed);
  select('600001');
  assert.equal(win.location.searchParams.get('name'), '样本');
  assert.equal(chart.dataset.kline, JSON.stringify(initial.kline));
  assert.deepEqual(requests.map(r => r.path), [
    '/api/charts/600001/regime', '/api/positions/600002/kline', '/api/charts/600001/regime',
  ]);
});

test('非持仓日 K 延后到达时先显示日线，再补充同日分钟分析，切回持仓重新校验', async () => {
  const { requests, field, chart, select } = fixture(null, false);
  assert.equal(requests[0].path, '/api/charts/600001/kline');
  assert.match(field('status').textContent, /正在加载/);
  await requests[0].respond(initial);
  assert.equal(chart.dataset.kline, JSON.stringify(initial.kline));
  assert.equal(field('hv20').textContent, '24%');
  assert.equal(requests[1].path, '/api/charts/600001/regime');
  await requests[1].respond({ code: '600001', latest_date: initial.latest_date, analysis: dual });
  assert.equal(field('bandwidth-30m').textContent, '78%');
  select('600002');
  const second = { ...initial, kline: [{ close: 20 }] };
  await requests[2].respond(second);
  select('600001');
  assert.equal(chart.dataset.kline, JSON.stringify(initial.kline));
  select('600002');
  assert.equal(chart.dataset.kline, JSON.stringify(second.kline));
  assert.match(field('status').textContent, /正在核对/);
  assert.equal(requests.at(-1).path, '/api/positions/600002/kline');
  await requests.at(-1).respond({ ...initial, kline: [{ close: 21 }] });
  assert.equal(chart.dataset.kline, JSON.stringify([{ close: 21 }]));
});

test('换股失败不沿用旧行情，重试只加载新标的，成功后隐藏按钮', async () => {
  const {field, select, requests, chart} = fixture();
  select('600002');
  await requests[1].respond(null);
  assert.equal(field('retry').hidden, false);
  assert.equal(chart.dataset.kline,'[]');
  field('retry').click();
  assert.equal(requests[2].path,'/api/positions/600002/kline?refresh=1');
  await requests[2].respond({kline:[{close:23}], latest_date:'2026-12-25'});
  assert.equal(field('retry').hidden,true);
  assert.equal(chart.dataset.kline,'[{"close":23}]');
});
