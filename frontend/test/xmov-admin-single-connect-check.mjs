import { chromium } from 'playwright-core';

/**
 * 回归：管理端 XMOV 面板在数据加载、StrictMode 效果重跑时只能建立一条会话。
 * 之前会先建一个无声音会话、数据回来后重建，账号并发数为 1 时直接报 UNKNOWN_ERROR 7。
 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const browser = await chromium.launch({ channel: 'msedge', headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 980 } });
await context.addInitScript(() => {
  window.localStorage.setItem('xj.xmov.config', JSON.stringify({
    appId: 'fake-app', appSecret: 'fake-secret',
    gatewayServer: 'https://nebula-agent.xingyun3d.com/user/v1/ttsa_v2/session',
  }));
  window.__xmovCount = 0;
  class FakeXingyunAvatarAgent {
    constructor(options) {
      window.__xmovCount += 1;
      this.options = options;
      window.__xmovLastOptions = options;
    }
    async init() {
      // 模拟真实 SDK：它会把容器的 inline style 改成 relative 并保留其余 style。
      const el = this.options.container;
      const style = el.getAttribute('style');
      el.setAttribute('style', style ? `position:relative;overflow:hidden;${style}` : 'position:relative;overflow:hidden;');
      setTimeout(() => this.options.onStatusChange?.(0), 20);
      return Promise.resolve();
    }
    speak() {}
    interrupt() { return 0; }
    idle() {}
    listen() {}
    think() {}
    destroy() { return Promise.resolve(); }
  }
  window.XingyunAvatarAgent = FakeXingyunAvatarAgent;
});
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
await page.goto(`${BASE}/admin/login`, { waitUntil: 'networkidle' });
await page.fill('input[placeholder="admin"]', 'admin');
await page.fill('input[type="password"]', 'admin');
await page.getByRole('button', { name: /进入后台/ }).click();
await page.waitForURL('**/admin/dashboard', { timeout: 15000 });
await page.goto(`${BASE}/admin/avatar`, { waitUntil: 'networkidle' });
await page.getByRole('heading', { name: 'XMOV 3D 接入（可选）' }).waitFor();
// 画面打开时只预填，不自动连接；必须点“保存并连接”才会开始加载。
await page.waitForTimeout(1000);
const countBeforeConnect = await page.evaluate(() => window.__xmovCount);
await page.getByRole('button', { name: '保存并连接' }).click();
await page.waitForFunction(() => window.__xmovCount >= 1, null, { timeout: 20000 });
await page.waitForTimeout(1800);
const count = await page.evaluate(() => window.__xmovCount);
const chip = await page.locator('.xmov-chip').first().innerText();
const layout = await page.evaluate(() => window.__xmovLastOptions?.config?.layout);
const dims = await page.locator('.xmov-canvas').first().evaluate((el) => {
  const rect = el.getBoundingClientRect();
  return { width: Math.round(rect.width), height: Math.round(rect.height) };
});
const topAtCanvasCenter = await page.locator('.xmov-settings .xmov-canvas').first().evaluate((el) => {
  const r = el.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return Boolean(hit && (hit === el || el.contains(hit)));
});
// SPA 内切到声音库再回来：模型/会话应复用，不重连也不重新加载。
await page.locator('.admin-nav a', { hasText: '声音库' }).click();
await page.waitForURL('**/admin/voices', { timeout: 15000 });
await page.waitForTimeout(600);
await page.locator('.admin-nav a', { hasText: '数字人' }).click();
await page.waitForURL('**/admin/avatar', { timeout: 15000 });
await page.getByRole('heading', { name: 'XMOV 3D 接入（可选）' }).waitFor();
await page.waitForTimeout(1200);
const countAfterTabSwitch = await page.evaluate(() => window.__xmovCount);
await page.evaluate(() => window.__xmovLastOptions.onStatusChange(4));
await page.waitForTimeout(100);
const disconnectedNoOverlay = await page.locator('.xmov-settings .xmov-fallback').evaluate((el) =>
  el.classList.contains('is-hidden') || getComputedStyle(el).opacity === '0');
console.log(JSON.stringify({ countBeforeConnect, connectionCount: count, chip, canvas: dims, topAtCanvasCenter, layout, countAfterTabSwitch, disconnectedNoOverlay, errors }));
await browser.close();
process.exit(countBeforeConnect === 0 && count === 1 && countAfterTabSwitch === 1 && chip.includes('在线')
  && layout?.avatar?.h_align === 'center' && layout?.avatar?.v_align === 'center'
  && topAtCanvasCenter && disconnectedNoOverlay && dims.width > 100 && dims.height > 200 && errors.length === 0 ? 0 : 1);
