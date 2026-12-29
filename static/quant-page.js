// ---------- Tab 切换：保留进入日 K / 回测前的浏览位置 ----------
const QUANT_VIEW_KEY = 'jungle-quant-view-v1';
let signalStrategy = 'breakout';
let quantView = {};
try { quantView = JSON.parse(localStorage.getItem(QUANT_VIEW_KEY) || '{}') || {}; } catch (e) {}
const overviewEl = id => document.getElementById('overview-' + id);
const overviewOptions = ['scope', 'strategy', 'mode'];
function overviewSelection() {
    return Object.fromEntries(overviewOptions.map(key => [key, overviewEl(key).value]));
}
function saveQuantView() {
    const tab = document.querySelector('#tab-row .tab-btn.active');
    const scan = document.querySelector('#scan-subtabs .sub-tab-btn.on');
    try { localStorage.setItem(QUANT_VIEW_KEY, JSON.stringify({
        tab: tab ? tab.dataset.tab : 'signals',
        scan: scan ? scan.dataset.scan : 'overview',
        overview: overviewSelection(),
        strategy: document.getElementById('signal-strategy').value || quantView.strategy || signalStrategy,
    })); } catch (e) {}
}
document.getElementById('tab-row').addEventListener('click', (e) => {
    const btn = e.target.closest('.tab-btn');
    if (!btn) return;
    document.querySelectorAll('.tab-btn').forEach(b => {
        b.classList.remove('active');
        b.setAttribute('aria-selected', 'false');
    });
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    btn.setAttribute('aria-selected', 'true');
    document.getElementById('panel-' + btn.dataset.tab).classList.add('active');
    if (!restoringView) loadActivePanel();
    if (!restoringView) saveQuantView();
    scheduleScrollHints();
});

// ---------- 综合扫描与单项扫描 ----------
document.getElementById('scan-subtabs').addEventListener('click', (e) => {
    const btn = e.target.closest('.sub-tab-btn');
    if (!btn) return;
    document.querySelectorAll('#scan-subtabs .sub-tab-btn').forEach(b => {
        b.classList.toggle('on', b === btn);
        b.setAttribute('aria-selected', b === btn ? 'true' : 'false');
    });
    document.querySelectorAll('.scan-section').forEach(s => { s.hidden = s.dataset.scanSec !== btn.dataset.scan; });
    if (!restoringView) loadActivePanel();
    if (!restoringView) saveQuantView();
    scheduleScrollHints();
});
function restoreQuantView() {
    const tab = [...document.querySelectorAll('#tab-row .tab-btn')]
        .find(b => b.dataset.tab === quantView.tab);
    if (tab && !tab.classList.contains('active')) tab.click();
    // 旧版没有综合页，首次升级默认展示综合页并沿用原信号策略。
    setOverviewSelection(quantView.overview || {strategy: quantView.strategy});
    if (!quantView.overview) return;
    const scan = [...document.querySelectorAll('#scan-subtabs .sub-tab-btn')]
        .find(b => b.dataset.scan === quantView.scan);
    if (scan && !scan.classList.contains('on')) scan.click();
}

// 图表组件和行情同时请求。组件加载失败时单独重试，保留已展示的表格和扫描结果。
function bindChartLoader(engine, retryId, ready) {
    const retry = document.getElementById(retryId);
    let started = false;
    async function load() {
        if (started) return;
        started = true;
        retry.hidden = true;
        try {
            await window.JTCharts.load(engine);
        } catch (_) {
            started = false;
            retry.hidden = false;
            return;
        }
        ready();
    }
    retry.addEventListener('click', load);
    return load;
}
const prepareSentChart = bindChartLoader('echarts', 'sent-engine-retry', () => {
    if (sentChartDirty) scheduleSentChart();
});
// 用户将要打开大盘时先取绘图库，不提前触发任何行情计算。
const sentTab = document.querySelector('[data-tab="sentiment"]');
for (const event of ['pointerenter', 'focus']) sentTab?.addEventListener?.(event, prepareSentChart);
const prepareLabCharts = bindChartLoader('lightweight', 'lab-engine-retry', drawLabStock);

async function fetchJSON(url, options) {
    const resp = await fetch(url, options);
    const data = await resp.json();
    if (!resp.ok) throw new Error(Array.isArray(data.detail) ? '请求参数有误' : data.detail || '加载失败');
    return data;
}

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// ---------- 空态（与加载中区分：图标+主文案+引导） ----------
function emptyRow(colspan, title, sub) {
    return `<tr><td colspan="${colspan}" class="empty-cell"><div class="empty-state">
        <svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12h4l2-7 4 14 2-7h6"/></svg>
        <div class="t">${esc(title)}</div>${sub ? `<div class="s">${esc(sub)}</div>` : ''}
    </div></td></tr>`;
}
// meta 结构化：关键数字加粗，分隔符不悬空（每段独立 span）
function metaHTML(parts) {
    return parts.filter(Boolean).map(p => `<span>${p}</span>`).join('<span class="sep">·</span>');
}
// ---------- 表格横滑 affordance：右缘渐隐 + 提示，按实际溢出状态开关 ----------
function updateScrollHints() {
    document.querySelectorAll('.scroll-fade').forEach(wrap => {
        const sc = wrap.querySelector('.table-scroll');
        if (!sc) return;
        const can = sc.scrollWidth > sc.clientWidth + 2;
        const atEnd = sc.scrollLeft + sc.clientWidth >= sc.scrollWidth - 4;
        wrap.classList.toggle('can-scroll', can && !atEnd);
        const hint = wrap.parentElement.querySelector(':scope > .scroll-hint');
        if (hint) hint.classList.toggle('show', can && !atEnd);
    });
}
let scrollHintsPending = false;
function scheduleScrollHints() {
    if (scrollHintsPending) return;
    scrollHintsPending = true;
    requestAnimationFrame(() => {
        scrollHintsPending = false;
        updateScrollHints();
    });
}
document.addEventListener('scroll', e => {
    if (e.target.classList?.contains('table-scroll')) scheduleScrollHints();
}, true);
window.addEventListener('resize', scheduleScrollHints);

// ---------- 扫描任务轮询（后端转后台后返回 status=scanning，3s 轮询到 ready） ----------
// 注意：refresh=1 只提交一次；进入轮询后必须剥掉它，否则任务完成后
// 下一次 force 轮询会误触发重扫（无限循环）。
const scanState = {};
function scanPlaceholder(section, state) {
    const message = {busy:'正在读取本次扫描结果…', error:'未能读取结果，请点「重新扫描」重试。', strategies:'请先重试加载策略。'}[state];
    const [name, columns] = {signals:['signal',7], trend:['trend',9], box:['box',11], chip:['chip',10]}[section];
    const body = document.getElementById(name + '-body');
    body.innerHTML = `<tr><td class="loading" colspan="${columns}">${message}</td></tr>`;
    if (name === 'signal') {
        signalRows = [];
        document.getElementById('signal-evidence').hidden = true;
    } else {
        document.getElementById(name + '-kpi').innerHTML = '';
        if (name === 'chip') document.getElementById('chip-more').hidden = true;
    }
}
async function pollScan(section, url, renderFn, meta, btn, est) {
    const st = scanState[section] = scanState[section] || { token: 0, timer: null };
    const my = ++st.token;
    if (st.timer) clearTimeout(st.timer);
    const t0 = Date.now();
    let pollUrl = url;
    btn.disabled = true;
    const sentiment = section === 'sentiment';
    let delay = sentiment ? 300 : 3000;
    let previewShown = false;
    if (sentiment) {
        clearTimeout(sentCheckTimer);
        document.getElementById('sent-err').hidden = true;
        showSentProgress('正在更新…');
    } else {
        meta.textContent = '扫描中（' + est + '）...';
        scanPlaceholder(section, 'busy');
    }
    const fail = message => {
        btn.disabled = false;
        if (sentiment) {
            showSentProgress('更新失败');
            document.getElementById('sent-err-text').textContent = message;
            document.getElementById('sent-err').hidden = false;
            planSentCheck(null);
        } else {
            meta.textContent = message;
            scanPlaceholder(section, 'error');
        }
    };
    const step = async () => {
        if (my !== st.token) return;   // 已被更新的请求接管
        if (sentiment && !sentVisible()) {
            // 只暂停浏览器轮询，服务端共享计算继续；切回后普通查询即可接上。
            btn.disabled = false;
            sentCheckAt = 0;
            return;
        }
        let d;
        try {
            d = await fetchJSON(pollUrl, sentiment ? {
                cache: 'no-store', signal: window.AbortSignal?.timeout?.(15000),
            } : undefined);
        }
        catch (e) {
            if (my === st.token) fail(e.name === 'TimeoutError' ? '请求超时，请稍后重试' : '加载失败：' + e.message);
            return;
        }
        if (my !== st.token) return;
        pollUrl = sentiment ? '/api/quant/sentiment?refresh=0&poll=1'
                            : url.replace('refresh=1', 'refresh=0');
        // 更新失败后的冷却期也可以显示旧图，保留日期和失败提示。
        if (sentiment && !previewShown && d.preview && !olderSentQuote(d.preview)) {
            previewShown = true;
            try {
                if (!sentSnapshot?.generatedAt || sentSnapshot.generatedAt !== d.preview.generatedAt) renderFn(d.preview);
            } catch (e) { console.warn('缓存预览无法显示', e); }
        }
        if (d.status === 'scanning') {
            const secs = Math.round((Date.now() - t0) / 1000);
            if (sentiment) {
                if (!previewShown && !sentData && d.indexPreview) {
                    previewShown = true;
                    fetchJSON('/api/quant/sentiment?preview=1', {cache: 'no-store'}).then(index => {
                        if (my === st.token && btn.disabled && !sentData && index.status === 'index') {
                            showIndexSketch(index);
                        }
                    }).catch(() => {});  // 辅助预览失败时仍等待正式结果。
                }
                showSentProgress((d.queued ? '排队中' : '正在更新') + (secs ? ' · 已等待 ' + secs + ' 秒' : '…'));
            } else {
                meta.textContent = `后台扫描中…已等待 ${secs}s（${est}）` + (d.queued ? ' · 排队中' : '');
            }
            st.timer = setTimeout(step, delay);
            if (sentiment) delay = d.waiting ? 150 : Math.min(3000, delay * 2);
            return;
        }
        if (d.status === 'error') {
            fail('扫描失败：' + (d.error || '未知错误') + (sentiment ? '' : ' —— 点「重新扫描」重试'));
            return;
        }
        btn.disabled = false;
        try {
            if (sentiment && (d.status !== 'ready' || !d.asOf)) throw new Error('未收到完整数据');
            if (sentiment && olderSentQuote(d)) throw new Error('行情源返回了更早的行情，已保留原数据');
            if (!sentiment || !d.generatedAt || d.generatedAt !== sentSnapshot?.generatedAt ||
                d.expired !== sentSnapshot?.expired || d.indexPending !== sentSnapshot?.indexPending) renderFn(d);
            if (sentiment) {
                const banner = document.getElementById('sent-preview');
                banner.hidden = !d.expired && !d.indexPending;
                if (!banner.hidden) {
                    banner.textContent = d.expired ? '本次计算跨过有效期，稍后自动重试。'
                        : d.intraday ? '盘中快照，待收盘数据确认。'
                        : '暂未取得今日指数，休市日沿用最近交易日。';
                }
                planSentCheck(d);
            }
        } catch (e) {
            if (!sentiment) throw e;
            fail('加载失败：' + e.message);
        }
    };
    await step();
}

// ---------- 全市场开关（成交额前300粗筛池） ----------
const MK_KEY = '***';
let mkState = {};
// storage 禁用（隐私模式/注入拦截）时裸 getItem 抛 SecurityError 中断整段脚本
// （QA t_c4e8437c §10 quant 'blocked'）→ try/catch 退化为默认全关
try { mkState = JSON.parse(localStorage.getItem(MK_KEY) || '{}'); } catch (e) {}
function mkOn(id) { return !!document.getElementById(id).checked; }
function mkScopeTag(d) {
    return d.scope === 'market' ? `成交额粗筛 ${d.poolSize || 300} 只（展示 ${d.stocks ? Math.min(d.stocks.length,200) : d.total || 0}）` : `股票池 ${d.poolSize || ''} 只`;
}
document.querySelectorAll('.mk-toggle input[id^="mk-"]').forEach(inp => {
    const id = inp.id.replace('mk-', '');
    if (mkState[id]) inp.checked = true;
    const lab = inp.closest('.mk-toggle');
    lab.classList.toggle('on', inp.checked);
    inp.addEventListener('change', () => {
        mkState[id] = inp.checked;
        try { localStorage.setItem(MK_KEY, JSON.stringify(mkState)); } catch (e) {}
        lab.classList.toggle('on', inp.checked);
        ({signals: () => loadSignals(false), trend: () => loadTrend(false),
          box: () => loadBox(false), chip: () => loadChip(false)})[id]();
    });
});

// ---------- 综合扫描（独立任务；只有明确点击才提交） ----------
const heldBadge = held => held ? '<span class="scan-held">持仓</span>' : '';
const overview = { page: 1, data: null, token: 0, timer: null, controller: null };
function setOverviewSelection(settings) {
    for (const key of overviewOptions) {
        const el = overviewEl(key);
        if (settings && [...el.options].some(o => o.value === settings[key])) el.value = settings[key];
    }
}
function shiftBadge(shift) {
    return shift?.triggered ? '<span class="shift-badge">上方筹码向主峰集中</span>' : '';
}
function shiftCard(x) {
    const label = '上方筹码向主峰集中（估算）';
    if (!x?.available) return `<div class="chip-shift">${label} · ${esc(x?.reason || '请重新扫描')}</div>`;
    const fmt = v => Number(v).toFixed(2);
    const change = (title, before, after, delta) =>
        `<div><span>${title}</span> <b>${fmt(before)}% → ${fmt(after)}%</b>
            <span>${delta > 0 ? '+' : ''}${fmt(delta)} 个百分点</span></div>`;
    return `<div class="chip-shift">
        <strong>${label}</strong> ${x.triggered
            ? `<span class="shift-badge">已触发 · 同步变化 ${fmt(x.strengthPp)} 个百分点</span>`
            : esc(x.reason)}
        <p>${esc(x.previousDate)} → ${esc(x.date)} · 换手率 ${fmt(x.turnoverPct)}% · 主峰 ${fmt(x.peak)}（${fmt(x.lower)} – ${fmt(x.upper)}）</p>
        <div class="shift-compare">
            ${change('上方', x.aboveBefore, x.aboveNow, x.aboveChange)}
            ${change('峰内', x.peakBefore, x.peakNow, x.peakChange)}
        </div>
        <p>收盘在主峰 ±${Number(x.bandPct)}% 内，上方减少和峰内增加均达到 ${Number(x.thresholdPp)} 个百分点时触发。按此前 ${Number(x.history)} 日换手率估算，无法追踪同一批持仓。</p>
    </div>`;
}
function overviewDetails(s, strategy, mode) {
    const {signal, trend, box, errors = {}} = s;
    const history = signal?.historicalSamples;
    const trigger = signal ? [
        [signal.date, signal.time, signal.metadata?.signal_type, signal.metadata?.side,
            signal.metadata?.score != null && `评分 ${signal.metadata.score}`].filter(Boolean).join(' · '),
        ...(signal.evidence || []).map(e => `${e.label} ${e.value ?? '—'}（${e.rule}）`),
        history && `历史同类触发 ${history.count} 次${history.count < 10 ? '，样本偏少' : ''}`,
    ] : ['近 30 天未触发'];
    const trendInfo = trend ? [
        (mode === 'oversold' ? '超卖' : '强趋势') + (trend.pass ? '通过' : '未通过'),
        (trend.reasons || []).join('、'),
        [5, 10, 20].map(n => `MA${n} ${trend.detail?.['ma' + n] ?? '—'}`).join(' · '),
    ] : ['暂无数据'];
    const range = box ? [
        `${box.box_start_date} 至 ${box.box_end_date}`,
        `下沿 ${box.box_low} · 中轴 ${box.box_mid} · 上沿 ${box.box_high}`,
        `箱内位置 ${box.price_position}% · 振幅 ${box.box_width}%`,
    ] : ['未检测到横向箱体'];
    const column = (key, title, lines) => `<div><strong>${title}</strong>
        ${errors[key] ? `<p class="issue">${esc(errors[key])}</p>` : ''}
        ${!errors[key] || (key === 'signal' && signal) ?
            lines.filter(Boolean).map(line => `<p>${esc(line)}</p>`).join('') : ''}</div>`;
    const params = new URLSearchParams({code: s.symbol, name: s.name});
    if (signal && !errors.signal) {
        params.set('strategy', strategy);
        params.set('date', signal.date);
    }
    const links = /^(?:[48]|92)/.test(s.symbol) ? '北交所暂不支持图表与回测' : `
        <a href="/charts?${esc(params)}">查看日 K</a>
        ${signal?.backtestEligible && !errors.signal ? `<a href="/backtest?${esc(params)}">同规则回测</a>` : ''}`;
    return `<div class="overview-detail">
        ${column('signal', '信号依据', trigger)}
        ${column('trend', '趋势判断', trendInfo)}
        ${column('box', '横向箱体', range)}
        ${shiftCard(s.chipShift)}
        <div class="overview-links">${links}
            <button type="button" class="link-btn" data-open-chip="${esc(s.symbol)}">查看筹码分布</button>
        </div></div>`;
}

overviewEl('rows').addEventListener('click', event => {
    const symbol = event.target.closest('[data-open-chip]')?.dataset.openChip;
    const row = symbol && overview.data?.rows?.find(s => s.symbol === symbol);
    if (!row) return;
    document.querySelector('#tab-row [data-tab="chip"]').click();
    showChipDetail(symbol, row.name);
});

function renderOverviewRows(d) {
    const list = overviewEl('rows');
    // 后台追加数据时，按代码保留已展开的行，不按原排名套用。
    const expanded = new Set([...list.querySelectorAll('details[open]')].map(el => el.dataset.symbol));
    const active = document.activeElement;
    const focusCode = active?.closest('details')?.dataset.symbol;
    const actions = focusCode && [...active.closest('details').querySelectorAll('summary,a,button')];
    const focusIndex = actions ? actions.indexOf(active) : -1;
    const markup = d.rows.map(s => {
        const {signal, trend, box, errors = {}} = s;
        const cell = (key, label, hit, text, note) => `<span><small class="overview-key">${label}</small>
            ${errors[key] ? '<span class="issue">不可用</span>' :
                `<span class="${hit ? 'hit' : 'muted'}">${esc(text)}</span>${note ? `<small>${esc(note)}</small>` : ''}`}</span>`;
        const sig = signal?.metadata || {};
        const trigger = signal ? sig.side || sig.signal_type || '已触发' : '未触发';
        const pos = box?.price_position != null ? `箱内 ${box.price_position}%` : '有箱体';
        return `<details data-symbol="${esc(s.symbol)}"${expanded.has(s.symbol) ? ' open' : ''}>
            <summary>
                <span class="overview-name"><strong>${esc(s.name)}${heldBadge(s.held)}</strong><small>${esc(s.symbol)}</small>${shiftBadge(s.chipShift)}</span>
                <span class="overview-price"><strong>${esc(s.price ?? '—')}</strong><small>${esc(s.date || '暂无日线')}</small></span>
                ${cell('signal', '信号 · 近 30 天', !!signal, trigger, signal?.date)}
                ${cell('trend', '趋势过滤', trend?.pass, trend ? (trend.pass ? '通过' : '未过') : '不可用')}
                ${cell('box', '横向箱体', !!box, box ? pos : '无箱体', box && `${box.box_low} – ${box.box_high}`)}
            </summary>
            ${overviewDetails(s, d.strategy, d.mode)}
        </details>`;
    }).join('');
    const empty = d.status === 'scanning' ? '已扫描的标的中暂无匹配结果' : '没有匹配的结果，请调整筛选条件。';
    list.innerHTML = markup || `<p class="overview-empty">${empty}</p>`;
    if (focusCode) {
        const focused = [...list.querySelectorAll('details')].find(el => el.dataset.symbol === focusCode);
        const next = focused?.querySelectorAll('summary,a,button')[focusIndex];
        const target = next?.textContent === active.textContent ? next : focused?.querySelector('summary');
        (target || overviewEl('query')).focus({preventScroll:true});
    }
}

function overviewNote(id, message) {
    overviewEl(id).hidden = !message;
    overviewEl(id).textContent = message || '';
}
function renderOverview(d) {
    const running = d.status === 'scanning';
    const counts = d.counts || {};
    const market = d.scope === 'market';
    const start = overviewEl('start'), progress = overviewEl('progress');
    start.hidden = !d.busy && running;
    start.disabled = !!d.busy;
    start.textContent = d.status === 'idle' ? '开始扫描' : '重新扫描';
    overviewEl('stop').hidden = !running || !!d.busy;
    overviewEl('active').hidden = !(d.busy && d.active);
    progress.hidden = !running;
    if (d.total) {
        progress.max = d.total;
        progress.value = d.processed;
    } else progress.removeAttribute('value');
    const labels = {scanning:'扫描中', ready:'扫描完成', stopped:'已停止，仅展示已扫描部分', error:'扫描失败'};
    const scope = market ? '沪深京 A 股及持仓' : '股票池及持仓';
    const meta = d.status === 'idle'
        ? `${scope} · 同时查看近期信号、趋势、箱体和筹码变化。${market ? '全市场耗时较长，优先扫描持仓，可离开后再查看。' : '点击开始扫描查看结果。'}`
        : [labels[d.status], d.source || scope, `已处理 ${d.processed} / ${d.total} 只`,
            d.processed && `有信号 ${counts.signal} · 趋势通过 ${counts.trend} · 有箱体 ${counts.box} · 三项命中 ${counts.triple}`,
            d.shiftEligible != null && `上方筹码向主峰集中 ${d.shiftCount} 只（可判定 ${d.shiftEligible} 只）`,
            counts.error && `数据异常 ${counts.error} 只`,
            d.fetchedAt || (d.startedAt && `开始于 ${d.startedAt}`)].filter(Boolean).join(' · ');
    overviewEl('meta').textContent = meta;
    overviewNote('error', d.error);
    overviewNote('warning', [d.warning, d.busy && '另一组扫描正在进行，完成或停止后可启动本组。'].filter(Boolean).join(' '));
    overviewEl('results').hidden = !d.processed;
    if (!d.processed) return;
    overview.page = d.page;
    overviewEl('held-count').textContent = counts.held;
    overviewEl('reset').hidden = !overviewEl('query').value && !overviewEl('held').checked && overviewEl('match').value === 'all';
    overviewEl('matched').textContent = `符合条件 ${d.matched} 只`;
    const pages = Math.ceil(d.matched / d.pageSize);
    overviewEl('pages').hidden = pages < 2;
    overviewEl('prev').disabled = d.page <= 1;
    overviewEl('next').disabled = d.page >= pages;
    overviewEl('index').textContent = `第 ${d.page} / ${pages} 页`;
    renderOverviewRows(d);
}

function cancelOverviewRead() {
    overview.token++;
    overview.controller?.abort();
    if (overview.timer != null) clearTimeout(overview.timer);
    overview.timer = null;
}
async function loadOverview(action = 'read') {
    cancelOverviewRead();
    const token = overview.token;
    const params = new URLSearchParams(overviewSelection());
    const read = action === 'read';
    const controls = [...overviewOptions, 'query', 'reset', 'held', 'match', 'start', 'stop', 'next', 'prev'];
    const setPending = value => {
        for (const id of controls) overviewEl(id).disabled = value;
    };
    if (!read) setPending(true);
    overviewEl('retry').hidden = true;
    try {
        // POST 只由按钮触发，切换页面仅取消读取，不中断后台任务。
        overview.controller = new AbortController();
        if (action === 'stop') {
            params.set('runId', overview.data.runId);
            await fetchJSON('/api/quant/overview/stop?' + params, {method: 'POST'});
            if (token !== overview.token) return;
        }
        params.set('query', overviewEl('query').value.trim());
        params.set('held', overviewEl('held').checked ? '1' : '0');
        params.set('match', overviewEl('match').value);
        params.set('page', overview.page);
        const d = await fetchJSON('/api/quant/overview?' + params, action === 'start'
            ? {method:'POST'} : {signal:overview.controller.signal, cache:'no-store'});
        if (token !== overview.token) return;
        if (!['idle','ready','scanning','stopped','error'].includes(d.status)) throw new Error('未收到扫描状态');
        setPending(false);
        overview.data = d;
        renderOverview(d);
        if (d.status === 'scanning' || d.busy) {
            overview.timer = setTimeout(() => loadOverview(), d.busy ? 6000 : 3000);
        }
    } catch (e) {
        if (token !== overview.token) return;
        setPending(false);
        overviewEl('start').disabled = true;
        overviewEl('progress').hidden = true;
        overviewEl('meta').textContent = overview.data ? '无法刷新扫描状态，显示上次读取的结果。' : '扫描状态暂时不可用。';
        overviewEl('retry').hidden = false;
        overviewNote('error', `${e.message}。请重新读取扫描状态。`);
    }
}
function selectOverview() {
    overview.page = 1;
    overview.data = null;
    overviewEl('meta').textContent = '正在读取扫描状态…';
    for (const id of ['progress','stop','active','results','warning','error']) overviewEl(id).hidden = true;
    overviewEl('start').hidden = false;
    overviewEl('start').disabled = true;
    overviewEl('rows').innerHTML = '';
    saveQuantView();
    loadOverview();
}
for (const key of overviewOptions) overviewEl(key).addEventListener('change', selectOverview);
overviewEl('active').addEventListener('click', () => {
    setOverviewSelection(overview.data?.active);
    selectOverview();
});
overviewEl('start').addEventListener('click', () => {
    overview.page = 1;
    loadOverview('start');
});
overviewEl('stop').addEventListener('click', () => loadOverview('stop'));
overviewEl('retry').addEventListener('click', () => loadOverview());
for (const key of ['held','match']) overviewEl(key).addEventListener('change', () => {
    overview.page = 1;
    loadOverview();
});
overviewEl('reset').addEventListener('click', () => {
    overviewEl('query').value = '';
    overviewEl('held').checked = false;
    overviewEl('match').value = 'all';
    overview.page = 1;
    overviewEl('query').focus();
    loadOverview();
});
overviewEl('query').addEventListener('input', () => {
    cancelOverviewRead();
    overview.page = 1;
    overview.timer = setTimeout(() => loadOverview(), 250);
});
for (const [key, delta] of [['next', 1], ['prev', -1]]) overviewEl(key).addEventListener('click', async () => {
    overview.page = Math.max(1, overview.page + delta);
    const pending = loadOverview();
    const token = overview.token;
    await pending;
    if (token !== overview.token || !overviewEl('retry').hidden) return;
    overviewEl('results').scrollIntoView({block:'start'});
    overviewEl('rows').querySelector?.('summary')?.focus({preventScroll:true});
});

// ---------- 1. 策略信号 ----------
const strategyRetry = document.getElementById('signal-strategy-retry');
strategyRetry.addEventListener('click', initSignals);
async function initSignals() {
    strategyRetry.hidden = true;
    const btn = document.getElementById('signal-refresh');
    const scope = document.getElementById('mk-signals');
    btn.disabled = scope.disabled = true;
    document.getElementById('signal-meta').textContent = '正在加载策略…';
    try {
        const d = await fetchJSON(`/api/quant/strategies`);
        if (!d.strategies?.length) throw new Error('暂无可用策略');
        const sel = document.getElementById('signal-strategy');
        sel.innerHTML = d.strategies.map(s =>
            `<option value="${s.key}">${esc(s.name)}（${s.timeframe}）</option>`).join('');
        const available = d.strategies.map(s => s.key);
        signalStrategy = available.includes(quantView.strategy)
            ? quantView.strategy : (available[0] || 'breakout');
        sel.value = signalStrategy;
        sel.onchange = () => { signalStrategy = sel.value; saveQuantView(); loadSignals(false); };
    } catch (e) {
        document.getElementById('signal-meta').textContent = '策略列表加载失败，' + e.message;
        strategyRetry.hidden = false;
        scanPlaceholder('signals', 'strategies');
        return;
    }
    scope.disabled = false;
    return loadSignals(false);
}
async function loadSignals(refresh) {
    const meta = document.getElementById('signal-meta');
    const btn = document.getElementById('signal-refresh');
    const url = `/api/quant/signals?strategy=${signalStrategy}` + (refresh ? '&refresh=1' : '') + (mkOn('mk-signals') ? '&full=1' : '');
    return pollScan('signals', url, renderSignals, meta, btn,
        mkOn('mk-signals') ? '300只粗筛，首次约5-15分钟' : '全池取数+信号计算，首次约1-2分钟');
}
let signalRows = [];
function renderSignals(d) {
    const meta = document.getElementById('signal-meta');
    signalRows = d.signals || [];
    document.getElementById('signal-evidence').hidden = true;
    document.getElementById('signal-body').innerHTML = signalRows.length ? signalRows.map((s, i) => {
        const md = s.metadata || {};
        const detailParts = md.score_detail ? [md.score_detail] : (md.side ?
            [md.signal_type, md.ma, md.bucket].filter(Boolean) : [
            md.box_width ? `箱体宽${md.box_width}` : '',
            md.pullback || '',
            md.vol_ratio ? `量比${md.vol_ratio}` : '',
        ].filter(Boolean));
        const warn = md.obv_alert ? `<span class="sig-warn">${esc(md.obv_alert)}</span>` : '';
        const detail = detailParts.map(esc).join(' · ') + (warn ? (detailParts.length ? ' · ' : '') + warn : '');
        const scoreCell = md.side
            ? `<span class="badge ${md.side === '买入' ? 'buy' : 'sell'}">${md.side}</span>`
            : (md.score == null ? '<span style="color:var(--muted-2)">—</span>'
               : `<span class="badge ${md.score >= 70 ? 'ok' : 'no'}">${md.score}</span>`);
        return `<tr>
            <td class="mono">${s.date}</td>
            <td style="font-weight:600"><button type="button" class="link-btn" data-signal-index="${i}" aria-expanded="false" aria-controls="signal-evidence" aria-label="查看 ${esc(s.name)} 触发证据">${esc(s.name)}</button>${heldBadge(d.holdingCodes?.includes(s.symbol))}</td>
            <td class="mono" style="color:var(--muted-2)">${s.symbol}</td>
            <td class="mono">${s.close}</td>
            <td>${scoreCell}</td>
            <td style="font-size:12px;color:var(--muted-2)">${detail}</td>
            <td class="mono" style="font-size:12px">${md.stop_loss ?? '-'} / ${md.take_profit ?? '-'}</td>
        </tr>`;
    }).join('') : emptyRow(7, `近${d.lookbackDays || 30}天暂无信号`, '可切换策略，或到综合扫描查看全市场');
    meta.innerHTML = metaHTML([
        `数据日期 <b>${d.asOf}</b>`, `更新于 ${d.fetchedAt}`,
        mkScopeTag(d).replace(/ · $/, ''),
        `近${d.lookbackDays}天共 <b>${d.total}</b> 条信号`,
        d.failures && d.failures.length ? `<span class="sig-warn">${d.failures.length} 只取数失败</span>` : '',
    ]);
    updateScrollHints();
}
function showSignalEvidence(index) {
    const s = signalRows[index];
    if (!s) return;
    const sample = s.historicalSamples || { count: 0, note: '暂无历史样本信息' };
    const period = sample.start ? `，${sample.start} ~ ${sample.end}` : '';
    const params = new URLSearchParams({ code: s.symbol, name: s.name, strategy: signalStrategy, date: s.date });
    const evidence = (s.evidence || []).map(e => `<div class="signal-evidence-item"><b>${esc(e.label)}：${esc(e.value ?? '—')}</b><span>依据：${esc(e.rule)}</span></div>`).join('');
    document.getElementById('signal-evidence').innerHTML = `
        <h3>${esc(s.name)}（${esc(s.symbol)}）· ${esc(s.date)} 触发证据</h3>
        <button class="link-btn" type="button" data-close-evidence>收起并返回信号</button>
        <div class="signal-evidence-grid">${evidence || '<p>该旧缓存未包含逐项证据，请重新扫描。</p>'}</div>
        <p class="signal-evidence-meta">历史样本：<b>${sample.count}</b> 次${esc(period)}。<span class="${sample.count < 10 ? 'signal-sample-warn' : ''}">${sample.count < 10 ? '样本不足，仅供方向参考。' : ''}</span>${esc(sample.note || '')}</p>
        <div class="signal-evidence-actions">
            <a href="/charts?${params.toString()}">带同一标的和规则看日 K</a>
            ${s.backtestEligible ? `<a href="/backtest?${params.toString()}">带同一标的和同规则回测</a>` : '<span>60 分钟吸筹策略暂无同规则回测入口，不映射到其他策略。</span>'}
        </div>`;
    const panel = document.getElementById('signal-evidence');
    const button = document.querySelector(`[data-signal-index="${index}"]`);
    document.querySelectorAll('[data-signal-index]').forEach(b => b.setAttribute('aria-expanded', String(b === button)));
    panel.hidden = false;
    const closeEvidence = () => {
        panel.hidden = true;
        button?.setAttribute('aria-expanded', 'false');
        button?.focus();
    };
    panel.querySelector('[data-close-evidence]').onclick = closeEvidence;
    panel.onkeydown = event => { if (event.key === 'Escape') closeEvidence(); };
    panel.focus({preventScroll:true});
    panel.scrollIntoView({block:'nearest'});
}
document.getElementById('signal-body').addEventListener('click', event => {
    const btn = event.target.closest('[data-signal-index]');
    if (btn) showSignalEvidence(Number(btn.dataset.signalIndex));
});
document.getElementById('signal-refresh').addEventListener('click', () => loadSignals(true));

// ---------- 2. 趋势过滤 ----------
async function loadTrend(refresh) {
    const mode = document.getElementById('trend-mode').value;
    const meta = document.getElementById('trend-meta');
    const btn = document.getElementById('trend-refresh');
    const url = `/api/quant/trend?mode=${mode}` + (refresh ? '&refresh=1' : '') + (mkOn('mk-trend') ? '&full=1' : '');
    return pollScan('trend', url, renderTrend, meta, btn,
        mkOn('mk-trend') ? '成交额粗筛模式' : '全池模式');
}
function renderTrend(d) {
    const meta = document.getElementById('trend-meta');
    {
        document.getElementById('trend-kpi').innerHTML = `
            <div class="kpi-card pass"><div class="v">${d.passedCount}</div><div class="l">通过筛选（共 ${d.stocks.length} 只）</div></div>
            <div class="kpi-card"><div class="v">${d.stocks.length - d.passedCount}</div><div class="l">未通过</div></div>
            <div class="kpi-card"><div class="v">${d.failures ? d.failures.length : 0}</div><div class="l">取数失败</div></div>`;
        const CHECK_SVG = '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
    const CROSS_SVG = '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>';
    const mark = (v) => v ? `<span class="mark yes" role="img" aria-label="达标">${CHECK_SVG}</span>` : `<span class="mark no" role="img" aria-label="未达标">${CROSS_SVG}</span>`;
        document.getElementById('trend-body').innerHTML = d.stocks.length ? d.stocks.map(s => `
            <tr>
                <td>${s.pass ? '<span class="badge ok">通过</span>' : '<span class="badge no">未过</span>'}</td>
                <td style="font-weight:600">${esc(s.name)}${heldBadge(d.holdingCodes?.includes(s.symbol))}</td>
                <td class="mono" style="color:var(--muted-2)">${s.symbol}</td>
                <td class="mono">${s.detail?.close ?? '-'}</td>
                <td>${mark(s.ma_bullish)}</td><td>${mark(s.ma20_up)}</td>
                <td>${mark(s.near_high)}</td><td>${mark(s.vol_ok)}</td>
                <td style="font-size:12px;color:var(--red)">${esc((s.reasons || []).join('、'))}</td>
            </tr>`).join('') : emptyRow(9, '暂无趋势数据', '点击「重新扫描」计算当前模式的筛选结果');
        meta.innerHTML = metaHTML([
            `数据日期 <b>${d.asOf}</b>`, `更新于 ${d.fetchedAt}`,
            `模式 <b>${d.mode === 'strong' ? '强趋势' : '超卖'}</b>`,
            mkScopeTag(d).replace(/ · $/, ''),
        ]);
        updateScrollHints();
    }
}
document.getElementById('trend-refresh').addEventListener('click', () => loadTrend(true));
document.getElementById('trend-mode').addEventListener('change', () => loadTrend(false));

// ---------- 3. 箱体检测 ----------
async function loadBox(refresh) {
    const meta = document.getElementById('box-meta');
    const btn = document.getElementById('box-refresh');
    const url = `/api/quant/box` + (refresh ? '?refresh=1' : '') + (mkOn('mk-box') ? (refresh ? '&full=1' : '?full=1') : '');
    return pollScan('box', url, renderBox, meta, btn,
        mkOn('mk-box') ? '成交额粗筛，首次约1-2分钟' : '全池模式');
}
function renderBox(d) {
    const meta = document.getElementById('box-meta');
    {
        document.getElementById('box-kpi').innerHTML = `
            <div class="kpi-card box"><div class="v">${d.total}</div><div class="l">横向箱体（跨度>振幅，长>宽）</div></div>
            <div class="kpi-card"><div class="v">${d.failures ? d.failures.length : 0}</div><div class="l">取数失败</div></div>`;
        const posBar = (s) => {
            const p = Math.max(0, Math.min(100, s.price_position));
            const cls = p >= 80 ? 'hot' : (p <= 20 ? 'cold' : '');
            return `<div class="bx-poswrap" title="现价在箱体内的位置：${s.price_position}%（0=下沿 100=上沿）">
                <div class="bx-posbar"><div class="bx-posfill ${cls}" style="width:${p}%"></div><span class="bx-posdot" style="left:calc(${p}% - 4px)"></span></div>
                <span class="bx-pospct">${s.price_position}%</span></div>`;
        };
        const detailRow = (s, i) => {
            const upDist = s.current_price > 0 ? ((s.box_high - s.current_price) / s.current_price * 100) : null;
            const dnDist = s.current_price > 0 ? ((s.current_price - s.box_low) / s.current_price * 100) : null;
            const vol = s.avg_volume >= 1e8 ? (s.avg_volume / 1e8).toFixed(2) + '亿' : (s.avg_volume / 1e4).toFixed(0) + '万';
            return `<tr class="bx-detail" id="bx-d-${i}" hidden><td colspan="11">
                <div class="bx-dgrid">
                    <div class="bx-ditem"><span class="l">箱体区间</span><b>${s.box_start_date} ~ ${s.box_end_date}</b><small>${s.box_span_bars} 个交易日</small></div>
                    <div class="bx-ditem"><span class="l">下沿 → 中轴 → 上沿</span><b class="mono">${s.box_low} → ${s.box_mid} → ${s.box_high}</b><small>振幅 ${s.box_width}%</small></div>
                    <div class="bx-ditem"><span class="l">距上沿（突破空间）</span><b style="color:${upDist != null && upDist <= 2 ? 'var(--red)' : 'var(--text-soft)'}">${upDist == null ? '-' : upDist.toFixed(2) + '%'}</b><small>触及上沿 ${s.touch_high_count} 次</small></div>
                    <div class="bx-ditem"><span class="l">距下沿（回撤缓冲）</span><b style="color:${dnDist != null && dnDist <= 2 ? 'var(--blue)' : 'var(--text-soft)'}">${dnDist == null ? '-' : dnDist.toFixed(2) + '%'}</b><small>触及下沿 ${s.touch_low_count} 次</small></div>
                    <div class="bx-ditem"><span class="l">箱内波动率</span><b>${s.volatility}%</b><small>收盘 std/均值</small></div>
                    <div class="bx-ditem"><span class="l">箱内日均量</span><b>${vol}</b><small>突破需放量确认</small></div>
                    <div class="bx-ditem wide"><span class="l">位置解读</span><b>${esc((s.price_hint || '').replace(/^[^一-龥A-Za-z0-9]+/, ''))}</b><small>${esc(s.action_hint || '')} · 质量 ${esc(s.quality_text || '')}（触沿合计 ${s.touch_high_count + s.touch_low_count} 次）</small></div>
                </div></td></tr>`;
        };
        document.getElementById('box-body').innerHTML = d.stocks.length ? d.stocks.map((s, i) => `
            <tr class="bx-row" data-bx="${i}">
                <td style="font-weight:600"><button class="link-btn" type="button" aria-expanded="false" aria-controls="bx-d-${i}" aria-label="查看 ${esc(s.name)} 箱体细节"><span class="bx-chev" aria-hidden="true">▸</span>${esc(s.name)}</button>${heldBadge(d.holdingCodes?.includes(s.symbol))}</td>
                <td class="mono">${s.symbol}</td>
                <td class="mono" style="font-weight:600">${s.current_price}</td>
                <td>${posBar(s)}</td>
                <td class="mono bx-range">${s.box_low} ~ ${s.box_high}</td>
                <td class="mono">${s.box_width}%</td>
                <td class="mono">${s.box_span_bars || '-'}</td>
                <td class="mono" style="color:${(s.aspect_ratio||0) >= 2 ? 'var(--green)' : 'var(--warn)'};font-weight:600">${s.aspect_ratio != null ? s.aspect_ratio + ':1' : '-'}</td>
                <td>${esc(s.quality_text)}</td>
                <td>${esc(s.trend)}</td>
                <td style="font-size:12px">${esc(s.action_hint)}</td>
            </tr>` + detailRow(s, i)).join('') : emptyRow(11, '股票池中没有横向箱体', '可切换到综合扫描查看全市场');
        document.querySelectorAll('#box-body .bx-row').forEach(row => {
            const toggle = () => {
                const det = document.getElementById('bx-d-' + row.dataset.bx);
                const open = det.hidden;
                det.hidden = !open;
                row.classList.toggle('open', open);
                row.querySelector('button').setAttribute('aria-expanded', String(open));
            };
            row.addEventListener('click', toggle);
        });
        // 细节网格宽度锁定为滚动容器可视宽度（否则随表格全宽铺开，移动端被裁切）
        const fitBoxDetail = () => {
            const wrap = document.querySelector('[data-scan-sec="box"] .table-scroll');
            if (!wrap) return;
            const w = Math.max(240, wrap.clientWidth - 28);
            document.querySelectorAll('#box-body .bx-dgrid').forEach(g => { g.style.width = w + 'px'; });
        };
        fitBoxDetail();
        if (!window.__bxFitBound) {
            window.__bxFitBound = true;
            window.addEventListener('resize', fitBoxDetail);
        }
        meta.innerHTML = metaHTML([
            `数据日期 <b>${d.asOf}</b>`, `更新于 ${d.fetchedAt}`,
            mkScopeTag(d).replace(/ · $/, ''),
        ]);
        updateScrollHints();
    }
}
document.getElementById('box-refresh').addEventListener('click', () => loadBox(true));

// ---------- 4. 筹码分布 ----------
async function loadChip(refresh) {
    closeChipDetail();
    const meta = document.getElementById('chip-meta');
    const btn = document.getElementById('chip-refresh');
    const url = `/api/quant/chip` + (refresh ? '?refresh=1' : '') + (mkOn('mk-chip') ? (refresh ? '&full=1' : '?full=1') : '');
    return pollScan('chip', url, renderChip, meta, btn,
        mkOn('mk-chip') ? '成交额粗筛，首次约2-5分钟' : '全池模式');
}
const CHIP_TOP_N = 10;
let chipExpanded = false;  // 会话内记忆展开态，重扫后保持
let CHIP_LAST = null;   // 最近一次筹码图入参（主题切换重绘用）
let chipRows = [], chipExtraReady = false;
function chipRowHTML(s, i) {
    const m = s.metrics;
    const shift = s.chipShift;
    // 扫描完成时间可能与各股最后一根日线相差数日。旧快照缺行情日时保留空值。
    const day = s.date || shift?.date || '—';
    const movement = !shift?.available ? '缺数据' : !shift.confirmed ? '待确认' :
        shift.triggered ? `<span class="shift-badge">已触发</span><br>${Number(shift.strengthPp).toFixed(2)} 个百分点` : '未触发';
    return `<tr class="${i >= CHIP_TOP_N ? 'chip-extra' : ''}">
        <td><strong>${esc(s.name)}</strong><br><small>${esc(s.symbol)}</small></td>
        <td class="mono">${esc(day)}</td>
        <td class="mono">${s.close}</td>
        <td class="mono">${m.peak_price}</td>
        <td class="mono">${m.conc_90}%</td>
        <td class="mono">${m.conc_70}%</td>
        <td class="mono">${m.peak_ratio}%</td>
        <td><span class="badge ${m.pass ? 'ok' : 'no'}">${m.score}</span></td>
        <td class="mono" title="${esc(shift?.reason || '')}">${movement}</td>
        <td><button type="button" class="link-btn" data-chip-row="${i}">查看分布</button></td>
    </tr>`;
}
document.getElementById('chip-body').addEventListener('click', event => {
    const button = event.target.closest('[data-chip-row]');
    const row = button && chipRows[button.dataset.chipRow];
    if (row) showChipDetail(row.symbol, row.name);
});
function renderChip(d) {
    const meta = document.getElementById('chip-meta');
    {
        const total = d.stocks.length;
        const shown = chipExpanded ? total : Math.min(CHIP_TOP_N, total);
        document.getElementById('chip-kpi').innerHTML = `
            <div class="kpi-card score-badge"><div class="v">${total}</div><div class="l">完成扫描</div></div>
            <div class="kpi-card pass"><div class="v">${d.passedCount}</div><div class="l">集中度达标</div></div>
            <div class="kpi-card"><div class="v">${shown}</div><div class="l">当前展示</div></div>`;
        chipRows = d.stocks;
        chipExtraReady = chipExpanded;
        document.getElementById('chip-body').innerHTML = total
            ? chipRows.slice(0, shown).map(chipRowHTML).join('')
            : emptyRow(10, '暂无筹码数据', '点击「重新扫描」计算股票池筹码分布');
        // 收缩/展开按钮：≤10 只不显示
        const moreBtn = document.getElementById('chip-more');
        const body = document.getElementById('chip-body');
        body.classList.toggle('show-all', chipExpanded);
        if (total > CHIP_TOP_N) {
            moreBtn.hidden = false;
            moreBtn.setAttribute('aria-expanded', String(chipExpanded));
            moreBtn.innerHTML = chipExpanded
                ? `收起 ▴ 仅看前 ${CHIP_TOP_N}`
                : `展开其余 ${total - CHIP_TOP_N} 只 ▾（按评分降序）`;
        } else {
            moreBtn.hidden = true;
        }
        meta.innerHTML = metaHTML([
            `上次扫描 <b>${esc(d.fetchedAt || d.asOf || '—')}</b>`,
            esc(mkScopeTag(d)),
            d.scope === 'market' ? '按需扫描，点「重新扫描」更新列表' :
                '周一至周五 15:45（北京时间）起自动重扫，刷新页面查看新结果',
        ]);
        updateScrollHints();
    }
}
if (window.JTTheme) JTTheme.onTheme(() => {
    if (sentData) scheduleSentChart();
    if (labChartsReady) updateLabTheme();
    scheduleChipChart();
});
document.getElementById('chip-more').addEventListener('click', () => {
    chipExpanded = !chipExpanded;
    const body = document.getElementById('chip-body');
    body.classList.toggle('show-all', chipExpanded);
    const btn = document.getElementById('chip-more');
    const total = chipRows.length;
    if (chipExpanded && !chipExtraReady) {
        body.insertAdjacentHTML('beforeend', chipRows.slice(CHIP_TOP_N)
            .map((row, i) => chipRowHTML(row, i + CHIP_TOP_N)).join(''));
        chipExtraReady = true;
    }
    btn.setAttribute('aria-expanded', String(chipExpanded));
    btn.innerHTML = chipExpanded
        ? `收起 ▴ 仅看前 ${CHIP_TOP_N}`
        : `展开其余 ${total - CHIP_TOP_N} 只 ▾（按评分降序）`;
    // KPI「当前展示」同步
    const kpis = document.querySelectorAll('#chip-kpi .kpi-card .v');
    if (kpis.length >= 3) kpis[2].textContent = chipExpanded ? total : Math.min(CHIP_TOP_N, total);
    updateScrollHints();
});
document.getElementById('chip-refresh').addEventListener('click', () => loadChip(true));
document.getElementById('chip-detail-close').addEventListener('click', () => closeChipDetail(true));
document.getElementById('chip-detail').addEventListener('keydown', e => {
    if (e.key === 'Escape') closeChipDetail(true);
});
document.getElementById('chip-search').addEventListener('submit', event => {
    event.preventDefault();
    const symbol = document.getElementById('chip-symbol').value.trim();
    if (/^[0-9]{6}$/.test(symbol))
        showChipDetail(symbol, chipRows.find(s => s.symbol === symbol)?.name || '单股');
});

// ---------- 5. 大盘点金（智能点金） ----------
let sentChart = null, sentData = null, sentSnapshot = null;
let sentChartPending = false, sentChartDirty = false;
let sentCheckAt = 0, sentCheckTimer = null;

function sentVisible() {
    return !document.hidden && document.getElementById('panel-sentiment').classList.contains('active');
}
function olderSentQuote(d) {
    if (!sentSnapshot) return false;
    return d.asOf < sentSnapshot.asOf || (d.asOf === sentSnapshot.asOf &&
        (Date.parse(d.indexTime) < Date.parse(sentSnapshot.indexTime) ||
         Date.parse(d.generatedAt) < Date.parse(sentSnapshot.generatedAt)));
}
function planSentCheck(d) {
    const now = Date.now();
    if (!d || d.expired) {
        sentCheckAt = now + 30000;
    } else if (Number.isFinite(d.refreshAfterSeconds)) {
        // 使用服务端的剩余有效期，避免读取缓存后又多等一个完整刷新周期。
        sentCheckAt = now + Math.max(1, Math.min(86400, d.refreshAfterSeconds)) * 1000;
    } else {
        // 兼容尚未升级的服务端，跨收盘时不等满 5 分钟。
        const generated = Date.parse(d.generatedAt);
        const age = now - generated;
        sentCheckAt = (age >= 0 && age < 300000 ? generated : now) + 300000;
        const close = Date.parse(d.asOf + 'T15:00:00+08:00');
        if (d.intraday && close > now) sentCheckAt = Math.min(sentCheckAt, close);
    }
    checkSentiment();
}
function checkSentiment() {
    clearTimeout(sentCheckTimer);
    if (!sentVisible() || document.getElementById('sent-refresh').disabled) return;
    const remaining = sentCheckAt - Date.now();
    if (remaining <= 0) return loadSentiment(false);
    sentCheckTimer = setTimeout(checkSentiment, remaining);
}
document.addEventListener('visibilitychange', checkSentiment);
window.addEventListener('pageshow', checkSentiment);
window.addEventListener('focus', checkSentiment);

// 行情与完整图表库独立到达。首屏只画指数 K 线，不推算广度、力道或信号。
function showIndexSketch(d) {
    const rows = d.series?.slice(-90);
    if (!rows?.length || rows.some(r => ![r.low,r.high,r.open,r.close].every(Number.isFinite))) return;
    const hi = Math.max(...rows.map(r => r.high)), lo = Math.min(...rows.map(r => r.low));
    const y = value => 8 + 180 * (hi - value) / (hi - lo || 1);
    const step = 720 / rows.length;
    const bodies = rows.map((r, i) => {
        const x = (i + .5) * step;
        return `<g fill="none" stroke="var(--${r.close >= r.open ? 'red' : 'green'})">
            <path d="M${x} ${y(r.low)} V${y(r.high)}"/>
            <path stroke-width="${step * .7}" d="M${x} ${y(r.open)} V${r.close === r.open ? y(r.open) + 1 : y(r.close)}"/>
        </g>`;
    });
    const panel = document.getElementById('sent-sketch');
    const label = d.status === 'index' ? '腾讯指数预览，暂不含信号' : '指数预览';
    document.getElementById('sent-sketch-title').textContent =
        `${label} · ${rows[0].date} 至 ${d.asOf}${d.intraday ? '（盘中）' : ''} · ${rows.at(-1).close.toFixed(2)}`;
    document.getElementById('sent-sketch-svg').innerHTML = bodies.join('');
    panel.hidden = false;
}
function scheduleSentChart() {
    sentChartDirty = true;
    if (!window.echarts || sentChartPending || !document.getElementById('panel-sentiment').classList.contains('active')) return;
    sentChartPending = true;
    requestAnimationFrame(() => {
        sentChartPending = false;
        if (!sentData || !document.getElementById('panel-sentiment').classList.contains('active')) return;
        // 预览和新结果同帧到达时只画最新一份，隐藏面板不初始化图表。
        const sketch = document.getElementById('sent-sketch');
        const wasHidden = sketch.hidden;
        try {
            sketch.hidden = true;
            renderSentChart(sentData);
            sentChartDirty = false;
        } catch (error) {
            sketch.hidden = wasHidden;
            document.getElementById('sent-chart-sub').textContent = '图表绘制失败，点击刷新重试';
            console.warn('大盘图表未能显示', error);
        }
    });
}
function showSentProgress(message) {
    const preview = document.getElementById('sent-preview');
    preview.hidden = !sentData;
    if (sentData) {
        preview.textContent = `缓存预览 · 数据截至 ${sentData.asOf || '未知'} · ${message}`;
    } else {
        document.getElementById('sent-meta').textContent = message;
        for (const id of ['sent-log', 'sent-bt']) {
            document.getElementById(id).textContent = message;
        }
    }
}
function initSentIfNeeded() {
    prepareSentChart();
    if (sentChart) resizeSentChart();
    if (sentChartDirty) scheduleSentChart();
    return checkSentiment();
}
async function loadSentiment(refresh) {
    const meta = document.getElementById('sent-meta');
    const btn = document.getElementById('sent-refresh');
    if (btn.disabled) return;
    const url = `/api/quant/sentiment` + (refresh ? '?refresh=1' : '');
    return pollScan('sentiment', url, renderSentiment, meta, btn, '首次约10-30秒');
}
function sentClock(iso) {
    const stamp = Date.parse(iso);
    if (!Number.isFinite(stamp)) return '';
    return new Date(stamp + 8 * 3600000).toISOString().slice(5, 19).replace('T', ' ');
}
function renderSentiment(payload) {
    const useTrend = document.getElementById('sent-rule').value === 'experimental';
    const d = sentimentView(payload, useTrend);
    const first = !sentSnapshot;
    sentSnapshot = payload;
    sentData = d;
    if (!window.echarts) showIndexSketch(d);
    // 广度降级横幅：unavailable=退回指数自身口径（显著标注）；stale=沿用旧缓存+截至日
    // provisional=盘中暂定值披露（诚实性红线 t_73d0235d：盘中值不得冒充收盘定稿）
    const bw = document.getElementById('sent-breadth-warn');
    const bd = d.breadth || {};
    const notices = [];
    if (d.yangSource === 'index_self') {
        notices.push('广度源不可用，阳谱改用指数上涨日占比。原规则统计与广度口径不可直接比较。');
    } else {
        if (bd.historyGapDays > 0) {
            notices.push(`广度截至 ${bd.asOf || '未知'}，历史缺 ${bd.historyGapDays} 个交易日，缺口附近暂停确认原规则信号。`);
        } else if (bd.status === 'stale') {
            notices.push(`广度增量更新失败，沿用截至 ${bd.asOf || '未知'} 的缓存。指数截至 ${d.asOf}。`);
        }
        if (bd.provisionalDate) notices.push(`${bd.provisionalDate} 广度为盘中暂定值，待收盘确认。`);
    }
    bw.hidden = !notices.length;
    bw.textContent = notices.length ? '⚠ ' + notices.join(' ') : '';
    const meta = document.getElementById('sent-meta');
    const yangTag = d.yangSource === 'hs300_breadth'
        ? `阳谱口径 <b>广度·HS300上涨家数占比</b>${bd.asOf && bd.asOf !== d.asOf ? `（广度截至 ${esc(bd.asOf)}）` : ''}${bd.provisionalDate ? ' <span style="color:var(--amber)">盘中暂定值</span>' : ''}`
        : `阳谱口径 <b style="color:var(--amber)">指数自身（降级）</b>`;
    const source = d.indexSource === 'tencent' ? '腾讯' : d.indexSource === 'sina' ? '新浪' : '';
    const quoteTime = sentClock(d.indexTime), generated = sentClock(d.generatedAt);
    meta.innerHTML = metaHTML([
        `数据截至 <b>${esc(d.asOf)}</b>`, esc(d.index),
        quoteTime ? `${source}指数时间 <b>${quoteTime}</b>` : source && `指数来自${source}`,
        generated && `计算时间 ${generated}（北京时间）`, `窗口 <b>${d.series.length}</b> 个交易日`,
        yangTag, useTrend ? '趋势确认（实验）' : '原规则',
        d.intraday && !d.indexPending ? '盘中行情，收盘后确认信号' : '',
        d.forceAsOf && d.forceAsOf !== d.asOf ? `力道截至 ${esc(d.forceAsOf)}` : '',
        d.forceSource === 'none' && !useTrend ? '力道缺失，原规则仅用双重确认' : '',
        d.forcePending && !useTrend ? '当日资金流待补齐，原规则暂停确认' : '',
    ]);
    const L = d.latest;
    const noForce = d.forceSource === 'none';
    const forceTxt = L.force == null ? (noForce ? '源不可达' : '—') : (L.force > 0 ? '+' : '') + L.force.toFixed(2) + '%';
    document.getElementById('sent-kpi').innerHTML = `
        <div class="k"><div class="l">${d.intraday ? '盘中' : '收盘'}（${L.date.slice(5)}）</div><div class="v">${L.close}</div></div>
        <div class="k"><div class="l">趋势线（MA20）</div><div class="v" style="color:${L.trendRed ? 'var(--red)' : 'var(--green)'}">${L.trendRed ? '红 · 多头' : '绿 · 空头'}</div></div>
        <div class="k"><div class="l">阳谱 / 阴谱</div><div class="v"><span style="color:var(--red)">${L.yang.toFixed(1)}%</span> / <span style="color:var(--green)">${L.yin.toFixed(1)}%</span></div></div>
        <div class="k"><div class="l">机构力道（3日EMA）</div><div class="v" style="color:${L.force == null ? 'var(--muted-2)' : (L.force > 0 ? 'var(--red)' : 'var(--green)')};${noForce ? 'font-size:13px' : ''}">${forceTxt}</div></div>`;
    // 图例：阳谱/阴谱用实心点，机构力道用空心环，避免同色歧义
    const ring = (c) => `<span class="dot" style="background:transparent;border:2px solid ${c};width:8px;height:8px"></span>`;
    document.getElementById('sent-legend').innerHTML = noForce ? `
        <span><span class="dot" style="background:var(--red)"></span>阳谱 ${L.yang.toFixed(1)}%</span>
        <span><span class="dot" style="background:var(--green)"></span>阴谱 ${L.yin.toFixed(1)}%</span>
        <span style="color:var(--amber)">▲金手指 / ▼银手指（${useTrend ? "趋势确认" : "趋势+阳谱双确认"}）</span>
        <span style="color:var(--muted-2)">机构力道源暂不可达</span>` : `
        <span><span class="dot" style="background:var(--red)"></span>阳谱 ${L.yang.toFixed(1)}%</span>
        <span><span class="dot" style="background:var(--green)"></span>阴谱 ${L.yin.toFixed(1)}%</span>
        <span>${ring('var(--red)')}机构吸筹力道</span>
        <span>${ring('var(--green)')}机构抛压力道</span>
        <span style="color:var(--amber)">▲金手指 / ▼银手指</span>`;
    scheduleSentChart();
    // 智能点金表（近14日，最新两列高亮圈注）
    const tb = d.table;
    let html = '<tr><th scope="col">日期</th>' + tb.map(r => `<th scope="col" aria-label="${esc(r.date)}">${esc(r.date.slice(5))}</th>`).join('') + '</tr>';
    html += '<tr><th scope="row" class="rowlab">指数</th>' + tb.map(r =>
        `<td>${r.close ?? '—'}</td>`).join('') + '</tr>';
    html += '<tr><th scope="row" class="rowlab">力道</th>' + tb.map(r =>
        `<td>${r.force == null ? '—' : (r.force > 0 ? '+' : '') + r.force.toFixed(2) + '%'}</td>`).join('') + '</tr>';
    html += '<tr class="yang"><th scope="row" class="rowlab">阳谱</th>' + tb.map((r, i) =>
        `<td class="${i >= tb.length - 2 ? 'hot' : ''}">${r.yang.toFixed(0)}%</td>`).join('') + '</tr>';
    html += '<tr class="yin"><th scope="row" class="rowlab">阴谱</th>' + tb.map((r, i) =>
        `<td class="${i >= tb.length - 2 ? 'hot' : ''}">${r.yin.toFixed(0)}%</td>`).join('') + '</tr>';
    document.getElementById('sent-table').innerHTML = html;
    // 默认滚到最右：最新两列（高亮）首屏可见
    const tw = document.querySelector('.sent-table-wrap');
    if (tw && first) tw.scrollLeft = tw.scrollWidth;
    document.getElementById('sent-note').textContent = useTrend
        ? '实验规则只看指数收盘。金手指要求上穿 MA20、仍低于 MA120 且高于 5 日前，银手指反向。每次符合条件的穿越各记一次，阳谱和机构力道只作背景。'
        : d.note || '';
    // 信号日志
    document.getElementById('sent-log-sub').textContent = `共 ${d.signals.length} 条`;
    document.getElementById('sent-log').innerHTML = d.signals.length ? d.signals.map(s => `
        <div class="sent-log-item ${s.type === 'risk' ? 'risk' : 'opp'}">
            <div class="head"><span class="dot"></span>${s.type === 'risk' ? '大盘风险' : '大盘机会'}
                <span class="tag">【${esc(s.tag)}】</span>${s.finger ? `<span class="finger ${/gold|金/.test(s.finger) ? 'finger-gold' : 'finger-silver'}">${esc(s.finger)}</span>` : ''}
                <span class="date">${s.date}</span></div>
            <div>${esc(s.text)}</div>
        </div>`).join('') : `<div class="empty-state"><div class="t">窗口内暂无信号</div><div class="s">${useTrend ? '满足趋势确认条件后在此记录' : '金手指、银手指与反弹信号触发后在此记录'}</div></div>`;
    // 近三年回测
    const bt = d.backtest;
    document.getElementById('sent-bt-sub').textContent = `${d.index} · ${bt.sample_start} ~ ${bt.sample_end}`;
    document.getElementById('sent-bt').innerHTML = segBtHTML(d);
}
function sentimentView(snapshot, useTrend) {
    if (!useTrend) return snapshot;
    const exp = snapshot.experimental;
    return {...snapshot, signals: exp.signals,
        series: snapshot.series.map((row, i) => ({...row, finger: exp.markers[i]}))};
}
document.getElementById('sent-rule').addEventListener('change', () => {
    if (sentSnapshot) renderSentiment(sentSnapshot);
});

// 分段回测表：全量/双重确认段/三重确认段各报一行，n<10 带 ⚠样本不足
function segBtHTML(d) {
    const bt = d.backtest, g = bt.gold, s = bt.silver;
    const rb = d.randomBaseline || {};
    const esc2 = (x) => (x == null ? '—' : x);
    const exp = d.experimental;
    const baseline = b => `<tr><td class="rowlab">全部交易日基线</td><td>${b.days}</td>
        <td>上涨 ${b.up_prob ?? '—'}% / 下跌 ${b.down_prob ?? '—'}%</td><td colspan="2">同窗口可评估交易日</td></tr>`;
    function row(label, r, isGold) {
        const cls = isGold ? 'up' : 'down';
        if (!r || !r.count) {
            return `<tr><td class="rowlab">${label}</td><td class="warncell" colspan="4">暂无满 20 个交易日的样本</td></tr>`;
        }
        const warn = r.count < 10 ? ' <span style="color:var(--amber)">⚠样本不足</span>' : '';
        return `<tr><td class="rowlab">${label}</td>` +
            `<td><b class="${cls}">${r.hits}/${r.count}</b>${warn}</td>` +
            `<td><b class="${cls}">${r.hit_prob}%</b><br><small style="color:var(--muted)">95%CI ${r.ci}</small></td>` +
            `<td>${r.avg > 0 ? '+' : ''}${r.avg}%</td>` +
            `<td>${isGold ? esc2(r.max_up) + '% / ' + esc2(r.min_up) + '%' : esc2(r.max_down) + '% / ' + esc2(r.min_down) + '%'}</td></tr>`;
    }
    const grp = (t) => `<tr class="grp"><td colspan="5">${t}</td></tr>`;
    function coverage(window) {
        const c = window.coverage;
        if (!c) return '';
        const basis = d.yangSource === 'hs300_breadth' ? '沪深300广度' : '指数自身（降级）';
        return `<tr><td colspan="5">阳谱 · ${basis} ｜ 已收盘 ${c.days} 日，广度有效 ${c.breadthDays} 日，力道有效 ${c.forceDays} 日</td></tr>`;
    }
    let html = `<div class="table-scroll" style="overflow-x:auto"><table class="sent-seg" aria-label="金手指银手指分段回测表">` +
        `<thead><tr><th>口径</th><th>命中/样本</th><th>方向命中率<br><small>金=后20日上涨 / 银=后20日下跌</small></th><th>20日均幅</th><th>最好/最差</th></tr></thead><tbody>` +
        grp(`近${bt.years}年窗口（截至 ${bt.sample_end}）`) + coverage(bt) +
        row('金手指 · 原规则', g, true) +
        row('└ 双重确认段', g.segments && g.segments.double, true) +
        row('└ 三重确认段', g.segments && g.segments.triple, true) +
        row('银手指 · 原规则', s, false) +
        row('└ 双重确认段', s.segments && s.segments.double, false) +
        row('└ 三重确认段', s.segments && s.segments.triple, false) +
        row('金手指 · 趋势确认', exp.gold, true) +
        row('银手指 · 趋势确认', exp.silver, false) + baseline(rb);
    if (bt.long && bt.long.silver) {
        const lg = bt.long.gold, ls = bt.long.silver, lb = bt.long.baseline || {};
        html += grp(`近${bt.long.years || 5}年长窗口（两种规则对照）`) + coverage(bt.long) +
            row('金手指 · 原规则', lg, true) +
            row('银手指 · 原规则', ls, false) +
            row('金手指 · 趋势确认', exp.long.gold, true) +
            row('银手指 · 趋势确认', exp.long.silver, false) + baseline(lb);
    }
    html += '</tbody></table></div>';
    return html;
}
function renderSentChart(d) {
    const el = document.getElementById('sent-chart');
    if (!sentChart) sentChart = echarts.init(el);
    const T = JTTheme.colors(), rgba = JTTheme.toRgba;   // 图表色运行时读 token
    const rows = d.series;
    const dates = rows.map(r => r.date);
    // ECharts candlestick 数据序：[open, close, low, high]
    const ohlc = rows.map(r => [r.open, r.close, r.low, r.high]);
    const yang = rows.map(r => r.yang);
    const yin = rows.map(r => r.yin);
    const force = rows.map(r => r.force);
    const fingers = rows.map((r, i) => r.finger ? {
        coord: [r.date, r.close], value: r.finger === 'gold' ? '▲' : '▼',
        itemStyle: { color: r.finger === 'gold' ? T.warn : T.muted2 },
        label: { color: r.finger === 'gold' ? T.amber : T.textSoft }
    } : null).filter(Boolean);
    const trendAreas = [];
    let segStart = null, segRed = null;
    rows.forEach((r, i) => {
        if (segRed === null || r.trendRed !== segRed) {
            if (segStart !== null) trendAreas.push([{ xAxis: dates[segStart], itemStyle: { color: rgba(segRed ? T.red : T.green, T.dark ? 0.13 : 0.06) } }, { xAxis: dates[i - 1] }]);
            segStart = i; segRed = r.trendRed;
        }
    });
    if (segStart !== null) trendAreas.push([{ xAxis: dates[segStart], itemStyle: { color: rgba(segRed ? T.red : T.green, T.dark ? 0.13 : 0.06) } }, { xAxis: dates[dates.length - 1] }]);
    const markPtsAll = rows.map((r, i) => r.mark ? {
        coord: [r.date, r.force], value: r.mark,
        itemStyle: { color: r.mark === '吸' ? T.red : (r.mark === '减' ? T.green : T.warn) }
    } : null).filter(Boolean);
    // 窄屏抽稀标注防重叠（保留最近一个），桌面全显
    const narrow = el.clientWidth < 560;
    // 自动更新时保留用户正在查看的区间，首次绘图或切换屏幕宽度才使用默认比例。
    const zoom = sentNarrow === narrow ? sentChart.getOption?.().dataZoom?.[0] : null;
    sentNarrow = narrow;
    const markPts = narrow ? markPtsAll.filter((_, i) => i % 3 === 0 || i === markPtsAll.length - 1) : markPtsAll;
    sentChart.setOption({
        animation: false,
        axisPointer: { link: [{ xAxisIndex: 'all' }] },
        tooltip: { trigger: 'axis', axisPointer: { type: 'cross' }, confine: true, backgroundColor: T.dark ? T.panel2 : 'rgba(255,255,255,0.96)', borderColor: T.line, textStyle: { color: T.text },
            formatter: (ps) => {
                const i = ps[0].dataIndex, r = rows[i];
                let t = `<b>${r.date}</b><br>${d.intraday && d.asOf === r.date ? '盘中' : '收盘'} ${r.close} · MA20 ${r.ma20 ?? '—'}<br>`;
                t += `<span style="color:${T.red}">阳谱 ${r.yang.toFixed(1)}%</span> / <span style="color:${T.green}">阴谱 ${r.yin.toFixed(1)}%</span><br>`;
                t += `机构力道 ${r.force == null ? '—（无资金流数据）' : r.force.toFixed(2) + '%'}`;
                if (r.mark) t += ` · 标记【${r.mark}】`;
                if (r.finger) t += `<br><b style="color:var(--amber)">${r.finger === 'gold' ? '▲ 金手指' : '▼ 银手指'}</b>`;
                return t;
            } },
        grid: [
            { left: narrow ? 44 : 52, right: 14, top: 24, height: '34%' },
            { left: narrow ? 44 : 52, right: 14, top: '48%', height: '18%' },
            { left: narrow ? 44 : 52, right: 14, top: '72%', height: '20%' }
        ],
        xAxis: [
            { type: 'category', data: dates, gridIndex: 0, axisLabel: { show: false }, axisTick: { show: false }, boundaryGap: true },
            { type: 'category', data: dates, gridIndex: 1, axisLabel: { show: false }, axisTick: { show: false }, boundaryGap: true },
            { type: 'category', data: dates, gridIndex: 2, axisLabel: { fontSize: 10, color: T.axis, formatter: v => v.slice(5) }, axisLine: { lineStyle: { color: T.lineStrong } }, axisTick: { show: false }, boundaryGap: true }
        ],
        yAxis: [
            { gridIndex: 0, scale: true, axisLabel: { fontSize: 10, color: T.axis }, splitLine: { lineStyle: { color: T.grid } } },
            { gridIndex: 1, min: 0, max: 100, axisLabel: { fontSize: 10, color: T.axis, formatter: '{value}%' }, splitLine: { lineStyle: { color: T.grid } } },
            { gridIndex: 2, scale: true, axisLabel: { fontSize: 10, color: T.axis, formatter: '{value}%' }, splitLine: { lineStyle: { color: T.grid } } }
        ],
        dataZoom: [
            { type: 'inside', xAxisIndex: [0, 1, 2], start: zoom?.start ?? (narrow ? 40 : 0), end: zoom?.end ?? 100 },
            { type: 'slider', xAxisIndex: [0, 1, 2], bottom: 2, height: narrow ? 22 : 16, borderColor: T.line, fillerColor: rgba(T.accent, T.dark ? 0.2 : 0.12), handleStyle: { color: T.accent }, textStyle: { color: T.axis }, handleSize: narrow ? '110%' : '80%' }
        ],
        series: [
            { name: '上证指数', type: 'candlestick', data: ohlc, xAxisIndex: 0, yAxisIndex: 0,
              itemStyle: { color: T.red, color0: T.green, borderColor: T.red, borderColor0: T.green },
              markArea: { silent: true, data: trendAreas },
              markPoint: { symbol: 'triangle', symbolSize: narrow ? 14 : 12, data: fingers.map(f => ({ ...f, symbolRotate: f.value === '▼' ? 180 : 0 })), label: { show: false } } },
            { name: 'MA20', type: 'line', data: rows.map(r => r.ma20), xAxisIndex: 0, yAxisIndex: 0, symbol: 'none', lineStyle: { width: 1.2, color: T.warn, type: 'dashed' } },
            { name: '阳谱', type: 'line', data: yang, xAxisIndex: 1, yAxisIndex: 1, symbol: 'none', lineStyle: { width: 1, color: T.red }, areaStyle: { color: rgba(T.red, 0.30) }, stack: 'spec' },
            { name: '阴谱', type: 'line', data: yin, xAxisIndex: 1, yAxisIndex: 1, symbol: 'none', lineStyle: { width: 0 }, areaStyle: { color: rgba(T.green, 0.30) }, stack: 'spec' },
            { name: '机构力道', type: 'bar', data: force.map(v => v == null ? null : { value: v, itemStyle: { color: v >= 0 ? T.red : T.green } }), xAxisIndex: 2, yAxisIndex: 2, barMaxWidth: 7,
              markPoint: { symbol: 'circle', symbolSize: 1, data: markPts, label: { show: true, position: 'top', fontSize: 10, fontWeight: 700, formatter: p => p.value, color: T.textSoft } },
              markLine: { silent: true, symbol: 'none', lineStyle: { color: T.lineStrong, type: 'dashed' }, data: [{ yAxis: 0 }], label: { show: false } } }
        ]
    }, true);
    document.getElementById('sent-chart-sub').textContent = `日K + MA20 · 红带=趋势多头区 绿带=空头区`;
}
document.getElementById('sent-refresh').addEventListener('click', () => loadSentiment(true));
document.getElementById('sent-retry').addEventListener('click', () => { document.getElementById('sent-err').hidden = true; loadSentiment(true); });
let sentNarrow = null;
function resizeSentChart() {
    const el = document.getElementById('sent-chart');
    if (!sentChart || !el.clientWidth || !el.clientHeight) return;
    if (sentChart.getWidth() === el.clientWidth && sentChart.getHeight() === el.clientHeight) return;
    sentChart.resize();
    if (sentData && sentNarrow !== (el.clientWidth < 560)) scheduleSentChart();
}
function watchSize(id, resize) {
    if (typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(resize).observe(document.getElementById(id));
    } else {
        window.addEventListener('resize', resize);
    }
}
watchSize('sent-chart', resizeSentChart);

// 只在画布可见时绘制最新标的。切股、关闭、切换扫描范围都会作废之前的请求。
let chipRequest = null, chipFrame = false, chipOpener;
function closeChipDetail(restoreFocus = false) {
    chipRequest?.controller.abort();
    chipRequest = CHIP_LAST = null;
    document.getElementById('chip-detail').style.display = 'none';
    if (restoreFocus) {
        const target = chipOpener?.isConnected ? chipOpener : document.getElementById('chip-symbol');
        target.focus?.();
    }
    chipOpener = null;
}
function scheduleChipChart() {
    if (!CHIP_LAST || chipFrame) return;
    chipFrame = true;
    requestAnimationFrame(() => {
        chipFrame = false;
        const canvas = document.getElementById('chip-canvas');
        if (!CHIP_LAST || !canvas.clientWidth) return;
        drawChipChart(CHIP_LAST.dist, CHIP_LAST.close, CHIP_LAST.peak, CHIP_LAST.previous, CHIP_LAST.shift);
        canvas.style.visibility = 'visible';
    });
}
watchSize('chip-canvas', scheduleChipChart);
async function showChipDetail(symbol, name) {
    if (chipRequest?.symbol === symbol) return;
    chipRequest?.controller.abort();
    const controller = new AbortController();
    chipRequest = { symbol, controller };
    CHIP_LAST = null;
    document.getElementById('chip-canvas').style.visibility = 'hidden';
    const box = document.getElementById('chip-detail');
    box.style.display = 'block';
    document.getElementById('chip-detail-title').innerHTML = `<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 8h20 M2 16h20 M2 4v16 M22 4v16 M7 4v4 M17 8v4 M7 16v4 M12 4v4"/></svg> ${esc(name)}（${esc(symbol)}）筹码分布`;
    document.getElementById('chip-detail-sub').textContent = '计算中...';
    document.getElementById('chip-detail-metrics').innerHTML = '';
    document.getElementById('chip-detail-shift').innerHTML = '';
    chipOpener = document.activeElement?.closest?.('[data-chip-row], #chip-search input, #chip-search button');
    box.focus?.({preventScroll:true});
    box.scrollIntoView({block:'start'});
    try {
        const d = await fetchJSON(`/api/quant/chip/detail?symbol=${encodeURIComponent(symbol)}`,
            { signal: controller.signal });
        if (controller.signal.aborted) return;
        const m = d.metrics;
        document.getElementById('chip-detail-sub').innerHTML =
            [`行情日期 ${d.asOf || '—'}`, `日线价格 ${d.close}`, `峰值价 ${m.peak_price}`, `90%集中 ${m.conc_90}%`, `综合评分 ${m.score}${m.pass ? '（达标）' : ''}`,
             d.previous ? `对比 ${d.previous.date}：收盘 ${d.previous.close} / 旧峰 ${d.previous.metrics.peak_price}` : '历史不足，暂无上一日对比']
            .map(t => `<span class="sub-item">${esc(t)}</span>`).join('');
        const items = [
            ['90%集中度', m.conc_90 + '%'], ['70%集中度', m.conc_70 + '%'],
            ['主峰占比（±2σ）', m.peak_ratio + '%'], ['峰度', m.kurtosis],
            ['偏度', m.skewness], ['中心偏离', m.center_offset + '%'],
        ];
        document.getElementById('chip-detail-metrics').innerHTML = items.map(i =>
            `<div class="detail-item"><div class="k">${i[0]}</div><div class="v">${i[1]}</div></div>`).join('');
        document.getElementById('chip-detail-shift').innerHTML = shiftCard(d.chipShift);
        CHIP_LAST = { dist: d.distribution, close: d.close, peak: m.peak_price, previous: d.previous, shift: d.chipShift };
        scheduleChipChart();
    } catch (e) {
        if (!controller.signal.aborted) document.getElementById('chip-detail-sub').textContent = '加载失败：' + e.message;
    } finally {
        if (chipRequest?.controller === controller) chipRequest = null;
    }
}

function drawChipChart(dist, currentPrice, peakPrice, previous = null, shift = null) {
    const canvas = document.getElementById('chip-canvas');
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = 300;
    canvas.width = w * dpr; canvas.height = h * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const narrow = w < 420;
    const padL = narrow ? 44 : 56, padR = 16, padT = 16, padB = 28;
    const priorDist = previous?.distribution || [];
    const prices = dist.concat(priorDist).map(p => p.price);
    const pMin = Math.min(...prices), pMax = Math.max(...prices);
    const maxRatio = Math.max(...dist.concat(priorDist).map(p => p.ratio)) * 1.15 || 1;
    // 两日共用同一 x/y 比例尺，禁止各自归一化制造“新峰”错觉。
    const x = price => padL + (price - pMin) / (pMax - pMin || 1) * (w - padL - padR);
    const y = ratio => h - padB - ratio / maxRatio * (h - padT - padB);

    const T = JTTheme.colors();
    const accent = T.accent;
    if (shift?.available) {
        const left = x(Math.max(pMin, shift.lower)), right = x(Math.min(pMax, shift.upper));
        ctx.fillStyle = JTTheme.toRgba(accent, .13);
        ctx.fillRect(left, padT, right - left, h - padT - padB);
    }
    const barW = Math.max(1, (w - padL - padR) / Math.max(dist.length, priorDist.length, 1) / (priorDist.length ? 2 : 1) - 1);
    priorDist.forEach(p => {
        ctx.fillStyle = T.muted;
        ctx.fillRect(x(p.price) - barW - 0.5, y(p.ratio), barW, h - padB - y(p.ratio));
    });
    dist.forEach(p => {
        const inBand = shift?.available ? p.price >= shift.lower && p.price <= shift.upper :
            Math.abs(p.price - peakPrice) < (pMax - pMin) * 0.03;
        ctx.fillStyle = inBand ? T.warn : accent;
        ctx.fillRect(x(p.price) + (priorDist.length ? 0.5 : -barW / 2), y(p.ratio), barW, h - padB - y(p.ratio));
    });
    if (previous?.metrics?.peak_price != null) {
        ctx.strokeStyle = T.muted; ctx.setLineDash([2, 3]); ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(x(previous.metrics.peak_price), padT); ctx.lineTo(x(previous.metrics.peak_price), h - padB); ctx.stroke();
    }
    ctx.strokeStyle = T.warn; ctx.setLineDash([5, 4]); ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(x(peakPrice), padT); ctx.lineTo(x(peakPrice), h - padB); ctx.stroke();
    const red = T.red;
    ctx.strokeStyle = red; ctx.setLineDash([]);
    ctx.beginPath(); ctx.moveTo(x(currentPrice), padT); ctx.lineTo(x(currentPrice), h - padB); ctx.stroke();
    ctx.strokeStyle = T.line; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(padL, h - padB); ctx.lineTo(w - padR, h - padB); ctx.stroke();
    ctx.fillStyle = T.axis; ctx.font = '11px sans-serif';
    const ticks = narrow ? 3 : 4;
    for (let i = 0; i <= ticks; i++) {
        const price = pMin + (pMax - pMin) * i / ticks;
        const tx = x(price);
        ctx.textAlign = i === 0 ? 'left' : (i === ticks ? 'right' : 'center');
        ctx.fillText(price.toFixed(2), tx, h - 10);
    }
    ctx.textAlign = 'left';
    const legend = [
        { c: T.warn, t: (narrow ? '峰 ' : '当前峰 ') + peakPrice },
        { c: red, t: (narrow ? '现 ' : '现价 ') + currentPrice },
    ];
    if (previous) legend.push({ c: T.muted, t: narrow ? '灰=前日' : `灰柱=${previous.date}` });
    ctx.font = '11px sans-serif';
    legend.forEach((g, i) => {
        const tw = ctx.measureText(g.t).width;
        ctx.fillStyle = g.c;
        ctx.fillText(g.t, w - padR - tw, padT + 12 + i * 15);
    });
}

// ---------- 5. 实验室（原 /lab 页并入） ----------
let LAB_RESULT = null, LAB_DBINFO = null, labCurrentCode = null;
let labKChart = null, labKSeries = null, labEqChart = null, labEqSeries = null;
let labInited = false, labChartsReady = false, labLoadSeq = 0;
let labSelection = null, labDrawn = null;
const lab$ = (id) => document.getElementById(id);
const labFmt = (v, suffix = "", dp = 2) => (v === null || v === undefined) ? "—" : Number(v).toFixed(dp) + suffix;
const labCls = (v) => v > 0 ? "gain" : (v < 0 ? "loss" : "mono");
function labCell(v, suffix, dp) {
    const t = labFmt(v, suffix, dp);
    const c = (suffix === "%") ? labCls(v) : "mono";
    return `<span class="${c}">${t}</span>`;
}
function labError(msg, retry = false) {
    lab$("lab-err-text").textContent = msg;
    lab$("lab-retry").hidden = !retry;
    lab$("lab-err").classList.add("show");
}
lab$("lab-retry").addEventListener("click", () => {
    labInited = true;
    loadLab();
});
function labInvalid(input, message) {
    labError(message);
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", "lab-err-text");
    input.focus?.();
}
function clearLabValidation() {
    document.querySelectorAll('#lab-ctrl input[aria-invalid]').forEach(el => {
        el.removeAttribute('aria-invalid');
        el.removeAttribute('aria-describedby');
    });
}
lab$("lab-ctrl").addEventListener("input", clearLabValidation);
lab$("lab-err-close").addEventListener("click", () => lab$("lab-err").classList.remove("show"));

const labTransfer = {none:"股票过户费另计", sh:"沪市过户费已含，深市另计", sz:"深市过户费已含，沪市另计", both:"已含沪深过户费"};
const labMoneyFmt = new Intl.NumberFormat("zh-CN", {minimumFractionDigits:2, maximumFractionDigits:2});
const labMoney = value => Number.isFinite(value) ? labMoneyFmt.format(value) : "—";
const labPrice = value => Number.isFinite(value) ? +value.toFixed(6) : "—";
function readLabCosts() {
    const costs = {transfer_included:lab$("lab-transfer-included").value};
    const inputs = [
        ["initial_cash", "lab-initial-cash", "每只本金"],
        ["commission_bps", "lab-commission", "全佣"],
        ["min_commission", "lab-min-commission", "每笔最低佣金"],
        ["slippage_bps", "lab-slippage", "单边滑点"],
    ];
    for (const [key, id, label] of inputs) {
        const input = lab$(id);
        const value = Number(input.value);
        const scale = Math.round(1 / Number(input.step));
        if (!input.value.trim() || !Number.isFinite(value) || value < Number(input.min)
            || value > Number(input.max) || Math.round(value * scale) / scale !== value) {
            lab$("lab-cost-settings").open = true;
            labInvalid(input, `${label}应在 ${input.min} 至 ${input.max} 之间，最多 ${Math.log10(scale)} 位小数。`);
            return null;
        }
        costs[key] = value;
    }
    return costs;
}

function labHasCosts() {
    // 只能依据已返回的快照判断计费方式，输入框中的值仅供下一次手动运行。
    return LAB_RESULT?.params?.cost_model === "cn_cash_v1" && LAB_RESULT.params.costs
        && LAB_RESULT.stocks.every(s => s.costs && Array.isArray(s.orders));
}

function renderLabMethod() {
    const ready = LAB_RESULT?.ready && LAB_RESULT.stocks?.length;
    const legacy = !!ready && !labHasCosts();
    const note = lab$("lab-result-note");
    note.classList.toggle("legacy", legacy);
    lab$("lab-ret-label").textContent = legacy ? "区间收益" : "区间净收益";
    lab$("lab-hold-label").textContent = legacy ? "买入持有" : "买入持有净收益";
    lab$("lab-win-label").textContent = legacy ? "胜率" : "平仓胜率";
    lab$("lab-count-label").textContent = legacy ? "笔数" : "平仓笔数";
    if (!ready) {
        note.textContent = "";
    } else if (legacy) {
        note.textContent = "旧版结果仅按统一费率和滑点估算，未按新规则分项计费。请重新运行回测。";
    } else {
        const c = LAB_RESULT.params.costs;
        const mode = LAB_RESULT.mode === "adaptive" ? "自适应逐日选参" : "固定均线";
        note.textContent = `本次结果 · ${mode} · 每只本金 ${labMoney(c.initial_cash)} 元 · 全佣万分之 ${c.commission_bps}，每笔最低 ${c.min_commission} 元 · 单边滑点万分之 ${c.slippage_bps} · ${labTransfer[c.transfer_included] || labTransfer.none}。`
            + "收盘产生信号，下个有效交易日按开盘价计滑点成交。每手 100 股或份，年化按 252 个交易日计算。买入持有按相同规则在首个有效开盘买入。期末持仓按收盘价估值，不预扣卖出费。";
    }
}

function renderLabCosts(stock) {
    const panel = lab$("lab-cost-report");
    panel.hidden = !stock || !labHasCosts();
    if (panel.hidden) return;
    const {costs, metrics, orders} = stock;
    const totals = [
        ["区间净收益", labCell(metrics.total_return,"%")],
        ["同股数毛收益", labCell(metrics.gross_return,"%")],
        ["总成本（元）", labMoney(costs.total)],
        ["期末权益（元）", labMoney(metrics.ending_value)],
    ];
    lab$("lab-cost-totals").innerHTML = totals.map(([key,value]) => `<div><dt>${key}</dt><dd>${value}</dd></div>`).join("");
    lab$("lab-cost-items").innerHTML = [
        ["佣金", costs.commission], ["印花税", costs.stamp_tax], ["另付过户费", costs.transfer_fee],
        ["税费合计", costs.fees], ["滑点估算", costs.slippage],
    ].map(([key,value]) => `<span>${key} ${labMoney(value)} 元</span>`).join("");
    lab$("lab-orders-label").textContent = `逐笔成交（${orders.length} 笔）`;
    lab$("lab-order-rows").innerHTML = orders.map(o => {
        const buy = o.side === "buy";
        return `<tr><td>${esc(o.date)}</td><td class="${buy ? 'gain' : 'loss'}">${buy ? '买入' : '卖出'}</td>
            <td>${esc(o.quantity)}</td><td>${labPrice(o.reference_price)}</td><td>${labPrice(o.price)}</td>
            ${[o.amount,o.commission,o.stamp_tax,o.transfer_fee,o.fees,o.slippage,o.cash_after].map(v => `<td>${labMoney(v)}</td>`).join("")}
            <td>${esc(o.signal_date)}</td><td>${esc(o.ma)}</td></tr>`;
    }).join("") || emptyRow(14, "本期没有成交");
}

function labPalette(T) {
    return {
        base: {
            layout: { background: { color: T.panel }, textColor: T.textSoft, fontSize: 11 },
            grid: { vertLines: { color: T.grid }, horzLines: { color: T.grid } },
            rightPriceScale: { borderColor: T.line },
            timeScale: { borderColor: T.line },
        },
        candles: {
            upColor: T.red, downColor: T.green,
            borderUpColor: T.red, borderDownColor: T.green,
            wickUpColor: T.red, wickDownColor: T.green,
        },
        equity: {
            lineColor: T.accent, topColor: JTTheme.toRgba(T.accent, .25),
            bottomColor: JTTheme.toRgba(T.accent, T.dark ? .05 : .02),
        },
    };
}

function updateLabTheme() {
    const T = JTTheme.colors();
    const { base, candles, equity } = labPalette(T);
    labKChart.applyOptions(base);
    labEqChart.applyOptions(base);
    labKSeries.applyOptions(candles);
    labEqSeries.applyOptions(equity);
    if (labDrawn) updateLabMarkers(labDrawn, T);
}

function ensureLabCharts(width, T) {
    if (labChartsReady) return;
    const { base, candles, equity } = labPalette(T);
    const opts = { ...base, width, timeScale: { ...base.timeScale, rightOffset: 4 }, crosshair: { mode: 0 } };
    labKChart = LightweightCharts.createChart(lab$("lab-kline-chart"), { ...opts, height: 300 });
    labKSeries = labKChart.addCandlestickSeries(candles);
    labEqChart = LightweightCharts.createChart(lab$("lab-equity-chart"), { ...opts, height: 150 });
    labEqSeries = labEqChart.addAreaSeries({ ...equity, lineWidth: 2, priceLineVisible: false });
    let chartWidth = width;
    watchSize('lab-kline-chart', () => {
        const next = lab$("lab-kline-chart").clientWidth;
        if (!next || next === chartWidth) return;
        chartWidth = next;
        labKChart.applyOptions({ width: next });
        labEqChart.applyOptions({ width: next });
    });
    labChartsReady = true;
}

function renderLabStock(code) {
    const s = LAB_RESULT.stocks.find(x => x.code === code);
    if (!s) return;
    labSelection = s;
    labCurrentCode = code;
    document.querySelectorAll("#lab-bt-tbody tr[data-code]").forEach(tr => {
        const selected = tr.dataset.code === code;
        tr.classList.toggle("sel", selected);
        tr.querySelector('button').setAttribute('aria-pressed', String(selected));
    });
    lab$("lab-chart-title").textContent = `${s.code} ${s.name}${s.instrument === "etf" ? " · ETF" : ""}`;
    const m = s.metrics;
    const current = labHasCosts();
    lab$("lab-chart-meta").textContent = [
        s.range.join(" 至 "), s.source,
        s.candles?.at(-1)?.c != null && `末日收盘价 ${s.candles.at(-1).c}${s.equity?.at(-1)?.v != null ? ' · 期末资金 ' + labMoney(s.equity.at(-1).v) + ' 元' : ''}`, s.adaptive && `期末 MA${s.adaptive.ma} ${s.adaptive.bucket || ""}`,
        !current && `区间收益 ${labFmt(m.total_return,"%")}`,
        `买入持有${current ? "净收益" : ""} ${labFmt(m.buy_hold_return,"%")}`, `最大回撤 ${labFmt(m.max_drawdown,"%")}`,
        m.open_count ? "期末持仓中" : "期末空仓",
        m.skipped_buys && `有 ${m.skipped_buys} 天资金不足一手，跳过买入`,
        m.skipped_sells && `有 ${m.skipped_sells} 天可用现金加卖出金额不足以支付税费，跳过卖出`,
    ].filter(Boolean).join(" · ");
    renderLabCosts(s);
    drawLabStock();
}

// 成绩表先显示。行情、组件、容器任一晚到，都只绘制最后选择的那只股票。
function drawLabStock() {
    const s = labSelection;
    if (!s || labDrawn === s || !window.LightweightCharts) return;
    const width = lab$("lab-kline-chart").clientWidth;
    if (!width) return;
    try {
        const T = JTTheme.colors();
        ensureLabCharts(width, T);
        const etf = s.instrument === "etf";
        labKSeries.applyOptions({priceFormat:{type:"price", precision:etf ? 3 : 2, minMove:etf ? 0.001 : 0.01}});
        labKSeries.setData(s.candles.map(x => ({ time: x.t, open: x.o, high: x.h, low: x.l, close: x.c })));
        updateLabMarkers(s, T);
        labEqSeries.setData(s.equity.map(x => ({ time: x.t, value: x.v })));
        labKChart.timeScale().fitContent();
        labEqChart.timeScale().fitContent();
        labDrawn = s;
    } catch (e) {
        labError("图表渲染失败：" + e.message);
    }
}

function updateLabMarkers(s, T) {
    const markers = [];
    for (const t of s.trades) {
        markers.push({ time: t.entry_date, position: "belowBar", color: T.red, shape: "arrowUp", text: "买" });
        if (t.status === "Closed" && t.exit_date) markers.push({ time: t.exit_date, position: "aboveBar", color: T.green, shape: "arrowDown", text: "卖" });
    }
    markers.sort((a, b) => a.time < b.time ? -1 : 1);
    labKSeries.setMarkers(markers);
}

function renderLabResult() {
    renderLabMethod();
    if (!LAB_RESULT?.ready || !LAB_RESULT.stocks?.length) {
        labDrawn = labSelection = null;
        renderLabCosts(null);
        lab$("lab-chart-title").textContent = "—";
        lab$("lab-chart-meta").textContent = "";
        if (labChartsReady) {
            labKSeries.setMarkers([]);
            labKSeries.setData([]);
            labEqSeries.setData([]);
        }
        lab$("lab-kpi-time").textContent = "—";
        lab$("lab-kpi-status").innerHTML = `<span class="run-badge info">未运行</span>`;
        lab$("lab-bt-tbody").innerHTML = emptyRow(12, '暂无回测结果', '点击上方「运行回测」，或等定时任务自动执行');
        return;
    }
    const missed = LAB_RESULT.failed?.length || 0;
    const badge = missed ? "info" : "ok";
    lab$("lab-kpi-status").innerHTML = `<span class="run-badge ${badge}">run#${esc(LAB_RESULT.run_id)} · ${esc(LAB_RESULT.trigger)}${missed ? " · " + missed + " 只失败" : ""}</span>`;
    lab$("lab-kpi-time").textContent = LAB_RESULT.generated_at;
    const tb = lab$("lab-bt-tbody");
    const current = labHasCosts();
    tb.innerHTML = LAB_RESULT.stocks.map(s => {
        const m = s.metrics, ad = s.adaptive;
        const maCell = ad ? `<span title="${esc(ad.bucket)}${ad.vol60 ? ' · vol60 ' + esc(ad.vol60) + '% · ER120 ' + esc(ad.er120) : ''}">${esc(ad.ma)}</span>` : "—";
        return `<tr data-code="${esc(s.code)}"><td><button class="link-btn" type="button" aria-pressed="false" aria-label="查看 ${esc(s.name)} 回测明细">${esc(s.name)}</button><small>${esc(s.code)}</small></td>
        <td>${labCell(m.total_return,"%")}</td><td>${current ? labMoney(s.costs.total) : "—"}</td><td>${labCell(m.buy_hold_return,"%")}</td>
        <td>${labCell(m.annual_return,"%")}</td><td><span class="loss">${labFmt(m.max_drawdown,"%")}</span></td>
        <td>${labFmt(m.sharpe,"",2)}</td><td>${labFmt(m.sortino,"",2)}</td>
        <td>${labFmt(m.win_rate,"%",1)}</td><td>${labFmt(current ? m.closed_count : m.trade_count,"",0)}</td><td>${maCell}</td><td>${s.bars}</td></tr>`;
    }).join("");
    tb.querySelectorAll("tr[data-code]").forEach(tr => {
        tr.addEventListener("click", () => renderLabStock(tr.dataset.code));
    });
    const selected = LAB_RESULT.stocks.find(x => x.code === labCurrentCode) || LAB_RESULT.stocks[0];
    if (selected) renderLabStock(selected.code);
}

function renderLabDb() {
    if (!LAB_DBINFO) return;
    lab$("lab-kpi-rows").textContent = LAB_DBINFO.kline_rows.toLocaleString();
    lab$("lab-kpi-size").textContent = LAB_DBINFO.db_size_kb + " KB";
    const sch = (LAB_DBINFO.scheduler || [])[0];
    lab$("lab-kpi-next").textContent = sch && sch.next ? sch.next.replace("T", " ").slice(5, 16) : "未启用";
    lab$("lab-db-codes").innerHTML = LAB_DBINFO.per_code.map(p =>
        `<tr><td>${p.code}</td><td>${p.bars}</td><td>${p.first}</td><td>${p.last}</td><td>${p.source}</td></tr>`
    ).join("") || emptyRow(5, '行情库为空', '运行管线后自动落库');
    lab$("lab-db-runs").innerHTML = LAB_DBINFO.runs.map(r =>
        `<tr><td>${r.run_id}</td><td>${r.ts}</td><td>${esc(r.strategy)}</td><td>${esc(r.params)}</td><td>${r.ok_count}</td><td>${esc(r.note || "—")}</td></tr>`
    ).join("") || emptyRow(6, '暂无运行记录', '每次跑管线会在此留痕');
    const badge = { ok: "ok", error: "err", start: "info", skip: "info" };
    lab$("lab-db-jobs").innerHTML = LAB_DBINFO.jobs.map(j =>
        `<tr><td>${j.ts}</td><td>${esc(j.task)}</td><td><span class="run-badge ${badge[j.status] || 'info'}">${j.status}</span></td><td>${esc(j.detail || "")}</td></tr>`
    ).join("") || emptyRow(4, '暂无日志', '定时任务与手动运行的执行日志在此展示');
}

// 行情库统计和回测结果独立到达，较慢或失败的请求不能阻塞另一块。
async function loadLab() {
    const seq = ++labLoadSeq;
    lab$("lab-retry").hidden = true;
    lab$("lab-err").classList.remove("show");
    const failures = [];
    async function loadPart(path, label, render) {
        try {
            const data = await fetchJSON(path);
            if (seq === labLoadSeq) render(data);
        } catch (e) {
            if (seq !== labLoadSeq) return;
            labInited = false;
            failures.push(label);
            labError(failures.join('、') + '读取失败，已显示的内容可能是上一次结果。', true);
            if (path.endsWith('/result') && !LAB_RESULT) {
                lab$('lab-kpi-status').textContent = '不可用';
                lab$('lab-bt-tbody').innerHTML = emptyRow(12, '未能读取回测结果', '请点「重试读取」，无需重新计算。');
            } else if (!LAB_DBINFO && path.endsWith('/db')) {
                for (const [id, count] of [['lab-db-codes',5],['lab-db-runs',6],['lab-db-jobs',4]])
                    lab$(id).innerHTML = emptyRow(count, '行情库读取失败', '请点「重试读取」。');
            }
        }
    }
    await Promise.all([
        loadPart('/api/lab/result', '回测结果', data => { LAB_RESULT = data; renderLabResult(); }),
        loadPart('/api/lab/db', '行情库统计', data => { LAB_DBINFO = data; renderLabDb(); }),
    ]);
}

function initLabIfNeeded() {
    prepareLabCharts();
    if (labInited) return drawLabStock();
    labInited = true;
    return loadLab();
}

// lab 子 tab（回测结果 / 数据底座）
document.querySelectorAll("[data-labtab]").forEach(btn => {
    btn.addEventListener("click", () => {
        document.querySelectorAll("[data-labtab]").forEach(b => {
            b.classList.toggle("on", b === btn);
            b.setAttribute("aria-selected", b === btn ? "true" : "false");
        });
        lab$("lab-panel-bt").hidden = btn.dataset.labtab !== "bt";
        lab$("lab-panel-db").hidden = btn.dataset.labtab !== "db";
        if (btn.dataset.labtab === "bt") drawLabStock();
    });
});

// 自适应模式不会提交手动周期，切回固定模式后保留原输入。
lab$("lab-inp-adaptive").addEventListener("change", () => {
    const on = lab$("lab-inp-adaptive").checked;
    lab$("lab-inp-fast").disabled = lab$("lab-inp-slow").disabled = on;
    if (lab$("lab-retry").hidden) lab$("lab-err").classList.remove("show");
    lab$("lab-ctrl").classList.toggle("adaptive-on", on);
    lab$("lab-run-hint").textContent = on
        ? "根据波动率和趋势效率逐日选参，关闭自适应后可手动输入均线。"
        : "请输入 2 至 250 的整数，快线小于慢线。";
});

// 手动触发管线
lab$("lab-btn-run").addEventListener("click", async () => {
    if (lab$("lab-btn-run").disabled) return;
    clearLabValidation();
    const adaptive = lab$("lab-inp-adaptive").checked;
    const fast = Number(lab$("lab-inp-fast").value), slow = Number(lab$("lab-inp-slow").value);
    if (!adaptive && !(Number.isInteger(fast) && Number.isInteger(slow) && fast >= 2 && slow > fast && slow <= 250)) {
        const invalidFast = !Number.isInteger(fast) || fast < 2 || fast >= 250;
        labInvalid(lab$(invalidFast ? "lab-inp-fast" : "lab-inp-slow"), "快慢线应为整数，且满足 2 ≤ 快线 < 慢线 ≤ 250。");
        return;
    }
    const costs = readLabCosts();
    if (!costs) return;
    const btn = lab$("lab-btn-run");
    const fields = [...document.querySelectorAll('#lab-ctrl :is(input, select):enabled')];
    fields.forEach(el => { el.disabled = true; });
    btn.disabled = true;
    lab$("lab-run-hint").textContent = adaptive
        ? "管线运行中（自适应：按波动率+ER自动选参）…"
        : `管线运行中（固定 ${fast}/${slow}）…`;
    lab$("lab-err").classList.remove("show");
    try {
        const resp = await fetch(`/api/lab/run`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(adaptive ? {mode: "adaptive", costs} : {mode: "fixed", fast, slow, costs}),
        });
        const d = await resp.json();
        if (!resp.ok) throw new Error(d.detail || resp.status);
        const failed = d.failed?.length || 0;
        lab$("lab-run-hint").textContent = failed
            ? `部分完成，${d.stocks} 只成功，${failed} 只失败（${d.failed.join("、")}）。`
            : `完成：run#${d.run_id}，${d.stocks} 只成功。`;
        await loadLab();
    } catch (e) {
        labError("管线失败：" + e.message);
        lab$("lab-run-hint").textContent = "运行失败，可重试。";
    } finally {
        btn.disabled = false;
        fields.forEach(el => { el.disabled = false; });
    }
});

// ---------- 启动 ----------
// tab.click() 会同步调用扫描逻辑，须等所有面板的状态变量初始化完成。
const loadedScans = new Set();
function loadActivePanel() {
    const tab = document.querySelector('#tab-row .tab-btn.active').dataset.tab;
    if (tab !== 'sentiment') clearTimeout(sentCheckTimer);
    if (tab === 'signals' && document.querySelector('#scan-subtabs .sub-tab-btn.on').dataset.scan === 'overview') return loadOverview();
    cancelOverviewRead();
    if (tab === 'lab') return initLabIfNeeded();
    if (tab === 'sentiment') return initSentIfNeeded();
    const key = tab === 'chip' ? tab : document.querySelector('#scan-subtabs .sub-tab-btn.on').dataset.scan;
    if (key === 'chip' && CHIP_LAST) scheduleChipChart();
    if (loadedScans.has(key)) return;
    loadedScans.add(key);
    // 隐藏面板不争抢后台扫描的两个并发名额。
    return {signal: initSignals, trend: loadTrend, box: loadBox, chip: loadChip}[key](false);
}
let restoringView = true;
restoreQuantView();
restoringView = false;
loadActivePanel();
