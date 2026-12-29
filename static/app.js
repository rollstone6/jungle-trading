// ===== 批次0：集中色板（唯一色值字面量来源；语义色读 :root token） =====
// canvas/SVG/echarts 不认 CSS 变量，必须内联的字面量统一在此管理，禁散落。
// 语义色（gain/loss/warn/info）运行时读 styles.css token，单一真源仍是共享层。
// 黑夜模式（t_712add03）：buildPalette 可重建；主题切换时 refreshPalette 原地刷新
// 同一对象引用（PALETTE.xxx 的运行时引用自动生效），K_MA_COLORS 改为函数取值。
function buildPalette() {
  const cs = getComputedStyle(document.documentElement);
  const t = (name, fallback) => (cs.getPropertyValue(name).trim() || fallback);
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  const p = {
    ink: t("--text", "#111827"),          // K线主图深色线（MA5/EMA12）——暗底自动翻亮
    purple: t("--accent-2", "#8b5cf6"),   // MA10/牛熊线
    gold: dark ? "#e3b341" : "#a16207",   // MA120
    slate: t("--muted-2", "#64748b"),     // MA250
    redBright: t("--red", "#ef4444"),     // 轨道上沿（涨=红语义）
    greenBright: t("--green", "#22c55e"), // 轨道下沿（跌=绿语义）
    white: "#fff",
    gain: t("--gain", "#d92d20"),
    loss: t("--loss", "#0a7d57"),
    warn: t("--warn", "#f59e0b"),
    info: t("--info", "#3b82f6"),
    axis: t("--chart-axis", "#64748b"),
    grid: t("--grid-line", "rgba(217, 226, 236, 0.9)"),
    panel: t("--panel", "#ffffff"),
    text: t("--text", "#121826"),
  };
  // 徽章使用 CSS 渐变，切换主题时无需重新请求行情。
  p.regimeGrad = {
    squeeze: "var(--rg-squeeze-grad)", trending: "var(--rg-trending-grad)",
    ranging: "var(--rg-ranging-grad)", neutral: "var(--rg-neutral-grad)",
  };
  return p;
}
const PALETTE = buildPalette();
function refreshPalette() { Object.assign(PALETTE, buildPalette()); }

function pad(value) {
  return String(value).padStart(2, "0");
}

function updateClock() {
  const clock = document.querySelector("[data-clock]");
  if (!clock) return;
  const now = new Date();
  const cn = new Date(now.toLocaleString("en-US", { timeZone: "Asia/Shanghai" }));
  const text = `${cn.getFullYear()}-${pad(cn.getMonth() + 1)}-${pad(cn.getDate())} ${pad(cn.getHours())}:${pad(cn.getMinutes())}:${pad(cn.getSeconds())}`;
  clock.textContent = text;
}

updateClock();
window.setInterval(updateClock, 1000);

function showToast(message) {
  const toast = document.querySelector("#toast");
  if (!toast) return;
  toast.textContent = message;
  toast.classList.add("show");
  window.setTimeout(() => toast.classList.remove("show"), 3600);
}

function apiUrl(path) {
  const url = new URL(path, window.location.origin);
  return url.toString();
}

function readDecimal(value) {
  const raw = String(value ?? "").trim();
  if (!raw) return null;
  // 只接受完整十进制数字。粘贴时允许正确分组的千分位。
  if (!/^[+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)$/.test(raw)) return NaN;
  const parsed = Number(raw.replace(/,/g, ""));
  return Number.isFinite(parsed) ? parsed : NaN;
}

function pmEsc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function bindManualPositionForm() {
  const form = document.querySelector("[data-manual-position-form]");
  if (!form) return;
  const modal = document.querySelector("[data-position-modal]");
  const rows = form.querySelector("[data-position-rows]");
  const addButton = form.querySelector("[data-add-position-row]");
  const searchInput = form.querySelector("[data-pm-search-input]");
  const suggestBox = form.querySelector("[data-pm-suggest]");
  const poolBox = form.querySelector("[data-pm-pool]");
  const changesBox = form.querySelector("[data-pm-changes]");
  const submitBtn = form.querySelector("[data-pm-submit]");
  const draftBar = form.querySelector("[data-pm-draft]");
  const errorBox = modal.querySelector("[data-pm-error]");
  const searchStatus = form.querySelector("[data-pm-search-status]");
  let opener, draft, account;

  // 每次打开时读取。加载期间、失败和关闭后均不可提交空表。
  const loadBox = modal.querySelector("[data-pm-load]");
  const status = loadBox.querySelector("[data-pm-status]");
  const retry = loadBox.querySelector("[data-pm-retry]");
  const ORIGINAL = new Map();
  let POOL = [];
  let editRequest = null;
  let revision = null;
  let saving = false;
  const DRAFT_KEY = "jungle-pm-draft-v1";

  let searchTimer = null;
  let searchSeq = 0;
  let selected = -1;

  function editMessage(text = "") {
    errorBox.textContent = text;
    errorBox.hidden = !text;
    if (text) errorBox.scrollIntoView({block: "nearest"});
  }

  // ---- 行构造 ----
  function createPositionRow(item = {}) {
    const row = document.createElement("div");
    row.className = "manual-row";
    row.dataset.positionRow = "";
    const manual = item.manual === true || !item.code;
    const qtyVal = pmEsc(item.draftQty ?? (item.quantity > 0 ? item.quantity : ""));
    const costVal = pmEsc(item.draftCost ?? (item.cost_price > 0 ? item.cost_price : ""));
    const canFill = !costVal && Number.isFinite(item.latest_price) && item.latest_price > 0;
    row.innerHTML = `
      <div class="pm-id">${manual
        ? `<input name="code" class="pm-code" inputmode="numeric" maxlength="6" pattern="\\d{6}" placeholder="6位代码" aria-label="股票代码" value="${pmEsc(item.code || "")}" />`
        : `<strong>${pmEsc(item.name || "?")}</strong><small>${pmEsc(item.code)}</small>`}</div>
      <label class="pm-quantity"><span class="pm-label">数量（股）</span>
        <input name="quantity" class="pm-qty" inputmode="numeric" value="${qtyVal}" placeholder="数量" aria-label="${pmEsc(item.name || item.code || "该行")} 持仓数量（股）" />
      </label>
      <div class="pm-costwrap">
        <label><span class="pm-label">成本价（元）</span>
          <input name="cost_price" class="pm-cost" inputmode="decimal" value="${costVal}" placeholder="成本价" aria-label="${pmEsc(item.name || item.code || "该行")} 成本价（元）" />
        </label>
        ${canFill ? `<button type="button" class="pm-fill" data-fill-cost="${item.latest_price}" aria-label="用现价 ${item.latest_price} 填入 ${pmEsc(item.name || item.code)} 成本" title="按最新价 ${item.latest_price} 填入">现价</button>` : ""}
      </div>
      <button type="button" class="icon-button" data-remove-row title="从清单移除，保存后生效" aria-label="移除 ${pmEsc(item.name || item.code || "此行")}"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12 M18 6L6 18"/></svg></button>
    `;
    if (!manual) {
      row.dataset.code = item.code;
      if (item.name) row.dataset.name = item.name;
      if (item.latest_price) row.dataset.latest = item.latest_price;
    }
    return row;
  }

  function existingCodes() {
    return new Set([...rows.querySelectorAll("[data-position-row]")]
      .map(r => r.dataset.code || r.querySelector(".pm-code")?.value.trim()));
  }

  function addPosition(item) {
    if (existingCodes().has(item.code)) {
      editMessage(`${item.name || item.code} 已在列表中`);
      return;
    }
    const row = createPositionRow(item);
    rows.appendChild(row);
    updateChanges();
    saveDraft();
    row.querySelector(".pm-qty").focus();
  }

  // ---- 快捷股票池 ----
  function renderPool() {
    if (!poolBox) return;
    poolBox.innerHTML = POOL.map((s) =>
      `<button type="button" class="pm-pool-chip" data-pool-code="${s.code}" data-pool-name="${pmEsc(s.name)}">${pmEsc(s.name)}</button>`
    ).join("");
  }

  function syncPoolChips() {
    const held = existingCodes();
    poolBox.querySelectorAll("[data-pool-code]").forEach((chip) => {
      const on = held.has(chip.dataset.poolCode);
      chip.classList.toggle("on", on);
      chip.setAttribute("aria-pressed", String(on));
    });
  }

  poolBox.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-pool-code]");
    if (!chip) return;
    if (chip.classList.contains("on")) return; // 已在列表，不重复加
    addPosition({ code: chip.dataset.poolCode, name: chip.dataset.poolName, quantity: 0, cost_price: 0 });
  });

  // ---- 搜索选股（名称/代码/拼音首字母） ----
  function closeSuggest(message = "") {
    clearTimeout(searchTimer);
    ++searchSeq;
    selected = -1;
    suggestBox.hidden = true;
    suggestBox.innerHTML = "";
    searchStatus.textContent = message;
    searchInput.removeAttribute("aria-activedescendant");
    searchInput.setAttribute("aria-expanded", "false");
  }

  function renderSuggest(results) {
    const stocks = results.filter(r => /^\d{6}$/.test(r.code));
    if (!stocks.length) return closeSuggest("未找到匹配的股票，请更换名称或代码。");
    const held = existingCodes();
    suggestBox.innerHTML = stocks.map((r, i) => {
      const tag = held.has(r.code) ? "已添加" : (POOL.some(s => s.code === r.code) ? "股票池" : "池外");
      return `<div class="pm-suggest-item" role="option" id="pm-stock-${i}" aria-selected="false" data-code="${r.code}" data-name="${pmEsc(r.name)}">
        <span class="pm-s-name">${pmEsc(r.name)}</span>
        <span class="pm-s-code">${r.code}</span>
        <span class="pm-s-tag ${held.has(r.code) ? 'held' : ''}">${tag}</span>
      </div>`;
    }).join("");
    suggestBox.hidden = false;
    searchInput.setAttribute("aria-expanded", "true");
    searchStatus.textContent = `找到 ${stocks.length} 只，用上下键选择并按回车添加。`;
  }

  async function runSearch(q, seq) {
    try {
      const resp = await fetch(apiUrl(`/api/backtest/search?q=${encodeURIComponent(q)}`));
      if (!resp.ok) throw new Error();
      const data = await resp.json();
      if (seq !== searchSeq) return;
      renderSuggest(data.results || []);
    } catch (e) {
      if (seq !== searchSeq) return;
      if (/^\d{6}$/.test(q)) {
        try {
          const r = await fetch(apiUrl(`/api/backtest/lookup?code=${q}`));
          if (r.ok) {
            const info = await r.json();
            if (seq === searchSeq) renderSuggest([{ code: info.code, name: info.name }]);
            return;
          }
        } catch (_) { /* 在下方统一给出下一步。 */ }
      }
      if (seq === searchSeq) closeSuggest("搜索失败，请重新搜索或手动输入代码。");
    }
  }

  searchInput.addEventListener("input", () => {
    const q = searchInput.value.trim();
    closeSuggest(q ? "正在搜索…" : "");
    const seq = searchSeq;
    if (q) searchTimer = setTimeout(() => runSearch(q, seq), 250);
  });
  searchInput.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault(); // 搜索框回车绝不能提交整份持仓。
      const item = suggestBox.children[selected];
      if (item) pickSuggest(item);
      return;
    }
    if (event.key === "Escape" && (searchInput.value || !suggestBox.hidden)) {
      event.preventDefault();
      event.stopPropagation();
      searchInput.value = "";
      closeSuggest();
      return;
    }
    if (suggestBox.hidden) return;
    if (event.key === "Tab") return closeSuggest();
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const items = [...suggestBox.children];
    const last = items.length - 1;
    if (event.key === "Home") selected = 0;
    else if (event.key === "End") selected = last;
    else if (event.key === "ArrowDown") selected = selected === last ? 0 : selected + 1;
    else selected = selected <= 0 ? last : selected - 1;
    items.forEach((el, i) => el.setAttribute("aria-selected", String(i === selected)));
    searchInput.setAttribute("aria-activedescendant", items[selected].id);
    items[selected].scrollIntoView({block:"nearest"});
  });

  function pickSuggest(item) {
    searchInput.value = "";
    closeSuggest();
    addPosition({ code: item.dataset.code, name: item.dataset.name, quantity: 0, cost_price: 0 });
  }

  suggestBox.addEventListener("click", event => {
    const item = event.target.closest("[data-code]");
    if (item) pickSuggest(item);
  });
  document.addEventListener("click", event => {
    if (!modal.hidden && !event.target.closest("[data-pm-search]")) closeSuggest();
  });

  // ---- 变更摘要（新增/修改/清仓） ----
  function collectRows() {
    const out = [];
    rows.querySelectorAll("[data-position-row]").forEach((row) => {
      const codeInput = row.querySelector(".pm-code");
      const qtyRaw = row.querySelector(".pm-qty").value.trim();
      const costRaw = row.querySelector(".pm-cost").value.trim();
      const code = (codeInput ? codeInput.value : row.dataset.code || "").trim();
      // 全空的手动行直接忽略（不拦提交）
      if (codeInput && !code && !qtyRaw && !costRaw) return;
      out.push({ row, code, qty: readDecimal(qtyRaw), cost: readDecimal(costRaw), name: row.dataset.name || "" });
    });
    return out;
  }

  function validate(items, focus = false) {
    const seen = new Set();
    rows.querySelectorAll(".pm-bad").forEach(r => r.classList.remove("pm-bad"));
    rows.querySelectorAll("[aria-invalid]").forEach(input => {
      input.removeAttribute("aria-invalid");
      input.removeAttribute("aria-describedby");
    });
    for (const it of items) {
      const invalid = (key, message) => {
        it.row.classList.add("pm-bad");
        const input = it.row.querySelector(key) || it.row.querySelector(".pm-qty");
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", "pm-changes");
        if (focus) input.focus();
        return message;
      };
      if (!/^\d{6}$/.test(it.code)) return invalid(".pm-code", "代码需要 6 位数字");
      if (seen.has(it.code)) return invalid(".pm-code", `${it.code} 已在清单中，请移除重复项`);
      seen.add(it.code);
      if (it.qty !== null && (!Number.isSafeInteger(it.qty) || it.qty < 0))
        return invalid(".pm-qty", `${it.code} 数量须为非负整数`);
      if (it.cost !== null && (!Number.isFinite(it.cost) || it.cost < 0))
        return invalid(".pm-cost", `${it.code} 成本须为非负数字`);
    }
    return null;
  }

  function updateChanges() {
    editMessage();
    const items = collectRows();
    const err = validate(items);
    syncPoolChips();
    if (err) {
      changesBox.innerHTML = `<span class="pm-change-warn">${pmEsc(err)}</span>`;
      submitBtn.textContent = "检查输入";
      submitBtn.disabled = false; // 允许定位首个错误字段，不会提交。
      return;
    }
    submitBtn.disabled = false;
    const newCodes = new Set(items.map((i) => i.code));
    const added = items.filter((i) => !ORIGINAL.has(i.code));
    const modified = items.filter((i) => {
      const o = ORIGINAL.get(i.code);
      if (!o) return false;
      const q = i.qty === null ? 0 : i.qty;
      const c = i.cost === null ? 0 : i.cost;
      return q !== o.quantity || Math.abs(c - (o.cost_price || 0)) > 1e-6;
    });
    const removedNames = [...ORIGINAL.values()].filter((p) => !newCodes.has(p.code)).map((p) => p.name || p.code);
    const parts = [];
    if (added.length) parts.push(`<span class="pm-tag add">+ 新增 ${added.length}</span>`);
    if (modified.length) parts.push(`<span class="pm-tag mod">± 修改 ${modified.length}</span>`);
    if (removedNames.length) parts.push(`<span class="pm-tag del">− 移除 ${removedNames.length}（${pmEsc(removedNames.join("、"))}）</span>`);
    if (account && (readDecimal(form.elements.principal.value) !== account.principal ||
        readDecimal(form.elements.total_asset.value) !== account.total_asset)) parts.push('<span class="pm-tag mod">账户设置已修改</span>');
    changesBox.innerHTML = parts.length
      ? parts.join(" ")
      : '<span class="pm-change-none">无变更</span>';
    submitBtn.textContent = removedNames.length
      ? `保存变更（含移除 ${removedNames.length} 只）`
      : "保存变更";
    if (!parts.length) submitBtn.disabled = true;
  }

  rows.addEventListener("input", (event) => {
    const row = event.target.closest("[data-position-row]");
    if (row) row.classList.remove("pm-bad");
    updateChanges();
    saveDraft();
  });

  // 「现价」一键回填
  rows.addEventListener("click", (event) => {
    const fill = event.target.closest("[data-fill-cost]");
    if (!fill) return;
    const input = fill.closest(".pm-costwrap").querySelector(".pm-cost");
    input.value = fill.dataset.fillCost;
    fill.remove();
    input.focus();
    updateChanges();
    saveDraft();
  });

  // ---- 草稿 ----
  function rowSnapshot(row) {
    const codeInput = row.querySelector(".pm-code");
    return {
      manual: !!codeInput,
      code: codeInput ? codeInput.value.trim() : row.dataset.code,
      name: row.dataset.name || "",
      latest: row.dataset.latest || 0,
      qty: row.querySelector(".pm-qty").value,
      cost: row.querySelector(".pm-cost").value,
    };
  }

  // 仅在本页面存活期间保留临时编辑。旧版浏览器草稿仍可选取，不再写入持久存储。
  function saveDraft() {
    const items = [...rows.querySelectorAll("[data-position-row]")].map(rowSnapshot)
      .filter(i => i.code || i.qty || i.cost);
    const principal = form.elements.principal.value, total = form.elements.total_asset.value;
    const changed = draftDiffers(items) || readDecimal(principal) !== account.principal ||
      readDecimal(total) !== account.total_asset;
    draft = changed ? {items, principal, total, revision} : null;
    modal.dataset.unsaved = String(changed);
    draftBar.hidden = true;
  }

  function clearDraft() {
    try { localStorage.removeItem(DRAFT_KEY); } catch (_) {}
    draft = null;
    modal.dataset.unsaved = "false";
    draftBar.hidden = true;
  }

  for (const input of [form.elements.principal, form.elements.total_asset]) {
    input.addEventListener("input", () => {
      input.removeAttribute("aria-invalid");
      updateChanges();
      saveDraft();
    });
  }
  window.addEventListener("beforeunload", event => {
    if (!draft) return;
    event.preventDefault();
    event.returnValue = true;
  });

  function draftDiffers(items) {
    if (items.length !== ORIGINAL.size) return true;
    return items.some((i) => {
      if (i.manual) return true;
      const o = ORIGINAL.get(i.code);
      if (!o) return true;
      const q = (i.qty || "").trim();
      const c = (i.cost || "").trim();
      return (readDecimal(q) ?? 0) !== (o.quantity || 0) || (readDecimal(c) ?? 0) !== (o.cost_price || 0);
    });
  }

  let pendingDraft = null;
  function loadDraft() {
    pendingDraft = draft;
    if (!pendingDraft) {
      let items;
      try { items = JSON.parse(localStorage.getItem(DRAFT_KEY)); } catch (_) { return; }
      if (!Array.isArray(items) || !items.length || items.some(i => !i ||
          typeof i.code !== "string" || typeof i.qty !== "string" || typeof i.cost !== "string")) return;
      if (!draftDiffers(items)) { clearDraft(); return; }
      pendingDraft = {items};
    }
    const source = pendingDraft.revision ? "本页临时草稿" : "旧版浏览器草稿";
    const stale = pendingDraft.revision !== revision ? " 恢复后请对照当前持仓和移除项。" : "";
    draftBar.querySelector("[data-pm-draft-text]").textContent =
      `${source}（${pendingDraft.items.length} 行），是否恢复？${stale}`;
    draftBar.hidden = false;
  }

  form.querySelector("[data-draft-restore]")?.addEventListener("click", () => {
    if (!pendingDraft) return;
    const restored = pendingDraft.items.map(i => createPositionRow({
      manual: i.manual,
      code: i.code,
      name: i.name || ORIGINAL.get(i.code)?.name || "",
      draftQty: i.qty, draftCost: i.cost,
      latest_price: ORIGINAL.get(i.code)?.latest_price || 0,
    }));
    rows.replaceChildren(...restored);
    if (pendingDraft.revision === revision) {
      form.elements.principal.value = pendingDraft.principal;
      form.elements.total_asset.value = pendingDraft.total;
    }
    pendingDraft = null;
    updateChanges();
    saveDraft();
    searchInput.focus();
  });
  form.querySelector("[data-draft-discard]")?.addEventListener("click", () => {
    if (!window.confirm("丢弃未保存的草稿？已保存的持仓不会改变。")) return;
    clearDraft();
    pendingDraft = null;
    searchInput.focus();
  });

  // ---- 打开/关闭 ----
  function fillServerState(data) {
    if (!data?.account || typeof data.revision !== "string" || !data.revision || !Array.isArray(data.positions) || !Array.isArray(data.pool)
        || !Number.isFinite(data.account.principal) || !Number.isFinite(data.account.total_asset)
        || data.positions.some(p => !p?.code || !Number.isFinite(p.quantity) || !Number.isFinite(p.cost_price))) {
      throw new Error("持仓数据不完整，请重新加载。");
    }
    ORIGINAL.clear();
    for (const p of data.positions) ORIGINAL.set(p.code, p);
    revision = data.revision;
    account = data.account;
    POOL = data.pool;
    renderPool();
    rows.replaceChildren(...data.positions.map(createPositionRow));
    form.elements.principal.value = data.account.principal;
    form.elements.total_asset.value = data.account.total_asset;
    updateChanges();
    loadDraft();
  }

  async function openModal() {
    if (editRequest || saving || !form.hidden) return;
    const request = new AbortController();
    editRequest = request;
    if (modal.hidden) {
      opener = document.activeElement;
      modal.hidden = false;
      modal.showModal?.();
    }
    editMessage();
    document.body.classList.add("modal-open");
    status.textContent = "正在读取持仓…";
    retry.hidden = true;
    loadBox.hidden = false;
    modal.querySelector("[data-close-position-modal]").focus();
    try {
      const response = await fetch(apiUrl("/api/positions/edit-data"), {
        cache: "no-store", signal: request.signal,
      });
      if (response.status === 403 || response.status === 401) throw new Error("登录已过期，请刷新页面重新登录。");
      if (!response.ok) throw new Error("读取持仓失败，请重试。");
      const data = await response.json();
      if (request !== editRequest) return;
      fillServerState(data);
      loadBox.hidden = true;
      form.hidden = false;
      searchInput.focus();
    } catch (error) {
      if (request !== editRequest) return;
      status.textContent = error.message || "读取持仓失败，请重试。";
      retry.hidden = false;
      retry.focus();
    } finally {
      if (request === editRequest) editRequest = null;
    }
  }

  function closeModal() {
    if (saving || modal.hidden) return;
    if (draft && !form.hidden && draftBar.hidden &&
        !window.confirm("尚未保存。关闭后仅在本页保留临时草稿，刷新或离开页面会丢失。确定关闭？")) return;
    editRequest?.abort();
    editRequest = null;
    modal.close?.();
    modal.hidden = form.hidden = submitBtn.disabled = true;
    if (opener && opener !== document.body) opener.focus();
    else document.querySelector("[data-open-position-modal]")?.focus();
    document.body.classList.remove("modal-open");
    clearTimeout(searchTimer);
    searchSeq++;
    closeSuggest();
    form.reset();
    form.querySelector(".pm-account").open = false;
    for (const input of [form.elements.principal, form.elements.total_asset]) input.removeAttribute("aria-invalid");
    rows.replaceChildren();
    ORIGINAL.clear();
    POOL = [];
    revision = null;
    changesBox.textContent = "";
    draftBar.hidden = true;
    pendingDraft = account = null;
    editMessage();
  }

  retry.addEventListener("click", openModal);
  document.querySelectorAll("[data-open-position-modal]").forEach((b) => b.addEventListener("click", openModal));
  modal?.querySelectorAll("[data-close-position-modal]").forEach((b) => b.addEventListener("click", closeModal));
  if (modal) {
    modal.addEventListener("click", (event) => {
      if (event.target === modal) closeModal();
    });
  }
  modal.addEventListener("cancel", event => {
    event.preventDefault();
    closeModal();
  });
  form.addEventListener("keydown", event => {
    // 在数字框内用回车结束输入，不应直接覆盖持仓。
    if (event.key === "Enter" && !event.isComposing && event.target.tagName === "INPUT") event.preventDefault();
  });

  addButton.addEventListener("click", () => {
    rows.appendChild(createPositionRow());
    const inputs = rows.querySelectorAll("[data-position-row]");
    const last = inputs[inputs.length - 1];
    const codeInput = last.querySelector(".pm-code");
    if (codeInput) codeInput.focus();
    updateChanges();
  });

  rows.addEventListener("click", (event) => {
    const removeButton = event.target.closest("[data-remove-row]");
    if (!removeButton) return;
    const row = removeButton.closest("[data-position-row]");
    if (!row) return;
    const focus = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    (focus?.querySelector(".pm-qty") || addButton).focus();
    updateChanges();
    saveDraft();
  });

  // ---- 提交 ----
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (modal.hidden || form.hidden || editRequest || saving) return;
    const items = collectRows();
    const err = validate(items, true);
    if (err) { changesBox.textContent = err; return; }
    const principal = readDecimal(form.elements.principal.value);
    const totalAsset = readDecimal(form.elements.total_asset.value);
    if (!Number.isFinite(principal) || !Number.isFinite(totalAsset)) {
      form.querySelector(".pm-account").open = true;
      const input = !Number.isFinite(principal) ? form.elements.principal : form.elements.total_asset;
      input.setAttribute("aria-invalid", "true");
      input.setAttribute("aria-describedby", "pm-error");
      editMessage(!Number.isFinite(principal) ? "请在账户设置中填写有效的本金。" : "请在账户设置中填写有效的总资产。");
      input.focus();
      return;
    }
    const removals = [...ORIGINAL.values()].filter((p) => !items.some((i) => i.code === p.code));
    if (removals.length && !window.confirm(`将从持仓清单移除 ${removals.length} 只（${removals.map((r) => r.name || r.code).join("、")}）。不会向券商下单。确认保存？`)) return;
    const payload = {
      revision,
      account: {principal, total_asset: totalAsset},
      positions: items.map((i) => ({
        code: i.code, name: i.name,
        quantity: i.qty ?? 0,
        cost_price: i.cost ?? 0,
      })),
    };
    submitBtn.disabled = true;
    saving = true;
    form.inert = true;
    form.setAttribute("aria-busy", "true");
    loadBox.hidden = false;
    retry.hidden = true;
    status.textContent = "正在保存变更…";
    status.scrollIntoView({block: "nearest"});
    editMessage();
    submitBtn.textContent = "保存中…";
    try {
      const response = await fetch(apiUrl("/api/positions/manual"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof result.detail === "string"
        ? result.detail : "持仓更新失败，请核对输入。");
      clearDraft();
      status.textContent = result.message || "持仓已更新。";
      const url = new URL(window.location.href);
      if (url.searchParams.has("update")) {
        url.searchParams.delete("update");
        window.history.replaceState(null, "", url);
      }
      try { window.sessionStorage.setItem(SCROLL_STATE_KEY, String(window.scrollY || 0)); } catch (_) {}
      window.setTimeout(() => window.location.reload(), 1200);
    } catch (error) {
      showToast(error.message || "持仓更新失败，请检查输入。");
      saving = false;
      form.inert = false;
      form.setAttribute("aria-busy", "false");
      loadBox.hidden = true;
      submitBtn.disabled = form.hidden;
      submitBtn.focus({preventScroll: true});
      editMessage(error.message || "持仓更新失败，请检查输入。");
      submitBtn.textContent = "保存变更";
    }
  });

  // 维护模式直达：/?update=1 自动打开弹窗（成本补录横幅链接）
  if (new URLSearchParams(window.location.search).get("update") === "1") openModal();
}

bindManualPositionForm();

function bindReportDatePicker() {
  const control = document.querySelector("[data-report-date-control]");
  const calendar = document.querySelector("[data-report-calendar]");
  const content = document.querySelector("[data-ai-report-content]");
  const timeLabel = document.querySelector("[data-ai-report-time]");
  const button = document.querySelector("[data-open-report-date]");
  if (!control || !calendar || !content || !button) return;

  const availableDates = new Set(
    (control.dataset.availableDates || "")
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean),
  );
  const activeDate = parseIsoDate(control.dataset.currentDate) || new Date();
  let activeMonth = new Date(activeDate.getFullYear(), activeDate.getMonth(), 1);
  let requestId = 0, retryDate;
  const retry = document.querySelector("[data-report-retry]");
  retry.addEventListener("click", () => loadReport(retryDate));

  function parseIsoDate(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    if (!match) return null;
    return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  }

  function isoDate(date) {
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }

  function renderCalendar() {
    const year = activeMonth.getFullYear();
    const month = activeMonth.getMonth();
    const firstDay = new Date(year, month, 1);
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const offset = firstDay.getDay();
    const cells = [];
    for (let index = 0; index < offset; index += 1) {
      cells.push('<span class="calendar-empty"></span>');
    }
    for (let day = 1; day <= daysInMonth; day += 1) {
      const date = new Date(year, month, day);
      const key = isoDate(date);
      const hasReport = availableDates.has(key);
      const isActive = key === control.dataset.currentDate;
      cells.push(
        `<button type="button" class="${hasReport ? "has-report" : ""} ${isActive ? "active" : ""}" data-report-day="${key}" aria-label="${key}" aria-pressed="${isActive}" ${hasReport ? "" : "disabled"}>${day}</button>`,
      );
    }
    calendar.innerHTML = `
      <div class="calendar-head">
        <button type="button" data-calendar-prev aria-label="上个月">‹</button>
        <strong aria-live="polite">${year} 年 ${month + 1} 月</strong>
        <button type="button" data-calendar-next aria-label="下个月">›</button>
      </div>
      <div class="calendar-week">
        <span>日</span><span>一</span><span>二</span><span>三</span><span>四</span><span>五</span><span>六</span>
      </div>
      <div class="calendar-grid">${cells.join("")}</div>
    `;
  }

  function placeCalendar() {
    const rect = button.getBoundingClientRect();
    const width = Math.min(316, window.innerWidth - 16);
    calendar.style.width = `${width}px`;
    const left = clamp(rect.right - width, 8, window.innerWidth - width - 8);
    const top = clamp(rect.bottom + 8, 8, window.innerHeight - calendar.offsetHeight - 8);
    calendar.style.left = `${left}px`;
    calendar.style.top = `${top}px`;
  }

  async function loadReport(dateKey) {
    if (!availableDates.has(dateKey)) return;
    const id = ++requestId;
    retry.hidden = true;
    content.setAttribute("aria-busy", "true");
    content.classList.add("loading");
    if (timeLabel) timeLabel.textContent = `正在加载 ${dateKey} 的报告…`;
    try {
      const response = await fetch(apiUrl(`/api/reports/strategies?date=${encodeURIComponent(dateKey)}`));
      const payload = await response.json().catch(() => ({}));
      if (id !== requestId) return;
      if (!response.ok) throw new Error(payload.detail || "报告读取失败。");
      if (!payload.combined?.trim()) throw new Error("当天没有 AI 报告。");
      content.innerHTML = payload.combined;
      control.dataset.currentDate = dateKey;
      button.textContent = `报告日期 ${dateKey}`;
      if (timeLabel) {
        timeLabel.textContent = payload.updated_at ? `更新于 ${payload.updated_at}` : "暂无同步时间";
      }
      if (calendar.hidden) renderCalendar();
    } catch (error) {
      if (id !== requestId) return;
      retryDate = dateKey;
      retry.hidden = false;
      const previous = content.innerHTML ? `下方保留 ${control.dataset.currentDate} 的报告。` : "";
      const message = `${dateKey} 报告加载失败。${previous}`;
      if (timeLabel) timeLabel.textContent = message;
      showToast(error.message || message);
    } finally {
      if (id === requestId) {
        content.classList.remove("loading");
        content.setAttribute("aria-busy", "false");
      }
    }
  }

  renderCalendar();
  loadReport(control.dataset.currentDate);

  function showCalendar(open) {
    calendar.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    if (open) {
      renderCalendar();
      placeCalendar();
      (calendar.querySelector(".active") || calendar.querySelector("[data-report-day]:enabled"))?.focus();
    }
  }

  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    showCalendar(calendar.hidden);
  });

  calendar.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    if (event.target.closest("[data-calendar-prev]")) {
      activeMonth = new Date(activeMonth.getFullYear(), activeMonth.getMonth() - 1, 1);
      renderCalendar();
      calendar.querySelector("[data-calendar-prev]").focus();
      return;
    }
    if (event.target.closest("[data-calendar-next]")) {
      activeMonth = new Date(activeMonth.getFullYear(), activeMonth.getMonth() + 1, 1);
      renderCalendar();
      calendar.querySelector("[data-calendar-next]").focus();
      return;
    }
    const dayButton = event.target.closest("[data-report-day]");
    if (!dayButton || dayButton.disabled) return;
    showCalendar(false);
    button.focus?.();
    loadReport(dayButton.dataset.reportDay);
  });

  document.addEventListener("click", (event) => {
    if (!calendar.hidden && !control.contains(event.target)) showCalendar(false);
  });

  control.addEventListener("focusout", event => {
    if (event.relatedTarget && !control.contains(event.relatedTarget)) showCalendar(false);
  });
  control.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !calendar.hidden) {
      showCalendar(false);
      button.focus();
    }
  });

  window.addEventListener("resize", () => {
    if (!calendar.hidden) placeCalendar();
  });

  window.addEventListener("scroll", () => {
    if (!calendar.hidden) placeCalendar();
  }, { passive: true });
}

bindReportDatePicker();

const PANEL_STATE_KEY = "jungle.panelState.v1";
const SCROLL_STATE_KEY = "jungle.scrollY.v1";

function readPanelState() {
  try {
    return JSON.parse(window.localStorage.getItem(PANEL_STATE_KEY) || "{}");
  } catch (_) {
    return {};
  }
}

function bindCollapsiblePanelState() {
  const panels = [...document.querySelectorAll("[data-panel-key]")];
  if (!panels.length) return;
  const state = readPanelState();
  panels.forEach((panel) => {
    const key = panel.dataset.panelKey;
    if (Object.prototype.hasOwnProperty.call(state, key)) {
      panel.open = Boolean(state[key]);
    }
    panel.addEventListener("toggle", () => {
      try {
        const nextState = readPanelState();
        nextState[key] = panel.open;
        window.localStorage.setItem(PANEL_STATE_KEY, JSON.stringify(nextState));
      } catch (_) { /* storage 禁用/配额：状态不持久化即可，功能不炸 */ }
    });
  });

  try {
    const savedScroll = Number.parseInt(window.sessionStorage.getItem(SCROLL_STATE_KEY) || "", 10);
    if (Number.isFinite(savedScroll)) {
      window.sessionStorage.removeItem(SCROLL_STATE_KEY);
      window.requestAnimationFrame(() => window.scrollTo({ top: savedScroll, behavior: "auto" }));
    }
  } catch (_) { /* storage 禁用：跳过滚动恢复 */ }
}

bindCollapsiblePanelState();

function priceY(value, min, max, top, height) {
  if (max <= min) return top + height / 2;
  return top + ((max - value) / (max - min)) * height;
}

function clamp(value, min, max) {
  return Math.min(max, Math.max(min, value));
}

function fmtPercent(value) {
  if (!Number.isFinite(value)) return "--";
  return `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function readKlinePoints(el) {
  let points = [];
  try {
    points = JSON.parse(el.dataset.kline || "[]");
  } catch (_) {
    points = [];
  }
  if (!Array.isArray(points)) return [];
  const datePattern = el.dataset.period === "60m" || el.dataset.period === "120m"
    ? /^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d$/
    : /^(?:\d{4}-?)?\d{2}-?\d{2}$/;
  return points
    .filter(item => item != null)
    .map((item) => ({
      date: String(item.date ?? ""),
      open: Number(item.open),
      high: Number(item.high),
      low: Number(item.low),
      close: Number(item.close),
      volume: Number(item.volume) || 0,
    }))
    .filter(
      (item) =>
        datePattern.test(item.date) &&
        item.low > 0 && Number.isFinite(item.high) &&
        item.low <= Math.min(item.open, item.close) &&
        item.high >= Math.max(item.open, item.close),
    );
}

// ===== K线主图指标：按当前周期的整段 K 线计算 =====
function K_MA_COLORS() { return { 5: PALETTE.ink, 10: PALETTE.purple, 20: PALETTE.warn, 60: PALETTE.info, 120: PALETTE.gold, 250: PALETTE.slate }; }
const K_MA_PERIODS = [5, 10, 20, 60, 120, 250];

function kSMA(points, period) {
  const out = new Array(points.length).fill(null);
  let sum = 0;
  for (let i = 0; i < points.length; i++) {
    sum += points[i].close;
    if (i >= period) sum -= points[i - period].close;
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

function kEMA(points, period) {
  const out = new Array(points.length).fill(null);
  if (!points.length) return out;
  const k = 2 / (period + 1);
  let prev = points[0].close;
  out[0] = prev;
  for (let i = 1; i < points.length; i++) {
    prev = points[i].close * k + prev * (1 - k);
    out[i] = prev;
  }
  return out;
}

function kSTDEV(points, period, maArr) {
  const out = new Array(points.length).fill(null);
  for (let i = period - 1; i < points.length; i++) {
    let s = 0;
    for (let j = i - period + 1; j <= i; j++) {
      const d = points[j].close - maArr[i];
      s += d * d;
    }
    out[i] = Math.sqrt(s / period);
  }
  return out;
}

// 神奇九转（TD Setup 简化版）：同方向计到 9，直到相等或换向后才能开始新一轮。
function kNineTurn(points) {
  const low = new Array(points.length).fill(0);
  const high = new Array(points.length).fill(0);
  let direction = 0;
  let count = 0;
  for (let i = 4; i < points.length; i++) {
    const next = Math.sign(points[i].close - points[i - 4].close);
    if (next !== direction) {
      direction = next;
      count = 0;
    }
    if (!direction || count === 9) continue;
    const marks = direction < 0 ? low : high;
    marks[i] = ++count;
  }
  return { low, high };
}

// 仅用于绘图。按完整行情筛选，不能把视窗右端当成最新交易日。
function kNineDisplay(points, now = new Date()) {
  const raw = kNineTurn(points);
  function visible(counts) {
    const result = new Array(counts.length).fill(0);
    counts.forEach((count, i) => {
      if (count !== 9 && !(i === counts.length - 1 && count >= 6)) return;
      for (let j = i - count + 1; j <= i; j++) result[j] = counts[j];
    });
    return result;
  }
  // 以收到这批日线的时间为准，收盘后须刷新行情才能确认盘中标记。
  const shanghai = new Date(now.getTime() + 8 * 3600000);
  const today = shanghai.toISOString().slice(0, 10).replaceAll("-", "");
  const lastDay = String(points.at(-1)?.date ?? "").replaceAll("-", "");
  const pending = shanghai.getUTCHours() < 15 &&
    (lastDay === today || lastDay === today.slice(4));
  return { low: visible(raw.low), high: visible(raw.high), pending };
}

function kNineLabel(count, last, pending, step) {
  if (!count || (count < 9 && step < 9)) return "";
  return last && pending ? count + "暂" : String(count);
}

// 多空信号：MA5 上穿 MA20 → 多；下穿 → 空
function kCrossSignals(points) {
  const m5 = kSMA(points, 5), m20 = kSMA(points, 20);
  const marks = [];
  for (let i = 1; i < points.length; i++) {
    if (m5[i] == null || m20[i] == null || m5[i - 1] == null || m20[i - 1] == null) continue;
    const prev = m5[i - 1] - m20[i - 1], cur = m5[i] - m20[i];
    if (prev <= 0 && cur > 0) marks.push({ i, type: "B" });
    else if (prev >= 0 && cur < 0) marks.push({ i, type: "S" });
  }
  return marks;
}

// ===== 策略K线（复刻同花顺GS策略指标版思路，规则透明可回测） =====
// 状态机与回测引擎 MAStrategy 同口径：MA5×MA20 金叉转多持有、死叉转空观望。
// K线颜色按策略状态染色（而非当日涨跌）；B/S 标在状态切换点；
// T = 持仓期间偏离 MA5 过远的日内高抛低吸提示（正偏离高抛/负偏离低吸）。
function kStrategyState(points, fast = 5, slow = 20) {
  const mf = kSMA(points, fast), ms = kSMA(points, slow);
  const n = points.length;
  const state = new Array(n).fill(0); // 1=多头持有 0=空头观望
  const marks = [];
  let holding = false, entryIdx = -1;
  for (let i = 1; i < n; i++) {
    if (mf[i] == null || ms[i] == null || mf[i - 1] == null || ms[i - 1] == null) { state[i] = holding ? 1 : 0; continue; }
    const prev = mf[i - 1] - ms[i - 1], cur = mf[i] - ms[i];
    if (!holding && prev <= 0 && cur > 0) {
      holding = true; entryIdx = i; marks.push({ i, type: "B" });
    } else if (holding && prev >= 0 && cur < 0) {
      holding = false; marks.push({ i, type: "S" }); entryIdx = -1;
    }
    state[i] = holding ? 1 : 0;
    // T 提示：持仓中收盘偏离 MA5 ≥4%，且距入场/上个T ≥3根
    if (holding && mf[i] > 0 && i - entryIdx >= 3) {
      const dev = (points[i].close - mf[i]) / mf[i];
      const lastT = marks.length && marks[marks.length - 1].type === "T" ? marks[marks.length - 1].i : -99;
      if (Math.abs(dev) >= 0.04 && i - lastT >= 3) {
        marks.push({ i, type: "T", side: dev > 0 ? "high" : "low" });
      }
    }
  }
  return { state, marks };
}

// 主图指标线组：返回 [{name,color,values}]，values 与 points 等长（不足期=null）
function kIndicatorLines(points, mode) {
  const n = points.length;
  const lines = [];
  if (!n) return lines;
  if (mode === "ma") {
    const maC = K_MA_COLORS();
    for (const p of K_MA_PERIODS) lines.push({ name: `MA${p}`, color: maC[p], values: kSMA(points, p) });
  } else if (mode === "boll") {
    const mid = kSMA(points, 20), sd = kSTDEV(points, 20, mid);
    const up = mid.map((v, i) => (v == null ? null : v + 2 * sd[i]));
    const dn = mid.map((v, i) => (v == null ? null : v - 2 * sd[i]));
    lines.push({ name: "上轨", color: PALETTE.redBright, values: up });
    lines.push({ name: "中轨", color: PALETTE.warn, values: mid });
    lines.push({ name: "下轨", color: PALETTE.greenBright, values: dn });
  } else if (mode === "ene") {
    const mid = kSMA(points, 25);
    const up = mid.map((v) => (v == null ? null : v * 1.06));
    const dn = mid.map((v) => (v == null ? null : v * 0.94));
    lines.push({ name: "上轨", color: PALETTE.redBright, values: up });
    lines.push({ name: "中轨", color: PALETTE.warn, values: mid });
    lines.push({ name: "下轨", color: PALETTE.greenBright, values: dn });
  } else if (mode === "expma") {
    lines.push({ name: "EMA12", color: PALETTE.ink, values: kEMA(points, 12) });
    lines.push({ name: "EMA50", color: PALETTE.warn, values: kEMA(points, 50) });
  } else if (mode === "bullbear") {
    const m20 = kSMA(points, 20), m60 = kSMA(points, 60);
    const bb = m20.map((v, i) => (v == null || m60[i] == null ? null : (v + m60[i]) / 2));
    lines.push({ name: "牛熊线", color: PALETTE.purple, values: bb, width: 2 });
  }
  return lines;
}

// ===== K线设置（全局记忆，localStorage） =====
const K_SETTINGS_KEY = "jungle-kline-settings-v1";
const K_DEFAULTS = { indicator: "ma", form: "basic", nine: true, bs: false, chips: true };
let K_SETTINGS = (() => {
  try { return { ...K_DEFAULTS, ...JSON.parse(localStorage.getItem(K_SETTINGS_KEY) || "{}") }; }
  catch (_) { return { ...K_DEFAULTS }; }
})();
function saveKSettings() { try { localStorage.setItem(K_SETTINGS_KEY, JSON.stringify(K_SETTINGS)); } catch (_) {} }
function rerenderAllKlines() {
  document.querySelectorAll(".mini-kline").forEach(renderKlineChart);
}

// 底部抽屉：K线主图快捷设置（仿同花顺交互，单例）
function openKlineSettings() {
  let sheet = document.getElementById("k-settings-sheet");
  if (!sheet) {
    sheet = document.createElement("div");
    sheet.id = "k-settings-sheet";
    sheet.className = "k-sheet-backdrop";
    sheet.innerHTML = `
      <div class="k-sheet" role="dialog" aria-modal="true" aria-label="K线主图快捷设置">
        <div class="k-sheet-head"><strong>K线主图快捷设置</strong><button type="button" class="k-sheet-close" data-k-close aria-label="关闭">×</button></div>
        <div class="k-sheet-body">
          <div class="k-sheet-group">主图指标</div>
          <div class="k-sheet-grid" data-k-indicators>
            <button type="button" data-k-ind="none">不显示指标</button>
            <button type="button" data-k-ind="ma">均线</button>
            <button type="button" data-k-ind="bullbear">牛熊线</button>
            <button type="button" data-k-ind="boll">BOLL</button>
            <button type="button" data-k-ind="ene">ENE</button>
            <button type="button" data-k-ind="expma">EXPMA</button>
          </div>
          <div class="k-sheet-group">K线形态</div>
          <div class="k-sheet-grid k-sheet-grid-2" data-k-forms>
            <button type="button" data-k-form="basic">基本K线</button>
            <button type="button" data-k-form="strategy">策略指标版</button>
          </div>
          <div class="k-sheet-note" data-k-form-note hidden>按 MA5 与 MA20 交叉状态染色。红色为多头持有，绿色为空头观望。B 表示买入模拟信号，S 表示卖出，T 提示偏离 MA5。</div>
          <div class="k-sheet-group">提示信号</div>
          <div class="k-sheet-toggle-row"><span>神奇九转<small id="k-nine-how">与往前第 4 根 K 线的收盘价比较，连续 6 次开始显示，未满 9 中断则隐藏，满 9 保留。「暂」表示收线后需刷新确认。</small></span><button type="button" class="k-switch" data-k-toggle="nine" role="switch" aria-label="神奇九转" aria-describedby="k-nine-how"></button></div>
          <div class="k-sheet-toggle-row"><span>多空信号<small id="k-bs-how">仅基本 K 线显示。MA5 上穿 MA20 提示「多」，下穿提示「空」。</small></span><button type="button" class="k-switch" data-k-toggle="bs" role="switch" aria-label="多空信号" aria-describedby="k-bs-how"></button></div>
          <div class="k-sheet-toggle-row"><span>筹码分布<small id="k-chips-how">按当前周期整段成交量估算。移动滑块不改变此分布，逐日换手估算见信号中心。</small></span><button type="button" class="k-switch" data-k-toggle="chips" role="switch" aria-label="筹码分布" aria-describedby="k-chips-how"></button></div>
          <div class="k-sheet-foot">设置自动保存，对所有持仓K线生效</div>
        </div>
      </div>`;
    document.body.appendChild(sheet);
    sheet.addEventListener("click", (e) => { if (e.target === sheet) closeKlineSettings(); });
    sheet.querySelector("[data-k-close]").addEventListener("click", closeKlineSettings);
    sheet.querySelectorAll("[data-k-ind]").forEach((btn) => {
      btn.addEventListener("click", () => {
        K_SETTINGS.indicator = btn.dataset.kInd;
        saveKSettings(); syncKSettingsUI(); rerenderAllKlines();
      });
    });
    sheet.querySelectorAll("[data-k-form]").forEach((btn) => {
      btn.addEventListener("click", () => {
        K_SETTINGS.form = btn.dataset.kForm;
        saveKSettings(); syncKSettingsUI(); rerenderAllKlines();
      });
    });
    sheet.querySelectorAll("[data-k-toggle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.kToggle;
        K_SETTINGS[key] = !K_SETTINGS[key];
        saveKSettings(); syncKSettingsUI(); rerenderAllKlines();
      });
    });
    sheet.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeKlineSettings();
      } else if (event.key === "Tab") {
        const buttons = sheet.querySelectorAll("button:not(:disabled)");
        const first = buttons[0];
        const last = buttons[buttons.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    });
  }
  syncKSettingsUI();
  document.querySelector(".container").inert = true;
  sheet.classList.add("open");
  document.body.style.overflow = "hidden";
  sheet.querySelector("[data-k-close]").focus();
}
function closeKlineSettings() {
  const sheet = document.getElementById("k-settings-sheet");
  if (!sheet?.classList.contains("open")) return;
  sheet.classList.remove("open");
  document.querySelector(".container").inert = false;
  document.body.style.overflow = "";
  document.getElementById("chart-settings").focus();
}
function syncKSettingsUI() {
  const sheet = document.getElementById("k-settings-sheet");
  if (!sheet) return;
  sheet.querySelectorAll("[data-k-ind], [data-k-form]").forEach(b => {
    const active = b.dataset.kInd === K_SETTINGS.indicator || b.dataset.kForm === K_SETTINGS.form;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
  sheet.querySelector('[data-k-toggle="bs"]').disabled = K_SETTINGS.form === "strategy";
  const note = sheet.querySelector("[data-k-form-note]");
  if (note) note.hidden = K_SETTINGS.form !== "strategy";
  sheet.querySelectorAll("[data-k-toggle]").forEach((b) => {
    const on = !!K_SETTINGS[b.dataset.kToggle];
    b.classList.toggle("on", on);
    b.setAttribute("aria-checked", on ? "true" : "false");
  });
}

function ensureKlineState(el) {
  if (el._klineState) return el._klineState;
  const points = readKlinePoints(el);
  const visible = Math.min(points.length, 60);
  const minute = el.dataset.period === "60m" || el.dataset.period === "120m";
  const nine = kNineDisplay(points);
  // 分钟线按接口取数时的收线状态标记，不能按日线 15 点分界来推断。
  if (minute) nine.pending = el.dataset.intraday === "true";
  el._klineState = {
    points, minute, nine,
    // ETF 等品种的实际报价可能细至 0.001，图例、坐标轴和当前价保持相同精度。
    decimals: points.some(p => [p.open, p.close, p.low, p.high].some(
      v => Math.abs(v * 100 - Math.round(v * 100)) > 1e-8
    )) ? 3 : 2,
    visible,
    start: Math.max(0, points.length - visible),
    selected: points.length ? points.length - 1 : null,
    pointers: new Map(),
    drag: null,
    pinch: null,
    hadMultiTouch: false,
  };
  return el._klineState;
}

function klineGeometry(el, state) {
  const width = Math.max(160, Math.floor(el.clientWidth || 320));
  const maxHeight = clamp(Math.round((globalThis.innerHeight || 900) * 0.49), 350, 580);
  const height = clamp(Math.round(width * 0.48), 176, maxHeight);
  const pad = { top: 8, right: 6, bottom: 20, left: 36 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;
  const visible = clamp(state.visible || 20, Math.min(5, state.points.length || 5), state.points.length || 5);
  const start = clamp(state.start || 0, 0, Math.max(0, state.points.length - visible));
  return { width, height, pad, plotW, plotH, visible, start };
}

// 筹码分布（成本分布直方图）：把每根K线的量按三角权重摊到 [low, high] 的价格区间上
function calcChipDistribution(points, binCount) {
  const empty = { dist: [], max: 0, lo: 0, hi: 0, width: 0, peakPrice: 0, avgCost: 0 };
  if (!points || points.length < 5 || !Number.isInteger(binCount) || binCount < 1) return empty;
  const traded = points.filter(p => Number.isFinite(p.volume) && p.volume > 0);
  if (!traded.length) return empty;
  const lo = Math.min(...traded.map(p => p.low));
  const hi = Math.max(...traded.map(p => p.high));
  if (hi === lo) {
    const volume = traded.reduce((sum, p) => sum + p.volume, 0);
    return { dist: [volume], max: volume, lo, hi, width: 0, peakPrice: lo, avgCost: lo };
  }
  const binW = (hi - lo) / binCount;
  const dist = new Array(binCount).fill(0);
  const weights = new Array(binCount);
  for (const p of traded) {
    const i0 = clamp(Math.floor((p.low - lo) / binW), 0, binCount - 1);
    const i1 = clamp(Math.ceil((p.high - lo) / binW) - 1, i0, binCount - 1);
    if (i0 === i1) { // 一字板和窄幅日的成交量也计入最近档。
      dist[i0] += p.volume;
      continue;
    }
    const center = (p.low + p.high + p.close) / 3; // 日内成交重心近似
    const half = Math.max((p.high - p.low) / 2, 1e-6);
    let total = 0;
    for (let i = i0; i <= i1; i++) {
      const left = Math.max(p.low, lo + i * binW);
      const right = Math.min(p.high, lo + (i + 1) * binW);
      const w = Math.max(0, 1 - Math.abs((left + right) / 2 - center) / half);
      weights[i] = Math.max(0, right - left) * (w + 0.12);
      total += weights[i];
    }
    // 每天只分配一次成交量，避免振幅大的交易日按覆盖档数重复放大。
    for (let i = i0; i <= i1; i++) {
      dist[i] += p.volume * weights[i] / total;
    }
  }
  const max = Math.max(...dist);
  if (!(max > 0)) return empty;
  let peakPrice = 0, peakVal = -1, sumV = 0, sumVC = 0;
  for (let i = 0; i < binCount; i++) {
    const price = lo + (i + 0.5) * binW;
    sumV += dist[i];
    sumVC += dist[i] * price;
    if (dist[i] > peakVal) { peakVal = dist[i]; peakPrice = price; }
  }
  return { dist, max, lo, hi, width: binW, peakPrice, avgCost: sumV ? sumVC / sumV : 0 };
}

function renderKlineChart(el) {
  const state = ensureKlineState(el);
  const points = state.points;
  const controls = el.ownerDocument?.getElementById("chart-controls");
  if (controls) controls.hidden = !points.length;
  if (!points.length) {
    el.innerHTML = '<p class="kline-empty">暂无K线数据</p>';
    return;
  }

  const geom = klineGeometry(el, state);
  state.visible = geom.visible;
  state.start = geom.start;

  const { width, height, pad, plotW, plotH } = geom;
  const fmtPrice = value => value.toFixed(state.decimals);
  const view = points.slice(state.start, state.start + state.visible);
  const lows = view.map((item) => item.low);
  const highs = view.map((item) => item.high);
  let min = Math.min(...lows);
  let max = Math.max(...highs);

  // 主图指标线（全序列计算，视窗切片绘制；MA250 等长周期依赖完整历史）
  // 视窗平移和缩放只切片，整段指标只在数据、主题或指标改变时重建。
  if (!state.lines || state.mode !== K_SETTINGS.indicator) {
    state.mode = K_SETTINGS.indicator;
    state.lines = kIndicatorLines(points, state.mode);
  }
  const indLines = state.lines;
  const viewLines = indLines.map((l) => ({ ...l, slice: l.values.slice(state.start, state.start + state.visible) }));
  for (const l of viewLines) {
    for (const v of l.slice) {
      if (v != null && Number.isFinite(v)) { min = Math.min(min, v); max = Math.max(max, v); }
    }
  }
  const range = max - min || Math.max(max * 0.02, 1);
  // 在价格区间上下预留标记空间，避免极值附近的数字贴住影线。
  const pricePadding = range * (K_SETTINGS.nine ? 34 / (plotH - 68) : 0.08);
  const minY = min - pricePadding;
  const maxY = max + pricePadding;
  const step = plotW / Math.max(view.length, 1);
  const candleW = Math.max(2, Math.min(8, step * 0.7));
  const last = view[view.length - 1];

  const grid = [0, 0.5, 1]
    .map((ratio) => {
      const y = pad.top + plotH * ratio;
      const value = maxY - (maxY - minY) * ratio;
      return `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${width - pad.right}" y2="${y.toFixed(1)}" class="k-grid"/><text x="4" y="${(y + 4).toFixed(1)}" class="k-axis">${fmtPrice(value)}</text>`;
    })
    .join("");

  // 筹码峰层：灰度横条铺在K线背后（可在设置中关闭）
  const chips = K_SETTINGS.chips ? (state.chips ??= calcChipDistribution(points, 40)) : { dist: [], max: 0, lo: 0, hi: 0, width: 0, peakPrice: 0, avgCost: 0 };
  let chipLayer = "";
  if (chips.max > 0) {
    const maxBarW = plotW * 0.62;
    chipLayer = chips.dist
      .map((v, i) => {
        if (v <= 0) return "";
        const price = chips.lo + (i + 0.5) * chips.width;
        if (price < minY || price > maxY) return "";
        const yTop = priceY(price + chips.width / 2, minY, maxY, pad.top, plotH);
        const yBot = priceY(price - chips.width / 2, minY, maxY, pad.top, plotH);
        const w = (v / chips.max) * maxBarW;
        const g = Math.round(232 - (v / chips.max) * 148); // 密度越高灰度越深
        const isPeak = price >= chips.peakPrice - chips.width && price <= chips.peakPrice + chips.width;
        return `<rect x="${pad.left}" y="${yTop.toFixed(1)}" width="${w.toFixed(1)}" height="${Math.max(1, yBot - yTop - 0.6).toFixed(1)}" fill="rgb(${g},${g},${g})" opacity="${isPeak ? 0.75 : 0.5}"/>`;
      })
      .join("");
  }

  // 策略K线形态：状态机染色 + B/S/T 标记（与基本K线互斥）
  const strat = K_SETTINGS.form === "strategy" ? (state.strategy ??= kStrategyState(points)) : null;
  const crossMarks = K_SETTINGS.bs && !strat ? (state.cross ??= kCrossSignals(points)) : [];

  const candles = view
    .map((item, index) => {
      const x = pad.left + step * index + step / 2;
      const openY = priceY(item.open, minY, maxY, pad.top, plotH);
      const closeY = priceY(item.close, minY, maxY, pad.top, plotH);
      const highY = priceY(item.high, minY, maxY, pad.top, plotH);
      const lowY = priceY(item.low, minY, maxY, pad.top, plotH);
      const up = strat ? strat.state[state.start + index] === 1 : item.close >= item.open;
      const cls = up ? "k-up" : "k-down";
      const bodyY = Math.min(openY, closeY);
      const bodyH = Math.max(2, Math.abs(closeY - openY));
      return `<g class="${cls}">
        <line x1="${x.toFixed(1)}" y1="${highY.toFixed(1)}" x2="${x.toFixed(1)}" y2="${lowY.toFixed(1)}"/>
        <rect x="${(x - candleW / 2).toFixed(1)}" y="${bodyY.toFixed(1)}" width="${candleW.toFixed(1)}" height="${bodyH.toFixed(1)}" rx="1"/>
      </g>`;
    })
    .join("");

  // 指标线层（画在蜡烛之上）
  const indicatorLayer = viewLines
    .map((l) => {
      const pts = [];
      l.slice.forEach((v, i) => {
        if (v == null || !Number.isFinite(v)) return;
        const x = pad.left + step * i + step / 2;
        const y = priceY(v, minY, maxY, pad.top, plotH);
        pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
      });
      if (pts.length < 2) return "";
      return `<polyline points="${pts.join(" ")}" fill="none" stroke="${l.color}" stroke-width="${l.width || 1.2}" stroke-linejoin="round" stroke-linecap="round" opacity="0.9"/>`;
    })
    .join("");

  // 提示信号层：神奇九转（1-8 小数字，9 高亮）+ 多空 B/S
  let signalLayer = "";
  const nine = K_SETTINGS.nine ? state.nine : null;
  if (nine) {
    const otherMarks = new Map((strat?.marks ?? crossMarks).map((mark) => [
      mark.i, mark.type === "T" ? mark.side : mark.type === "B" ? "low" : "high",
    ]));
    view.forEach((item, i) => {
      const gi = state.start + i;
      const side = nine.low[gi] ? "low" : "high";
      const count = nine[side][gi];
      const label = kNineLabel(count, gi === points.length - 1, nine.pending, step);
      if (!label) return;

      const x = pad.left + step * i + step / 2;
      const distance = otherMarks.get(gi) === side ? 29 : 11;
      const y = priceY(item[side], minY, maxY, pad.top, plotH) + (side === "low" ? distance : -distance);
      signalLayer += `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle" dominant-baseline="central" class="k-nine k-nine-${side}${count === 9 && label === "9" ? " nine-big" : ""}">${label}</text>`;
    });
  }
  if (crossMarks.length) {
    for (const m of crossMarks) {
      if (m.i < state.start || m.i >= state.start + state.visible) continue;
      const i = m.i - state.start;
      const item = view[i];
      const x = pad.left + step * i + step / 2;
      const isB = m.type === "B";
      const y = isB ? priceY(item.low, minY, maxY, pad.top, plotH) + 14 : priceY(item.high, minY, maxY, pad.top, plotH) - 14;
      const cy = clamp(y, pad.top + 7, height - pad.bottom - 7);
      signalLayer += `<g class="k-bs ${isB ? "k-bs-b" : "k-bs-s"}"><circle cx="${x.toFixed(1)}" cy="${cy.toFixed(1)}" r="6.5"/><text x="${x.toFixed(1)}" y="${(cy + 3).toFixed(1)}" text-anchor="middle">${isB ? "多" : "空"}</text></g>`;
    }
  }
  // 策略形态 B/S/T 标记（方块，仿同花顺）
  if (strat) {
    for (const m of strat.marks) {
      if (m.i < state.start || m.i >= state.start + state.visible) continue;
      const i = m.i - state.start;
      const item = view[i];
      const x = pad.left + step * i + step / 2;
      let y, cls, label;
      if (m.type === "B") { y = priceY(item.low, minY, maxY, pad.top, plotH) + 15; cls = "k-st-b"; label = "B"; }
      else if (m.type === "S") { y = priceY(item.high, minY, maxY, pad.top, plotH) - 15; cls = "k-st-s"; label = "S"; }
      else { y = m.side === "high" ? priceY(item.high, minY, maxY, pad.top, plotH) - 15 : priceY(item.low, minY, maxY, pad.top, plotH) + 15; cls = "k-st-t"; label = "T"; }
      const cy = clamp(y, pad.top + 7, height - pad.bottom - 7);
      signalLayer += `<g class="k-st ${cls}"><rect x="${(x - 6).toFixed(1)}" y="${(cy - 6).toFixed(1)}" width="12" height="12" rx="2.5"/><text x="${x.toFixed(1)}" y="${(cy + 3.2).toFixed(1)}" text-anchor="middle">${label}</text></g>`;
    }
  }

  const lastY = priceY(last.close, minY, maxY, pad.top, plotH);

  // 点选只更新读数和十字线，保留当前视窗内的蜡烛、筹码和指标 SVG。
  function selection() {
    const selectedIndex = state.selected === null ? -1 : state.selected - state.start;
    const selected = selectedIndex >= 0 && selectedIndex < view.length ? view[selectedIndex] : last;
    const selectedLocal = selectedIndex >= 0 && selectedIndex < view.length ? selectedIndex : view.length - 1;
    const selectedGlobal = state.start + selectedLocal;
    state.selected = selectedGlobal;
    const previous = points[selectedGlobal - 1];
    const changePercent = previous && previous.close ? ((selected.close - previous.close) / previous.close) * 100 : null;
    const changeClass = changePercent === null ? "" : changePercent >= 0 ? "gain" : "loss";
    const selectedX = pad.left + step * selectedLocal + step / 2;
    const selectedY = priceY(selected.close, minY, maxY, pad.top, plotH);

    // 指标读数图例（跟随选中K线）
    const legend = viewLines
      .map((l) => {
        const v = l.slice[selectedLocal];
        if (v == null || !Number.isFinite(v)) return "";
        return `<span style="--indicator-color:${l.color}">${l.name}:${fmtPrice(v)}</span>`;
      })
      .join("");
    // 策略形态状态读数
    const stratLegend = strat
      ? `<span class="k-strat-state ${strat.state[selectedGlobal] === 1 ? "st-long" : "st-short"}">${strat.state[selectedGlobal] === 1 ? "策略·多头持有" : "策略·空头观望"}</span>`
      : "";

    const turn = nine && (nine.low[selectedGlobal] || nine.high[selectedGlobal]);
    const forming = state.minute && state.nine.pending && selectedGlobal === points.length - 1;
    const signal = (strat?.marks ?? crossMarks).find(m => m.i === selectedGlobal);
    const readings = [
      forming && "未收线",
      turn && `${nine.low[selectedGlobal] ? '低' : '高'}九转 ${turn}${selectedGlobal === points.length - 1 && nine.pending ? '（盘中暂定）' : ''}`,
      signal && (strat ? `策略 ${signal.type}` : signal.type === 'B' ? '均线上穿' : '均线下穿'),
    ].filter(Boolean).join(" · ");
    const tip = `
      <strong>${selected.date} ${readings}</strong>
      <span class="${changeClass}">涨幅 ${fmtPercent(changePercent)}</span>
      <span>开 ${fmtPrice(selected.open)}</span>
      <span>${forming ? "现" : "收"} ${fmtPrice(selected.close)}</span>
      <span>高 ${fmtPrice(selected.high)}</span>
      <span>低 ${fmtPrice(selected.low)}</span>
      ${chips.max > 0 ? `<span class="k-chip-hint">全段估算峰 ${fmtPrice(chips.peakPrice)} · 均 ${fmtPrice(chips.avgCost)}</span>` : ""}
    `;
    if (controls) {
      const slider = controls.querySelector("#chart-cursor");
      slider.max = points.length - 1;
      slider.value = selectedGlobal;
      const text = (tip + stratLegend + legend).replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
      slider.setAttribute("aria-valuetext", text);
      const range = controls.querySelector("#chart-range");
      const label = `显示 ${state.visible} ${state.minute ? "根" : "日"} · ${selected.date}`;
      if (range.textContent !== label) range.textContent = label;
    }
    return { tip, legend: stratLegend + legend, selectedX, selectedY };
  }

  state.updateSelection = () => {
    const { tip, legend, selectedX, selectedY } = selection();
    const legendNode = el.querySelector(".k-legend");
    if (Boolean(legend) !== Boolean(legendNode)) return renderKlineChart(el);
    el.querySelector(".kline-tip").innerHTML = tip;
    if (legendNode) legendNode.innerHTML = legend;
    const line = el.querySelector(".k-select");
    line.setAttribute("x1", selectedX.toFixed(1));
    line.setAttribute("x2", selectedX.toFixed(1));
    const dot = el.querySelector(".k-selected-dot");
    dot.setAttribute("cx", selectedX.toFixed(1));
    dot.setAttribute("cy", selectedY.toFixed(1));
  };

  const { tip, legend, selectedX, selectedY } = selection();
  const tickDate = date => state.minute && width < 340 ? date.slice(5) : date;
  el.innerHTML = `
    <div class="kline-tip">${tip}</div>
    ${legend ? `<div class="k-legend">${legend}</div>` : ""}
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="近期K线图（含主图指标与信号）">
      <rect x="0" y="0" width="${width}" height="${height}" class="k-bg"/>
      ${grid}
      ${chipLayer}
      ${candles}
      ${indicatorLayer}
      ${signalLayer}
      <line x1="${pad.left}" y1="${lastY.toFixed(1)}" x2="${width - pad.right}" y2="${lastY.toFixed(1)}" class="k-last"/>
      <text x="${width - pad.right - 4}" y="${(lastY - 5).toFixed(1)}" text-anchor="end" class="k-last-label">${fmtPrice(last.close)}</text>
      <line x1="${selectedX.toFixed(1)}" y1="${pad.top}" x2="${selectedX.toFixed(1)}" y2="${height - pad.bottom}" class="k-select"/>
      <circle cx="${selectedX.toFixed(1)}" cy="${selectedY.toFixed(1)}" r="3.2" class="k-selected-dot"/>
      <text x="${pad.left}" y="${height - 7}" class="k-date">${tickDate(view[0].date)}</text>
      <text x="${width - pad.right}" y="${height - 7}" text-anchor="end" class="k-date">${tickDate(last.date)}</text>
    </svg>
  `;
}

function pointerDistance(a, b) {
  return Math.hypot(a.x - b.x, a.y - b.y);
}

function pointerCenterRatio(el, a, b) {
  const rect = el.getBoundingClientRect();
  const x = (a.x + b.x) / 2 - rect.left;
  const geom = klineGeometry(el, ensureKlineState(el));
  return clamp((x - geom.pad.left) / Math.max(geom.plotW, 1), 0, 1);
}

function scheduleKlineRender(el) {
  const state = ensureKlineState(el);
  if (state.pendingFrame) return;
  state.pendingFrame = true;
  requestAnimationFrame(() => {
    state.pendingFrame = false;
    if (state === el._klineState) renderKlineChart(el);
  });
}

function setKlineVisibleAround(el, visible, ratio) {
  const state = ensureKlineState(el);
  const oldVisible = state.visible;
  const center = state.start + oldVisible * ratio;
  state.visible = clamp(visible, Math.min(5, state.points.length), state.points.length);
  state.start = clamp(Math.round(center - state.visible * ratio), 0, Math.max(0, state.points.length - state.visible));
  scheduleKlineRender(el);
}

function selectKlineAt(el, clientX) {
  const state = ensureKlineState(el);
  const geom = klineGeometry(el, state);
  const rect = el.getBoundingClientRect();
  const x = clientX - rect.left;
  const local = clamp(Math.floor(((x - geom.pad.left) / Math.max(geom.plotW, 1)) * geom.visible), 0, geom.visible - 1);
  const selected = clamp(state.start + local, 0, state.points.length - 1);
  if (state.selected === selected) return;
  state.selected = selected;
  if (!state.pendingFrame) state.updateSelection();
}

function bindKlineInteraction(el) {
  if (el._klineBound) return;
  el._klineBound = true;
  const controls = document.getElementById("chart-controls");
  const cursor = controls.querySelector("#chart-cursor");
  function goTo(index) {
    const state = ensureKlineState(el);
    if (!state.points.length) return;
    state.selected = clamp(index, 0, state.points.length - 1);
    const start = clamp(state.start, state.selected - state.visible + 1, state.selected);
    if (start === state.start && !state.pendingFrame) return state.updateSelection();
    state.start = start;
    scheduleKlineRender(el);
  }
  cursor.addEventListener("input", () => goTo(Number(cursor.value)));
  controls.addEventListener("click", event => {
    const action = event.target.closest("[data-k-action]")?.dataset.kAction;
    if (!action) return;
    const state = ensureKlineState(el);
    const n = state.points.length;
    if (!n) return;
    if (action === "prev" || action === "next") return goTo(state.selected + (action === "next" ? 1 : -1));
    if (action === "reset") {
      state.visible = Math.min(60, n);
      state.start = n - state.visible;
      state.selected = n - 1;
      scheduleKlineRender(el);
      return;
    }
    const ratio = (state.selected + .5 - state.start) / state.visible;
    setKlineVisibleAround(el, Math.round(state.visible * (action === "in" ? .75 : 1.4)), ratio);
  });
  el.addEventListener("pointerdown", (event) => {
    const state = ensureKlineState(el);
    if (!state.points.length) return;
    el.setPointerCapture?.(event.pointerId);
    state.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    state.hadMultiTouch = state.pointers.size > 1;
    state.drag = { x: event.clientX, y: event.clientY, start: state.start, moved: false };
    if (state.pointers.size === 2) {
      const [a, b] = [...state.pointers.values()];
      state.pinch = {
        distance: pointerDistance(a, b),
        visible: state.visible,
        ratio: pointerCenterRatio(el, a, b),
      };
    }
  });

  el.addEventListener("pointermove", (event) => {
    const state = ensureKlineState(el);
    if (!state.pointers.has(event.pointerId)) return;
    state.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });

    if (state.pointers.size >= 2 && state.pinch) {
      const [a, b] = [...state.pointers.values()];
      const distance = pointerDistance(a, b);
      if (distance > 0 && state.pinch.distance > 0) {
        const ratio = distance / state.pinch.distance;
        const nextVisible = Math.round(state.pinch.visible / ratio);
        state.hadMultiTouch = true;
        setKlineVisibleAround(el, nextVisible, state.pinch.ratio);
      }
      return;
    }

    if (!state.drag) return;
    const dx = event.clientX - state.drag.x;
    const dy = event.clientY - state.drag.y;
    if (Math.abs(dx) > 5 || Math.abs(dy) > 5) state.drag.moved = true;
    const geom = klineGeometry(el, state);
    const candleStep = geom.plotW / Math.max(geom.visible, 1);
    const delta = Math.round(-dx / Math.max(candleStep, 1));
    const nextStart = clamp(state.drag.start + delta, 0, Math.max(0, state.points.length - state.visible));
    if (nextStart !== state.start) {
      state.start = nextStart;
      scheduleKlineRender(el);
    }
  });

  const releasePointer = (event) => {
    const state = ensureKlineState(el);
    const wasTap = state.drag && !state.drag.moved && !state.hadMultiTouch && state.pointers.size <= 1;
    if (wasTap) selectKlineAt(el, event.clientX);
    state.pointers.delete(event.pointerId);
    state.drag = null;
    state.pinch = null;
    if (state.pointers.size < 2) state.hadMultiTouch = false;
  };

  el.addEventListener("pointerup", releasePointer);
  el.addEventListener("pointercancel", (event) => {
    const state = ensureKlineState(el);
    state.pointers.delete(event.pointerId);
    state.drag = null;
    state.pinch = null;
    state.hadMultiTouch = false;
  });

  el.addEventListener(
    "wheel",
    (event) => {
      const state = ensureKlineState(el);
      if (!state.points.length || event.ctrlKey || event.metaKey || !event.shiftKey) return;
      event.preventDefault();
      const geom = klineGeometry(el, state);
      const rect = el.getBoundingClientRect();
      const ratio = clamp((event.clientX - rect.left - geom.pad.left) / Math.max(geom.plotW, 1), 0, 1);
      const factor = event.deltaY > 0 ? 1.18 : 0.84;
      setKlineVisibleAround(el, Math.round(state.visible * factor), ratio);
    },
    { passive: false },
  );
}

function renderChartRegime(option, data, pending = false, minute = false) {
  const field = id => document.getElementById("chart-" + id);
  const info = !minute && data?.analysis;
  const badge = field("regime-label");
  field("regime-symbol").textContent = option.textContent.trim();
  badge.hidden = !info;
  field("regime-data").hidden = !info;
  field("regime-state").textContent = "";
  if (!info) {
    field("regime-status").textContent = minute
      ? "分钟图使用新浪原始行情，未另做复权。切换到日 K 查看走势与波动分析。"
      : !data ? "正在加载…" :
      data.kline.length < 30 ? "日 K 不足 30 根，暂无法分析" : "日 K 数据不完整，暂无法分析";
    return;
  }

  const vol = info.vol;
  const pct = value => Number.isFinite(value) ? value + "%" : "—";
  const rank = value => Number.isFinite(value) ? pct(Math.round(value * 100)) : "—";
  badge.textContent = info.label;
  badge.style.background = PALETTE.regimeGrad[info.regime];
  field("regime-state").textContent = vol.hv60 == null ? "" : `波动${vol.state}`;
  const minutes = pending ? "加载中…" : info.label_30m;
  field("regime-status").textContent =
    `日 K ${info.label_daily} · 30 分钟 ${minutes} · 日线截至 ${data.latest_date || "—"}`;
  field("hv20").textContent = pct(vol.hv20);
  field("hv60").textContent = pct(vol.hv60);
  field("pctile").textContent = pct(vol.pctile);
  field("atr").textContent = pct(vol.atr_pct);
  field("outside").textContent = rank(info.outside_ratio);
  field("bandwidth").textContent = rank(info.bandwidth_pct);
  field("bandwidth-30m").textContent = rank(info.bandwidth_pct_30m);
  field("ma-dev").textContent = (info.ma_dev_pct > 0 ? "+" : "") + pct(info.ma_dev_pct);

  const combined = field("combined");
  combined.hidden = !info.combined;
  combined.textContent = info.combined ? `${info.combined.label} · ${info.combined.title}` : "";
  const alert = field("alert");
  alert.textContent = [info.alert?.[1], vol.alert_text].filter(Boolean).join(" · ");
  alert.hidden = !alert.textContent;
}

function bindPositionChart() {
  const stock = document.getElementById("chart-stock");
  if (!stock) return;
  const chart = document.getElementById("position-kline");
  const status = document.getElementById("chart-status");
  const search = document.getElementById("chart-search");
  const filterResult = document.getElementById("chart-filter-result");
  const retry = document.getElementById("chart-retry");
  const auto = document.getElementById("chart-auto");
  const autoKey = "jungle-chart-auto-refresh";
  const refreshInterval = 15 * 60 * 1000;
  let lastCheck = 0;
  const initial = JSON.parse(document.getElementById("position-kline-data").textContent);
  const initialCode = [...stock.options].find(option => option.defaultSelected).value;
  const periods = [...document.querySelectorAll("#chart-periods [data-period]")];
  let active = periods.find(btn => btn.getAttribute("aria-pressed") === "true");
  // 缓存按标的和周期分开，未收线的快照只作预览，切回时仍请求新数据。
  const recent = new Map();
  let request;

  function followingLatest() {
    const state = chart._klineState;
    return !state?.points.length || (!state.pointers.size && !state.drag && !state.pinch &&
      state.selected === state.points.length - 1 && state.start + state.visible >= state.points.length);
  }

  async function showStock(cached, force = false, automatic = false) {
    request?.abort();
    lastCheck = Date.now();
    const controller = new AbortController();
    request = controller;
    const period = active.dataset.period;
    const minute = period !== "1d";
    const label = active.textContent.trim();
    if (!automatic) retry.hidden = !minute;
    retry.disabled = true;
    if (!automatic) retry.textContent = minute ? "刷新行情" : "重试加载日 K";
    const option = stock.selectedOptions[0];
    const code = option.value;
    const held = option.hasAttribute("data-held");
    const key = `${code}:${period}`;
    const endpoint = `/api/${held ? "positions" : "charts"}/${encodeURIComponent(code)}/kline` +
      (minute ? `?period=${period}` : "");
    let data = recent.get(key) || (code === initialCode && !minute ? initial : null);
    let detail = "";

    function display(message = "") {
      const provisional = minute && !!data?.intraday;
      const latest = !data?.latest_date ? `暂无${label}数据` : [
        provisional ? `${label} · ${data.latest_date} 结束（未收线）` : `${label} 截至 ${data.latest_date}`,
        data.needs_refresh ? "可能滞后" : "",
      ].filter(Boolean).join(" · ");
      status.textContent = !data ? message : [latest, message].filter(Boolean).join(" · ");
      const signalDate = document.getElementById("signal-chart-date");
      if (signalDate) signalDate.textContent = (data?.latest_date || "—") + (provisional ? "（未收线）" : "");
      const serialized = JSON.stringify(data?.kline || []);
      if (chart.dataset.kline !== serialized || chart.dataset.period !== period ||
          chart.dataset.intraday !== String(provisional)) {
        const visible = automatic && chart._klineState?.visible;
        chart.dataset.kline = serialized;
        chart.dataset.period = period;
        chart.dataset.intraday = String(provisional);
        delete chart._klineState;
        if (visible) {
          const state = ensureKlineState(chart);
          state.visible = Math.min(visible, state.points.length);
          state.start = state.points.length - state.visible;
        }
        renderKlineChart(chart);
      }
      renderChartRegime(option, data, true, minute);
    }

    async function load(path) {
      const response = await fetch(apiUrl(path), { signal: controller.signal });
      const result = await response.json();
      if (!response.ok) {
        if (minute && [404, 503].includes(response.status) && typeof result?.detail === "string") {
          detail = result.detail;
        }
        throw new Error("行情请求失败");
      }
      if ((result.period || "1d") !== period || (minute && !Array.isArray(result.kline))) {
        throw new Error("行情周期不符");
      }
      return result;
    }

    try {
      if (minute || force || !data || (held && !cached)) {
        if (!automatic) display(data ? "正在核对缓存" : `正在加载${label}…`);
        const refresh = force && (minute || held) ? (minute ? "&refresh=1" : "?refresh=1") : "";
        data = await load(endpoint + refresh);
        if (controller.signal.aborted) return;
        // 新数据返回前可能已经开始拖动或回看历史，这时保持原图及光标。
        if (automatic) {
          if (!auto.checked || document.hidden || !followingLatest()) return;
          retry.hidden = !minute;
          retry.textContent = minute ? "刷新行情" : "重试加载日 K";
        }
      }
      if (!minute && !force && held && data.needs_refresh) {
        display("正在检查更新");
        data = await load(`${endpoint}?refresh=1`);
        if (controller.signal.aborted) return;
        display(data.checked ? "" : "暂未获取到更新");
      } else {
        display(data.checked === false ? "暂未获取到更新" : "");
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      retry.hidden = false;
      retry.textContent = "重试加载";
      display(data ? (detail || "加载失败。") + "已保留上次行情。" : detail || `${label}加载失败，请稍后重试`);
      if (!data) {
        if (!minute) document.getElementById("chart-regime-status").textContent = "暂无分析数据";
        return;
      }
    } finally {
      if (!controller.signal.aborted) retry.disabled = false;
    }

    if (!data?.kline?.length || data.checked === false) retry.hidden = false;
    recent.delete(key);
    recent.set(key, data);
    if (recent.size > 8) recent.delete(recent.keys().next().value);
    if (minute || !data.analysis) return;
    // 只补齐同一标的、同一交易日的双周期结果。分钟源失败时保留图中日线。
    let analysis = data.analysis;
    try {
      const result = await load(`/api/charts/${encodeURIComponent(code)}/regime`);
      if (result.code === code && result.latest_date === data.latest_date && result.analysis) {
        analysis = result.analysis;
      }
    } catch (_) { /* 日线分析已显示 */ }
    if (!controller.signal.aborted) renderChartRegime(option, { ...data, analysis });
  }

  function filterStocks() {
    const query = search.value.trim().toLowerCase();
    const matches = [...stock.options].filter(option => option.textContent.toLowerCase().includes(query));
    for (const option of stock.options) option.hidden = !option.selected && !matches.includes(option);
    filterResult.hidden = !query;
    filterResult.textContent = matches.length ?
      `匹配 ${matches.length} 只。${matches.length === 1 ? '按回车查看。' : '从列表切换股票。'}` : "未匹配可选股票，仍显示当前图表。";
    return matches;
  }

  function changeStock() {
    search.value = "";
    filterStocks();
    const url = new URL(window.location.href);
    url.hash = "";
    url.searchParams.set("code", stock.value);
    for (const key of ["name", "strategy", "date"]) url.searchParams.delete(key);
    const option = stock.selectedOptions[0];
    if (!option.hasAttribute("data-held")) url.searchParams.set("name", option.dataset.name);
    document.querySelector(".signal-context")?.remove();
    window.history.replaceState(null, "", url);
    showStock();
  }

  for (const btn of periods) {
    btn.addEventListener("click", () => {
      if (btn === active) return;
      active = btn;
      for (const other of periods) other.setAttribute("aria-pressed", String(other === active));
      const title = active.dataset.period === "1d" ? "日 K 图" : active.textContent.trim() + "图";
      document.getElementById("position-charts-title").textContent = title;
      document.title = title + " · 持仓工作台";
      chart.setAttribute("aria-label", title + "走势");
      const url = new URL(window.location.href);
      if (active.dataset.period === "1d") url.searchParams.delete("period");
      else url.searchParams.set("period", active.dataset.period);
      window.history.replaceState(null, "", url);
      showStock();
    });
  }
  retry.addEventListener("click", () => showStock(null, true));
  try { auto.checked = localStorage.getItem(autoKey) !== "off"; } catch (_) {}
  function refreshLatest(resumed = false) {
    if (!auto.checked || document.hidden || retry.disabled || !followingLatest()) return;
    if (Date.now() - lastCheck < refreshInterval) return;
    // 预留一轮午间收线检查。后台标签恢复后也补查一次，避免错过收盘。
    if (resumed || isCnTradingRefreshWindow(15)) showStock(null, true, true);
  }
  auto.addEventListener("change", () => {
    try { localStorage.setItem(autoKey, auto.checked ? "on" : "off"); } catch (_) {}
    if (auto.checked) refreshLatest(true);
  });
  window.setInterval(() => refreshLatest(), 60 * 1000);
  document.addEventListener("visibilitychange", () => refreshLatest(true));
  search.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    const matches = filterStocks();
    if (matches.length !== 1) return;
    stock.value = matches[0].value;
    changeStock();
    stock.focus();
  });
  search.addEventListener("input", filterStocks);
  stock.addEventListener("change", changeStock);
  document.getElementById("chart-settings").addEventListener("click", openKlineSettings);
  bindKlineInteraction(chart);
  document.querySelector('#chart-controls [data-k-action="reset"]')?.addEventListener("click", () => {
    // 先让图表处理回到最新，再检查回看期间错过的更新。
    queueMicrotask(() => refreshLatest(true));
  });
  window.addEventListener("resize", () => scheduleKlineRender(chart));

  const linkedCode = window.location.hash.replace(/^#kcard-/, "");
  if (linkedCode && [...stock.options].some(option => option.value === linkedCode)) {
    stock.value = linkedCode;
  }
  if (stock.value === initialCode) showStock(initial);
  else changeStock();
}

bindPositionChart();

// 消息面区块折叠（t_946d673a：复刻日K折叠交互，默认收缩，localStorage 按 code 记忆展开态）
function bindNewsCards() {
  const cards = [...document.querySelectorAll(".news-card")];
  if (!cards.length) return;
  const KEY = "jungle-news-expand-v1";
  let expanded = {};
  try { expanded = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { expanded = {}; }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(expanded)); } catch (e) {} };

  cards.forEach((card) => {
    // 按钮与列表同容器内查询（t_c2936bbb 教训），绑定前判空
    const toggle = card.querySelector(".news-toggle");
    const chev = toggle ? toggle.querySelector(".kchev") : null;
    const code = card.id.replace(/^newscard-/, "");
    if (!toggle) return;

    const setOpen = (isOpen) => {
      card.classList.toggle("collapsed", !isOpen);
      if (chev) chev.textContent = isOpen ? "▾ 收起" : "▸ 展开";
      toggle.setAttribute("aria-expanded", isOpen ? "true" : "false");
    };

    toggle.addEventListener("click", () => {
      expanded[code] = !card.classList.contains("collapsed") ? false : true;
      save();
      setOpen(expanded[code]);
    });
    setOpen(!!expanded[code]);
  });
}

bindNewsCards();

// ETF资金流向（双维度：盘中主力净流入 + 当日申购净流入T+1）
let _etfData = null;
let _etfBusy = false;
function etfText(value) {
    return String(value ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
let _etfTab = 'realtime';

async function loadETFFlow() {
    const listEl = document.getElementById('etf-flow-list');
    if (!listEl || _etfBusy) return;
    _etfBusy = true;
    const reload = document.getElementById('etf-refresh');
    reload.disabled = true;
    reload.textContent = '读取中…';
    listEl.setAttribute('aria-busy', 'true');
    try {
        const response = await fetch(apiUrl('/api/etf-moneyflow'));
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        // 接口未提供行情时间。只记录本页读取时刻，切换标签时不重新计时。
        _etfData = {...data, readAt: new Date().toLocaleString('zh-CN', {
            timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
            hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
        })};
        renderETFTab();
    } catch (err) {
        console.error('加载ETF资金流向失败:', err);
        document.getElementById('etf-update-time').textContent = '读取失败';
        if (!_etfData?.items?.length && !_etfData?.apply?.top_inflow?.length) {
            listEl.innerHTML = '<div class="etf-loading">加载失败，请点击上方按钮重试</div>';
        } else {
            document.getElementById('etf-update-time').textContent = `读取失败，保留上次结果（${_etfData.readAt} 读取）`;
        }
    } finally {
        _etfBusy = false;
        reload.disabled = false;
        reload.textContent = '重新读取';
        listEl.setAttribute('aria-busy', 'false');
    }
}

function renderETFTab() {
    const data = _etfData;
    if (!data) return;
    const listEl = document.getElementById('etf-flow-list');
    const summaryEl = document.getElementById('etf-summary');
    const timeEl = document.getElementById('etf-update-time');
    const noteEl = document.getElementById('etf-note');

    if (_etfTab === 'realtime') {
        const items = data.items || [];
        if (!items.length) {
            timeEl.textContent = '暂无主力净流入数据';
            listEl.innerHTML = '<div class="etf-loading">暂无数据</div>';
            summaryEl.innerHTML = '';
            noteEl.textContent = '';
            return;
        }
        timeEl.textContent = `页面读取于 ${data.readAt}（北京时间）`;
        const totalInflow = items.every(x => Number.isFinite(x.main_net_inflow))
            ? items.reduce((s, x) => s + x.main_net_inflow, 0) : null;
        const top = items[0];
        summaryEl.innerHTML = `
            <div class="etf-summary-card"><div class="label">榜内 ${items.length} 只净额合计</div><div class="value ${totalInflow > 0 ? 'positive' : 'negative'}">${formatMoney(totalInflow)}</div></div>
            <div class="etf-summary-card"><div class="label">净额最高</div><div class="value" style="font-size:13px;">${etfText(top.name)}</div></div>
            <div class="etf-summary-card"><div class="label">统计口径</div><div class="value" style="font-size:13px;">超大单+大单净额</div></div>
        `;
        listEl.innerHTML = `
            <table class="etf-flow-table" aria-label="盘中主力净流入">
                <thead><tr><th>ETF</th><th>现价</th><th>涨跌幅</th><th class="etf-hide-mobile">成交额</th><th>主力净流入</th></tr></thead>
                <tbody>
                ${items.map(it => {
                    const chgCls = it.change_pct > 0 ? 'gain' : it.change_pct < 0 ? 'loss' : 'neutral';
                    const flowCls = it.main_net_inflow > 0 ? 'positive' : 'negative';
                    return `<tr>
                        <th scope="row" class="etf-name-cell"><span class="n">${etfText(it.name)}</span><span class="c">${etfText(it.code)}</span></th>
                        <td>${it.price > 0 ? it.price.toFixed(3) : "—"}</td>
                        <td class="${chgCls}">${it.change_pct > 0 ? '+' : ''}${Number.isFinite(it.change_pct) ? it.change_pct.toFixed(2) + "%" : "—"}</td>
                        <td class="etf-hide-mobile neutral">${formatMoney(it.amount)}</td>
                        <td class="inflow-cell ${flowCls}">${it.main_net_inflow > 0 ? '+' : ''}${formatMoney(it.main_net_inflow)}</td>
                    </tr>`;
                }).join('')}
                </tbody>
            </table>`;
        noteEl.textContent = '主力净流入为超大单和大单买卖净额。新浪行情最多缓存约 3 分钟，页面读取时间与成交时间可能不同。金额单位为元。';
    } else {
        const apply = data.apply;
        if (!apply || !apply.top_inflow || !apply.top_inflow.length) {
            timeEl.textContent = '暂无申购数据';
            listEl.innerHTML = '<div class="etf-loading">申购数据未生成，等待每日刷新任务…</div>';
            summaryEl.innerHTML = '';
            noteEl.textContent = '';
            return;
        }
        timeEl.textContent = `数据日期 ${apply.data_date || "未知"}（T+1 官方份额）`;
        summaryEl.innerHTML = `
            <div class="etf-summary-card"><div class="label">净申购ETF数</div><div class="value positive">${etfText(apply.inflow_count)} 只</div></div>
            <div class="etf-summary-card"><div class="label">净申购总额</div><div class="value positive">${formatMoney(apply.total_inflow)}</div></div>
            <div class="etf-summary-card"><div class="label">净赎回总额</div><div class="value negative">${formatMoney(apply.total_outflow)}</div></div>
        `;
        listEl.innerHTML = `
            <table class="etf-flow-table" aria-label="申购净流入">
                <thead><tr><th>ETF</th><th>现价</th><th class="etf-hide-mobile">份额变动</th><th>申购净流入</th></tr></thead>
                <tbody>
                ${apply.top_inflow.map(it => {
                    const chgCls = it.change_pct > 0 ? 'gain' : it.change_pct < 0 ? 'loss' : 'neutral';
                    const flowCls = it.net_inflow > 0 ? 'positive' : 'negative';
                    const deltaTxt = !Number.isFinite(it.delta_shares) ? "—" : it.delta_shares > 0 ? '+' + (it.delta_shares / 1e8).toFixed(2) + '亿份' : (it.delta_shares / 1e8).toFixed(2) + '亿份';
                    return `<tr>
                        <th scope="row" class="etf-name-cell"><span class="n">${etfText(it.name)}</span><span class="c">${etfText(it.code)}</span></th>
                        <td>${it.price > 0 ? it.price.toFixed(3) : "—"}</td>
                        <td class="etf-hide-mobile ${flowCls}">${deltaTxt}</td>
                        <td class="inflow-cell ${flowCls}">${it.net_inflow > 0 ? '+' : ''}${formatMoney(it.net_inflow)}</td>
                    </tr>`;
                }).join('')}
                </tbody>
            </table>`;
        noteEl.textContent = '申购净流入按交易所份额变动 × 单位净值估算，反映一级市场申赎，金额单位为元。';
    }
}

function bindETFTabs() {
    document.getElementById('etf-refresh')?.addEventListener('click', loadETFFlow);
    document.querySelectorAll('.etf-tab').forEach(btn => {
        btn.addEventListener('click', () => {
            _etfTab = btn.dataset.etfTab;
            document.querySelectorAll('.etf-tab').forEach(b => {
                b.classList.toggle('active', b === btn);
                b.setAttribute('aria-pressed', String(b === btn));
            });
            renderETFTab();
        });
    });
}

function formatMoney(value) {
    if (!Number.isFinite(value)) return "—";
    const abs = Math.abs(value);
    if (abs >= 100000000) {
        return (value / 100000000).toFixed(2) + '亿';
    } else if (abs >= 10000) {
        return (value / 10000).toFixed(2) + '万';
    } else {
        return value.toFixed(2);
    }
}

// 页面加载时获取ETF数据
bindETFTabs();
loadETFFlow();

// 持仓页只同步徽章和筛选，不加载股票池。
async function loadHoldingBadges() {
    const cards = document.querySelectorAll('.holdings-row[data-code]');
    if (!cards.length) return;
    try {
        const response = await fetch(apiUrl('/api/regime/holdings'));
        if (!response.ok) return;
        const { stocks } = await response.json();
        const byCode = Object.fromEntries(stocks.map(s => [s.code, s]));
        cards.forEach(card => {
            const s = byCode[card.dataset.code];
            if (!s) return;
            const badge = card.querySelector('.regime-badge');
            const sub = card.parentElement.querySelector('.regime-sub');
            if (badge) {
                badge.textContent = s.label;
                badge.dataset.fallback = s.label;
                const grad = PALETTE.regimeGrad[s.regime] || PALETTE.regimeGrad.neutral;
                badge.style.background = grad;
                badge.style.color = PALETTE.white;
            }
            if (sub) sub.textContent = `${s.label} · 日 K ${s.label_daily || '-'} / 30 分 ${s.label_30m || '-'}`;
            card.dataset.regime = s.label;   // 双周期结果同步给筛选条
        });
        document.dispatchEvent(new Event('jt-holdings-regime'));
    } catch (_) { /* 保留首屏日线分类 */ }
}

loadHoldingBadges();

async function loadPositionRegime(refresh = false) {
    const posCodes = Array.from(document.querySelectorAll('#chart-stock option[data-held]'), o => o.value);
    const listEl = document.getElementById('regime-panel-list');
    if (!listEl || listEl.dataset.scanning === '1') return;
    const timeEl = document.getElementById('regime-panel-time');
    const countEl = document.getElementById('regime-countbar');
    const alertEl = document.getElementById('regime-alerts');
    const poolEl = document.getElementById('regime-pool');
    listEl.dataset.scanning = '1';
    const rescan = document.getElementById('regime-rescan-btn');
    const restoreRescan = rescan && document.activeElement === rescan;
    if (rescan) {
        rescan.disabled = true;
        rescan.textContent = '扫描中…';
    }
    try {
        const response = await fetch(apiUrl('/api/regime/latest' + (refresh ? '?refresh=1' : '')));
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        if (!Array.isArray(data.stocks) || !data.stocks.length) throw new Error('暂无有效扫描结果');
        const byCode = {};
        (data.stocks || []).forEach(s => { byCode[s.code] = s; });
        const alertByCode = {};
        (data.alerts || []).forEach(a => { alertByCode[a.code] = a; });

        // 更新时间
        if (timeEl) {
            const stamp = data.fetchedAt || data.asOf || '未知时间';
            timeEl.textContent = data.stale ? `扫描未完成，显示 ${stamp} 缓存` : `更新于 ${stamp}`;
        }

        // 0) 计数条：全池四分类统计 + 操作按钮
        const c = data.counts || {};
        const ORDER = { squeeze: 0, trending: 1, ranging: 2, neutral: 3 };
        const LABELS = { squeeze: '挤压待变', trending: '趋势型', ranging: '区间型', neutral: '中性' };
        if (countEl) {
            countEl.innerHTML = Object.keys(LABELS).map(k =>
                `<span class="rc-cnt ${k}">${LABELS[k]} ${c[k] || 0}</span>`).join('') +
                `<span class="rc-actions">
                    <button type="button" class="regime-mini-btn" id="regime-rescan-btn">重新扫描</button>
                    <button type="button" class="regime-mini-btn" id="regime-pool-btn">股票池</button>
                </span>`;
            document.getElementById('regime-rescan-btn').addEventListener('click', () => loadPositionRegime(true));
            const poolButton = document.getElementById('regime-pool-btn');
            poolButton.disabled = !data.stocks.some(s => !posCodes.includes(s.code));
            poolButton.setAttribute('aria-controls', 'regime-pool');
            poolButton.setAttribute('aria-expanded', String(!poolEl.hidden));
            poolButton.addEventListener('click', () => {
                if (!poolEl) return;
                const show = poolEl.hidden;
                poolEl.hidden = !show;
                poolButton.setAttribute('aria-expanded', String(show));
                if (show && !poolEl.dataset.rendered) renderPool();
            });
        }

        // 0.5) 预警区合并展示：带宽张开预警 + 波动率警示（扩张红/收敛绿，A股语义）
        if (alertEl) {
            const volAlerts = (data.stocks || []).filter(s => s.vol && s.vol.alert)
                .map(s => ({
                    code: s.code, name: s.name, text: s.vol.alert_text,
                    cls: s.vol.state_cls === 'expand' ? 'up' : s.vol.state_cls === 'squeeze' ? 'down' : '',
                }));
            const bwAlerts = (data.alerts || []).map(a => ({
                code: a.code, name: a.name, text: a.text,
                cls: a.type === 'squeeze_break_up' ? 'up' : 'down',
            }));
            alertEl.innerHTML = [...bwAlerts, ...volAlerts].map(a =>
                `<div class="ra-row ${a.cls}">${esc(a.name)}（${esc(a.code)}）：${esc(a.text)}</div>`
            ).join('');
        }

        // chip 渲染器（持仓与股票池共用）：走势分类 × 波动率观察 合并卡
        function esc(value) {
            const el = document.createElement('div');
            el.textContent = String(value ?? '');
            return el.innerHTML.replaceAll('"', '&quot;');
        }

        function chipHtml(s, al, isHeld, code) {
            if (!s) return `<div class="vol-chip"><div class="vc-top"><span class="vc-name">${esc(code)} · 暂无分类数据</span></div></div>`;
            const v = s.vol || {};
            const hasVol = v.hv20 != null;
            const grad = PALETTE.regimeGrad[s.regime] || PALETTE.regimeGrad.neutral;
            const alertHtml = al ? `<div class="rc-alert"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 2L3 14h7l-1 8 10-12h-7l1-8Z"/></svg> ${esc(al.text || '带宽张开预警')}</div>` : '';
            const cb = s.combined;
            const cbHtml = cb ? `<span class="rv-combined ${esc(cb.cls)}" title="${esc(cb.title)}">${esc(cb.label)}</span>` : '';
            const posTag = isHeld ? '<span class="rv-pos-tag">持仓</span>' : '';
            const volBlock = hasVol ? `
                    <div class="vc-hv">
                        <strong>${v.hv20}%</strong>
                        <small>HV20 年化${v.hv60 != null ? ' · HV60 ' + v.hv60 + '%' : ''}</small>
                        <span class="vc-state">${esc(v.state)}</span>
                    </div>
                    ${v.pctile != null ? `<div class="vc-barwrap" title="当前 HV20 在近一年滚动值中的分位：${v.pctile}%">
                        <div class="vc-bar"><div class="vc-fill ${v.pctile >= 80 ? 'hot' : v.pctile <= 25 ? 'cold' : ''}" style="width: ${v.pctile}%"></div></div>
                        <span class="vc-pct">${v.pctile}%分位</span>
                    </div>` : ''}` : `<div class="vc-hv"><small>波动数据不足</small></div>`;
            return `
                <div class="vol-chip ${esc(v.state_cls || '')}" data-rv-code="${esc(s.code)}" title="${esc(s.name)}：日线 ${esc(s.label_daily || s.label)} / 30分钟 ${esc(s.label_30m)}；轨外${(s.outside_ratio*100).toFixed(0)}% 带宽分位${(s.bandwidth_pct*100).toFixed(0)}%">
                    <div class="vc-top">
                        <span class="vc-name" title="${esc(s.name)} ${esc(s.code)}">${posTag}${esc(s.name)}</span>
                        <span class="rv-badge" style="background:${grad}">${esc(s.label)}</span>
                    </div>
                    <div class="rv-tf">日K ${esc(s.label_daily || '-')} · 30分 ${esc(s.label_30m)}</div>
                    ${volBlock}
                    <div class="rv-ev">轨外${(s.outside_ratio*100).toFixed(0)}% · 带宽分位${(s.bandwidth_pct*100).toFixed(0)}% · 偏离MA20 ${s.ma_dev_pct > 0 ? '+' : ''}${Number(s.ma_dev_pct).toFixed(1)}%</div>
                    ${v.atr_pct != null ? `<div class="vc-foot"><span title="ATR14 / 现价：日均真实波幅，可对照止损距离">日均波幅 ${v.atr_pct}%</span></div>` : ''}
                    ${alertHtml}
                    <div class="rv-bottom">${cbHtml}
                        <a href="/charts?code=${encodeURIComponent(s.code)}" class="vc-link">看日 K ↗</a>
                        ${isHeld ? `<a href="/#pos-${encodeURIComponent(s.code)}" class="vc-link">看持仓 ↗</a>` : ''}
                    </div>
                </div>`;
        }

        // 1) 面板：持仓合并卡（置顶，按分类排序）+ 更新时间
        const posChips = posCodes
            .map(code => ({ code, s: byCode[code] }))
            .sort((a, b) => {
                const ra = a.s ? (ORDER[a.s.regime] ?? 9) : 8;
                const rb = b.s ? (ORDER[b.s.regime] ?? 9) : 8;
                return ra - rb;
            })
            .map(({ code, s }) => chipHtml(s, alertByCode[code], true, code));
        listEl.innerHTML = posChips.join('') || '<div class="etf-loading">暂无持仓，可直接查看股票池。</div>';

        // 1.5) 股票池其余票（默认折叠，点开渲染）
        function renderPool() {
            if (!poolEl) return;
            const others = (data.stocks || []).filter(s => !posCodes.includes(s.code))
                .sort((a, b) => (ORDER[a.regime] ?? 9) - (ORDER[b.regime] ?? 9));
            if (!others.length) {
                poolEl.hidden = true;
                document.getElementById('regime-pool-btn').setAttribute('aria-expanded', 'false');
                return;
            }
            poolEl.classList.add('regime-panel-list');
            poolEl.innerHTML = others.map(s => chipHtml(s, alertByCode[s.code], false)).join('');
            poolEl.dataset.rendered = '1';
        }
        if (poolEl) {
            // 展开的股票池随新结果一起更新，折叠时丢弃旧内容，按需重绘。
            delete poolEl.dataset.rendered;
            poolEl.innerHTML = '';
            if (!poolEl.hidden) renderPool();
        }
        listEl.dataset.updated = '1';
    } catch (err) {
        console.error('加载走势分类失败:', err);
        if (timeEl) timeEl.textContent = listEl.dataset.updated ? '刷新失败，保留上次结果' : '扫描失败';
        if (!listEl.dataset.updated) {
            listEl.innerHTML = '<div class="etf-loading">走势分类暂不可用</div>';
            if (countEl) {
                countEl.innerHTML = '<button type="button" class="regime-mini-btn" id="regime-rescan-btn">重试</button>';
                document.getElementById('regime-rescan-btn').addEventListener('click', () => loadPositionRegime(true));
            }
        }
    } finally {
        delete listEl.dataset.scanning;
        if (rescan) {
            rescan.disabled = false;
            rescan.textContent = '重新扫描';
        }
        if (restoreRescan && document.activeElement === document.body) {
            document.getElementById('regime-rescan-btn')?.focus({preventScroll:true});
        }
    }
}

function bindRegimeScan() {
    const panel = document.getElementById('position-regime');
    const linked = window.location.hash === '#position-regime';
    if (!panel) {
        if (linked) window.location.replace('/charts#position-regime');
        return;
    }
    const list = document.getElementById('regime-panel-list');
    function loadIfOpen() {
        if (panel.open && !list.dataset.updated) loadPositionRegime();
    }
    if (linked) panel.open = true;
    panel.addEventListener('toggle', loadIfOpen);
    loadIfOpen();
}

bindRegimeScan();

function isCnTradingRefreshWindow(lunchGrace = 1) {
  const now = new Date();
  const cn = new Date(now.toLocaleString("en-US", { timeZone: "Asia/Shanghai" }));
  const day = cn.getDay();
  if (day === 0 || day === 6) return false;

  const minutes = cn.getHours() * 60 + cn.getMinutes();
  const morningOpen = 9 * 60 + 30;
  const middayRefresh = 11 * 60 + 30 + lunchGrace;
  const afternoonOpen = 13 * 60;
  const afterCloseRefresh = 15 * 60 + 31;
  return (minutes >= morningOpen && minutes <= middayRefresh) || (minutes >= afternoonOpen && minutes <= afterCloseRefresh);
}

function bindAutoRefresh() {
  const toggle = document.getElementById("auto-holdings");
  if (!toggle) return;
  const key = "jungle-auto-refresh", hint = document.getElementById("refresh-hint");
  const reload = () => {
    try { window.sessionStorage.setItem(SCROLL_STATE_KEY, String(window.scrollY || 0)); } catch (_) {}
    window.location.reload();
  };
  const editor = document.querySelector("[data-position-modal]");
  const calendar = document.querySelector("[data-report-calendar]");
  try { toggle.checked = localStorage.getItem(key) !== "off"; } catch (_) {}
  toggle.addEventListener("change", () => {
    hint.textContent = toggle.checked ? "已开启自动刷新" : "已暂停自动刷新";
    try { localStorage.setItem(key, toggle.checked ? "on" : "off"); } catch (_) {}
  });
  document.getElementById("refresh-holdings").addEventListener("click", reload);
  window.setInterval(() => {
    if (!toggle.checked || document.hidden || !isCnTradingRefreshWindow()) return;
    if (!editor.hidden || editor.dataset.unsaved === "true" || (calendar && !calendar.hidden) ||
        document.querySelector('.holdings-detail:not([hidden]), #holdings-search:focus, [data-report-date-control]:focus-within')) {
      hint.textContent = "正在查看或编辑，本轮已跳过自动刷新";
      return;
    }
    reload();
  }, 15 * 60 * 1000);
}

bindAutoRefresh();

// ===== 黑夜模式（t_712add03）：主题切换 → 重建色板 + 重绘已渲染图表 =====
window.addEventListener("jt-theme-change", () => {
  refreshPalette();
  document.querySelectorAll(".mini-kline").forEach(el => {
    if (el._klineState) delete el._klineState.lines;
  });
  rerenderAllKlines();
});
