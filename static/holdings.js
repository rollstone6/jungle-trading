(() => {
  const root = document.querySelector('[data-holdings]');
  const table = root?.querySelector('.holdings-table');
  if (!table) return;

  const search = root.querySelector('#holdings-search');
  const sort = root.querySelector('#holdings-sort');
  const clear = root.querySelector('[data-holdings-clear]');
  const empty = root.querySelector('[data-holdings-no-match]');
  const count = root.querySelector('[data-holdings-count]');
  const rows = [...root.querySelectorAll('.holdings-row')];
  const filters = [...root.querySelectorAll('.regime-filter .rf-btn')];
  const direction = root.querySelector('[data-holdings-direction]');
  const headers = new Map([...root.querySelectorAll('[data-holdings-order]')]
    .map(button => [button.dataset.holdingsOrder, button]));
  const columnHeads = new Set([...headers.values()].map(btn => btn.closest('th')));
  const nameOrder = new Intl.Collator('zh-CN', { numeric: true });
  const defaultAsc = key => key === 'name' || key === 'code';
  let ascending = false;
  const byAnchor = new Map(rows.map(row => ['#' + row.id, row]));
  const filterKey = 'jungle-rf-filter-v1';
  const controlsKey = 'jungle-holdings-controls-v1';
  let regime = 'all';
  let locatedRow = null;
  try {
    const saved = localStorage.getItem(filterKey);
    if (filters.some(btn => btn.dataset.filter === saved)) regime = saved;
    const controls = JSON.parse(localStorage.getItem(controlsKey) || '{}');
    if (typeof controls.query === 'string') search.value = controls.query;
    if (headers.has(controls.sort)) {
      sort.value = controls.sort;
      ascending = typeof controls.ascending === 'boolean' ? controls.ascending : defaultAsc(sort.value);
    }
  } catch (_) { /* Storage can be unavailable or contain an old value. */ }
  function saveControls() {
    try { localStorage.setItem(controlsKey, JSON.stringify({ query: search.value, sort: sort.value, ascending })); }
    catch (_) { /* Optional persistence. */ }
  }

  const term = () => search.value.trim().toLowerCase();
  const matches = (row, query) => row.dataset.name.toLowerCase().includes(query) || row.dataset.code.includes(query);
  const matchesRegime = row => regime === 'all' || row.dataset.regime === regime;

  function renderFilters() {
    const counts = new Map();
    const query = term();
    let shown = 0;
    let shownOutsideFilter = false;
    for (const row of rows) {
      counts.set(row.dataset.regime, (counts.get(row.dataset.regime) || 0) + 1);
      const matched = matchesRegime(row) && matches(row, query);
      const located = row === locatedRow;
      if (located && !matched) shownOutsideFilter = true;
      row.classList.toggle('holdings-located', located);
      const visible = matched || located;
      row.parentElement.hidden = !visible;
      if (visible) shown++;
    }
    for (const btn of filters) {
      const key = btn.dataset.filter;
      const active = key === regime;
      btn.classList.toggle('on', active);
      btn.setAttribute('aria-pressed', String(active));
      btn.querySelector('small').textContent = String(key === 'all' ? rows.length : (counts.get(key) || 0));
    }
    clear.hidden = !query && regime === 'all';
    empty.hidden = shown !== 0;
    table.hidden = shown === 0;
    const message = shown
      ? `显示 ${shown} / ${rows.length} 只持仓${shownOutsideFilter ? '（含定位标的）' : ''}`
      : '没有匹配的持仓';
    if (count.textContent !== message) count.textContent = message;
  }

  function setRegime(value) {
    regime = value;
    try { localStorage.setItem(filterKey, value); } catch (_) { /* Optional persistence. */ }
  }

  function sortRows() {
    const key = sort.value;
    const value = row => {
      const raw = row.dataset[key];
      if (key === 'name' || key === 'code') return raw || null;
      if (key === 'risk') return ({ 高: 3, 中: 2, 低: 1 })[raw] ?? null;
      return raw && Number.isFinite(Number(raw)) ? Number(raw) : null;
    };
    const ordered = [...rows].sort((a, b) => {
      const x = value(a), y = value(b);
      if (x === null && y !== null) return 1;
      if (y === null && x !== null) return -1;
      const diff = x === null ? 0 : typeof x === 'string' ? nameOrder.compare(x, y) : x - y;
      return (ascending ? diff : -diff) || a.dataset.code.localeCompare(b.dataset.code);
    });
    table.append(...ordered.map(row => row.parentElement));
    table.classList.toggle('by-risk', key === 'risk');
    // 名称和代码共享表头，箭头只标记实际生效的字段。
    for (const col of columnHeads) col.removeAttribute('aria-sort');
    const active = headers.get(key);
    const order = ascending ? 'ascending' : 'descending';
    active.closest('th').setAttribute('aria-sort', order);
    direction.textContent = ascending ? '↑ 升序' : '↓ 降序';
    direction.setAttribute('aria-label', active.textContent + (ascending ? '升序，切换为降序' : '降序，切换为升序'));
    for (const [field, button] of headers) {
      const nextAsc = field === key ? !ascending : defaultAsc(field);
      button.setAttribute('aria-label', '按' + button.textContent + (nextAsc ? '升序排列' : '降序排列'));
      if (button === active) button.setAttribute('data-order', order);
      else button.removeAttribute('data-order');
    }
  }

  function setSort(key, asc) {
    sort.value = key;
    ascending = asc;
    sortRows();
    saveControls();
  }

  function revealAnchor(hash, expand = false) {
    const row = byAnchor.get(hash);
    if (!row) {
      if (locatedRow) {
        locatedRow = null;
        renderFilters();
      }
      return;
    }
    // Keep only the located row visible if a pending regime result changes its match.
    locatedRow = row;
    if (!matches(row, term())) { search.value = ''; saveControls(); }
    if (!matchesRegime(row)) setRegime('all');
    renderFilters();
    if (expand) {
      const toggle = row.querySelector('[data-holdings-detail-toggle]');
      document.getElementById(toggle.getAttribute('aria-controls')).hidden = false;
      toggle.setAttribute('aria-expanded', 'true');
    }
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: 'start' });
  }

  for (const row of rows) {
    const toggle = row.querySelector('[data-holdings-detail-toggle]');
    const detail = document.getElementById(toggle.getAttribute('aria-controls'));
    toggle.addEventListener('click', () => {
      detail.hidden = !detail.hidden;
      toggle.setAttribute('aria-expanded', String(!detail.hidden));
    });
    toggle.hidden = false;
  }
  for (const btn of filters) btn.addEventListener('click', () => {
    locatedRow = null;
    setRegime(btn.dataset.filter);
    renderFilters();
  });
  clear.addEventListener('click', () => {
    locatedRow = null;
    search.value = '';
    setRegime('all');
    saveControls();
    renderFilters();
    search.focus();
  });
  search.addEventListener('input', () => {
    locatedRow = null;
    saveControls();
    renderFilters();
  });
  sort.addEventListener('change', () => setSort(sort.value, defaultAsc(sort.value)));
  direction.addEventListener('click', () => setSort(sort.value, !ascending));
  for (const [key, button] of headers) {
    button.hidden = false;
    button.addEventListener('click', () => setSort(key, key === sort.value ? !ascending : defaultAsc(key)));
  }
  document.addEventListener('jt-holdings-regime', renderFilters);
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href^="#pos-"]');
    const hash = link?.getAttribute('href');
    if (!byAnchor.has(hash)) return;
    // Reveal once; a queued native hashchange could undo a subsequent filter edit.
    if (location.hash !== hash) history.pushState(null, '', hash);
    event.preventDefault();
    revealAnchor(hash, !!link.closest?.('.triage-item'));
  });
  window.addEventListener('hashchange', () => revealAnchor(location.hash));

  table.classList.add('holdings-enhanced');
  root.querySelector('[data-holdings-controls]').hidden = false;
  renderFilters();
  sortRows();
  revealAnchor(location.hash);
})();
