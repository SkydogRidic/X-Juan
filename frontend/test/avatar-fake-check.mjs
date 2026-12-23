// 用假凭据验证：SDK 加载/鉴权失败时页面不崩、有明确提示，并退回静态形象。
import { chromium } from 'playwright-core';

const BASE = process.env.BASE_URL || 'http://127.0.0.1:5174';
const errors = [];
const browser = await chromium.launch({ channel: 'msedge', headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => {
  if (m.type() === 'error' && !/xmovAvatar|Failed to load resource|WebGL|vite/.test(m.text())) {
    errors.push(`console: ${m.text()}`);
  }
});

await page.goto(`${BASE}/admin/login`, { waitUntil: 'networkidle' });
await page.fill('input[placeholder="admin"]', 'admin');
await page.fill('input[type="password"]', 'admin');
await page.getByRole('button', { name: /进入后台/ }).click();
await page.waitForURL('**/admin/dashboard', { timeout: 15000 });
await page.goto(`${BASE}/admin/avatar`, { waitUntil: 'networkidle' });
await page.evaluate(() => {
  window.localStorage.setItem(
    'xj.xmov.config',
    JSON.stringify({ appId: 'fake-app-id', appSecret: 'fake-secret', gatewayServer: 'wss://fake.invalid/gateway' }),
  );
});
await page.reload({ waitUntil: 'networkidle' });
await page.getByRole('button', { name: '保存并连接' }).click();

// 等 SDK 拉取 + 鉴权失败（最长 45s），期间 UI 必须保持可用
await page.waitForTimeout(45000);

const chip = (await page.locator('.xmov-chip').innerText().catch(() => '(none)')).trim();
const fallbackVisible = await page.locator('.lab-host img.xmov-fallback').isVisible().catch(() => false);
const logRows = await page.locator('.lab-log-row').count().catch(() => 0);
const logText = (await page.locator('.lab-log').innerText().catch(() => '')).slice(-600);
const saveBtnUsable = await page.locator('button:has-text("保存并连接")').isEnabled().catch(() => false);
await page.screenshot({ path: 'test-output/15-avatar-lab-fake.png' });

await page.evaluate(() => window.localStorage.removeItem('xj.xmov.config'));

console.log(`chip: ${chip}`);
console.log(`fallback visible: ${fallbackVisible}`);
console.log(`log rows: ${logRows}, save button usable: ${saveBtnUsable}`);
console.log(`--- log tail ---\n${logText}`);
console.log(errors.length ? `ERRORS:\n${errors.join('\n')}` : 'NO PAGE/CONSOLE ERRORS');

await browser.close();
process.exit(0);
