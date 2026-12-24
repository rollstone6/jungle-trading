// Offline: node --test tests/research_pboc_refresh.test.cjs
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const template = readFileSync(process.env.PBOC_TEST_TEMPLATE ||
    path.join(__dirname, '../templates/research_pboc.html'), 'utf8');
const script = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(match => match[1]).find(source => source.includes('async function load('));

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
        JTTheme: { colors: () => ({}), toRgba: () => '' },
        echarts: { getInstanceByDom: element => ({
            setOption(option) {
                if (option.series) chartData.set(element, structuredClone({
                    axes: [option.xAxis].flat().map(axis => axis.data),
                    series: option.series.map(series => series.data),
                }));
            },
        }) },
        // UTC is still Nov 30; Shanghai has already reached Dec 1.
        Date: class extends Date { constructor() { super('2026-11-30T16:30:00Z'); } },
        fetch(url) {
            return new Promise((resolve, reject) => requests.push({
                url, resolve, reject,
                reply(data) {
                    const body = JSON.stringify(data);
                    resolve({ ok: true, status: 200, json: async () => JSON.parse(body) });
                },
            }));
        },
    });
    vm.runInContext(script, ctx);
    return { el, requests, load: ctx.load, chartData };
}

const payload = {
    fetchedAt: '2026-12-01 00:29:54',
    today: { inflow: 432, maturity: 100 },
    daily: [{ date: '2026-12-01', inflow: 432, maturity: 100, net: 332, rr: 432, bo: 0 }],
    rr_ops: [{ date: '2026-12-01', term_days: 1, rate: 1.25 }],
    future_dist: [],
    upcoming_bo: [],
    points: {},
};
const tick = () => new Promise(resolve => setImmediate(resolve));

// Keep this assertion ahead of status assertions so removing the guard fails on request count.
test('initial load and rapid re-entry share one request; later clicks can refresh', async () => {
    const { el, requests, load } = fixture();
    const button = el('refresh');
    assert.equal(requests.length, 1);
    assert.doesNotMatch(requests[0].url, /[&?]refresh=/);
    button.click();
    void load(true);
    assert.equal(requests.length, 1, 'initial load must reject programmatic re-entry');
    assert.equal(button.disabled, true);
    assert.match(button.textContent, /刷新中…/);
    assert.match(el('refresh-status').textContent, /正在加载/);
    requests[0].reply(payload);
    await tick();
    assert.equal(button.disabled, false);
    assert.match(button.textContent, /立即刷新/);

    button.click();
    button.click();
    void load(true);
    void load(true);
    assert.equal(requests.length, 2, 'clicks and direct calls must not issue duplicate fetches');
    assert.match(requests[1].url, /[?]refresh=1$/);
    assert.equal(button.disabled, true);
    assert.match(button.textContent, /刷新中…/);
    assert.match(el('refresh-status').textContent, /正在刷新/);
    requests[1].reply(payload);
    await tick();
    assert.equal(button.disabled, false);
});

test('successful responses distinguish Shanghai today, prior dates and no announcements', async () => {
    const { el, requests } = fixture();
    const status = el('refresh-status');
    requests[0].reply({ ...payload, parse_errors: 2 });
    await tick();
    assert.match(status.textContent, /刷新成功/);
    assert.match(status.textContent, /2026-12-01 00:29:54/);
    assert.match(status.textContent, /最近逆回购公告[： ]+2026-12-01/);
    assert.match(status.textContent, /已收录今日公告/);
    assert.match(el('meta').textContent, /2 条解析失败/);

    el('refresh').click();
    requests[1].reply({ ...payload, rr_ops: [{ date: '2026-11-30' }] });
    await tick();
    assert.match(status.textContent, /刷新成功/);
    assert.match(status.textContent, /最近逆回购公告[： ]+2026-11-30/);
    assert.match(status.textContent, /未收录今日公告/);
    assert.doesNotMatch(status.textContent, /未发布/);

    el('refresh').click();
    requests[2].reply({ ...payload, rr_ops: [] });
    await tick();
    assert.match(status.textContent, /未收录逆回购公告/);
    assert.match(status.textContent, /未收录今日公告/);
});

const errors = [
    ['HTTP 500 (even without JSON)', r => r.resolve({ ok: false, status: 500 }), /HTTP 500/],
    ['network rejection', r => r.reject(new TypeError('Failed to fetch')), /网络连接/],
    ['malformed JSON', r => r.resolve({ ok: true, json: async () => { throw new SyntaxError(); } }), /数据格式/],
    ['invalid payload', r => r.reply(null), /数据格式/],
    ['HTTP 200 stale cache', r => r.reply({ ...payload, stale: true, today: { inflow: 111 } }), /旧缓存/],
];

for (const [name, respond, message] of errors) {
    test(`${name}: retains visible data and allows a subsequent refresh`, async () => {
        const { el, requests } = fixture();
        requests[0].reply(payload);
        await tick();
        const ids = ['kpi', 'rr', 'bo', 'p-status', 'meta'];
        const snapshot = () => ids.map(id => [el(id).innerHTML, el(id).textContent]);
        const before = snapshot();
        assert.match(el('kpi').innerHTML, /432/);

        el('refresh').click();
        respond(requests[1]);
        await tick();
        const result = el('refresh-status').textContent;
        assert.match(result, /刷新失败/);
        assert.match(result, message);
        assert.match(result, /保留/);
        assert.doesNotMatch(result, /刷新成功/);
        assert.deepEqual(snapshot(), before);
        assert.equal(el('refresh').disabled, false);

        el('refresh').click();
        assert.equal(requests.length, 3);
        requests[2].reply({ ...payload, today: { inflow: 321 } });
        await tick();
        assert.match(el('refresh-status').textContent, /刷新成功/);
        assert.match(el('kpi').innerHTML, /321/);
    });
}

test('first response can display stale data without reporting success', async () => {
    const { el, requests } = fixture();
    requests[0].reply({ ...payload, stale: true });
    await tick();
    assert.match(el('refresh-status').textContent, /刷新失败.*显示.*旧缓存/);
    assert.doesNotMatch(el('refresh-status').textContent, /刷新成功/);
    assert.match(el('kpi').innerHTML, /432/);
    assert.equal(el('refresh').disabled, false);
});

test('first request failure does not leave sections in loading state', async () => {
    const { el, requests } = fixture();
    requests[0].reject(new TypeError('Failed to fetch'));
    await tick();
    assert.match(el('refresh-status').textContent, /失败.*网络连接.*重试/);
    assert.match(el('meta').textContent, /数据未就绪/);
    assert.match(el('p-status').innerHTML, /数据未就绪/);
    assert.match(el('rr').innerHTML, /数据未就绪/);
    assert.match(el('bo').innerHTML, /数据未就绪/);
    assert.equal(el('refresh').disabled, false);
});

function populatedPayload(day, amount) {
    const date = `2026-12-${day}`;
    const point = { tone: 'g', title: '到期观察', text: date };
    return {
        ...payload,
        fetchedAt: `${date} 01:02:03`,
        parse_errors: Number(day),
        today: { date, inflow: amount, maturity: 20 },
        balance: { total: amount },
        tomorrow_maturity: amount + 20,
        daily: [{ date, inflow: amount, maturity: 20, net: amount - 20, cum: amount - 20,
            rr: amount, bo: 0, index: 3200 + amount, future: false }],
        rr_ops: [{ date, term_days: 1, rate: 1.25 }],
        future_dist: [{ month: '2027-01', rr: amount, bo: 50 }],
        upcoming_bo: [{ date, amount, term: null, date_maturity: '2027-01-01', days_to_maturity: 20 }],
        points: { status: [point], outlook: [point, { ...point, title: '关键观察点' }], env: [point], risk: [point] },
    };
}

const snapshotIds = ['meta', 'state-tag', 'kpi', 'p-status', 'p-outlook', 'p-outlook2', 'p-env', 'p-risk', 'hist-bars', 'rr', 'bo'];
const chartIds = ['chart-net', 'chart-type', 'chart-future'];

function snapshot({ el, chartData }) {
    return Object.fromEntries([
        ...snapshotIds.map(id => [id, [el(id).textContent, el(id).innerHTML]]),
        ...chartIds.map(id => [id, chartData.get(el(id))]),
    ]);
}

for (const [name, corrupt] of [
    ['daily object', { daily: {} }],
    ['upcoming_bo object', { upcoming_bo: {} }],
    ['rr_ops object', { rr_ops: {} }],
    ['future_dist row without month', { future_dist: [{ rr: 1, bo: 2 }] }],
    ['points.outlook object', { points: { outlook: {} } }],
    ['null point', { points: { risk: [null] } }],
    ['null upcoming_bo row', { upcoming_bo: [null] }],
    ['daily row with string index', { daily: [{ ...payload.daily[0], index: '3200' }] }],
    ['KPI amount with invalid coercion', { tomorrow_maturity: { toString: null } }],
]) {
    test(`malformed snapshot (${name}): retains all data and accepts a valid retry`, async () => {
        const page = fixture();
        const { el, requests } = page;
        requests[0].reply(populatedPayload('01', 432));
        await tick();
        assert.equal(el('refresh-status').dataset.state, 'success');
        const before = snapshot(page);
        for (const id of chartIds) assert.ok(before[id].series.length, `${id} must have chart data`);

        el('refresh').click();
        requests[1].reply({ ...populatedPayload('02', 999), ...corrupt });
        await tick();
        const afterFailure = snapshot(page);
        for (const id of [...snapshotIds, ...chartIds]) {
            assert.deepEqual(afterFailure[id], before[id], `${id} must retain the previous snapshot`);
        }
        assert.equal(el('refresh-status').dataset.state, 'error');
        assert.match(el('refresh-status').textContent, /刷新失败.*已保留当前数据.*重试/);
        assert.equal(el('refresh').disabled, false);
        assert.equal(el('refresh').textContent, '↻ 立即刷新');

        el('refresh').click();
        assert.equal(requests.length, 3);
        requests[2].reply(populatedPayload('03', 543));
        await tick();
        assert.equal(el('refresh-status').dataset.state, 'success');
        assert.match(el('refresh-status').textContent, /数据更新于 2026-12-03 01:02:03/);
        assert.equal(el('refresh').disabled, false);
        const after = snapshot(page);
        for (const id of [...snapshotIds, ...chartIds].filter(id => id !== 'state-tag')) {
            assert.notDeepEqual(after[id], before[id], `${id} must publish the valid retry`);
        }
    });
}

test('legitimate empty arrays, omitted sections and nullable defaults still render', async () => {
    const { el, requests, chartData } = fixture();
    requests[0].reply(populatedPayload('01', 432));
    await tick();
    assert.match(el('bo').innerHTML, /<td>-<\/td>/, 'the backend can return a null buyout term');
    for (const [i, empty] of [
        { daily: [], future_dist: [], upcoming_bo: [], rr_ops: [], points: { status: [], outlook: [], env: [], risk: [] } },
        {},
        { daily: null, future_dist: null, upcoming_bo: null, rr_ops: null, points: null, today: null, balance: null },
    ].entries()) {
        el('refresh').click();
        requests[i + 1].reply({ fetchedAt: payload.fetchedAt, ...empty });
        await tick();
        assert.equal(el('refresh-status').dataset.state, 'success');
        assert.match(el('rr').innerHTML, /暂无数据/);
        assert.match(el('bo').innerHTML, /暂无未来到期/);
        assert.match(el('hist-bars').innerHTML, /未来95天内无可推算到期/);
        for (const id of chartIds) {
            const { axes, series } = chartData.get(el(id));
            assert.ok([...axes, ...series].every(values => values.length === 0), `${id} must clear old data`);
        }
    }
});
