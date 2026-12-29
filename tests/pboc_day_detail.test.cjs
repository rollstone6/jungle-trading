// P0 央行对账 · 前端离线断言：逐日来源明细、链接白名单、未来不影响累计。
// 运行: node --test tests/pboc_day_detail.test.cjs
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const template = readFileSync(path.join(__dirname, '../templates/research_pboc.html'), 'utf8');
const script = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(match => match[1]).find(source => source.includes('async function load('));

const PBC_URL = 'http://www.pbc.gov.cn/zhengcehuobisi/125207/125213/125431/5492845/2026112412000000000/index.html';
const EVIL_URL = 'javascript:alert(1)';

function fixture() {
    const elements = new Map();
    const el = id => {
        if (!elements.has(id)) elements.set(id, {
            textContent: '', innerHTML: '', disabled: false, dataset: {}, style: {},
            addEventListener(type, listener) { this[type + 'Listener'] = listener; },
            click() { if (!this.disabled) return this.clickListener(); },
        });
        return elements.get(id);
    };
    const requests = [];
    const chartData = new Map();
    const ctx = vm.createContext({
        document: { getElementById: el },
        window: { addEventListener() {} },
        URL,
        JTTheme: { colors: () => ({}), toRgba: () => '' },
        echarts: { getInstanceByDom: element => ({
            setOption(option) {
                if (option.series) chartData.set(element, structuredClone({
                    series: option.series.map(series => series.data),
                }));
            },
        }) },
        Date: class extends Date { constructor() { super('2026-12-09T02:00:00Z'); } },
        fetch(url) {
            return new Promise((resolve, reject) => requests.push({
                url, resolve, reject,
                reply(data) { resolve({ ok: true, status: 200, json: async () => data }); },
            }));
        },
    });
    vm.runInContext(script, ctx);
    return { el, requests, chartData, showDay: ctx.showDay, document: ctx.document };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

const d7 = { type: '逆回购', term: '7天', term_days: 7, amount: 5000, op_date: '2026-11-25',
    nominal_maturity: '2026-12-02', maturity: '2026-12-02', url: PBC_URL, source: '招标公告' };
const on = { type: '逆回购', term: '隔夜', term_days: 1, amount: 13970, op_date: '2026-12-01',
    nominal_maturity: '2026-12-02', maturity: '2026-12-02', url: PBC_URL, source: '交易公告' };
const bo = { type: '买断式逆回购', term: '3个月', term_days: 90, amount: 5000, op_date: '2026-09-07',
    nominal_maturity: '2026-12-05', maturity: '2026-12-07', url: PBC_URL, source: '招标公告' };
const evil = { ...on, amount: 0, url: EVIL_URL };

function payload() {
    return {
        fetchedAt: '2026-12-09 10:00:00',
        today: { date: '2026-12-07', inflow: 3045, maturity: 7230 },
        balance: { total: 100 },
        tomorrow_maturity: 0,
        daily: [
            { date: '2026-12-02', inflow: 7060, maturity: 18970, net: -11910, cum: -11910,
                rr: 7060, bo: 0, index: 3200, future: false,
                details: { inflow: [], maturity: [on, d7, evil] } },
            { date: '2026-12-07', inflow: 3045, maturity: 7230, net: -4185, cum: -16095,
                rr: 3045, bo: 0, index: 3210, future: false,
                details: { inflow: [], maturity: [bo] } },
            { date: '2026-12-08', inflow: 0, maturity: 3045, net: null, cum: null,
                rr: 0, bo: 0, index: null, future: true,
                details: { inflow: [], maturity: [] } },
        ],
        recent5: { dates: ['2026-12-02', '2026-12-07'], start: '2026-12-02', end: '2026-12-07',
            count: 2, net: -16095, avg_inflow: 5052.5, complete: false },
        rr_ops: [{ date: '2026-12-07', term_days: 1, rate: 1.25 }],
        future_dist: [],
        upcoming_bo: [{ date: '2026-09-07', amount: 5000, term: '3个月',
            date_maturity: '2026-12-07', date_maturity_nominal: '2026-12-05',
            days_to_maturity: 0, url: PBC_URL }],
        announced: [],
        points: {},
    };
}

test('day detail renders per-event sources with nominal→effective and consistent totals', async () => {
    const { el, requests, showDay } = fixture();
    requests[0].reply(payload());
    await tick();
    showDay('2026-12-02');
    const html = el('day-detail').innerHTML;
    assert.equal(el('day-detail-card').style.display, '');
    assert.match(el('day-detail-title').textContent, /2026-12-02/);
    assert.match(html, /7天/);
    assert.match(html, /招标公告/);
    assert.match(html, /2026-11-25/);
    assert.match(html, /与当日读数一致/);
    assert.match(html, /href="http:\/\/www\.pbc\.gov\.cn\//);
    assert.match(html, /rel="noopener noreferrer"/);

    showDay('2026-12-07');
    const html7 = el('day-detail').innerHTML;
    assert.match(html7, /2026-12-05 → 2026-12-07/, '名义日→有效日必须可见');
    assert.match(html7, /买断式逆回购/);
});

test('使用键盘从图表数据进入未来日期，关闭详情后焦点返回原位置', async () => {
    const { el, requests, showDay, document } = fixture();
    const origin = {matches: () => true, focus() { document.activeElement = this; }};
    const title = el('day-detail-title');
    title.focus = () => { document.activeElement = title; };
    requests[0].reply({...payload(), future_dist:[{month:'2026-12',rr:12,bo:4}]});
    await tick();
    assert.match(el('kpi').innerHTML, /<button type="button" class="kpi"/);
    assert.match(el('future-series-rows').innerHTML, /2026-12.*12.*4/);
    assert.equal(el('daily-series-rows').innerHTML, '');
    el('daily-series').open = true;
    el('daily-series').toggleListener();
    assert.match(el('daily-series-rows').innerHTML, /2026-12-08（推算）/);
    document.activeElement = origin;
    showDay('2026-12-08');
    assert.equal(document.activeElement, title);
    assert.match(title.textContent, /未来推算/);
    el('day-detail-card').keydownListener({key:'Escape',preventDefault() {}});
    assert.equal(document.activeElement, origin);
    assert.equal(el('day-detail-card').style.display, 'none');
});

test('untrusted URLs never render as outbound links', async () => {
    const { el, requests, showDay } = fixture();
    requests[0].reply(payload());
    await tick();
    showDay('2026-12-02');
    const html = el('day-detail').innerHTML;
    assert.doesNotMatch(html, /javascript:/);
    assert.doesNotMatch(html, /href="javascript/);
});

test('future days keep net/cum null so history cum is not pre-deducted', async () => {
    const { el, requests, chartData } = fixture();
    requests[0].reply(payload());
    await tick();
    const net = chartData.get(el('chart-net'));
    const cumSeries = net.series[5];
    assert.equal(cumSeries[0], -11910);
    assert.equal(cumSeries[1], -16095);
    assert.equal(cumSeries[2], null, '未来日累计必须为 null（不预扣）');
    const netSeries = net.series[4];
    assert.equal(netSeries[2], null);
});

test('KPI amounts and table dates are clickable entry points to the same day detail', async () => {
    const { el, requests } = fixture();
    requests[0].reply(payload());
    await tick();
    assert.match(el('kpi').innerHTML, /onclick="showDay\('2026-12-07'\)"/);
    assert.match(el('rr').innerHTML, /onclick="showDay\('2026-12-02'\)"/);
    assert.match(el('bo').innerHTML, /2026-12-05 → 2026-12-07/);
});

test('malformed details are rejected and previous snapshot retained', async () => {
    const { el, requests } = fixture();
    requests[0].reply(payload());
    await tick();
    const before = el('rr').innerHTML;
    el('refresh').click();
    const bad = payload();
    bad.daily[0].details = { inflow: {} };
    requests[1].reply(bad);
    await tick();
    assert.equal(el('refresh-status').dataset.state, 'error');
    assert.equal(el('rr').innerHTML, before);
});

test('missing announcements do not show a false zero or link to a prior day', async () => {
    const { el, requests, showDay } = fixture();
    const d = payload();
    d.today = { date: '2026-12-09', inflow: null, maturity: 25 };
    d.daily = [{ ...d.today, rr: null, bo: 0, net: null, cum: null,
        future: false, confirmed: false, details: { inflow: [], maturity: [] } }];
    d.rr_ops.unshift({ date: d.today.date, source: '招标公告' });
    requests[0].reply(d);
    await tick();
    assert.match(el('refresh-status').textContent, /未收录今日公告/);
    assert.match(el('state-tag').textContent, /不完整/);
    assert.match(el('kpi').innerHTML, /showDay\('2026-12-09'\)/);
    assert.doesNotMatch(el('kpi').innerHTML, /2026-12-07|-25/);
    assert.equal(el('kpi').innerHTML.match(/待确认/g).length, 2);
    assert.match(el('rr').innerHTML, /待确认/);
    assert.doesNotMatch(el('rr').innerHTML, /零操作|\+-/);
    showDay(d.today.date);
    assert.match(el('day-detail').innerHTML, /合计待确认/);
    assert.doesNotMatch(el('day-detail').innerHTML, /合计 - 亿/);
    el('refresh').click();
    requests[1].reply(payload());
    await tick();
    assert.equal(el('day-detail-card').style.display, 'none');
});
