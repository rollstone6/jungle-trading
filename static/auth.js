// 保留浏览器原生表单提交和密码管理器，不在客户端保存表单值。
(() => {
  'use strict';
  for (const field of document.querySelectorAll('input[type="password"]')) {
    const row = document.createElement('div');
    row.className = 'password-row';
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'reveal';
    toggle.setAttribute('aria-controls', field.id);
    const label = field.labels[0].textContent;
    function reveal(show) {
      field.type = show ? 'text' : 'password';
      toggle.textContent = show ? '隐藏' : '显示';
      toggle.setAttribute('aria-label', toggle.textContent + label);
    }
    field.before(row);
    row.append(field, toggle);
    reveal(false);
    toggle.addEventListener('click', () => reveal(field.type === 'password'));
    window.addEventListener('pagehide', () => reveal(false));
  }

  const form = document.querySelector('form.fields[action="/login"], form.fields[action="/register"]');
  if (form) {
    // 已离开登录会话，下一位用户无需沿用上次搜索。排序、主题及历史回测偏好保留。
    try {
      const key = 'jungle-holdings-controls-v1';
      const saved = JSON.parse(localStorage.getItem(key));
      if (saved && typeof saved.query === 'string') {
        delete saved.query;
        localStorage.setItem(key, JSON.stringify(saved));
      }
      localStorage.removeItem('jungle-news-expand-v1');
    } catch (_) { /* 存储受限时不阻塞认证 */ }
    const fields = [...form.querySelectorAll('input[required]')];
    const errors = new Map();
    for (const field of fields) {
      const message = document.createElement('small');
      message.id = field.id + '-error';
      message.className = 'field-error';
      message.hidden = true;
      const row = field.closest('.password-row') || field;
      row.after(message);
      errors.set(field, message);
      field.setAttribute('aria-describedby', [message.id, field.getAttribute('aria-describedby')].filter(Boolean).join(' '));
    }
    function issue(field) {
      const value = field.value;
      if (!value) return '请填写' + field.labels[0].textContent;
      if (field.id === 'username' && !value.trim()) return '用户名不能为空格';
      if (!form.elements.invite_code) return '';
      if (field.id === 'invite_code' && !/^[A-Za-z0-9_-]{32}$/.test(value.trim()))
        return '请粘贴完整的 32 位邀请码';
      if (field.id === 'username' && !/^[A-Za-z0-9_.\-\u3400-\u4dbf\u4e00-\u9fff]{3,32}$/.test(value.normalize('NFKC').trim()))
        return '请按下方要求修改用户名';
      if (field.id === 'password' && (!value.trim() || [...value].length < 12 || [...value].length > 128))
        return '请设置 12 至 128 个字符的密码，不能全为空格';
      if (field.id === 'confirm_password' && value !== form.elements.password.value)
        return '两次输入的密码不一致，请重新确认';
      return '';
    }
    function validate(field) {
      const text = issue(field);
      const message = errors.get(field);
      message.textContent = text;
      message.hidden = !text;
      if (text) field.setAttribute('aria-invalid', 'true');
      else field.removeAttribute('aria-invalid');
      return !text;
    }
    form.addEventListener('input', e => {
      if (errors.has(e.target) && e.target.hasAttribute('aria-invalid')) validate(e.target);
      const other = form.elements.confirm_password;
      if (e.target.id === 'password' && other?.hasAttribute('aria-invalid')) validate(other);
    });
    form.addEventListener('submit', e => {
      const invalid = fields.filter(field => !validate(field));
      if (invalid.length) {
        e.preventDefault();
        invalid[0].focus();
      }
    });
    form.noValidate = true;
  }

  const copy = document.getElementById('copy-code');
  copy?.addEventListener('click', async () => {
    const code = document.getElementById('issued-code');
    const status = document.getElementById('copy-result');
    try {
      await navigator.clipboard.writeText(code.textContent);
      status.textContent = '已复制邀请码，请私下发送给受邀人。';
    } catch {
      const selection = window.getSelection();
      selection.selectAllChildren(code);
      status.textContent = '无法自动复制，请手动复制选中的邀请码。';
    }
  });

  // 拒绝重复提交，保留原控件以便键盘用户知道正在执行哪项操作。
  document.addEventListener('submit', e => {
    if (e.defaultPrevented) return;
    const target = e.target;
    if (target.hasAttribute('aria-busy') ||
        (target.dataset.confirm && !window.confirm(target.dataset.confirm))) {
      e.preventDefault();
      return;
    }
    const button = e.submitter || target.querySelector('[type="submit"]');
    if (!button) return;
    target.setAttribute('aria-busy', 'true');
    button.dataset.idleText = button.textContent;
    button.textContent = '处理中…';
    button.setAttribute('aria-disabled', 'true');
  });
  window.addEventListener('pageshow', () => {
    for (const button of document.querySelectorAll('button[data-idle-text]')) {
      button.form.removeAttribute('aria-busy');
      button.removeAttribute('aria-disabled');
      button.textContent = button.dataset.idleText;
      delete button.dataset.idleText;
    }
  });
})();
