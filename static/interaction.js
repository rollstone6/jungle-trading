// 交易台共有交互。脚本延迟加载，首帧主题由 head 内联脚本设置。
(() => {
  'use strict';

  function bindTheme(button) {
    if (!button) return;
    const root = document.documentElement;
    const next = {auto: 'light', light: 'dark', dark: 'auto'};
    const label = {auto: '自动', light: '浅色', dark: '深色'};
    function readMode() {
      try {
        const mode = localStorage.getItem('jt-theme');
        if (mode === 'light' || mode === 'dark') return mode;
      } catch (_) { /* 禁止本地存储时仍可在本页切换 */ }
      return 'auto';
    }
    let mode = readMode();
    function apply() {
      const hours = new Date().getHours();
      const theme = mode === 'auto' ? (hours >= 18 || hours < 6 ? 'dark' : 'light') : mode;
      const name = mode === 'auto' ? '自动（当前' + label[theme] + '，晚 6 点至早 6 点为深色）' : label[mode];
      if (!button.querySelector('svg')) button.textContent = '主题 · ' + label[mode];
      button.hidden = false;
      button.title = '主题 · ' + name + '，点击切换到' + label[next[mode]];
      button.setAttribute('aria-label', button.title);
      if (root.dataset.theme !== theme) {
        root.dataset.theme = theme;
        window.dispatchEvent(new Event('jt-theme-change'));
      }
    }
    button.addEventListener('click', () => {
      mode = next[mode];
      try {
        if (mode === 'auto') localStorage.removeItem('jt-theme');
        else localStorage.setItem('jt-theme', mode);
      } catch (_) { /* 仅本次生效 */ }
      apply();
    });
    window.addEventListener('storage', e => {
      if (e.key === 'jt-theme' || e.key === null) { mode = readMode(); apply(); }
    });
    window.addEventListener('pageshow', e => {
      if (e.persisted) { mode = readMode(); apply(); }
    });
    setInterval(() => { if (mode === 'auto' && !document.hidden) apply(); }, 60000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) apply(); });
    apply();
  }
  bindTheme(document.getElementById('theme-toggle'));
  if (!document.getElementById('workbench')) return;

  // 方向键只移动焦点。激活仍通过原按钮的 Enter / Space / 点击，避免触发后台扫描。
  function bindTabs(list) {
    const tabs = () => [...list.querySelectorAll('[role="tab"]:not([disabled]):not([hidden])')]
      .filter(el => el.closest('[role="tablist"]') === list && el.getAttribute('aria-disabled') !== 'true');
    function sync() {
      const group = tabs();
      const current = group.find(el => el.getAttribute('aria-selected') === 'true') || group[0];
      for (const item of group) item.tabIndex = item === current ? 0 : -1;
    }
    list.addEventListener('keydown', e => {
      if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented) return;
      const group = tabs();
      const i = group.indexOf(e.target);
      if (i < 0) return;
      const vertical = list.getAttribute('aria-orientation') === 'vertical';
      const delta = vertical ? {ArrowUp:-1, ArrowDown:1} : {ArrowLeft:-1, ArrowRight:1};
      let index;
      if (e.key === 'Home') index = 0;
      else if (e.key === 'End') index = group.length - 1;
      else if (Object.hasOwn(delta, e.key)) index = (i + delta[e.key] + group.length) % group.length;
      else return;
      e.preventDefault();
      for (const item of group) item.tabIndex = item === group[index] ? 0 : -1;
      group[index].focus();
    });
    list.addEventListener('focusout', e => { if (!list.contains(e.relatedTarget)) sync(); });
    new MutationObserver(sync).observe(list, {
      attributes:true, subtree:true, childList:true, attributeFilter:['aria-selected', 'disabled', 'hidden'],
    });
    sync();
  }
  document.querySelectorAll('[role="tablist"]').forEach(bindTabs);

  // 只给实际溢出的表格增加一个 Tab 停靠点，数据异步填充或切换面板后重新测量。
  const wrappers = [
    '.table-scroll', '.valuation-table-wrap', '.holdings-table-scroll',
    '.sweep-heat-scroll', '.sweep-detail-scroll', '.mtx-wrap', '.cmp-wrap',
    '.lab-table-wrap', '.sent-table-wrap', '.sent-seg-wrap',
  ].join(',');
  if (!window.ResizeObserver) {
    document.querySelectorAll(wrappers).forEach(box => {
      if (!box.hasAttribute('tabindex')) box.tabIndex = 0;
    });
    return;
  }
  const resize = new ResizeObserver(entries => {
    const containers = new Set(entries.map(entry => entry.target.closest(wrappers)));
    for (const box of containers) {
      if (!box || !box.isConnected) continue;
      const scrollable = box.clientWidth > 0 &&
        (box.scrollWidth > box.clientWidth + 1 || box.scrollHeight > box.clientHeight + 1);
      if (scrollable && !box.hasAttribute('tabindex')) {
        box.tabIndex = 0;
        box.dataset.uiScrollable = 'true';
        if (!box.hasAttribute('role') && !box.hasAttribute('aria-label') && !box.hasAttribute('aria-labelledby')) {
          box.setAttribute('role', 'group');
          box.setAttribute('aria-label', '数据表，可用方向键滚动');
          box.dataset.uiScrollLabel = 'true';
        }
      } else if (!scrollable && box.dataset.uiScrollable) {
        box.removeAttribute('tabindex');
        delete box.dataset.uiScrollable;
        if (box.dataset.uiScrollLabel) {
          box.removeAttribute('role');
          box.removeAttribute('aria-label');
          delete box.dataset.uiScrollLabel;
        }
      }
    }
  });
  function observe(element) {
    resize.observe(element);
    const table = element.querySelector('table');
    if (table) resize.observe(table);
  }
  document.querySelectorAll(wrappers).forEach(observe);
  // 表格可能由刷新结果整体替换，不监听单元格内的文字变化。
  const main = document.getElementById('workbench');
  if (main) new MutationObserver(changes => {
    for (const change of changes) {
      if (change.target.closest('table,svg')) continue;
      for (const node of change.addedNodes) {
        if (node.nodeType !== 1) continue;
        if (node.matches(wrappers)) observe(node);
        else if (node.tagName === 'TABLE' && node.closest(wrappers)) resize.observe(node);
        else node.querySelectorAll(wrappers).forEach(observe);
      }
    }
  }).observe(main, {childList:true, subtree:true});
})();
