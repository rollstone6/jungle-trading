// Offline interaction regression: real holdings script and regime loader, no browser/server.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

class Element {
  constructor(dataset = {}) {
    this.dataset = dataset;
    this.attributes = new Map();
    this.listeners = new Map();
    this.classList = { toggle() {} };
    this.children = new Map();
    this.style = {};
    this.hidden = false;
    this.value = '';
  }
  querySelector(key) { return this.children.get(key) || null; }
  setAttribute(key, value) { this.attributes.set(key, String(value)); }
  getAttribute(key) { return this.attributes.get(key) ?? null; }
  removeAttribute(key) { this.attributes.delete(key); }
  addEventListener(key, fn) {
    this.listeners.set(key, [...(this.listeners.get(key) || []), fn]);
  }
  dispatchEvent(event) { for (const fn of this.listeners.get(event.type) || []) fn(event); }
  fire(type, event = {}) { this.dispatchEvent({ type, ...event }); }
  focus() { this.focused = true; }
  scrollIntoView() { this.scrolled = true; }
  get innerHTML() { return this.html ?? this.textContent; }
  set innerHTML(value) { this.html = value; }
}

function fixture(saved = 'all') {
  const table = new Element();
  const root = new Element();
  const search = new Element();
  const sort = new Element();
  const controls = new Element();
  const clear = new Element();
  const empty = new Element();
  const count = new Element();
  const doc = new Element();
  const win = new Element();
  const regimeList = new Element();
  const ids = new Map([['regime-panel-list', regimeList]]);
  const presets = [
    ['600006', '主仓', '中性', '3000', '2', '100'],
    ['600002', '同仓盈利', '趋势型', '1000', '1', '300'],
    ['600003', '同仓平盘', '区间型', '1000', '0', '0'],
    ['600001', '低仓高风险', '趋势型', '500', '-2', '-120'],
    ['600005', '零仓', '中性', '0', '0', ''],
    ['600004', '未报价', '中性', '', '', ''],
  ];
  const rows = presets.map(([code, name, regime, weight, change, pnl]) => {
    const tr = new Element({ code, name, regime, weight, change, pnl });
    const group = new Element();
    const detail = new Element();
    const toggle = new Element();
    tr.id = 'pos-' + code;
    tr.parentElement = group;
    group.row = tr;
    ids.set(tr.id, tr);
    ids.set('holding-detail-' + code, detail);
    toggle.setAttribute('aria-controls', 'holding-detail-' + code);
    toggle.setAttribute('aria-expanded', 'false');
    detail.hidden = toggle.hidden = true;
    group.children.set('[data-holdings-detail-toggle]', toggle);
    group.children.set('.regime-sub', new Element());
    tr.children.set('.regime-badge', new Element());
    tr.children.set('[data-holdings-detail-toggle]', toggle);
    return { tr, group, detail, toggle };
  });
  const buttons = ['all', '趋势型', '区间型', '中性', '挤压待变'].map(filter => {
    const btn = new Element({ filter });
    btn.children.set('small', new Element());
    return btn;
  });
  sort.value = 'weight';
  const headers = ['weight', 'change', 'pnl'].map(key => {
    const header = new Element();
    ids.set('holdings-h-' + key, header);
    return header;
  });
  headers[0].setAttribute('aria-sort', 'descending');
  const allRows = rows.map(({ tr }) => tr);
  table.groups = rows.map(({ group }) => group);
  table.append = (...groups) => {
    table.groups = [...table.groups.filter(g => !groups.includes(g)), ...groups];
  };
  root.querySelectorAll = key => key === '.regime-filter .rf-btn' ? buttons : allRows;
  root.children = new Map([
    ['.holdings-table', table], ['#holdings-search', search], ['#holdings-sort', sort],
    ['[data-holdings-controls]', controls], ['[data-holdings-clear]', clear],
    ['[data-holdings-no-match]', empty], ['[data-holdings-count]', count],
  ]);
  for (const [id, node] of ids) root.children.set('#' + id, node);
  doc.children.set('[data-holdings]', root);
  doc.querySelectorAll = key => key.startsWith('.holdings-row') ? allRows : [];
  doc.getElementById = key => ids.get(key) || null;
  doc.createElement = () => new Element();
  const fetches = [];
  const localStorage = new Map([['jungle-rf-filter-v1', saved]]);
  const location = { hash: '' };
  let pending;
  const context = vm.createContext({
    document: doc, window: win, location,
    localStorage: { getItem: k => localStorage.get(k), setItem: (k, v) => localStorage.set(k, v) },
    Event: class { constructor(type) { this.type = type; } },
    PALETTE: { white: '#fff', regimeGrad: { ranging: 'ranging-gradient', neutral: 'neutral-gradient' } },
    console,
    apiUrl: path => path,
    fetch: path => { fetches.push(path); return new Promise(resolve => { pending = resolve; }); },
  });
  vm.runInContext(fs.readFileSync('static/holdings.js', 'utf8'), context);
  const app = fs.readFileSync('static/app.js', 'utf8');
  vm.runInContext(app.slice(app.indexOf('async function loadPositionRegime'), app.indexOf('\nloadPositionRegime();')), context);
  return {
    rows, search, sort, buttons, clear, root, doc, win, empty, count, headers, fetches, location,
    refresh(regimeByCode) {
      const refresh = context.loadPositionRegime();
      assert.ok(pending, 'existing regime loader must request its API');
      pending({ json: async () => ({ stocks: Object.entries(regimeByCode).map(([code, label]) => ({
        code, label, label_daily: label, label_30m: '中性', regime: 'ranging', ma_dev_pct: 0,
      })) }) });
      return refresh;
    },
    linksTo(id) { doc.fire('click', { target: { closest: () => ({ getAttribute: () => '#' + id }) }, button: 0 }); },
    visible: () => table.groups.filter(g => !g.hidden).map(g => g.row.dataset.code),
  };
}

test('sorts by all three numeric fields; preserves zero, stable code ties, and last missing', () => {
  const f = fixture();
  assert.deepEqual(f.visible(), ['600006','600002','600003','600001','600005','600004']);
  f.sort.value = 'pnl'; f.sort.fire('change');
  assert.deepEqual(f.visible(), ['600002','600006','600003','600001','600004','600005']);
  assert.equal(f.headers[2].getAttribute('aria-sort'), 'descending');
  assert.equal(f.headers[0].getAttribute('aria-sort'), null);
  f.sort.value = 'change'; f.sort.fire('change');
  assert.deepEqual(f.visible(), ['600006','600002','600003','600005','600001','600004']);
  f.sort.value = 'weight'; f.sort.fire('change');
  assert.deepEqual(f.visible(), ['600006','600002','600003','600001','600005','600004']);
  assert.deepEqual(f.fetches, []);
});

test('combines search with the persisted trend; shows and clears no-match immediately', () => {
  const f = fixture('趋势型');
  assert.deepEqual(f.visible(), ['600002','600001']);
  f.search.value = '同仓'; f.search.fire('input');
  assert.deepEqual(f.visible(), ['600002']);
  f.search.value = '600003'; f.search.fire('input');
  assert.deepEqual(f.visible(), []);
  assert.equal(f.empty.hidden, false);
  assert.equal(f.clear.hidden, false);
  f.clear.fire('click');
  assert.equal(f.search.value, '');
  assert.equal(f.search.focused, true);
  assert.equal(f.empty.hidden, true);
  assert.equal(f.clear.hidden, true);
  assert.equal(f.visible().length, 6);
  assert.deepEqual(f.fetches, []);
});

test('real asynchronous trend refresh preserves search, active filter and open detail by code', async () => {
  const f = fixture('趋势型');
  const hi = f.rows[3];
  hi.toggle.fire('click');
  assert.equal(hi.detail.hidden, false);
  assert.equal(hi.toggle.getAttribute('aria-expanded'), 'true');
  f.search.value = '60000'; f.search.fire('input');
  await f.refresh({ '600001': '区间型', '600002': '区间型' });
  assert.deepEqual(f.fetches, ['/api/regime/latest']);
  assert.equal(f.search.value, '60000');
  assert.equal(f.buttons[1].getAttribute('aria-pressed'), 'true');
  assert.equal(f.buttons[1].querySelector('small').textContent, '0');
  assert.equal(f.empty.hidden, false);
  assert.equal(hi.tr.querySelector('.regime-badge').textContent, '区间型');
  assert.equal(hi.group.querySelector('.regime-sub').textContent, '区间型 · 日 K 区间型 / 30 分 中性');
  f.buttons[2].fire('click');
  assert.ok(f.visible().includes('600001'));
  assert.equal(hi.detail.hidden, false);
  f.sort.value = 'pnl'; f.sort.fire('change');
  assert.equal(hi.detail.hidden, false);
  assert.equal(f.rows.filter(r => !r.detail.hidden).length, 1);
  hi.toggle.fire('click');
  assert.equal(hi.detail.hidden, true);
  assert.equal(hi.toggle.getAttribute('aria-expanded'), 'false');
  assert.deepEqual(f.fetches, ['/api/regime/latest']);
});

test('risk anchor reveals and focuses the requested stock, clearing only conflicting filters', () => {
  const f = fixture('区间型');
  f.search.value = '高风险'; f.search.fire('input');
  f.linksTo('pos-600001');
  assert.deepEqual(f.visible(), ['600001']);
  assert.equal(f.search.value, '高风险');
  assert.equal(f.rows[3].tr.focused, true);
  f.search.value = '同仓'; f.search.fire('input');
  f.linksTo('pos-600001');
  assert.equal(f.search.value, '');
  assert.ok(f.visible().includes('600001'));
  f.buttons[1].fire('click');
  f.search.value = 'different'; f.search.fire('input');
  f.location.hash = '#pos-600001'; f.win.fire('hashchange');
  assert.deepEqual(f.visible(), ['600002', '600001']);
  assert.equal(f.rows[3].tr.scrolled, true);
  assert.deepEqual(f.fetches, []);
});
