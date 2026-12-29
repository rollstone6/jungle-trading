const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync('templates/quant.html', 'utf8');
const page = fs.readFileSync('static/quant-page.js', 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

// 运行完整的页面脚本，独立推进数据、图表库及绘制帧，包含已经取消的迟到响应。
function fixture(tab, scan = 'overview') {
  const nodes = new Map(), requests = [], engines = [], frames = [], timers = [];
  const options = [], series = [], fills = [], markers = [];
  const node = id => {
    assert.ok(html.includes(`id="${id}"`), id);
    if (!nodes.has(id)) nodes.set(id, {
      style: {}, dataset: {}, hidden: false, disabled: false, clientWidth: 800, clientHeight: 560,
      classList: { add() {}, remove() {}, toggle() {}, contains: key => key === 'active' && id === 'panel-' + tab },
      addEventListener(key, fn) { this[key] = fn; }, setAttribute() {}, removeAttribute() {}, scrollIntoView() {},
      querySelectorAll() { return []; }, insertAdjacentHTML(_, markup) { this.innerHTML += markup; },
    });
    return nodes.get(id);
  };
  for (const field of ['initial-cash','commission','min-commission','slippage']) {
    const id = 'lab-' + field;
    const tag = html.match(new RegExp(`<input [^>]*id="${id}"[^>]*>`))[0];
    for (const attr of ['value','min','max','step']) node(id)[attr] = tag.match(new RegExp(`${attr}="([^"]*)"`))[1];
    node(id).focus = () => {node(id).focused = true;};
  }
  node('lab-transfer-included').value = 'none';
  for (const key of ['scope','strategy','mode','match']) {
    const el = node('overview-' + key);
    const markup = html.split(`id="overview-${key}"`)[1].split('</select>')[0];
    el.options = [...markup.matchAll(/<option value="(\w+)"/g)].map(m => ({value:m[1]}));
    el.value = el.options[0].value;
  }
  node('overview-query').value = '';
  const makeSeries = () => ({
    setData(rows) { series.push(rows); }, setMarkers(rows) { markers.push(rows); }, applyOptions() {},
  });
  const libraries = {
    echarts: { init: () => ({ setOption(data) { options.push(data); } }) },
    LightweightCharts: { createChart: () => ({
      addCandlestickSeries: makeSeries, addAreaSeries: makeSeries,
      applyOptions() {}, timeScale: () => ({fitContent() {}}),
    }) },
  };
  const ctx = {
    console, AbortController, URLSearchParams, addEventListener() {},
    setTimeout(fn) { timers.push(fn); return fn; },
    clearTimeout(fn) { const index = timers.indexOf(fn); if (index !== -1) timers.splice(index, 1); },
    requestAnimationFrame(fn) { frames.push(fn); },
    document: {
      getElementById: node, addEventListener() {}, querySelectorAll() { return []; },
      querySelector(s) {
        if (s.includes('#tab-row')) return {dataset: {tab}};
        if (s.includes('#scan-subtabs')) return {dataset: {scan}};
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
        url, method: opts?.method || 'GET', body: opts?.body, signal: opts?.signal, reject, reply(data) { resolve({ok:true, json: async () => data}); },
      }));
    },
  };
  node('chip-canvas').getContext = () => new Proxy({
    fillRect(...args) { fills.push(args); }, measureText: () => ({width: 1}),
  }, {get: (self, key) => self[key] || (() => {})});
  ctx.window = ctx;
  vm.runInNewContext(page, ctx);
  return {ctx, node, requests, engines, options, series, fills, markers, timers,
    setScan(key) { scan = key; }, flush() { frames.splice(0).forEach(fn => fn()); }};
}

test('信号页无阻塞脚本，默认页不请求图表库', () => {
  assert.doesNotMatch(html, /<script src=|echarts\.min\.js|lightweight-charts\.standalone/);
  const {requests, engines} = fixture('signals', 'signal');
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

test('点金行情、计算与资金流时间分开标注，广度已更新时仍说明历史缺口', async () => {
  const {node, requests, engines, options, flush} = fixture('sentiment');
  const row = {date:'2026-10-14', close:10, yang:60, yin:40, force:null};
  requests[0].reply({status:'ready', latest:row, series:[row], table:[row], signals:[],
    backtest:{gold:{}, silver:{}}, experimental:{}, asOf:row.date,
    indexSource:'tencent', indexTime:'2026-10-14T14:59:35+08:00', intraday:true, indexPending:true,
    generatedAt:'2026-10-14T07:00:52Z', forceAsOf:'2026-10-13', forcePending:true,
    yangSource:'hs300_breadth', breadth:{status:'stale', historyGapDays:4, asOf:row.date, provisionalDate:row.date}});
  engines[0].ready();
  await tick();
  flush();
  assert.match(node('sent-meta').innerHTML, /腾讯指数时间.*14:59:35.*计算时间.*15:00:52.*力道截至 2026-10-13/);
  assert.match(node('sent-breadth-warn').textContent, /广度截至 2026-10-14.*缺 4 个交易日.*暂停确认原规则.*盘中暂定值/);
  assert.match(node('sent-kpi').innerHTML, /盘中/);
  assert.match(options[0].tooltip.formatter([{dataIndex:0}]), /盘中 10/);
  assert.equal(node('sent-preview').hidden, false);
});

test('筹码列表区分扫描时间与逐股行情日期，成交额粗筛按需更新', async () => {
  const {node, requests, timers} = fixture('chip');
  const row = {name:'样本', symbol:'600000', close:8, metrics:{peak_price:8, conc_90:4, conc_70:3, peak_ratio:10, score:1}};
  const stocks = [
    {...row, date:'2026-12-28', chipShift:{available:true, confirmed:true, triggered:true, strengthPp:3.6}},
    {...row, symbol:'600001', chipShift:{date:'2026-12-25'}},
    {...row, symbol:'600002'},
  ];
  const result = {status:'ready', stocks, passedCount:0, asOf:'2026-12-29', fetchedAt:'2026-12-29 15:52:30'};
  requests[0].reply({...result, scope:'pool', poolSize:3});
  await tick();
  assert.match(node('chip-meta').innerHTML, /上次扫描.*2026-12-29 15:52:30.*周一至周五 15:45.*刷新页面/);
  assert.doesNotMatch(node('chip-meta').innerHTML, /数据日期/);
  assert.match(html, /<th>股票<\/th><th>行情日期<\/th><th>日线价格<\/th>/);
  const rows = node('chip-body').innerHTML.split('</tr>').slice(0, 3);
  assert.ok(rows.every(row => row.match(/<td\b/g).length === 10));
  assert.match(rows[0], /600000[\s\S]*>2026-12-28<[\s\S]*已触发.*3\.60 个百分点/);
  assert.match(rows[1], />2026-12-25</);
  assert.match(rows[2], />—</);
  assert.doesNotMatch(node('chip-body').innerHTML, /2026-12-29/);
  assert.equal(timers.length, 0);
  node('mk-chip').checked = true;
  node('chip-refresh').click();
  assert.equal(requests[1].url, '/api/quant/chip?refresh=1&full=1');
  requests[1].reply({status:'scanning'});
  await tick();
  timers.shift()();
  assert.equal(requests[2].url, '/api/quant/chip?refresh=0&full=1');
  requests[2].reply({...result, scope:'market', poolSize:300});
  await tick();
  assert.match(node('chip-meta').innerHTML, /成交额粗筛 300.*按需扫描/);
  assert.doesNotMatch(node('chip-meta').innerHTML, /15:45/);
  assert.equal(timers.length, 0);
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
  const payload = {asOf:'2026-12-28', metrics:{peak_price:11}, distribution:[{price:11,ratio:5}], close: 12};
  requests[2].reply(payload);
  await next;
  requests[1].reply({...payload, close: 22});
  await first;
  flush();
  assert.match(node('chip-detail-sub').innerHTML, /行情日期 2026-12-28.*日线价格 12/);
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
  assert.deepEqual(JSON.parse(requests[2].body), {mode:'adaptive', costs:{
    initial_cash:100000, commission_bps:5, min_commission:5, slippage_bps:10, transfer_included:'none',
  }});
  requests[2].reply({run_id:2, stocks:1, failed:['600001']});
  await tick();
  assert.match(node('lab-run-hint').textContent, /1 只失败/);
  requests[3].reply({ready:false});
  requests[4].reject(new Error('offline'));
  await pending;
  assert.equal(node('lab-btn-run').disabled, false);
});

test('手动运行校验费用的范围与精度，支持零费率与已含过户费的市场', async () => {
  const {node, requests} = fixture('lab');
  const run = node('lab-btn-run').click;
  node('lab-inp-fast').value = '5';
  node('lab-inp-slow').value = '20';
  for (const [field, bad] of [
    ['initial-cash', ['', '0', '1000000001', '88.881']], ['commission', ['-1', '30.1', '0.00001']],
    ['min-commission', ['10001', '5.001']], ['slippage', ['NaN', '-1', '101']],
  ]) {
    const el = node('lab-' + field), saved = el.value;
    for (const value of bad) {
      el.value = value;
      await run();
      assert.equal(node('lab-cost-settings').open, true);
      assert.equal(el.focused, true);
      assert.equal(requests.length, 2);
    }
    el.value = saved;
  }
  node('lab-initial-cash').value = '50000.50';
  node('lab-commission').value = '2.1234';
  node('lab-min-commission').value = '0';
  node('lab-slippage').value = '0';
  node('lab-transfer-included').value = 'sh';
  const pending = run();
  assert.deepEqual(JSON.parse(requests[2].body), {mode:'fixed', fast:5, slow:20, costs:{
    initial_cash:50000.5, commission_bps:2.1234, min_commission:0, slippage_bps:0, transfer_included:'sh',
  }});
  requests[2].reject(new Error('offline'));
  await pending;
  assert.equal(node('lab-btn-run').disabled, false);
});

test('费用按返回结果展示，未平仓不画卖点，切换标的或旧快照不沿用明细', async () => {
  const {node, requests, ctx, engines, markers} = fixture('lab');
  const order = {date:'2025-01-03', signal_date:'2025-01-02', side:'buy', quantity:100,
    reference_price:10, price:10.01, amount:1001, commission:5, stamp_tax:0, transfer_fee:0.01, slippage:1,
    fees:5.01, cash_after:98993.99, ma:'10/30'};
  const stock = {
    code:'600001', name:'样本', instrument:'stock', range:['2025-01-01','2025-02-01'], orders:[order],
    candles:[], equity:[], costs:{...order, total:6.01}, metrics:{total_return:1.25, gross_return:1.26,
      buy_hold_return:0.32, ending_value:101250, open_count:1, closed_count:0, skipped_sells:2},
    trades:[{entry_date:order.date, exit_date:'2025-02-01', status:'Open'}],
  };
  const params = {cost_model:'cn_cash_v1', costs:{
    initial_cash:100000, commission_bps:3.5, min_commission:5, slippage_bps:10, transfer_included:'sz',
  }};
  requests[0].reply({ready:true, mode:'adaptive', params, stocks:[stock, {
      ...stock, code:'513310', instrument:'etf', trades:[], orders:[],
      costs:{total:0, stamp_tax:0, commission:0, transfer_fee:0, fees:0, slippage:0}, metrics:{skipped_buys:3},
  }]});
  engines[0].ready();
  await tick();
  assert.match(node('lab-result-note').textContent, /3.5/);
  assert.match(node('lab-result-note').textContent, /深市/);
  assert.equal(node('lab-commission').value, '5');
  assert.equal(node('lab-cost-report').hidden, false);
  assert.match(node('lab-bt-tbody').innerHTML, /1.25%/);
  assert.match(node('lab-cost-totals').innerHTML, /6.01/);
  assert.match(node('lab-cost-items').innerHTML, /滑点估算 1.00 元/);
  assert.match(node('lab-order-rows').innerHTML, /98,993.99/);
  assert.match(node('lab-order-rows').innerHTML, /买入/);
  assert.ok(node('lab-order-rows').innerHTML.includes('<td>10</td><td>10.01</td>'));
  assert.match(node('lab-chart-meta').textContent, /2 天.*跳过卖出/);
  assert.equal(markers.at(-1).length, 1);
  assert.equal(markers.at(-1)[0].text, '买');
  ctx.renderLabStock('513310');
  assert.match(node('lab-chart-title').textContent, /ETF/);
  assert.match(node('lab-chart-meta').textContent, /3 天资金不足/);
  assert.doesNotMatch(node('lab-chart-meta').textContent, /跳过卖出/);
  assert.match(node('lab-order-rows').innerHTML, /没有成交/);
  assert.doesNotMatch(node('lab-cost-totals').innerHTML, /6.01/);
  ctx.loadLab();
  requests[2].reply({ready:true, stocks:[{...stock, orders:undefined, costs:undefined}]});
  await tick();
  assert.match(node('lab-result-note').textContent, /旧版.*重新运行/);
  assert.equal(node('lab-cost-report').hidden, true);
  assert.equal(node('lab-ret-label').textContent, '区间收益');
  assert.doesNotMatch(node('lab-bt-tbody').innerHTML, /6.01/);
});

const sample = {symbol:'002815', name:'测试<&>', price:16.2, date:'2026-12-28', held:true, errors:{},
  signal:{date:'2026-12-17', metadata:{side:'卖出'}, backtestEligible:true, evidence:[
    {label:'对照',value:'<不可信>',rule:'规则'}]}, trend:{pass:true}, box:{
    box_high:18,box_low:16,box_mid:17,price_position:10,box_start_date:'2026-10-15',
    box_end_date:'2026-12-28',box_width:12}};
const scanPayload = {status:'ready',rows:[sample],processed:5110,total:5110,page:1,pageSize:50,
  counts:{held:10,signal:200,trend:300,box:100,triple:2,error:1},matched:5110,runId:'x-123',
  scope:'market',strategy:'breakout',mode:'strong',source:'全市场名单'};
const search = request => new URL(request.url, 'https://test.invalid').searchParams;

test('上方筹码向主峰集中可与持仓联筛，展示两日占比、变动和缺数原因', async () => {
  const {node, requests, ctx} = fixture('signals');
  const chipShift = {available:true, confirmed:true, triggered:true, date:'2026-12-28',
    previousDate:'2026-12-25', strengthPp:4, aboveBefore:40, aboveNow:36, aboveChange:-4,
    peakBefore:20, peakNow:25, peakChange:5, peak:10, lower:9.8, upper:10.2,
    bandPct:2, thresholdPp:3, turnoverPct:10, history:120};
  requests[0].reply({...scanPayload, shiftCount:1, shiftEligible:2, rows:[{...sample,chipShift}]});
  await tick();
  assert.match(node('overview-meta').textContent,/上方筹码向主峰集中 1 只（可判定 2 只）/);
  const markup = node('overview-rows').innerHTML;
  for (const text of ['40.00% → 36.00%', '+5.00 个百分点', '4.00 个百分点', '查看筹码分布'])
    assert.ok(markup.includes(text));
  assert.doesNotMatch(markup,/NaN|undefined/);
  assert.match(ctx.shiftCard({available:false, reason:'缺少<换手率>'}),/缺少&lt;换手率&gt;/);
  node('overview-held').checked = true;
  node('overview-match').value = 'shift';
  node('overview-match').change();
  assert.equal(search(requests[1]).get('held'),'1');
  assert.equal(search(requests[1]).get('match'),'shift');
});

test('综合页默认只读，单次提交后轮询不重扫，按任务 ID 停止，部分结果保留', async () => {
  const {node, requests, timers, engines} = fixture('signals');
  assert.match(html,/class="sub-tab-btn on" data-scan="overview"/);
  assert.equal(requests.length, 1);
  assert.match(requests[0].url,/^\/api\/quant\/overview\?/);
  assert.equal(search(requests[0]).get('scope'),'market');
  assert.equal(engines.length, 0);
  requests[0].reply({...scanPayload,status:'idle',processed:0,total:0,rows:[]});
  await tick();
  assert.equal(node('overview-results').hidden,true);
  assert.equal(timers.length,0);
  node('overview-start').click();
  requests[1].reply({...scanPayload,status:'scanning',processed:12});
  await tick();
  assert.equal(node('overview-progress').value,12);
  assert.equal(node('overview-start').hidden,true);
  assert.match(node('overview-rows').innerHTML,/scan-held.*持仓/);
  timers.shift()();
  requests[2].reply({...scanPayload,status:'scanning',processed:50});
  await tick();
  node('overview-stop').click();
  assert.match(requests[3].url,/\/overview\/stop\?/);
  assert.equal(search(requests[3]).get('runId'),'x-123');
  requests[3].reply({ok:true});
  await tick();
  requests[4].reply({...scanPayload,status:'stopped',processed:50});
  await tick();
  assert.deepEqual(requests.map(r=>r.method),['GET','POST','GET','POST','GET']);
  assert.equal(timers.length,0);
  assert.match(node('overview-meta').textContent,/已停止/);
  assert.equal(node('overview-progress').hidden,true);
  assert.equal(node('overview-results').hidden,false);
});

test('综合页支持筛选、翻页、三项证据、异常和同一规则链接，切换后丢弃迟到结果', async () => {
  const {node, requests, timers} = fixture('signals');
  requests[0].reply(scanPayload);
  await tick();
  const first = node('overview-rows').innerHTML;
  for (const text of ['测试&lt;&amp;&gt;', '卖出', '2026-12-17', '2026-12-28', '箱内 10%', '通过',
    '同规则回测', 'strategy=breakout', 'code=002815', '&lt;不可信&gt;']) assert.ok(first.includes(text),text);
  node('overview-next').click();
  assert.equal(search(requests[1]).get('page'),'2');
  node('overview-held').checked=true;
  node('overview-held').change();
  assert.equal(search(requests[2]).get('held'),'1');
  assert.equal(search(requests[2]).get('page'),'1');
  node('overview-match').value='error';
  node('overview-match').change();
  node('overview-query').value='002815';
  node('overview-query').input();
  timers.shift()();
  assert.equal(search(requests[4]).get('query'),'002815');
  assert.equal(search(requests[4]).get('match'),'error');
  requests[4].reply({...scanPayload, rows:[{...sample,held:false,errors:{signal:'筹码未核验'}},
    {...sample,symbol:'920005',held:false,signal:null}]});
  requests[1].reply(scanPayload);
  await tick();
  const current = node('overview-rows').innerHTML;
  assert.match(current,/筹码未核验/);
  assert.match(current,/北交所/);
  assert.doesNotMatch(current,/同规则回测|scan-held/);
  assert.ok(requests[1].signal.aborted);
});

test('查看进行中组合，离开综合页停止轮询，旧三项只在命中持仓时标记', async () => {
  const {ctx, node, requests, timers, setScan} = fixture('signals');
  requests[0].reply({...scanPayload,busy:true,active:{scope:'pool',strategy:'ma_cross',mode:'strong'}});
  await tick();
  assert.equal(node('overview-start').disabled,true);
  node('overview-active').click();
  assert.equal(search(requests[1]).get('scope'),'pool');
  assert.equal(search(requests[1]).get('strategy'),'ma_cross');
  requests[1].reply({...scanPayload,status:'scanning'});
  await tick();
  assert.equal(timers.length,1);
  setScan('trend');
  ctx.loadActivePanel();
  assert.equal(timers.length,0);
  const rows = [{...sample,...sample.box},{...sample,...sample.box,symbol:'000002'}];
  const data = {signals:rows,stocks:rows,holdingCodes:['002815']};
  ctx.renderSignals(data); ctx.renderTrend(data); ctx.renderBox(data);
  for (const key of ['signal','trend','box']) {
    assert.equal(node(key+'-body').innerHTML.match(/scan-held/g).length,1);
  }
});

test('综合扫描请求失败后停止忙碌提示，重试仅查询当前结果', async () => {
  const {node,requests}=fixture('signals');
  requests[0].reject(new Error('模拟断网'));
  await tick();
  assert.match(node('overview-meta').textContent,/暂时不可用/);
  assert.equal(node('overview-progress').hidden,true);
  assert.equal(node('overview-retry').hidden,false);
  node('overview-retry').click();
  assert.equal(requests[1].method,'GET');
  requests[1].reply(scanPayload);
  await tick();
  assert.match(node('overview-meta').textContent,/扫描完成/);
  assert.equal(node('overview-error').hidden,true);
});

test('策略目录读取失败不启动默认策略，重试成功后再获取用户所见的策略', async () => {
  const {node,requests}=fixture('signals','signal');
  requests[0].reject(new Error('模拟断网'));
  await tick();
  assert.equal(requests.length,1);
  assert.equal(node('signal-refresh').disabled,true);
  assert.equal(node('signal-strategy-retry').hidden,false);
  node('signal-strategy-retry').click();
  requests[1].reply({strategies:[{name:'双均线',key:'ma_cross',timeframe:'1d'}]});
  await tick();
  assert.equal(search(requests[2]).get('strategy'),'ma_cross');
  requests[2].reply({status:'ready',signals:[],lookbackDays:30});
  await tick();
  assert.match(node('signal-body').innerHTML,/暂无信号/);
});

test('实验室读取失败可单独重试，切换自适应会禁用手动周期', async () => {
  const {node,requests}=fixture('lab');
  requests[0].reject(new Error('结果不可用'));
  requests[1].reply({kline_rows:0,db_size_kb:0,per_code:[],runs:[],jobs:[]});
  await tick();
  assert.match(node('lab-bt-tbody').innerHTML,/未能读取/);
  assert.equal(node('lab-retry').hidden,false);
  node('lab-retry').click();
  assert.deepEqual(requests.slice(-2).map(r=>r.method),['GET','GET']);
  requests[2].reply({ready:false});
  requests[3].reply({kline_rows:0,db_size_kb:0,per_code:[],runs:[],jobs:[]});
  await tick();
  assert.match(node('lab-bt-tbody').innerHTML,/暂无回测结果/);
  assert.equal(node('lab-retry').hidden,true);
  for (const checked of [true,false]) {
    node('lab-inp-adaptive').checked=checked;
    node('lab-inp-adaptive').change();
    assert.equal(node('lab-inp-fast').disabled,checked);
    assert.equal(node('lab-inp-slow').disabled,checked);
  }
});
