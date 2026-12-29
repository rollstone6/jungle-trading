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
    const classes = new Set();
    this.classList = {
      add: name => classes.add(name),
      remove: name => classes.delete(name),
      contains: name => classes.has(name),
      toggle: (name, force) => force ? classes.add(name) : classes.delete(name),
    };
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

function fixture(saved = 'all', initialHash = '', savedControls = null) {
  const table = new Element();
  const root = new Element();
  const search = new Element();
  const sort = new Element();
  const direction = new Element();
  const controls = new Element();
  const clear = new Element();
  const empty = new Element();
  const count = new Element();
  const doc = new Element();
  const win = new Element();
  const body = new Element();
  doc.activeElement = body;
  search.focus = () => { doc.activeElement = search; search.focused = true; };
  const ids = new Map();
  const presets = [
    ['600006', '主仓', '中性', '3', '2', '9.993', '中'],
    ['600002', '同仓甲', '趋势型', '2', '1', '10', '中'],
    ['600003', '同仓乙', '区间型', '2', '0', '10.001', '低'],
    ['600001', '低仓高风险', '趋势型', '1', '-2', '10', '高'],
    ['600005', '零仓', '中性', '0', '0', '102', '低'],
    ['600004', '未报价', '中性', '', '', '', '低'],
  ];
  const rows = presets.map(([code, name, regime, weight, change, price, risk]) => {
    const tr = new Element({ code, name, regime, weight, change, price, risk });
    const group = new Element();
    const detail = new Element();
    const toggle = new Element();
    tr.id = 'pos-' + code;
    tr.parentElement = group;
    tr.focus = () => { doc.activeElement = tr; tr.focused = true; };
    Object.defineProperty(group, 'hidden', {
      get() { return this.isHidden; },
      set(value) {
        this.isHidden = value;
        if (value && doc.activeElement === tr) doc.activeElement = body;
      },
    });
    group.hidden = false;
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
  const headers = ['weight', 'change', 'price', 'symbol', 'status'].map(key => {
    const header = new Element();
    ids.set('holdings-h-' + key, header);
    return header;
  });
  headers[0].setAttribute('aria-sort', 'descending');
  const order = {};
  for (const [key, title, col] of [['weight', '仓位', 0], ['change', '日涨跌', 1], ['price', '最新价', 2],
                                   ['name', '名称', 3], ['code', '代码', 3], ['risk', '风险', 4]]) {
    const btn = new Element({ holdingsOrder: key });
    btn.textContent = title;
    btn.closest = selector => selector === 'th' ? headers[col] : null;
    order[key] = btn;
  }
  const allRows = rows.map(({ tr }) => tr);
  table.groups = rows.map(({ group }) => group);
  table.append = (...groups) => {
    table.groups = [...table.groups.filter(g => !groups.includes(g)), ...groups];
  };
  root.querySelectorAll = key => key === '.regime-filter .rf-btn' ? buttons :
    key === '[data-holdings-order]' ? Object.values(order) : allRows;
  root.children = new Map([
    ['.holdings-table', table], ['#holdings-search', search], ['#holdings-sort', sort],
    ['[data-holdings-direction]', direction],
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
  if (savedControls) localStorage.set('jungle-holdings-controls-v1', JSON.stringify(savedControls));
  const location = { hash: initialHash };
  const history = { pushState: (_state, _unused, hash) => { location.hash = hash; } };
  let pending;
  const context = vm.createContext({
    document: doc, window: win, location, history,
    localStorage: { getItem: k => localStorage.get(k), setItem: (k, v) => localStorage.set(k, v) },
    Event: class { constructor(type) { this.type = type; } },
    PALETTE: { white: '#fff', regimeGrad: { ranging: 'ranging-gradient', neutral: 'neutral-gradient' } },
    console,
    apiUrl: path => path,
    fetch: path => { fetches.push(path); return new Promise(resolve => { pending = resolve; }); },
  });
  vm.runInContext(fs.readFileSync('static/holdings.js', 'utf8'), context);
  const app = fs.readFileSync('static/app.js', 'utf8');
  vm.runInContext(app.slice(app.indexOf('async function loadHoldingBadges'), app.indexOf('\nloadHoldingBadges();')), context);
  return {
    rows, search, sort, direction, order, buttons, clear, root, doc, win, empty, count, headers, fetches, location, localStorage,
    refresh(regimeByCode) {
      const refresh = context.loadHoldingBadges();
      assert.ok(pending, 'existing regime loader must request its API');
      pending({ ok: true, json: async () => ({ stocks: Object.entries(regimeByCode).map(([code, label]) => ({
        code, label, label_daily: label, label_30m: '中性', regime: 'ranging', ma_dev_pct: 0,
      })) }) });
      return refresh;
    },
    linksTo(id) {
      const hash = '#' + id;
      let prevented = false;
      doc.fire('click', {
        target: { closest: () => ({ getAttribute: () => hash }) }, button: 0,
        preventDefault: () => { prevented = true; },
      });
      if (!prevented && location.hash !== hash) {
        location.hash = hash;
        win.fire('hashchange');
      }
    },
    visible: () => table.groups.filter(g => !g.hidden).map(g => g.row.dataset.code),
  };
}

test('sorts by position rank and daily change, preserves zero, stable code ties, and last missing', () => {
  const f = fixture();
  assert.deepEqual(f.visible(), ['600006','600002','600003','600001','600005','600004']);
  f.sort.value = 'change'; f.sort.fire('change');
  assert.deepEqual(f.visible(), ['600006','600002','600003','600005','600001','600004']);
  assert.equal(f.headers[1].getAttribute('aria-sort'), 'descending');
  assert.equal(f.headers[0].getAttribute('aria-sort'), null);
  f.sort.value = 'weight'; f.sort.fire('change');
  assert.deepEqual(f.visible(), ['600006','600002','600003','600001','600005','600004']);
  assert.deepEqual(f.fetches, []);
});

test('headers and mobile order toggle stay in sync and missing numeric values always sort last', () => {
  const f = fixture();
  f.order.weight.fire('click');
  assert.equal(f.direction.textContent, '↑ 升序');
  assert.deepEqual(f.visible(), ['600005','600001','600002','600003','600006','600004']);
  f.order.price.fire('click');
  assert.equal(f.sort.value, 'price');
  assert.equal(f.direction.textContent, '↓ 降序');
  assert.deepEqual(f.visible(), ['600005','600003','600001','600002','600006','600004']);
  f.direction.fire('click');
  assert.deepEqual(f.visible(), ['600006','600001','600002','600003','600005','600004']);
  assert.equal(f.order.price.getAttribute('data-order'), 'ascending');
  assert.equal(f.headers[2].getAttribute('aria-sort'), 'ascending');
  assert.equal(f.headers.filter(h => h.getAttribute('aria-sort')).length, 1);
  f.sort.value = 'change'; f.sort.fire('change');
  f.order.change.fire('click');
  assert.deepEqual(f.visible(), ['600001','600003','600005','600002','600006','600004']);
  const saved = JSON.parse(f.localStorage.get('jungle-holdings-controls-v1'));
  assert.deepEqual(saved, { query: '', sort: 'change', ascending: true });
  const reload = fixture('all', '', saved);
  assert.deepEqual(reload.visible(), f.visible());
  assert.equal(reload.direction.textContent, '↑ 升序');
  assert.deepEqual(f.fetches, []);
});

test('name and code share one sortable header and risk follows actual levels', () => {
  const f = fixture();
  f.order.name.fire('click');
  assert.deepEqual(f.visible(), ['600001','600005','600002','600003','600004','600006']);
  assert.equal(f.headers[3].getAttribute('aria-sort'), 'ascending');
  f.order.name.fire('click');
  assert.equal(f.visible()[0], '600006');
  f.order.code.fire('click');
  assert.deepEqual(f.visible(), ['600001','600002','600003','600004','600005','600006']);
  assert.equal(f.order.code.getAttribute('data-order'), 'ascending');
  assert.equal(f.order.name.getAttribute('data-order'), null);
  assert.equal(f.headers[3].getAttribute('aria-sort'), 'ascending');
  f.order.code.fire('click');
  assert.equal(f.visible()[0], '600006');
  f.sort.value = 'risk'; f.sort.fire('change');
  assert.equal(f.root.querySelector('.holdings-table').classList.contains('by-risk'), true);
  assert.deepEqual(f.visible(), ['600001','600002','600006','600003','600004','600005']);
  f.direction.fire('click');
  assert.deepEqual(f.visible(), ['600003','600004','600005','600002','600006','600001']);
  assert.equal(f.headers[3].getAttribute('aria-sort'), null);
  assert.equal(f.headers[4].getAttribute('aria-sort'), 'ascending');
  f.order.weight.fire('click');
  assert.equal(f.root.querySelector('.holdings-table').classList.contains('by-risk'), false);
});

test('old profit sort preference falls back to weight without losing the query', () => {
  const f = fixture('all', '', { query: '同仓', sort: 'pnl' });
  assert.equal(f.sort.value, 'weight');
  assert.equal(f.search.value, '同仓');
  assert.deepEqual(f.visible(), ['600002', '600003']);
  assert.equal(f.headers[0].getAttribute('aria-sort'), 'descending');
  assert.equal(f.headers[1].getAttribute('aria-sort'), null);
});

test('restores search and sort, then saves both controls when they change', () => {
  const f = fixture('all', '', { query: '同仓', sort: 'change' });
  assert.equal(f.search.value, '同仓');
  assert.deepEqual(f.visible(), ['600002', '600003']);
  assert.deepEqual(f.root.querySelector('.holdings-table').groups.map(g => g.row.dataset.code),
    ['600006', '600002', '600003', '600005', '600001', '600004']);
  f.search.value = '60000'; f.search.fire('input');
  f.sort.value = 'weight'; f.sort.fire('change');
  assert.deepEqual(JSON.parse(f.localStorage.get('jungle-holdings-controls-v1')),
    { query: '60000', sort: 'weight', ascending: false });
  f.clear.fire('click');
  assert.deepEqual(f.visible(), ['600006', '600002', '600003', '600001', '600005', '600004']);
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
  assert.deepEqual(f.fetches, ['/api/regime/holdings']);
  assert.equal(f.search.value, '60000');
  assert.equal(f.buttons[1].getAttribute('aria-pressed'), 'true');
  assert.equal(f.buttons[1].querySelector('small').textContent, '0');
  assert.equal(f.empty.hidden, false);
  assert.equal(hi.tr.querySelector('.regime-badge').textContent, '区间型');
  assert.equal(hi.group.querySelector('.regime-sub').textContent, '区间型 · 日 K 区间型 / 30 分 中性');
  f.buttons[2].fire('click');
  assert.ok(f.visible().includes('600001'));
  assert.equal(hi.detail.hidden, false);
  f.sort.value = 'change'; f.sort.fire('change');
  assert.equal(hi.detail.hidden, false);
  assert.equal(f.rows.filter(r => !r.detail.hidden).length, 1);
  hi.toggle.fire('click');
  assert.equal(hi.detail.hidden, true);
  assert.equal(hi.toggle.getAttribute('aria-expanded'), 'false');
  assert.deepEqual(f.fetches, ['/api/regime/holdings']);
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

test('risk target survives a late classification change until the user changes search', async () => {
  const f = fixture('趋势型');
  f.search.value = '600001'; f.search.fire('input');
  const refresh = f.refresh({ '600001': '区间型' });
  f.linksTo('pos-600001');
  const { tr, toggle, detail } = f.rows[3];
  toggle.fire('click');
  assert.equal(f.doc.activeElement, tr);
  await refresh;
  assert.equal(f.location.hash, '#pos-600001');
  assert.deepEqual(f.visible(), ['600001']);
  assert.equal(f.doc.activeElement, tr);
  assert.equal(tr.classList.contains('holdings-located'), true);
  assert.equal(detail.hidden, false);
  assert.equal(f.search.value, '600001');
  assert.equal(f.buttons[1].getAttribute('aria-pressed'), 'true');
  assert.equal(f.buttons[1].querySelector('small').textContent, '1');
  f.search.focus();
  await f.refresh({ '600001': '中性' });
  assert.deepEqual(f.visible(), ['600001']);
  assert.equal(f.doc.activeElement, f.search, 'refresh must not steal focus');
  f.search.value = '60000'; f.search.fire('input');
  assert.deepEqual(f.visible(), ['600002']);
  assert.equal(tr.classList.contains('holdings-located'), false);
  await f.refresh({ '600001': '区间型' });
  assert.deepEqual(f.visible(), ['600002'], 'the old hash must not re-pin on refresh');
  assert.deepEqual(f.fetches, Array(3).fill('/api/regime/holdings'));
});

test('initial hash location survives classification change; clicking a trend filter releases it', async () => {
  const f = fixture('趋势型', '#pos-600001');
  await f.refresh({ '600001': '区间型' });
  assert.deepEqual(f.visible(), ['600002', '600001']);
  assert.equal(f.doc.activeElement, f.rows[3].tr);
  f.buttons[1].fire('click');
  assert.deepEqual(f.visible(), ['600002']);
  assert.deepEqual(f.fetches, ['/api/regime/holdings']);
});

function editorFixture(search = '') {
  const nodes = new Map();
  function node(key) {
    if (!nodes.has(key)) {
      const el = new Element();
      el.querySelector = node;
      el.querySelectorAll = selector => selector.endsWith('-position-modal]') ? [node(selector)] : [];
      el.replaceChildren = (...children) => { el.rows = children; };
      nodes.set(key, el);
    }
    return nodes.get(key);
  }
  const doc = node('document'), win = node('window'), form = node('[data-manual-position-form]');
  doc.body = new Element();
  doc.createElement = () => new Element();
  win.location = { search, origin: 'https://example.invalid' };
  form.elements = { principal: new Element(), total_asset: new Element() };
  form.reset = () => { for (const input of Object.values(form.elements)) input.value = ''; };
  form.hidden = node('[data-position-modal]').hidden = node('[data-pm-submit]').disabled = true;
  const requests = [];
  const app = fs.readFileSync('static/app.js', 'utf8');
  vm.runInNewContext(app.slice(app.indexOf('function apiUrl('), app.indexOf('bindManualPositionForm();') + 'bindManualPositionForm();'.length), {
    document: doc, window: win, URL, URLSearchParams, AbortController, clearTimeout,
    localStorage: { getItem: () => null },
    showToast: message => {node("toast").textContent = message;},
    fetch(url, options) { return new Promise(resolve => requests.push({ url, options, resolve })); },
  });
  return {
    requests, node, form,
    submit() { form.fire('submit', { preventDefault() {} }); },
    async resolve(i, data, status = 200) {
      requests[i].resolve({ ok: status === 200, status, json: async () => data });
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

test('the base stylesheet hides the pending editor even if holdings.css fails to load', () => {
  const css = fs.readFileSync('static/styles.css', 'utf8');
  assert.match(css, /\.manual-form\[hidden\]\s*\{[^}]*\bdisplay\s*:\s*none\b/);
});

test('editor fetches on demand and an incomplete response cannot submit an empty portfolio', async () => {
  const f = editorFixture();
  assert.equal(f.requests.length, 0);
  f.node('[data-open-position-modal]').fire('click');
  assert.equal(f.requests[0].url, 'https://example.invalid/api/positions/edit-data');
  assert.equal(f.requests[0].options.cache, 'no-store');
  assert.equal(f.form.hidden, true);
  f.submit();
  await f.resolve(0, {}, 503);
  assert.equal(f.node('[data-pm-retry]').hidden, false);
  assert.equal(f.form.hidden, true);
  f.submit();
  f.node('[data-pm-retry]').fire('click');
  assert.equal(f.form.hidden, true);
  await f.resolve(1, { positions: [] });
  f.submit();
  assert.equal(f.requests.length, 2);
  assert.equal(f.form.hidden, true);
  assert.equal(f.node('[data-pm-submit]').disabled, true);
});

test('update link opens the editor, closing drops account data and ignores late replies', async () => {
  const f = editorFixture('?update=1');
  const data = { revision: 'initial', account: { principal: 120, total_asset: 80 }, positions: [], pool: [] };
  assert.equal(f.requests.length, 1);
  f.node('[data-close-position-modal]').fire('click');
  assert.ok(f.requests[0].options.signal.aborted);
  f.node('[data-open-position-modal]').fire('click');
  await f.resolve(1, data);
  await f.resolve(0, { ...data, account: { principal: 999, total_asset: 999 } });
  assert.equal(f.form.hidden, false);
  assert.equal(f.form.elements.principal.value, 120);
  f.node('[data-close-position-modal]').fire('click');
  assert.equal(f.form.hidden, true);
  assert.equal(f.form.elements.principal.value, '');
  f.submit();
  assert.equal(f.requests.length, 2);
});

test('持仓金额与数量只接受完整数字，空白字段保持可区分', () => {
  const src = fs.readFileSync('static/app.js', 'utf8');
  const read = vm.runInNewContext(src.slice(src.indexOf('function readDecimal('), src.indexOf('function pmEsc(')) + 'readDecimal');
  assert.equal(read(' '), null);
  assert.equal(read('0'), 0);
  assert.equal(read('1,000.034'), 1000.034);
  for (const raw of ['20x', 'abc', '1,2', '1.2.3', 'Infinity']) assert.ok(Number.isNaN(read(raw)));
});

test('编辑器携带打开时的持仓版本，保存冲突时保留编辑内容', async () => {
  const f = editorFixture('?update=1');
  await f.resolve(0, {revision:'v1', account:{principal:100, total_asset:200}, positions:[], pool:[]});
  f.submit();
  const first = JSON.parse(f.requests[1].options.body);
  assert.equal(first.revision, 'v1');
  assert.deepEqual(first.account, {principal:100, total_asset:200});
  await f.resolve(1, {detail:'请重新打开编辑器'},409);
  assert.equal(f.form.hidden,false);
  assert.equal(f.form.elements.principal.value,100);
  assert.match(f.node('toast').textContent, /重新打开/);
});

test('非法股数和成本不会转换为 0 或截断后保存', async () => {
  const f = editorFixture('?update=1');
  await f.resolve(0, {revision:'v2', account:{principal:100,total_asset:100}, positions:[], pool:[]});
  const row = new Element({code: '600001'});
  const qty = new Element(), cost = new Element();
  row.children.set('.pm-qty', qty);
  row.children.set('.pm-cost', cost);
  f.node('[data-position-rows]').querySelectorAll = key => key === '[data-position-row]' ? [row] : [];
  for (const [q,c] of [['2.8','1.02'],['20x','1.02'],['20','abc'],['25','1,2']]) {
    qty.value = q;
    cost.value = c;
    f.submit();
  }
  assert.equal(f.requests.length, 1);
  qty.value = '2,000';
  cost.value = '1.234';
  f.submit();
  const sent = JSON.parse(f.requests[1].options.body).positions[0];
  assert.equal(sent.quantity, 2000);
  assert.equal(sent.cost_price, 1.234);
});

test('点击首页复查项定位并直接展开对应股票详情', () => {
  const f = fixture('区间型');
  const link = {getAttribute: () => '#pos-600001', closest: key => key === '.triage-item'};
  f.doc.fire('click', {target:{closest:()=>link},button:0,preventDefault(){}});
  assert.equal(f.rows[3].detail.hidden,false);
  assert.equal(f.rows[3].toggle.getAttribute('aria-expanded'),'true');
  assert.equal(f.rows[3].tr.focused,true);
  assert.equal(f.rows.filter(r=>!r.detail.hidden).length,1);
});

test('账户错误会定位，修正后只能提交一次，失败后保留可编辑表单', async () => {
  const f = editorFixture('?update=1');
  await f.resolve(0,{revision:'v3',account:{principal:100,total_asset:200},positions:[],pool:[]});
  const input = f.form.elements.principal;
  input.value='1.2.3';input.fire('input');f.submit();
  assert.equal(f.requests.length,1);
  assert.equal(input.getAttribute('aria-invalid'),'true');
  assert.equal(input.focused,true);
  assert.equal(f.node('.pm-account').open,true);
  input.value='123.4';input.fire('input');
  assert.equal(input.getAttribute('aria-invalid'),null);
  f.submit();f.submit();
  assert.equal(f.requests.length,2);
  assert.equal(f.form.inert,true);
  f.node('[data-close-position-modal]').fire('click');
  assert.equal(f.form.hidden,false);
  await f.resolve(1,{detail:'请重新打开编辑器'},409);
  assert.equal(f.form.inert,false);
  assert.equal(input.value,'123.4');
  assert.match(f.node('[data-pm-error]').textContent,/重新打开编辑器/);
});
