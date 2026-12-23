import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';

const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const SHOT_DIR = 'test-output';
mkdirSync(SHOT_DIR, { recursive: true });

const errors = [];
const notes = [];

async function main() {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.on('pageerror', (err) => errors.push(`pageerror: ${err.message}`));
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push(`console: ${msg.text()}`);
  });

  // 1. 管理端数字人页内的 XMOV 配置区：打开时只预填，不自动连接。
  await page.goto(`${BASE}/admin/login`, { waitUntil: 'networkidle' });
  await page.fill('input[placeholder="admin"]', 'admin');
  await page.fill('input[type="password"]', 'admin');
  await page.getByRole('button', { name: /进入后台/ }).click();
  await page.waitForURL('**/admin/dashboard', { timeout: 15000 });
  await page.goto(`${BASE}/admin/avatar`, { waitUntil: 'networkidle' });
  await page.waitForSelector('.xmov-settings', { timeout: 15000 });
  await page.waitForSelector('.xmov-idle', { timeout: 15000 });
  notes.push(`idle hint: ${(await page.locator('.xmov-idle').innerText()).replace(/\s+/g, ' ').slice(0, 80)}`);
  await page.screenshot({ path: `${SHOT_DIR}/12-avatar-lab.png`, fullPage: false });

  // 2. 应用 XMOV 到游客端后，对话页徽标应变化
  await page.evaluate(() => window.localStorage.setItem('xj.dh.kind', 'xmov'));
  await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
  await page.waitForSelector('.stage-frame', { timeout: 20000 });
  const badge = await page.locator('.stage-badge').first().textContent();
  notes.push(`chat badge: ${badge}`);
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `${SHOT_DIR}/13-avatar-chat-xmov.png`, fullPage: false });

  // 3. 游客欢迎页仍渲染舞台，但不再暴露游客端联调台入口
  await page.goto(`${BASE}/visitor/welcome`, { waitUntil: 'networkidle' });
  await page.waitForSelector('.home-stage .stage-frame', { timeout: 20000 });
  if (await page.locator('.home-stage .lab-entry').count()) throw new Error('游客端不应再有联调台入口');
  await page.waitForTimeout(1200);
  await page.screenshot({ path: `${SHOT_DIR}/14-avatar-welcome-xmov.png`, fullPage: false });

  // 4. 回收运行时开关，避免影响用户默认视图
  await page.evaluate(() => window.localStorage.removeItem('xj.dh.kind'));

  await browser.close();
}

main()
  .then(() => {
    console.log(notes.join('\n'));
    console.log(errors.length ? `PAGE ERRORS:\n${errors.join('\n')}` : 'NO PAGE/CONSOLE ERRORS');
    process.exit(errors.length ? 1 : 0);
  })
  .catch((err) => {
    console.error('CHECK FAILED:', err);
    process.exit(2);
  });
