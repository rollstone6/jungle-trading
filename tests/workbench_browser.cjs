// 由 check_workbench_ui.py 启动。依赖已安装的 Chromium、playwright-core 和 axe-core。
const assert = require('node:assert/strict');
const {randomBytes} = require('node:crypto');
const {chromium} = require('playwright-core');
const axe = require('axe-core');
const base = process.argv[2];
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);
const manage = '/admin/invitations';
const research = ['/research', ...['funds','rankings','moneyflow','pboc','valuation'].map(k => '/research/' + k)];
const workspace = ['/', '/charts', '/quant', '/backtest', ...research];
const errors = [];

async function browserPage(browser) {
  const page = await browser.newPage({baseURL:base, reducedMotion:'reduce', serviceWorkers:'block'});
  page.setDefaultTimeout(5000);
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (url.pathname.startsWith('/api/'))
      return route.fulfill({status:503, json:{detail:'测试数据暂不可用'}});
    return route.continue();
  });
  return page;
}

async function verifyPage(page, path, theme) {
  const resp = await page.goto(path);
  assert.equal(resp.status(), 200, path);
  assert.equal(new URL(page.url()).pathname, path);
  assert.equal(await page.locator('main').count(), 1, path);
  assert.equal(await page.locator('h1').count(), 1, path);
  if (workspace.includes(path)) {
    assert.equal(await page.locator('.mobile-quicknav [aria-current]').count(), 1, path);
    if (page.viewportSize().width >= 1200) {
      const layout = await page.locator('#workbench').evaluate(main => {
        const contentWidth = el => {
          const style = getComputedStyle(el);
          return el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        };
        return {width:contentWidth(main), available:contentWidth(main.parentElement)};
      });
      assert.ok(layout.width >= 1100 && Math.abs(layout.width - layout.available) <= 1,
        path + ' 正文应填满桌面版导航栏下的可用宽度 ' + JSON.stringify(layout));
      if (path === '/backtest') {
        const cash = await page.locator('#initial-cash').boundingBox();
        const fee = await page.locator('#commission').boundingBox();
        assert.ok(fee.x > cash.x + cash.width && Math.abs(fee.y - cash.y) < 2);
      }
      if (path === '/research') {
        const rows = await page.locator('.card-grid .card').evaluateAll(cards => cards.map(c => c.offsetTop));
        assert.equal(new Set(rows).size, 1);
      }
    }
    assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
    await page.locator('.skip-content').focus();
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'workbench', path);
  }
  await page.addScriptTag({content:axe.source});
  const issues = await page.evaluate(async () => {
    const result = await axe.run({runOnly:{type:'tag',values:[
      'wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa','best-practice',
    ]}});
    return result.violations.map(v => [v.id, v.nodes.map(n => n.target)]);
  });
  assert.deepEqual(issues, [], theme + ' ' + path + ' ' + JSON.stringify(issues));
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), path);
}

async function signIn(page) {
  await page.goto('/login');
  await page.fill('#username', process.env.SITE_USERNAME);
  await page.fill('#password', process.env.SITE_PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL(base + '/');
}

async function navigation(browser) {
  for (const [theme,width] of [['light',320],['dark',1280]]) {
    const page = await browserPage(browser);
    await page.setViewportSize({width,height:850});
    await page.emulateMedia({colorScheme:theme});
    await page.addInitScript(value => localStorage.setItem('jt-theme',value), theme);
    for (const path of ['/login','/register']) await verifyPage(page,path,theme);
    await signIn(page);
    for (const path of [...workspace,manage]) await verifyPage(page,path,theme);
    await page.goto('/quant');
    await page.locator('#tab-signals').focus();
    await page.keyboard.press('End');
    assert.equal(await page.evaluate(() => document.activeElement.id),'tab-lab');
    await page.keyboard.press('Home');
    await page.keyboard.press('ArrowRight');
    assert.equal(await page.evaluate(() => document.activeElement.id),'tab-sentiment');
    assert.ok(await page.locator('#panel-signals').isVisible());
    await page.keyboard.press('Enter');
    assert.ok(await page.locator('#panel-sentiment').isVisible());
    await page.keyboard.press('ArrowLeft');
    await page.keyboard.press('Space');
    assert.ok(await page.locator('#panel-signals').isVisible());
    await page.locator('#scan-tab-overview').focus();
    await page.keyboard.press('ArrowLeft');
    assert.equal(await page.evaluate(() => document.activeElement.id),'scan-tab-box');
    await page.keyboard.press('Space');
    assert.ok(await page.locator('#scan-panel-box').isVisible());
    await page.context().close();
    console.log(theme, width, '13 pages, landmarks, axe, keyboard OK');
  }
}

async function accounts(browser) {
  const owner = await browserPage(browser), member = await browserPage(browser);
  await owner.setViewportSize({width:320,height:750});
  await owner.goto('/login');
  await owner.click('#theme-toggle');
  assert.equal(await owner.getAttribute('html','data-theme'), 'light');
  await owner.click('#theme-toggle');
  assert.equal(await owner.getAttribute('html','data-theme'), 'dark');
  await owner.click('#theme-toggle');
  assert.ok(await owner.evaluate(() => !localStorage.getItem('jt-theme')));
  await owner.fill('#username','test-invalid');
  await owner.fill('#password', randomBytes(16).toString('hex'));
  await owner.click('.reveal');
  assert.equal(await owner.getAttribute('#password','type'), 'text');
  await owner.click('.reveal');
  await owner.click('[type=submit]');
  await owner.waitForSelector('#form-error:focus');
  assert.equal(await owner.inputValue('#password'),'');
  await signIn(owner);
  await owner.goto(manage);
  await owner.click('button:text("生成邀请码")');
  await owner.waitForSelector('#issued-code');
  await owner.evaluate(() => Object.defineProperty(navigator, 'clipboard', {value:undefined}));
  await owner.click('#copy-code');
  assert.match(await owner.textContent('#copy-result'), /手动复制/);
  const revoke = 'button:text("撤销")';
  owner.once('dialog', d => d.dismiss());
  await owner.click(revoke);
  assert.ok(await owner.isVisible(revoke));
  owner.once('dialog', d => d.accept());
  await owner.click(revoke);
  await owner.waitForSelector('li:target:has-text("已撤销")');
  await owner.click('button:text("生成邀请码")');
  await owner.waitForSelector('#issued-code');
  const invitation = await owner.textContent('#issued-code');
  await member.goto('/register');
  await member.click('button[type=submit]');
  await member.waitForSelector('#invite_code[aria-invalid=true]:focus');
  const secret = randomBytes(20).toString('hex');
  await member.fill('#invite_code',invitation);
  await member.fill('#username','测试研究员');
  await member.fill('#password',secret);
  await member.fill('#confirm_password',secret + 'x');
  await member.click('button[type=submit]');
  await member.waitForSelector('#confirm_password[aria-invalid=true]:focus');
  await member.fill('#confirm_password',secret);
  await member.click('button[type=submit]');
  await member.waitForURL(base + '/research');
  for (const path of research) {
    await member.goto(path);
    assert.equal(await member.locator('.mobile-quicknav a').count(),1);
    assert.equal(await member.locator('.mobile-quicknav a').getAttribute('href'),'/research');
    assert.ok(!await member.evaluate(() => document.body.innerText.includes('测试甲')));
  }
  for (const path of ['/quant','/charts','/backtest',manage,'/api/positions/edit-data'])
    assert.equal((await member.request.get(base+path)).status(),403);
  assert.equal((await member.goto(manage)).status(),403);
  assert.ok(await member.isVisible('a[href="/research"]'));
  assert.equal(await member.locator('input').count(),0);
  await member.click('a[href="/research"]');
  await member.waitForURL(base + '/research');
  await owner.goto(manage);
  owner.once('dialog', d => d.accept());
  await owner.click('[aria-label^="禁用成员"]');
  await owner.waitForSelector('li:target:has-text("已禁用")');
  await member.goto('/research');
  await member.waitForURL(base + '/login');
  owner.once('dialog', d => d.accept());
  await owner.click('[aria-label^="启用成员"]');
  await owner.waitForSelector('li:target:has-text("正常")');
  await owner.evaluate(() => localStorage.setItem('jungle-holdings-controls-v1',
    JSON.stringify({query:'测试甲',sort:'name'})));
  await owner.click('button:text("退出登录")');
  await owner.waitForURL(base + '/login');
  assert.deepEqual(await owner.evaluate(() =>
    JSON.parse(localStorage.getItem('jungle-holdings-controls-v1'))),{sort:'name'});
  console.log('Authentication, invitations, permissions, disabled sessions and logout OK');
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM || undefined});
  try {
    await accounts(browser);
    await navigation(browser);
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
