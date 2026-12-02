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
            textContent: '', innerHTML: '', disabled: false, dataset: {},
            addEventListener(type, listener) { this[type + 'Listener'] = listener; },
            click() { if (!this.disabled) return this.clickListener(); },
        });
        return elements.get(id);
    };
    const requests = [];
    const ctx = vm.createContext({
        document: { getElementById: el },
        window: { addEventListener() {} },
        JTTheme: { colors: () => ({}), toRgba: () => '' },
        echarts: { getInstanceByDom: () => ({ setOption() {} }) },
        // UTC is still Nov 30; Shanghai has already reached Dec 1.
        Date: class extends Date { constructor() { super('2026-11-30T16:30:00Z'); } },
        fetch(url) {
            return new Promise((resolve, reject) => requests.push({
                url, resolve, reject,
                reply(data) { resolve({ ok: true, json: async () => data }); },
            }));
        },
    });
    vm.runInContext(script, ctx);
    return { el, requests, load: ctx.load };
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
    assert.match(requests[1].url, /&refresh=1$/);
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
