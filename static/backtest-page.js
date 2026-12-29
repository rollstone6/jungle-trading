// URL、搜索服务和本机保存的名称只作为文本展示。
const escapeText = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;',
}[c]));
const signalQuery = new URLSearchParams(window.location.search);
const signalEntry = {
    code: signalQuery.get('code') || '',
    name: signalQuery.get('name') || '',
    strategy: signalQuery.get('strategy') || '',
    date: signalQuery.get('date') || '',
};
const fromSignal = /^\d{6}$/.test(signalEntry.code)
    && ['breakout', 'mean_reversion', 'ma_cross'].includes(signalEntry.strategy);
// 多选：Map<cardName, {name, display, engine}>，保持勾选顺序
const picked = new Map();

// ===== 多股票选择 =====
const ST_KEY = 'jungl…s-v1';
let selStocks = [];   // [{code, name, custom?}]，保持加入顺序
try { selStocks = JSON.parse(localStorage.getItem(ST_KEY) || '[]'); if (!Array.isArray(selStocks)) selStocks = []; } catch (e) { selStocks = []; }

function saveSelStocks() {
    try { localStorage.setItem(ST_KEY, JSON.stringify(selStocks)); } catch (e) {}
}

function renderStockChips() {
    const el = document.getElementById('stock-chips');
    el.innerHTML = selStocks.map((s, i) =>
        `<span class="st-chip${s.custom ? ' custom' : ''}" title="${escapeText(s.code)}">${escapeText(s.name)}<small>${escapeText(s.code)}</small><button type="button" class="st-x" data-i="${i}" aria-label="移除 ${escapeText(s.name)}">×</button></span>`
    ).join('');
    el.querySelectorAll('.st-x').forEach(btn => {
        btn.addEventListener('click', () => {
            const i = Number(btn.dataset.i);
            selStocks.splice(i, 1);
            saveSelStocks(); renderStockChips(); syncPoolChips(); classifyRegime();
            (el.querySelectorAll('.st-x')[Math.min(i, selStocks.length - 1)] || stSearch).focus();
        });
    });
}
function addStock(code, name, custom = false, classify = true) {
    if (selStocks.some(s => s.code === code)) { selStocks = selStocks.filter(s => s.code !== code); }  // 重复加入=置顶
    selStocks.push({ code, name, custom });
    saveSelStocks(); renderStockChips();
    if (typeof syncPoolChips === 'function') syncPoolChips();
    if (classify) classifyRegime();
}

// ===== 股票数据源：持仓 + 量化池（服务端注入）=====
const POOL = (() => { try { return JSON.parse(document.getElementById('pool-data').textContent); } catch (e) { return { held: [], pool: [] }; } })();
const POOL_MAP = {};   // code -> {code,name,group}
POOL.held.forEach(s => POOL_MAP[s.code] = { ...s, group: '持仓' });
POOL.pool.forEach(s => { if (!POOL_MAP[s.code]) POOL_MAP[s.code] = { ...s, group: '股票池' }; });

// ===== 搜索框：名称/代码/拼音，下拉建议，回车添加 =====
const stSearch = document.getElementById('st-search');
const stSuggest = document.getElementById('st-suggest');
const stInfo = document.getElementById('st-info');
let sgItems = [], sgIdx = -1, sgTimer = null, sgReq = 0;

function closeSuggest() {
    clearTimeout(sgTimer);
    sgReq++;
    sgItems = []; sgIdx = -1;
    stSuggest.style.display = 'none';
    stSearch.removeAttribute('aria-activedescendant');
    stSearch.setAttribute('aria-expanded', 'false');
}
function renderSuggest() {
    if (!sgItems.length) { closeSuggest(); return; }
    stSuggest.innerHTML = sgItems.map((s, i) => {
        const inPool = POOL_MAP[s.code];
        const added = selStocks.some(x => x.code === s.code);
        return `<div class="sg-item${i === sgIdx ? ' on' : ''}" id="st-option-${i}" data-i="${i}" role="option" aria-selected="${i === sgIdx}">
            <span class="sg-name">${escapeText(s.name)}</span><span class="sg-code">${escapeText(s.code)}</span>
            <span class="sg-tag${inPool ? ' pool' : ''}">${inPool ? inPool.group : (added ? '已加入' : '池外')}</span></div>`;
    }).join('');
    stSuggest.style.display = 'block';
    stSearch.setAttribute('aria-expanded', 'true');
    stSearch.setAttribute('aria-activedescendant', 'st-option-' + sgIdx);
    stSuggest.querySelector('.sg-item.on')?.scrollIntoView({block:'nearest'});
    stSuggest.querySelectorAll('.sg-item').forEach(el => {
        el.addEventListener('mousedown', e => e.preventDefault());
        el.addEventListener('click', () => chooseSuggest(sgItems[Number(el.dataset.i)]));
    });
}
function chooseSuggest(s) {
    if (!s) return;
    const pool = POOL_MAP[s.code];
    addStock(s.code, s.name, !pool);
    stSearch.value = ''; closeSuggest(); stInfo.className = 'st-info';
    stInfo.textContent = `已加入 ${s.name}，已选 ${selStocks.length} 只`;
    stSearch.focus();
}
async function doSearch(q) {
    const seq = ++sgReq;
    try {
        const resp = await fetch(`/api/backtest/search?q=${encodeURIComponent(q)}`);
        const data = await resp.json();
        if (seq !== sgReq) return;   // 丢弃过期响应
        if (!resp.ok) throw new Error('搜索失败');
        sgItems = data.results || [];
        sgIdx = sgItems.length ? 0 : -1;
        renderSuggest();
        stInfo.textContent = sgItems.length ? `找到 ${sgItems.length} 只，按回车加入当前项` : '没有匹配结果，请换一个名称或代码。';
    } catch (e) { if (seq === sgReq) { stInfo.className = 'st-info err'; stInfo.textContent = '搜索失败，请重新输入或展开股票池。'; } }
}
async function lookupByCode(code) {
    closeSuggest();
    const seq = sgReq;
    stInfo.className = 'st-info'; stInfo.textContent = '查询中…';
    try {
        const resp = await fetch(`/api/backtest/lookup?code=${code}`);
        const data = await resp.json();
        if (seq !== sgReq) return;
        if (!resp.ok) throw new Error(data.detail || '查询失败');
        chooseSuggest({ code: data.code, name: data.name });
    } catch (e) {
        if (seq !== sgReq) return;
        stInfo.className = 'st-info err'; stInfo.textContent = e.message;
    }
}
stSearch.addEventListener('input', e => {
    closeSuggest();
    stInfo.textContent = '';
    const q = stSearch.value.trim();
    if (!q || e.isComposing) return;
    sgTimer = setTimeout(() => doSearch(q), 250);
});
stSearch.addEventListener('compositionend', () => stSearch.dispatchEvent(new Event('input')));
stSearch.addEventListener('keydown', e => {
    if (e.isComposing) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!sgItems.length) return;
        e.preventDefault();
        sgIdx = (sgIdx + (e.key === 'ArrowDown' ? 1 : -1) + sgItems.length) % sgItems.length;
        renderSuggest();
    } else if (e.key === 'Enter') {
        e.preventDefault();
        if (sgIdx >= 0 && sgItems[sgIdx]) { chooseSuggest(sgItems[sgIdx]); return; }
        const q = stSearch.value.trim().replace(/^(sh|sz|bj)/i, '');
        if (/^\d{6}$/.test(q)) lookupByCode(q);
        else if (q) { clearTimeout(sgTimer); doSearch(q); }
    } else if (e.key === 'Escape') {
        closeSuggest();
    }
});
stSearch.addEventListener('blur', closeSuggest);

// ===== 股票池快捷点选（默认折叠）=====
(function initPoolChips() {
    const grpLabel = t => `<span class="st-pool-grp">${t}</span>`;
    const chip = s => `<button type="button" class="st-pick${selStocks.some(x => x.code === s.code) ? ' picked' : ''}" data-code="${escapeText(s.code)}" data-name="${escapeText(s.name)}" data-custom="${POOL_MAP[s.code] ? '' : '1'}" title="${escapeText(s.code)}">${escapeText(s.name)}</button>`;
    document.getElementById('st-quick-held').innerHTML = grpLabel('持仓') + POOL.held.map(chip).join('');
    document.getElementById('st-quick-pool').innerHTML = grpLabel('量化股票池') + POOL.pool.map(chip).join('');
    document.getElementById('st-pool-detail').addEventListener('click', e => {
        const btn = e.target.closest('.st-pick');
        if (!btn) return;
        if (selStocks.some(s => s.code === btn.dataset.code)) {
            selStocks = selStocks.filter(s => s.code !== btn.dataset.code);
            saveSelStocks(); renderStockChips(); syncPoolChips(); classifyRegime();
        } else {
            addStock(btn.dataset.code, btn.dataset.name, !!btn.dataset.custom);
        }
    });
    const detail = document.getElementById('st-pool-detail'), toggle = document.getElementById('st-toggle-pool');
    toggle.addEventListener('click', () => {
        const open = detail.style.display !== 'none';
        detail.style.display = open ? 'none' : 'block';
        toggle.textContent = open ? '展开股票池' : '收起股票池';
        toggle.setAttribute('aria-expanded', String(!open));
    });
})();
function syncPoolChips() {
    document.querySelectorAll('#st-pool-detail .st-pick').forEach(btn => {
        const on = selStocks.some(x => x.code === btn.dataset.code);
        btn.classList.toggle('picked', on);
        btn.setAttribute('aria-pressed', String(on));
    });
}

document.getElementById('st-clear').addEventListener('click', () => {
    selStocks = []; saveSelStocks(); renderStockChips(); syncPoolChips(); classifyRegime();
    stInfo.textContent = '已清空所选股票';
    stSearch.focus();
});
renderStockChips();
syncPoolChips();

function updatePickedLabel() {
    const pk = document.getElementById('strategy-picked');
    pk.textContent = picked.size
        ? `已选 ${picked.size} 个：` + [...picked.values()].map(v => v.display).join('、')
        : '';
}

// ===== 策略参数变体（自定义策略）=====
const VAR_KEY = 'jungl…s-v1';
const stratMeta = {};              // name -> {params, display}，loadStrategies 时填充
const variants = new Map();        // vkey -> {base, display, params, category}
try { (JSON.parse(localStorage.getItem(VAR_KEY) || '[]')).forEach(v => variants.set(variantKey(v.base, v.params), v)); } catch (e) {}

function variantKey(base, params) {
    return base + '|' + Object.keys(params).sort().map(k => `${k}=${params[k]}`).join(',');
}
function saveVariants() {
    try { localStorage.setItem(VAR_KEY, JSON.stringify([...variants.values()])); } catch (e) {}
}

function buildParamEditor(name) {
    const meta = stratMeta[name];
    const ed = document.getElementById(`ed-${name}`);
    if (!meta || !ed) return;
    ed.innerHTML =
        Object.entries(meta.params).map(([k, v]) =>
            `<div class="se-row"><label for="edp-${name}-${k}">${k}</label><input type="number" step="any" value="${v}" data-p="${k}" id="edp-${name}-${k}"></div>`
        ).join('') +
        `<input class="se-name" placeholder="变体名称（如：布林带(10,1.5)）" id="edn-${name}" aria-label="策略变体名称">` +
        `<div class="se-btns"><button type="button" class="sev-btn" data-save="${name}">存为变体并选中</button>` +
        `<button type="button" class="sev-btn ghost" data-close="${name}">收起</button></div>`;
    const gear = ed.closest('.strategy-card').querySelector('.sc-gear');
    const close = () => {
        ed.style.display = 'none';
        gear.setAttribute('aria-expanded', 'false');
        gear.focus();
    };
    ed.onkeydown = event => { if (event.key === 'Escape') close(); };
    ed.querySelector('[data-close]').addEventListener('click', close);
    ed.querySelector('[data-save]').addEventListener('click', (e) => {
        e.stopPropagation();
        const params = {};
        let bad;
        ed.querySelectorAll('input[data-p]').forEach(inp => {
            const num = Number(inp.value);
            const invalid = !Number.isFinite(num) || num <= 0;
            inp.setAttribute('aria-invalid', String(invalid));
            if (invalid && !bad) bad = inp;
            params[inp.dataset.p] = num;
        });
        if (bad) { bad.setCustomValidity('参数需为正数'); bad.reportValidity(); bad.oninput = () => bad.setCustomValidity(''); return; }
        const vkey = variantKey(name, params);
        const pstr = Object.values(params).map(v => (Number.isInteger(v) ? v : Math.round(v * 100) / 100)).join(',');
        const display = (document.getElementById(`edn-${name}`).value.trim()) || `${meta.display}(${pstr})`;
        if (!variants.has(vkey)) {
            variants.set(vkey, { base: name, display, params, category: '自定义' });
            saveVariants();
        }
        close();
        applyCatFilter('all');
        addVariantCard(variants.get(vkey), true);
    });
}

function addVariantCard(v, select = false) {
    const container = document.getElementById('strategy-cards');
    if (!container) return;
    const vkey = variantKey(v.base, v.params);
    const existing = [...container.querySelectorAll('.is-variant')].find(c => c.dataset.vkey === vkey);
    if (existing) {
        if (select) { toggleCard(existing, true); existing.querySelector('.sc-toggle').focus(); }
        return;
    }
    const card = document.createElement('div');
    card.className = 'strategy-card is-variant';
    card.dataset.name = v.base;
    card.dataset.vkey = vkey;
    card.dataset.engine = 'backtrader';
    card.dataset.category = '自定义';
    const fmt = Object.entries(v.params).map(([k, val]) => `${k}=${val}`).join(' ');
    card.innerHTML = `<span class="sc-check">✓</span>
        <div class="sc-head"><h3><button type="button" class="sc-toggle" aria-pressed="false">${escapeText(v.display)}</button></h3>
            <button type="button" class="sc-del-var" data-del="${escapeText(vkey)}" aria-label="删除变体 ${escapeText(v.display)}">删除</button></div>
        <div style="margin-bottom:4px;"><span class="sc-cat-tag">自定义</span><small style="color:var(--muted-2);font-size:11px;margin-left:6px;">基于 ${escapeText(stratMeta[v.base]?.display || v.base)}</small></div>
        <p>自定义参数变体</p><div class="sc-params">${escapeText(fmt)}</div>`;
    card.addEventListener('click', (e) => { if (!e.target.dataset.del) toggleCard(card); });
    card.querySelector('[data-del]').addEventListener('click', (e) => {
        e.stopPropagation();
        if (!confirm(`删除此浏览器保存的变体“${v.display}”？`)) return;
        variants.delete(vkey); saveVariants();
        if (picked.has(vkey)) { picked.delete(vkey); updatePickedLabel(); }
        card.remove();
        updateCatCounts();
        document.querySelector('#strat-cats .on')?.focus();
    });
    container.appendChild(card);
    updateCatCounts();
    if (select) { toggleCard(card, true); card.querySelector('.sc-toggle').focus(); }
}

function renderVariantCards() {
    variants.forEach(v => addVariantCard({ vkey: variantKey(v.base, v.params), ...v }, false));
}

function toggleCard(card, forceOn = null) {
    const name = card.dataset.name;
    const vkey = card.dataset.vkey || '';           // 变体卡用 vkey 区分
    const on = forceOn !== null ? forceOn : !picked.has(vkey || name);
    if (on) {
        picked.set(vkey || name, {
            name, variant: vkey, key: vkey,
            display: card.querySelector('h3').textContent,
            engine: card.dataset.engine,
            params: vkey ? (variants.get(vkey) || {}).params : null,
        });
        card.classList.add('selected');
        card.querySelector('.sc-toggle').setAttribute('aria-pressed', 'true');
    } else {
        picked.delete(vkey || name);
        card.classList.remove('selected');
        card.querySelector('.sc-toggle').setAttribute('aria-pressed', 'false');
    }
    updatePickedLabel();
}
const strategyRetry = document.getElementById('retry-strategies');
strategyRetry.addEventListener('click', loadStrategies);

// 加载策略列表
async function loadStrategies() {
    const status = document.getElementById('strategy-status');
    strategyRetry.hidden = true;
    status.textContent = '正在加载可用策略…';
    try {
        const response = await fetch(`/api/backtest/strategies`);
        const strategies = await response.json();
        if (!response.ok || !Array.isArray(strategies) || !strategies.length) throw new Error('暂无可用策略');

        const container = document.getElementById('strategy-cards');
        const fmtParams = p => Object.entries(p || {}).map(([k, v]) => `${k}=${v}`).join(' ');
        Object.keys(stratMeta).forEach(k => delete stratMeta[k]);
        strategies.forEach(s => { stratMeta[s.name] = { params: s.params || {}, display: s.display_name }; });
        container.innerHTML = strategies.map(s => {
            const engine = s.engine || (s.name.startsWith('vnpy') ? 'vnpy' : (s.name === 'zipline' ? 'zipline' : 'backtrader'));
            const vnpy = engine === 'vnpy';
            const cat = s.category || '其他';
            const gear = (engine === 'backtrader' && s.name !== 'zipline' && Object.keys(s.params || {}).length)
                ? `<button type="button" class="sc-gear" aria-expanded="false" aria-controls="ed-${s.name}" aria-label="修改${escapeText(s.display_name)}参数" data-gear="${s.name}" title="修改参数并存为变体"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg> 改参数</button>` : '';
            return `
            <div class="strategy-card" data-name="${s.name}" data-engine="${engine}" data-category="${cat}">
                <span class="sc-check">✓</span>
                <div class="sc-head">
                    <h3><button type="button" class="sc-toggle" aria-pressed="false">${escapeText(s.display_name)}</button></h3>
                    <span class="engine-badge ${vnpy ? 'vnpy' : ''}">${engine === 'backtrader' ? 'Backtrader' : (engine === 'quant' ? '信号同源' : engine)}</span>
                </div>
                <div style="margin-bottom:4px;"><span class="sc-cat-tag">${cat}</span>${gear}</div>
                <p>${s.description}</p>
                <div class="sc-params">${fmtParams(s.params)}</div>
                <div class="sc-editor" id="ed-${s.name}" style="display:none;"></div>
            </div>`;
        }).join('');

        // 齿轮按钮: 改参数：展开编辑器（点击卡片本身仍是勾选，不冲突）
        container.querySelectorAll('.sc-gear').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                const name = btn.dataset.gear;
                const ed = document.getElementById(`ed-${name}`);
                const open = ed.style.display !== 'none';
                container.querySelectorAll('.sc-editor').forEach(x => { x.style.display = 'none'; });
                container.querySelectorAll('.sc-gear').forEach(x => x.setAttribute('aria-expanded', String(!open && x === btn)));
                if (!open) {
                    if (!ed.childElementCount) buildParamEditor(name);
                    ed.style.display = 'block';
                    ed.querySelector('input')?.focus();
                }
            });
        });

        // 分类筛选 pill（按出现顺序聚合，带计数）
        const cats = new Map();
        strategies.forEach(s => {
            const c = s.category || '其他';
            cats.set(c, (cats.get(c) || 0) + 1);
        });
        const catsEl = document.getElementById('strat-cats');
        catsEl.innerHTML = `<button type="button" class="sc-cat all on" data-cat="all" aria-pressed="true">全部<small>${strategies.length}</small></button>` +
            [...cats.entries()].map(([c, n]) =>
                `<button type="button" class="sc-cat" data-cat="${c}" aria-pressed="false">${c}<small>${n}</small></button>`
            ).join('');
        catsEl.querySelectorAll('.sc-cat').forEach(btn => {
            btn.addEventListener('click', () => applyCatFilter(btn.dataset.cat));
        });

        // 点击=多选切换（再次点击取消）
        document.querySelectorAll('.strategy-card').forEach(card => {
            card.addEventListener('click', event => {
                if (!event.target.closest('.sc-editor, .sc-gear')) toggleCard(card);
            });
        });
        renderVariantCards();   // 恢复已保存的自定义变体卡
        document.getElementById('pick-all').addEventListener('click', () => {
            document.querySelectorAll('.strategy-card:not(.hidden-by-cat)').forEach(c => toggleCard(c, true));
        });
        document.getElementById('pick-none').addEventListener('click', () => {
            picked.clear();
            document.querySelectorAll('.strategy-card').forEach(c => { c.classList.remove('selected'); c.querySelector('.sc-toggle').setAttribute('aria-pressed', 'false'); });
            updatePickedLabel();
        });
        if (fromSignal) {
            const target = container.querySelector(`.strategy-card[data-name="${signalEntry.strategy}"][data-engine="quant"]`);
            if (target) toggleCard(target, true);
        }
        status.textContent = '';
    } catch (error) {
        status.textContent = '策略列表加载失败，已选股票和费用仍保留。';
        strategyRetry.hidden = false;
    }
}

function applyCatFilter(cat) {
    const catsEl = document.getElementById('strat-cats');
    if (!catsEl) return;
    catsEl.querySelectorAll('.sc-cat').forEach(b => {
        const on = b.dataset.cat === cat;
        b.classList.toggle('on', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    document.querySelectorAll('.strategy-card').forEach(card => {
        card.classList.toggle('hidden-by-cat', cat !== 'all' && card.dataset.category !== cat);
    });
}

// 变体增删后重算分类 pill 计数（保持当前选中分类）
function updateCatCounts() {
    const catsEl = document.getElementById('strat-cats');
    if (!catsEl) return;
    const active = catsEl.querySelector('.sc-cat.on');
    let cur = active ? active.dataset.cat : 'all';
    const counts = new Map();
    document.querySelectorAll('.strategy-card').forEach(c => {
        const cat = c.dataset.category || '其他';
        counts.set(cat, (counts.get(cat) || 0) + 1);
    });
    if (cur !== 'all' && !counts.has(cur)) { cur = 'all'; applyCatFilter(cur); }
    const total = [...counts.values()].reduce((a, b) => a + b, 0);
    catsEl.innerHTML = `<button type="button" class="sc-cat all${cur === 'all' ? ' on' : ''}" data-cat="all" aria-pressed="${cur === 'all'}">全部<small>${total}</small></button>` +
        [...counts.entries()].map(([c, n]) =>
            `<button type="button" class="sc-cat${c === cur ? ' on' : ''}" data-cat="${c}" aria-pressed="${c === cur}">${c}<small>${n}</small></button>`
        ).join('');
    catsEl.querySelectorAll('.sc-cat').forEach(btn => {
        btn.addEventListener('click', () => applyCatFilter(btn.dataset.cat));
    });
}

// 运行回测：首项独立展示，其余组合分批计算，最后按选择顺序对比
function scrollToEl(id) {
    const el = document.getElementById(id);
    if (!el) return;
    const y = el.getBoundingClientRect().top + window.scrollY - 70;  // 避开 sticky quicknav
    window.scrollTo({ top: Math.max(0, y), behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
}

// 收集全部候选股票（持仓 + 股票池 + 已查询添加的池外股）
function allStocksFromSelect() {
    const out = POOL.held.concat(POOL.pool);
    selStocks.forEach(s => { if (!out.some(o => o.code === s.code)) out.push({ code: s.code, name: s.name }); });
    return out.filter((s, i) => out.findIndex(o => o.code === s.code) === i);
}
// 收集全部策略卡（含自定义变体，无视分类筛选与勾选状态）
function allStrategyItems() {
    const items = [];
    document.querySelectorAll('.strategy-card').forEach(card => {
        const vkey = card.dataset.vkey || '';
        items.push({
            name: card.dataset.name, variant: vkey, key: vkey || card.dataset.name,
            display: card.querySelector('h3').textContent,
            engine: card.dataset.engine,
            params: vkey ? (variants.get(vkey) || {}).params : null,
        });
    });
    return items;
}

// ===== 多周期模式 =====
const PERIOD_LABELS = { '1d': '日线', '60m': '60分钟', '30m': '30分钟', '15m': '15分钟' };
const mpSel = new Set(['1d', '30m']);   // 默认：日线 + 30分钟
(function initMpBox() {
    const box = document.getElementById('multi-period-box');
    box.innerHTML = Object.entries(PERIOD_LABELS).map(([k, v]) =>
        `<button type="button" class="cat-pill${mpSel.has(k) ? ' on' : ''}" aria-pressed="${mpSel.has(k)}" data-p="${k}" onclick="mpToggle(this)">${v}</button>`).join('');
})();
function mpToggle(btn) {
    const k = btn.dataset.p;
    if (mpSel.has(k)) { if (mpSel.size > 1) mpSel.delete(k); } else { if (mpSel.size >= 4) { showError('最多同时对比 4 个周期'); return; } mpSel.add(k); }
    const selected = mpSel.has(k);
    btn.classList.toggle('on', selected);
    btn.setAttribute('aria-pressed', String(selected));
}
function mpPeriods() { return ['1d', '60m', '30m', '15m'].filter(k => mpSel.has(k)); }
document.getElementById('multi-period').addEventListener('change', e => {
    const box = document.getElementById('multi-period-box');
    box.style.display = e.target.checked ? 'flex' : 'none';
});

// ===== 回测历史（localStorage 保留最近 10 次摘要） =====
const HIST_KEY='jungle…y-v1';
const HIST_MAX = 10;
function histLight(res) {
    if (!res || !res.success) return { success: false, error: (res && res.error) || '失败' };
    const { total_return, annual_return, sharpe_ratio, max_drawdown, total_trades, win_rate, initial_cash, final_value, start_date, end_date, total_days,
        benchmark_return, commission_rate, fee_model, sample_signals, validation_note, out_of_sample } = res;
    return { success: true, total_return, annual_return, sharpe_ratio, max_drawdown, total_trades, win_rate, initial_cash, final_value, start_date, end_date, total_days,
        benchmark_return, commission_rate, fee_model, sample_signals, validation_note, out_of_sample };
}
function histStore(arr) {
    // 配额兜底：写不进就砍最旧的再试
    const trySet = n => { try { localStorage.setItem(HIST_KEY, JSON.stringify(arr.slice(0, n))); return true; } catch (e) { return false; } };
    for (const n of [arr.length, 5, 3, 1]) { if (trySet(n)) { arr.length = Math.min(arr.length, n); return; } }
    try { localStorage.removeItem(HIST_KEY); } catch (e) {}
}
function saveHistory(results, periods) {
    const ok = results.filter(r => r.result.success);
    if (!ok.length) return;
    const best = ok.reduce((a, b) => Number(b.result.total_return) > Number(a.result.total_return) ? b : a);
    const stocks = new Set(results.map(r => r.st.code)).size;
    const strats = new Set(results.map(r => `${r.name}|${r.variant || ''}`)).size;
    const entry = {
        t: Date.now(), stocks, strats, periods: Array.isArray(periods) ? periods.slice() : [periods || '1d'],
        best: { label: `${best.st.name}·${best.display}${(Array.isArray(periods) ? periods.length : 1) > 1 ? '·' + (PERIOD_LABELS[best.p] || '') : ''}`, ret: Number(best.result.total_return) },
        combos: results.map(r => ({ name: r.name, display: r.display, engine: r.engine, variant: r.variant || '', algo: r.algo || '', params: r.params || null, st: { code: r.st.code, name: r.st.name }, p: r.p || '1d', result: histLight(r.result) })),
    };
    let arr = []; try { arr = JSON.parse(localStorage.getItem(HIST_KEY) || '[]'); if (!Array.isArray(arr)) arr = []; } catch (e) { arr = []; }
    arr.unshift(entry); arr.length = Math.min(arr.length, HIST_MAX);
    histStore(arr);
    renderHistoryList();
}
function loadHist() { let a = []; try { a = JSON.parse(localStorage.getItem(HIST_KEY) || '[]'); } catch (e) {} return Array.isArray(a) ? a : []; }
function renderHistoryList() {
    const arr = loadHist();
    const group = document.getElementById('history-group');
    const list = document.getElementById('history-list');
    if (!arr.length) { group.style.display = 'none'; list.innerHTML = ''; return; }
    group.style.display = 'block';
    list.innerHTML = arr.map((h, i) => {
        const d = new Date(h.t);
        const pad = n => String(n).padStart(2, '0');
        const time = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
        const pArr = h.periods || ['1d'];
        const pdTxt = pArr.length > 1 ? `多周期(${pArr.length})` : (PERIOD_LABELS[pArr[0]] || pArr[0]);
        const pos = Number(h.best.ret) >= 0;
        return `<div class="hist-item">
            <button type="button" class="hist-open" onclick="restoreHistory(${i})" title="点击查看该次结果（矩阵/KPI 可还原，曲线图不保留）">
                <span class="hist-time">${time}</span>
                <span class="hist-desc">${h.stocks}股 × ${h.strats}策 × ${pdTxt} = ${h.combos.length}组合 · ${escapeText(h.best.label)} <b class="hist-best ${pos ? 'pos' : 'neg'}">${pos ? '+' : ''}${h.best.ret}%</b></span>
            </button>
            <button type="button" class="hist-load" onclick="rerunHistory(${i})" title="按这组的股票×策略×周期重新跑（拿最新数据和曲线）">重跑</button>
            <button type="button" class="hist-del" onclick="delHistory(${i})" title="删除" aria-label="删除这条历史">✕</button>
        </div>`;
    }).join('');
}
function delHistory(i) {
    const arr = loadHist();
    if (!arr[i] || !confirm('删除此浏览器中的这条回测摘要？')) return;
    arr.splice(i, 1); histStore(arr); renderHistoryList();
    (document.querySelectorAll('.hist-del')[Math.min(i, arr.length - 1)] || stSearch).focus();
}
document.getElementById('hist-clear').addEventListener('click', () => {
    if (!confirm('确定清空全部回测历史？')) return;
    try { localStorage.removeItem(HIST_KEY); } catch (e) {}
    renderHistoryList();
    stSearch.focus();
});
function restoreHistory(i) {
    if (document.getElementById('run-backtest').disabled) return;
    const h = loadHist()[i];
    if (!h) return;
    const results = h.combos.map(c => ({ name: c.name, display: c.display, engine: c.engine, variant: c.variant, st: c.st, p: c.p, result: c.result, key: `${c.st.code}|${c.p}|${c.name}|${c.variant || ''}` }));
    const d = new Date(h.t);
    const note = document.getElementById('hist-restored');
    note.textContent = `正在查看 ${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')} 的历史回测（保留矩阵与指标摘要；曲线图较重未保留，点「重跑」可获取最新完整结果）`;
    note.style.display = 'block';
    displayResults(results, h.periods || ['1d']);
    scrollToEl('results-section');
}
// 重跑：从历史组合提取股票/策略/周期，走与正常回测相同的执行链
function rerunHistory(i) {
    const h = loadHist()[i];
    if (!h) return;
    const stocks = [];
    h.combos.forEach(c => { if (!stocks.some(s => s.code === c.st.code)) stocks.push({ code: c.st.code, name: c.st.name }); });
    const items = [];
    h.combos.forEach(c => { const k = `${c.name}|${c.variant}`; if (!items.some(x => `${x.name}|${x.variant || ''}` === k)) items.push({ name: c.name, display: c.display, engine: c.engine, variant: c.variant || undefined, key: c.variant || c.name, params: c.params || null }); });
    document.getElementById('hist-restored').style.display = 'none';
    return runJobs(stocks, items, h.periods || undefined);
}
renderHistoryList();

// 第一项独立返回，之后每批至多 6 个组合。最多两个在途请求，结果按原始顺序存放。
async function runBatches(jobs, onBatch) {
    let next = 0;
    const results = new Array(jobs.length);
    async function worker() {
        while (next < jobs.length) {
            const start = next;
            const batch = jobs.slice(start, start + (start === 0 ? 1 : 6));
            next += batch.length;
            const single = batch.length === 1;
            let values;
            try {
                const body = JSON.stringify(single ? batch[0].body : batch.map(j => j.body));
                const url = single ? '/api/backtest/run' : '/api/backtest/batch';
                let response;
                for (let attempt = 0; attempt < 3; attempt++) {
                    response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
                    if (response.status !== 429 || attempt === 2) break;
                    const seconds = Number(response.headers.get('Retry-After')) || 1;
                    await new Promise(resolve => setTimeout(resolve, seconds * 1000));
                }
                const payload = await response.json();
                if (!response.ok) throw new Error(payload.detail || `HTTP ${response.status}`);
                values = single ? [payload] : payload;
                if (!Array.isArray(values) || values.length !== batch.length || values.some(v => !v)) {
                    throw new Error('回测响应不完整');
                }
            } catch (error) {
                values = batch.map(() => ({ success: false, error: error.message }));
            }
            const completed = batch.map(({ st, it, pd }, index) => ({
                ...it, st, p: pd, result: values[index], key: `${st.code}|${pd}|${it.name}|${it.variant || ''}`,
            }));
            completed.forEach((row, i) => { results[start + i] = row; });
            onBatch(completed);
        }
    }
    await Promise.all([worker(), worker()]);
    return results;
}

async function runJobs(stocks, items, forcePeriods) {
    if (document.getElementById('run-backtest').disabled) return;
    if (!stocks.length || !items.length) { showError('请先选择股票和策略'); return; }
    const multi = document.getElementById('multi-period').checked;
    let periods = [document.getElementById('period-select').value];
    if (Array.isArray(forcePeriods) && forcePeriods.length) {
        periods = forcePeriods.slice(0, 4);
    } else if (multi) {
        periods = mpPeriods();
        if (periods.length < 2) { showError('多周期模式请至少勾选 2 个周期'); return; }
    }
    const amounts = readAmounts();
    if (!amounts) return;
    const {initialCash, commission} = amounts;
    document.getElementById('hist-restored').style.display = 'none';

    document.getElementById('loading').style.display = 'block';
    document.getElementById('results-section').classList.remove('show', 'preview');
    renderBtCharts([]);
    document.getElementById('error-message').style.display = 'none';
    scrollToEl('loading');   // 点击后跳到进度/结果位置
    const btn = document.getElementById('run-backtest');
    const btnAll = document.getElementById('run-all');
    btn.disabled = true; btnAll.disabled = true;
    const loadText = document.getElementById('loading-text');

    const jobs = [];
    for (const st of stocks) for (const it of items) for (const pd of periods) {
        const body = { code: st.code, initial_cash: initialCash, engine: it.engine, period: pd, commission };
        if (it.engine !== 'zipline') body.strategy = it.name;
        if (it.params) body.params = it.params;
        jobs.push({ st, it, pd, body });
    }
    const total = jobs.length;
    let done = 0, previewed = false;
    const section = document.getElementById('results-section');
    const t0 = performance.now();
    loadText.textContent = `正在回测（0/${total}）`;
    JTCharts.load('echarts').catch(() => {});  // 与计算并行，展示时可重试
    try {
        const results = await runBatches(jobs, completed => {
            done += completed.length;
            const remaining = Math.ceil((performance.now() - t0) * (total - done) / done / 1000);
            loadText.textContent = `已完成 ${done}/${total} 个组合 · 剩余约 ${remaining} 秒`;
            if (previewed || done === total) return;
            const first = completed.find(r => r.result.success && r.result.chart?.dates?.length);
            if (first) {
                previewed = true;
                section.classList.add('preview', 'show');
                renderBtCharts([first]);
            }
        });
        section.classList.remove('preview');
        const failed = results.filter(r => !r.result.success);
        if (failed.length === results.length) {
            showError(failed[0].result.error || '回测失败');
        } else {
            displayResults(results, periods);
            saveHistory(results, periods);
            if (failed.length) {
                showError(`${failed.length} 个组合回测失败（${failed[0].result.error || '未知错误'}），其余已展示`);
            }
        }
    } finally {
        document.getElementById('loading').style.display = 'none';
        btn.disabled = false; btnAll.disabled = false;
        const resSec = document.getElementById('results-section');
        const errEl = document.getElementById('error-message');
        if (resSec.classList.contains('show')) scrollToEl('results-section');
        else if (errEl.style.display !== 'none') scrollToEl('error-message');
    }
}

function readAmounts() {
    const cash = document.getElementById('initial-cash');
    const fee = document.getElementById('commission');
    const initialCash = cash.valueAsNumber, commission = fee.valueAsNumber;
    const fields = [
        [cash, !cash.validity.valid || !Number.isFinite(initialCash) ? '初始资金至少 0.01 元，最多两位小数。' : ''],
        [fee, !Number.isFinite(commission) || commission < 0 || commission >= 1 ? '单边费率须大于等于 0 且小于 1。' : ''],
    ];
    let first;
    for (const [input, error] of fields) {
        document.getElementById(input.id + '-error').textContent = error;
        input.setAttribute('aria-invalid', String(!!error));
        if (!first && error) first = input;
    }
    if (first) { first.focus(); return null; }
    return {initialCash, commission};
}
for (const id of ['initial-cash', 'commission']) {
    document.getElementById(id).addEventListener('input', event => {
        event.target.removeAttribute('aria-invalid');
        document.getElementById(id + '-error').textContent = '';
    });
}

// 常规回测：已选 chips × 已勾选策略
function runBacktest() {
    if (!selStocks.length) { stInfo.textContent = '请先加入至少一只股票。'; stSearch.focus(); return; }
    if (!picked.size) {
        document.getElementById('strategy-picked').textContent = '请至少选择一个策略。';
        (document.querySelector('.strategy-card:not(.hidden-by-cat) .sc-toggle') || strategyRetry).focus();
        return;
    }
    return runJobs(selStocks.slice(), [...picked.values()]);
}

// 全量回测：所有候选股票 × 所有策略（含变体），无视勾选
function runAllBacktest() {
    const stocks = allStocksFromSelect();
    const items = allStrategyItems();
    if (!stocks.length) { showError('没有可回测的股票'); return; }
    if (!items.length) { showError('没有可回测的策略'); return; }
    const total = stocks.length * items.length;
    const pds = document.getElementById('multi-period').checked ? mpPeriods() : [document.getElementById('period-select').value];
    const totalAll = total * pds.length;
    const pTxt = pds.length > 1 ? ` × ${pds.length}个周期（${pds.map(k => PERIOD_LABELS[k]).join('+')}）` : '';
    if (!readAmounts()) return;
    if (!confirm(`全量回测：${stocks.length} 只股票 × ${items.length} 个策略${pTxt} = ${totalAll} 个组合。将分批回测，先展示已完成的组合。\n\n确定开始？`)) return;
    return runJobs(stocks, items);
}

// 指标行定义: 取数 + 样本内领先方向(用于高亮) + 格式化
const CMP_ROWS = [
    { key: 'total_return', label: '总收益率', max: true, fmt: v => `${v >= 0 ? '+' : ''}${v}%`, cls: v => v >= 0 ? 'pos' : 'neg' },
    { key: 'annual_return', label: '年化收益', max: true, fmt: v => `${v >= 0 ? '+' : ''}${v}%`, cls: v => v >= 0 ? 'pos' : 'neg' },
    { key: 'final_value', label: '最终价值', max: true, fmt: v => `¥${Number(v).toLocaleString()}` },
    { key: 'sharpe_ratio', label: '夏普比率', max: true, fmt: v => (v === null || v === undefined) ? '—' : v },
    { key: 'max_drawdown', label: '最大回撤%', max: false, fmt: v => `${v}%`, cls: () => 'neg' },
    { key: 'win_rate', label: '胜率', max: true, fmt: v => `${v}%` },
    { key: 'total_trades', label: '交易次数', max: null, fmt: v => v },
];

function cmpTableHtml(ok, periodLabel) {
    const multiP = new Set(ok.map(r => r.p || '1d')).size > 1;
    let html = `<div class="cmp-wrap"><table class="cmp-table"><thead><tr><th>指标</th>`;
    html += ok.map(r => `<th>${escapeText(r.display)}${multiP ? `<span class="eng-tag backtrader">${PERIOD_LABELS[r.p] || r.p}</span>` : ''}<span class="eng-tag ${r.engine}">${r.engine === 'backtrader' ? 'BT' : r.engine}</span></th>`).join('');
    html += `</tr></thead><tbody>`;
    for (const row of CMP_ROWS) {
        // 缺值不参与高亮比较。回撤按绝对值越小越好，正负两种展示口径一致。
        const scores = ok.map(r => {
            const v = r.result[row.key];
            if (v == null || v === '' || !Number.isFinite(Number(v))) return null;
            return row.max === false ? -Math.abs(Number(v)) : Number(v);
        });
        const best = row.max == null ? null : Math.max(...scores.filter(value => value != null));
        html += `<tr><th scope="row">${row.label}</th>`;
        html += ok.map((r, i) => {
            const v = r.result[row.key];
            if (scores[i] == null) return '<td>—</td>';
            const leading = scores[i] === best && ok.length > 1;
            const cls = [row.cls ? row.cls(Number(v)) : '', leading ? 'best' : ''].filter(Boolean).join(' ');
            const star = leading ? ' ★' : '';
            return `<td class="${cls}">${row.fmt(v)}${star}</td>`;
        }).join('');
        html += `</tr>`;
    }
    html += `</tbody></table></div>`;
    if (periodLabel) html += `<p style="color:var(--muted-2);font-size:12px;margin:0 0 16px;">${multiP ? "各周期覆盖区间可能不同。" : ""}★ 标注样本内领先值（${escapeText(periodLabel)}）。</p>`;
    return html;
}

function renderCompare(results, periods) {
    const ok = results.filter(r => r.result.success);
    const wrap = document.getElementById('compare-wrap');
    _mtxs = {};
    if (!ok.length) { wrap.innerHTML = ''; return; }
    const pKeys = periods.length > 1 ? periods : [...new Set(ok.map(r => r.p || '1d'))];
    const multip = pKeys.length > 1;
    const pLabel = pKeys.map(k => PERIOD_LABELS[k] || k).join(' / ');
    const stockCodes = [...new Set(ok.map(r => r.st.code))];
    let html = '';
    const strats = [];
    ok.forEach(r => {
        const k = `${r.name}|${r.variant || ''}`;
        if (!strats.some(s => s.key === k)) strats.push({ key: k, display: r.display });
    });
    const buildMtx = (sub, id) => {
        const byStock = {};
        const sts = {};
        const codes = [...new Set(sub.map(r => r.st.code))];
        codes.forEach(c => { byStock[c] = {}; sts[c] = sub.find(r => r.st.code === c).st; });
        sub.forEach(r => {
            byStock[r.st.code][strats.findIndex(s => s.key === `${r.name}|${r.variant || ''}`)] = r;
        });
        _mtxs[id] = { strats, byStock, sts, orig: codes.slice(), col: -1, dir: 0 };
        return `<div class="mtx-wrap" id="${id}"></div>`;
    };
    if (multip) {
        // 周期对比摘要：每个周期的样本内领先组合与平均收益
        const rows = pKeys.map(k => {
            const sub = ok.filter(r => (r.p || '1d') === k);
            if (!sub.length) return '';
            const best = sub.reduce((a, b) => Number(b.result.total_return) > Number(a.result.total_return) ? b : a);
            const avg = sub.reduce((s, r) => s + (Number(r.result.total_return) || 0), 0) / sub.length;
            return `<tr><td>${PERIOD_LABELS[k] || k}</td><td>${escapeText(best.st.name)} × ${escapeText(best.display)}<span class="eng-tag ${best.engine}">${best.engine === 'backtrader' ? 'BT' : best.engine}</span></td><td class="${Number(best.result.total_return) >= 0 ? 'pos' : 'neg'}">${best.result.total_return >= 0 ? '+' : ''}${best.result.total_return}%</td><td>${avg >= 0 ? '+' : ''}${avg.toFixed(2)}%</td></tr>`;
        }).join('');
        const bestP = pKeys.map(k => {
            const sub = ok.filter(r => (r.p || '1d') === k);
            return sub.length ? Math.max(...sub.map(r => Number(r.result.total_return))) : -Infinity;
        });
        const champIdx = bestP.indexOf(Math.max(...bestP));
        html += `<div class="cmp-stock-title">周期对比摘要（★ = 样本内领先周期：${PERIOD_LABELS[pKeys[champIdx]] || ''}）</div>
            <div class="cmp-wrap"><table class="cmp-table"><thead><tr><th>周期</th><th>样本内领先组合</th><th>样本内领先收益</th><th>平均收益</th></tr></thead><tbody>${rows}</tbody></table></div>`;
    }
    if (stockCodes.length > 1) {
        if (!multip) {
            html += `<div class="cmp-stock-title">交叉对比 · 总收益率（股票 × 策略，★ = 全场样本内领先，<span style="color:var(--muted-2);">点列头可按该策略排序</span>）</div>` + buildMtx(ok, 'mtx-wrap');
            const heavy = ok.length > 24;
            if (!heavy) {
                stockCodes.forEach(c => {
                    const st = _mtxs['mtx-wrap'].sts[c];
                    const sub = ok.filter(r => r.st.code === c);
                    if (sub.length > 1) html += `<div class="cmp-stock-title">${escapeText(st.name)} (${escapeText(c)})</div>` + cmpTableHtml(sub, pLabel);
                });
            } else {
                html += `<div class="cmp-stock-title" style="color:var(--muted-2);font-weight:400;">共 ${ok.length} 个组合，已省略每股明细对比表 — 可点击矩阵列头按该策略收益率排序，快速定位样本内领先股票/策略</div>`;
            }
        } else {
            // 多周期：每个周期一张矩阵（同结构可横向对照），明细表省略
            pKeys.forEach((k, pi) => {
                const sub = ok.filter(r => (r.p || '1d') === k);
                if (!sub.length) { html += `<div class="cmp-stock-title">${PERIOD_LABELS[k] || k}：无成功组合</div>`; return; }
                html += `<div class="cmp-stock-title">交叉对比 · 总收益率（${PERIOD_LABELS[k] || k}，★ = 该周期样本内领先，<span style="color:var(--muted-2);">点列头可按该策略排序</span>）</div>` + buildMtx(sub, `mtx-${pi}`);
            });
            html += `<div class="cmp-stock-title" style="color:var(--muted-2);font-weight:400;">多周期模式已省略每股明细对比表 — 各周期矩阵列结构一致，上下对照即可看出同一股票/策略在不同周期下的差异</div>`;
        }
    } else if (ok.length > 1 && !multip) {
        html = cmpTableHtml(ok, pLabel);
    } else if (ok.length > 1 && multip) {
        // 单股票多周期：一张 策略×周期 对比表（保留上方周期摘要）
        html += cmpTableHtml(ok, pLabel);
    }
    wrap.innerHTML = html;
    Object.keys(_mtxs).forEach(id => renderMtx(id));
}

// ===== 交叉矩阵：多实例状态 + 列排序（单周期 id='mtx-wrap'，多周期 id='mtx-0'/'mtx-1'…）=====
let _mtxs = {};
function mtxSortCol(i, id) {
    const m = _mtxs[id];
    if (!m) return;
    if (m.col !== i) { m.col = i; m.dir = 1; }
    else if (m.dir === 1) { m.dir = -1; }
    else { m.col = -1; m.dir = 0; }
    renderMtx(id);
    document.getElementById(id).querySelectorAll('.mtx-sort')[i]?.focus({preventScroll:true});
}
function renderMtx(id) {
    const el = document.getElementById(id);
    const M = _mtxs[id];
    if (!el || !M) return;
    const { strats, byStock, sts } = M;
    let rows = M.orig.slice();
    if (M.col >= 0 && M.dir) {
        rows.sort((a, b) => {
            const ra = byStock[a][M.col], rb = byStock[b][M.col];
            const va = ra && ra.result.success ? Number(ra.result.total_return) : null;
            const vb = rb && rb.result.success ? Number(rb.result.total_return) : null;
            if (va === null && vb === null) return 0;
            if (va === null) return 1;
            if (vb === null) return -1;
            return M.dir === 1 ? vb - va : va - vb;
        });
    }
    let globalBest = -Infinity, gbKey = '';
    rows.forEach(c => strats.forEach((s, si) => {
        const r = byStock[c][si];
        if (!r || !r.result.success) return;
        const v = Number(r.result.total_return);
        if (v > globalBest) { globalBest = v; gbKey = `${c}|${si}`; }
    }));
    const arrow = i => M.col === i ? (M.dir === 1 ? ' ↓' : M.dir === -1 ? ' ↑' : '') : '';
    el.innerHTML = `<table class="mtx-table" aria-label="股票与策略的总收益率比较"><thead><tr><th>股票 \\ 策略</th>${strats.map((s, i) =>
        `<th scope="col" class="sortable${M.col === i ? ' on' : ''}"${M.col === i ? ` aria-sort="${M.dir === 1 ? 'descending' : 'ascending'}"` : ''}>
            <button type="button" class="mtx-sort" onclick="mtxSortCol(${i},'${id}')" aria-label="按${escapeText(s.display)}收益率排序">${escapeText(s.display)}${arrow(i) || ' ↕'}</button></th>`).join('')}</tr></thead><tbody>` +
        rows.map(c => {
            const st = sts[c];
            let tr = `<tr><th scope="row" class="rowh">${escapeText(st.name)}<small style="color:var(--muted-2);font-weight:400;"> ${escapeText(c)}</small></th>`;
            tr += strats.map((s, si) => {
                const r = byStock[c][si];
                if (!r || !r.result.success) return '<td style="color:var(--line-strong);">—</td>';
                const v = Number(r.result.total_return) || 0;
                const best = `${c}|${si}` === gbKey;
                return `<td class="${v >= 0 ? 'pos' : 'neg'}${best ? ' best' : ''}">${v >= 0 ? '+' : ''}${v}%${best ? ' ★' : ''}</td>`;
            }).join('');
            return tr + '</tr>';
        }).join('') + '</tbody></table>';
}

// ===== 回测可视化：K线+买卖点+资金曲线 =====
let btChart = null;
let btChartResults = [];

function buildBtChartOption(ch) {
    const T = JTTheme.colors();
    const RED = T.red, GREEN = T.green;   // A股语义：红涨绿跌（跟随主题 token）
    let lo = Infinity, hi = -Infinity;
    ch.ohlc.forEach(o => { if (o[2] < lo) lo = o[2]; if (o[3] > hi) hi = o[3]; });
    const pad = Math.max((hi - lo) * 0.035, 0.01);
    const eq0 = ch.equity[0] || 1;
    ch.eq0 = eq0;   // 供 y 轴 formatter 闭包引用
    // 资金轴精度自适应：收益波动极小的策略（±0.01%）也要能看出刻度差异
    const eqSpan = (Math.max(...ch.equity) - Math.min(...ch.equity)) / eq0 * 100;
    ch.eqDec = eqSpan >= 20 ? 0 : eqSpan >= 2 ? 1 : eqSpan >= 0.2 ? 2 : 3;
    const sigByDate = {};
    ch.signals.forEach(s => { (sigByDate[s.dt] = sigByDate[s.dt] || []).push(s); });
    const idxByDate = {};
    ch.dates.forEach((d, i) => { idxByDate[d] = i; });
    const buys = ch.signals.filter(s => s.type === 'buy').map(s => {
        const i = idxByDate[s.dt]; const low = i != null ? ch.ohlc[i][2] : s.price;
        return { value: [s.dt, low - pad], price: s.price };
    });
    const sells = ch.signals.filter(s => s.type !== 'buy').map(s => {
        const i = idxByDate[s.dt]; const high = i != null ? ch.ohlc[i][3] : s.price;
        const point = { value: [s.dt, high + pad], price: s.price };
        if (s.settlement) Object.assign(point, { symbol: 'diamond', itemStyle: { color: T.muted } });
        return point;
    });
    return {
        animation: false,
        axisPointer: { link: [{ xAxisIndex: 'all' }] },
        tooltip: {
            trigger: 'axis', confine: true, axisPointer: { type: 'cross' }, backgroundColor: T.dark ? T.panel2 : 'rgba(255,255,255,0.96)', borderColor: T.line, textStyle: { color: T.text },
            formatter: (params) => {
                const di = params[0].dataIndex;
                const dt = ch.dates[di];
                let html = `<b>${dt}</b>`;
                const o = ch.ohlc[di];
                if (o) html += `<br/>开 ${o[0]}　收 ${o[1]}<br/>低 ${o[2]}　高 ${o[3]}`;
                const eq = ch.equity[di];
                if (eq != null) html += `<br/>账户：¥${Number(eq).toLocaleString()}`;
                (sigByDate[dt] || []).forEach(s => {
                    const buy = s.type === 'buy';
                    const action = s.settlement ? '◆ 期末结算' : buy ? '▲ 买入' : '▼ 卖出';
                    html += `<br/><span style="color:${s.settlement ? T.muted : buy ? RED : GREEN};font-weight:700">${action} @ ${s.price}</span>`;
                });
                return html;
            }
        },
        grid: [
            { left: 56, right: 14, top: 30, height: '50%' },
            { left: 56, right: 14, top: '66%', height: '17%' },
        ],
        xAxis: [
            { type: 'category', data: ch.dates, gridIndex: 0, boundaryGap: true, axisLine: { lineStyle: { color: T.lineStrong } }, axisTick: { show: false }, axisLabel: { show: false }, splitLine: { show: false } },
            { type: 'category', data: ch.dates, gridIndex: 1, axisLine: { lineStyle: { color: T.lineStrong } }, axisTick: { show: false }, axisLabel: { fontSize: 10, color: T.axis }, splitLine: { show: false } },
        ],
        yAxis: [
            { scale: true, gridIndex: 0, splitLine: { lineStyle: { color: T.grid } }, axisLabel: { fontSize: 10, color: T.axis } },
            { scale: true, gridIndex: 1, splitLine: { show: false }, axisLabel: { fontSize: 10, color: T.axis, formatter: (v) => { const p = (v / ch.eq0 - 1) * 100; return (p >= 0 ? '+' : '') + p.toFixed(ch.eqDec) + '%'; } } },
        ],
        dataZoom: [
            { type: 'inside', xAxisIndex: [0, 1], start: 0, end: 100 },
            { type: 'slider', xAxisIndex: [0, 1], height: 16, bottom: 2, borderColor: 'transparent', fillerColor: T.dark ? 'rgba(139,157,255,0.18)' : 'rgba(102,126,234,0.10)', handleStyle: { color: T.accent }, textStyle: { fontSize: 9, color: T.axis } },
        ],
        series: [
            {
                name: 'K线', type: 'candlestick', data: ch.ohlc,
                itemStyle: { color: RED, color0: GREEN, borderColor: RED, borderColor0: GREEN },
            },
            {
                name: '买入', type: 'scatter', data: buys, symbol: 'triangle', symbolSize: 12,
                itemStyle: { color: RED }, z: 10,
            },
            {
                name: '卖出', type: 'scatter', data: sells, symbol: 'triangle', symbolRotate: 180, symbolSize: 12,
                itemStyle: { color: GREEN }, z: 10,
            },
            {
                name: '账户资金', type: 'line', xAxisIndex: 1, yAxisIndex: 1,
                data: ch.equity, showSymbol: false,
                lineStyle: { width: 1.6, color: T.blue },
                areaStyle: { opacity: 0.07, color: T.blue },
            },
        ],
    };
}

let drawnChart = null;
async function renderBtCharts(results) {
    btChartResults = (results || []).filter(r => r.result && r.result.success
        && r.result.chart && r.result.chart.dates && r.result.chart.dates.length);
    if (btChartResults.length > 24) {
        // 组合过多时仅保留收益率前 24 的图表 tab，避免标签爆炸
        btChartResults.sort((a, b) => Number(b.result.total_return) - Number(a.result.total_return));
        btChartResults = btChartResults.slice(0, 24);
    }
    const tabs = document.getElementById('bt-chart-tabs');
    const wrap = document.getElementById('bt-chart-wrap');
    const status = document.getElementById('bt-chart-status');
    const current = btChartResults;
    status.hidden = true;
    if (!current.length) {
        tabs.innerHTML = '';
        wrap.style.display = 'none';
        btChart?.dispose();
        btChart = drawnChart = null;
        return;
    }
    if (!window.echarts) {
        tabs.innerHTML = '';
        wrap.style.display = 'none';
        status.textContent = '正在加载图表…';
        status.hidden = false;
        try {
            await JTCharts.load('echarts');
        } catch (_) {
            if (current !== btChartResults) return;
            status.textContent = '图表加载失败，回测数据仍可查看。';
            const retry = document.createElement('button');
            retry.textContent = '重试图表';
            retry.onclick = () => renderBtCharts(current);
            status.appendChild(retry);
            return;
        }
        if (current !== btChartResults) return;
        status.hidden = true;
    }
    const multiStock = new Set(current.map(x => x.st.code)).size > 1;
    const multiP = new Set(current.map(x => x.p || '1d')).size > 1;
    tabs.innerHTML = current.map((r, i) => {
        const label = `${multiStock ? r.st.name + '·' : ''}${r.display}${multiP ? '·' + (PERIOD_LABELS[r.p] || '') : ''}`;
        return `<button type="button" class="bct-tab${i === 0 ? ' on' : ''}" onclick="switchBtChart(${i})">${escapeText(label)}</button>`;
    }).join('');
    wrap.style.display = 'block';
    if (!btChart) btChart = echarts.init(document.getElementById('bt-chart-box'));
    else btChart.resize();
    switchBtChart(0);
}

function switchBtChart(i) {
    if (!btChart || !btChartResults[i]) return;
    document.querySelectorAll('#bt-chart-tabs .bct-tab').forEach((el, j) => {
        el.classList.toggle('on', j === i);
        el.setAttribute('aria-pressed', String(j === i));
    });
    const {result, display, st, p} = btChartResults[i];
    const chart = result.chart;
    document.getElementById('bt-chart-summary').textContent =
        `${st.name} · ${display} · ${PERIOD_LABELS[p]} · ${chart.dates[0]} 至 ${chart.dates.at(-1)} · 总收益 ${result.total_return}% · 最大回撤 ${result.max_drawdown}% · ${result.total_trades ?? '—'} 笔交易`;
    if (drawnChart === chart) return;
    btChart.setOption(buildBtChartOption(chart), true);
    drawnChart = chart;
}

let resizeScheduled = false;
window.addEventListener('resize', () => {
    if (!btChart || resizeScheduled) return;
    resizeScheduled = true;
    requestAnimationFrame(() => {
        resizeScheduled = false;
        if (btChart && document.getElementById('bt-chart-box').clientWidth) btChart.resize();
    });
});
if (window.JTTheme) JTTheme.onTheme(() => {
    if (btChart && drawnChart) btChart.setOption(buildBtChartOption(drawnChart), true);
});

// 显示结果
function displayResults(results, periods) {
    periods = Array.isArray(periods) ? periods : [periods || '1d'];
    // 回测周期（个别引擎未返回时隐藏）
    const first = (results.find(r => r.result.success) || results[0]).result;
    const periodEl = document.getElementById('period-info');
    if (first.start_date && first.end_date) {
        const label = periods.length > 1 ? `多周期：${periods.map(k => PERIOD_LABELS[k] || k).join(' / ')}` : (PERIOD_LABELS[periods[0]] || '');
        const multi = results.length > 1 ? ` · ${results.length} 个组合对比` : '';
        periodEl.textContent =
            `${label} · ${results.length > 1 ? "首个成功组合区间" : "回测区间"} ${first.start_date} ~ ${first.end_date} · ${first.total_days} 根K线${multi}`;
        periodEl.style.display = 'block';
    } else {
        periodEl.style.display = 'none';
    }

    const validation = document.getElementById('validation-info');
    validation.textContent = first.success
        ? `${results.length > 1 ? "首个成功组合" : "样本"} · ${first.total_days || '—'} 根 K 线，${first.total_trades || 0} 笔交易${first.sample_signals == null ? '' : `，${first.sample_signals} 个买入信号`} · 费用：${first.fee_model || `请求单边费率 ${first.commission_rate == null ? '—' : first.commission_rate}`} · 样本外：${first.validation_note || '未提供验证结果'}`
        : '';
    renderCompare(results, periods);

    // 单策略时保留原 KPI 卡片；多组合时每个组合一张小卡组（标题带股票名/周期）
    const container = document.getElementById('results-grid');
    const multiStock = new Set(results.filter(r => r.result.success).map(r => r.st.code)).size > 1;
    const mpRes = new Set(results.filter(r => r.result.success).map(r => r.p || '1d')).size > 1;
    let okAll = results.filter(r => r.result.success);
    const capNote = okAll.length > 24;
    if (capNote) okAll = okAll.sort((a, b) => Number(b.result.total_return) - Number(a.result.total_return)).slice(0, 12);
    container.innerHTML = (capNote ? `<div style="width:100%;font-weight:700;font-size:14px;color:var(--text-soft);margin-bottom:4px;">明细卡片仅显示总收益率前 12 的组合（共 ${results.filter(r => r.result.success).length} 个成功组合，完整对比见上方矩阵）</div>` : '') + okAll.map(r => {
        const result = r.result;
        const percent = v => v == null ? '—' : `${v > 0 ? '+' : ''}${v}%`;
        const direction = v => v == null ? '' : (v >= 0 ? 'positive' : 'negative');
        const metrics = [
            { label: '初始资金', value: `¥${result.initial_cash.toLocaleString()}` },
            { label: '最终价值', value: `¥${result.final_value.toLocaleString()}` },
            { label: '总收益率', value: percent(result.total_return), className: direction(result.total_return) },
            { label: '年化收益', value: percent(result.annual_return), className: direction(result.annual_return) },
            { label: '夏普比率', value: result.sharpe_ratio == null ? '—' : result.sharpe_ratio },
            { label: '最大回撤', value: result.max_drawdown == null ? '—' : `${result.max_drawdown}%`, className: 'negative' },
            { label: '交易次数', value: result.total_trades ?? '—' },
            { label: '买入持有基准', value: percent(result.benchmark_return), className: direction(result.benchmark_return) },
            { label: '单边手续费率', value: result.commission_rate == null ? '—' : `${(Number(result.commission_rate) * 100).toFixed(4)}%` },
            { label: '样本外结果', value: result.out_of_sample == null ? '未执行' : result.out_of_sample },
            { label: '胜率', value: result.win_rate == null ? '—' : `${result.win_rate}%` },
        ];
        const head = results.length > 1
            ? `<div style="width:100%;font-weight:700;font-size:14px;color:var(--text-soft);margin-bottom:4px;">${multiStock ? escapeText(r.st.name) + ' · ' : ''}${escapeText(r.display)}${mpRes ? ' · ' + (PERIOD_LABELS[r.p] || '') : ''}</div>` : '';
        return head + metrics.map(m => `
        <div class="metric-card">
            <div class="label">${m.label}</div>
            <div class="value ${m.className || ''}">${escapeText(m.value)}</div>
        </div>
    `).join('');
    }).join('');

    document.getElementById('results-section').classList.add('show');
    // 图表必须在结果区可见后渲染，否则容器宽度为0导致 canvas 回退到 100px
    renderBtCharts(results);
}

// 显示错误
function showError(message) {
    const errorDiv = document.getElementById('error-message');
    document.getElementById('error-text').textContent = message;
    errorDiv.style.display = 'flex';
    scrollToEl('error-message');   // 常驻直到手动关闭或下次操作，不再5秒自动消失
}
document.getElementById('error-close').addEventListener('click', () => {
    document.getElementById('error-message').style.display = 'none';
});

// ===== 走势量化分类 =====
const STRAT_NAME_MAP = {
    'ma': '均线交叉', 'macd': 'MACD策略', 'boll': '布林带均值回归',
    'boll_band': '布林带下买上卖',
    'boll_macd': '布林+MACD', 'ma_macd': '均线+MACD共振',
    'rsi_boll': 'RSI+布林', 'macd_vol': 'MACD+放量',
    'kdj': 'KDJ金叉死叉', 'kdj_macd': 'KDJ+MACD共振',
};

let classification;
async function classifyRegime() {
    classification?.abort();
    const controller = classification = new AbortController();
    const code = selStocks.at(-1)?.code;
    const period = document.getElementById('period-select').value;
    const group = document.getElementById('regime-group');
    const card = document.getElementById('regime-card');
    if (!code) { group.style.display = 'none'; return; }

    group.style.display = 'block';
    document.getElementById('regime-title').textContent = `走势分类 · ${selStocks.at(-1).name} ${code} · ${PERIOD_LABELS[period]}`;
    card.innerHTML = '<small style="color:var(--muted)">正在分析...</small>';
    try {
        const resp = await fetch(`/api/backtest/classify`, {
            signal: controller.signal,
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code, period })
        });
        const info = await resp.json();
        if (controller.signal.aborted) return;
        if (!resp.ok) throw new Error(info.detail || '分析失败');
        renderRegime(info);
    } catch (e) {
        if (controller.signal.aborted) return;
        card.innerHTML = `<small style="color:var(--red)">分类失败，${escapeText(e.message)}</small> <button type="button" class="mini-link-btn">重试分类</button>`;
        card.querySelector('button').onclick = classifyRegime;
    }
}

function renderRegime(info) {
    const card = document.getElementById('regime-card');
    if (info.regime === 'unknown') {
        card.innerHTML = `<small style="color:var(--muted)">${escapeText(info.note || info.reason)}</small>`;
        return;
    }
    const chips = info.strategies.map(name => {
        const label = STRAT_NAME_MAP[name] || name;
        return `<button type="button" class="regime-chip" data-strategy="${name}">${label}</button>`;
    }).join('');
    card.innerHTML = `
        <span class="regime-badge ${info.regime}">${info.label}</span>
        <div class="regime-metrics">
            <span>轨外运行比例 <b>${(info.outside_ratio * 100).toFixed(0)}%</b></span>
            <span>带宽百分位 <b>${(info.bandwidth_pct * 100).toFixed(0)}%</b></span>
            <span>布林带带宽 <b>${(info.bandwidth * 100).toFixed(1)}%</b></span>
            <span>均线多头排列 <b>${info.bullish_align ? '是' : '否'}</b></span>
            <span>偏离MA20 <b>${info.ma_dev_pct >= 0 ? '+' : ''}${info.ma_dev_pct}%</b></span>
        </div>
        <p class="regime-note">${escapeText(info.note)}</p>
        <div class="regime-chips">${chips}</div>
    `;
    // 点击推荐策略 chip -> 加入多选（已选则不取消，滚动定位）
    card.querySelectorAll('.regime-chip').forEach(chip => {
        chip.addEventListener('click', () => {
            const target = document.querySelector(`.strategy-card[data-name="${chip.dataset.strategy}"]`);
            if (target) {
                if (target.classList.contains('hidden-by-cat')) applyCatFilter('all');
                if (!picked.has(chip.dataset.strategy)) toggleCard(target, true);
                target.querySelector('.sc-toggle').focus({ preventScroll: true });
                target.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'center' });
            } else {
                showError('策略列表还没加载完，稍后再点');
            }
        });
    });
}

// ===== 参数扫描（MA均线策略 fast×slow 网格） =====
const sweepState = { scope: 'held', polling: false, timer: null, seq:0 };
const sweepStatus = document.getElementById('sweep-status');
const sweepBody = document.getElementById('sweep-body');

function sweepUrl(scope, refresh) {
    let u = `/api/backtest/sweep?scope=${scope}`;
    if (refresh) u += '&refresh=1';
    return u;
}
function setSweepStatus(text, isErr) {
    sweepStatus.textContent = text;
    sweepStatus.classList.toggle('err', !!isErr);
}
function stopSweepPoll() {
    sweepState.seq++;
    sweepState.polling = false;
    if (sweepState.timer) { clearTimeout(sweepState.timer); sweepState.timer = null; }
}
async function startSweep(refresh) {
    stopSweepPoll();
    const {scope, seq} = sweepState;
    const btn = document.getElementById('sweep-run');
    btn.disabled = true;
    sweepBody.style.display = 'none';
    setSweepStatus('提交扫描任务…');
    try {
        const resp = await fetch(sweepUrl(scope, refresh));
        const j = await resp.json();
        if (seq !== sweepState.seq) return;
        if (!resp.ok) throw new Error(j.detail || '提交失败');
        if (j.status === 'ready') { renderSweep(j); btn.disabled = false; return; }
        if (j.status === 'error') throw new Error(j.error || '扫描失败');
        sweepState.polling = true;
        setSweepStatus('扫描中（后台跑，可离开本页）…');
        pollSweep(scope, seq);
    } catch (e) {
        if (seq !== sweepState.seq) return;
        setSweepStatus('扫描失败：' + e.message, true);
        btn.disabled = false;
    }
}
function pollSweep(scope, seq, failures = 0) {
    if (!sweepState.polling || seq !== sweepState.seq) return;
    sweepState.timer = setTimeout(async () => {
        try {
            const resp = await fetch(sweepUrl(scope, false));
            const j = await resp.json();
            if (seq !== sweepState.seq) return;
            if (!resp.ok) throw new Error(j.detail || '查询失败');
            if (j.status === 'ready') {
                stopSweepPoll();
                renderSweep(j);
                document.getElementById('sweep-run').disabled = false;
            } else if (j.status === 'error') {
                stopSweepPoll();
                setSweepStatus('扫描失败：' + (j.error || ''), true);
                document.getElementById('sweep-run').disabled = false;
            } else {
                const el = j.startedAt ? `（${j.startedAt} 开始）` : '';
                setSweepStatus(`扫描中${el}…`);
                pollSweep(scope, seq);
            }
        } catch (e) {
            if (seq !== sweepState.seq) return;
            if (failures < 2) {
                setSweepStatus('暂时无法读取进度，稍后自动重试…');
                pollSweep(scope, seq, failures + 1);
            } else {
                stopSweepPoll();
                setSweepStatus('进度加载失败，可重新读取。', true);
                const btn = document.getElementById('sweep-run');
                btn.disabled = false;
                btn.dataset.refresh = '0';
                btn.textContent = '重新读取';
            }
        }
    }, 3000);
}
function heatColor(ret, maxAbs) {
    // 红赚绿亏（A股语义），按幅度插值背景
    const t = Math.min(1, Math.abs(ret) / (maxAbs || 1));
    const a = 0.06 + t * 0.3;
    return ret >= 0 ? `rgba(217,45,32,${a.toFixed(3)})` : `rgba(11,143,98,${a.toFixed(3)})`;
}
function renderSweep(j) {
    const btn = document.getElementById('sweep-run');
    btn.textContent = '重新扫描';
    btn.dataset.refresh = '1';
    sweepBody.style.display = 'block';
    setSweepStatus(`完成 · ${j.stock_count} 只 · 耗时 ${j.elapsed_sec}s · ${j.asOf}`);
    const bg = j.best_global, cg = j.current_global;
    const scopeName = { held: '持仓', pool: '持仓+股票池', market: '成交额前 300' }[j.scope] || j.scope;
    const fmtRet = v => `<span class="${v >= 0 ? 'pos' : 'neg'}">${v >= 0 ? '+' : ''}${v}%</span>`;
    let summary = `<div class="sweep-chip"><b>${j.stock_count}</b> 只 · ${scopeName}</div>`;
    if (bg) summary += `<div class="sweep-chip best">综合样本内领先 <b>MA${bg.fast}×${bg.slow}</b><br>均收益 ${fmtRet(bg.avg_return)} · 回撤 ${bg.avg_dd}% · 胜率 ${bg.avg_win}%</div>`;
    if (cg) summary += `<div class="sweep-chip">当前 MA5×20<br>均收益 ${fmtRet(cg.avg_return)} · 回撤 ${cg.avg_dd}% · 胜率 ${cg.avg_win}%</div>`;
    if (bg && cg) {
        const delta = (bg.avg_return - cg.avg_return).toFixed(1);
        summary += `<div class="sweep-chip">样本内领先 vs 当前<br>收益差 <span class="${delta >= 0 ? 'pos' : 'neg'}">${delta >= 0 ? '+' : ''}${delta} 个百分点</span></div>`;
    }
    if (j.skipped && j.skipped.length) summary += `<div class="sweep-chip">跳过 ${j.skipped.length} 只（数据不足）</div>`;
    document.getElementById('sweep-summary').innerHTML = summary;

    // 热力矩阵：行=fast，列=slow
    const fasts = j.grid.fast, slows = j.grid.slow;
    const cellMap = {};
    let maxAbs = 1;
    (j.matrix || []).forEach(c => { cellMap[`${c.fast}/${c.slow}`] = c; maxAbs = Math.max(maxAbs, Math.abs(c.avg_return)); });
    let html = '<tr><th>快\\慢</th>' + slows.map(s => `<th>MA${s}</th>`).join('') + '</tr>';
    fasts.forEach(f => {
        html += `<tr><th>MA${f}</th>`;
        slows.forEach(s => {
            const c = cellMap[`${f}/${s}`];
            if (!c || f >= s) { html += '<td style="color:var(--line-strong)">—</td>'; return; }
            const isBest = bg && c.fast === bg.fast && c.slow === bg.slow;
            const isCur = f === 5 && s === 20;
            const cls = (isBest ? ' star' : '') + (isCur ? ' cur' : '');
            html += `<td class="${cls.trim()}" style="background:${heatColor(c.avg_return, maxAbs)}" title="MA${f}×${s}：均收益${c.avg_return}% 回撤${c.avg_dd}% 胜率${c.avg_win}% 盈利占比${c.pos_ratio}% 评分${c.score}">
                <span class="hv" style="color:${c.avg_return >= 0 ? 'var(--red)' : 'var(--green)'}">${isBest ? '★' : ''}${c.avg_return >= 0 ? '+' : ''}${c.avg_return}</span>
                <span class="hs">撤${c.avg_dd} · 胜${c.avg_win}</span></td>`;
        });
        html += '</tr>';
    });
    document.getElementById('sweep-heat').innerHTML = html;

    // 个股样本内领先分布
    const dist = j.best_distribution || {};
    document.getElementById('sweep-dist').innerHTML = '<span style="color:var(--muted-2);font-weight:600">个股样本内领先分布：</span>' +
        Object.entries(dist).map(([k, n]) => `<span class="sd-tag">MA${k.replace('/', '×')} <b>${n}只</b></span>`).join('');

    // 个股明细
    const stocks = j.stocks || [];
    document.getElementById('sweep-detail-count').textContent = `（${stocks.length} 只）`;
    let st = '<tr><th>股票</th><th>样本内领先参数</th><th>收益%</th><th>回撤%</th><th>胜率%</th><th>笔数</th><th>当前5/20收益%</th><th>提升</th></tr>';
    stocks.forEach(s => {
        const b = s.best, cur = s.current;
        const imp = cur ? (b.return - cur.return) : null;
        const impTag = imp == null ? '' : (imp > 0.5 ? `<span class="imp up">+${imp.toFixed(1)} 个百分点</span>` : `<span class="imp same">≈当前</span>`);
        st += `<tr><td>${escapeText(s.name)}<small style="color:var(--muted)"> ${escapeText(s.code)}</small></td>
            <td><b>MA${b.fast}×${b.slow}</b></td>
            <td class="${b.return >= 0 ? 'pos' : 'neg'}">${b.return >= 0 ? '+' : ''}${b.return}</td>
            <td>${b.dd}</td><td>${b.win}</td><td>${b.trades}</td>
            <td class="${cur && cur.return >= 0 ? 'pos' : 'neg'}">${cur ? (cur.return >= 0 ? '+' : '') + cur.return : '—'}</td>
            <td>${impTag}</td></tr>`;
    });
    document.getElementById('sweep-stocks').innerHTML = st;
    document.getElementById('sweep-note').textContent = j.note || '';
}
document.querySelectorAll('.sweep-scope').forEach(btn => {
    btn.addEventListener('click', () => {
        if (sweepState.scope === btn.dataset.scope) return;
        document.querySelectorAll('.sweep-scope').forEach(b => {
            b.classList.toggle('on', b === btn);
            b.setAttribute('aria-pressed', String(b === btn));
        });
        sweepState.scope = btn.dataset.scope;
        stopSweepPoll();
        document.getElementById('sweep-run').disabled = false;
        sweepBody.style.display = 'none';
        resetSweepButton();
    });
});
// 读取无缓存的范围也会触发长耗时计算，只在明确点击后提交。
function resetSweepButton() {
    const btn = document.getElementById('sweep-run');
    btn.textContent = '开始扫描';
    btn.dataset.refresh = '0';
    setSweepStatus('优先读取当日结果，无缓存时启动后台计算。');
}
document.getElementById('sweep-run').addEventListener('click', e => startSweep(e.currentTarget.dataset.refresh === '1'));
resetSweepButton();

// 初始化
document.getElementById('run-backtest').addEventListener('click', runBacktest);
document.getElementById('run-all').addEventListener('click', runAllBacktest);
document.getElementById('period-select').addEventListener('change', classifyRegime);
if (fromSignal) {
    if (!selStocks.some(s => s.code === signalEntry.code)) {
        selStocks.push({code:signalEntry.code, name:POOL_MAP[signalEntry.code]?.name || signalEntry.name || signalEntry.code, custom:!POOL_MAP[signalEntry.code]});
        renderStockChips();
        syncPoolChips();
    }
    document.getElementById('period-select').value = '1d';
    document.getElementById('multi-period').checked = false;
    const source = document.getElementById('signal-source');
    source.textContent = `来自信号：${signalEntry.name || signalEntry.code}（${signalEntry.code}）· 信号日期 ${signalEntry.date || '—'}。已预选同标的、同规则与日线周期，请核对参数后手动开始回测；信号日期仅用于定位，不代表自动限定回测区间。`;
    source.style.display = 'block';
}
if (selStocks.length) classifyRegime();
loadStrategies();
