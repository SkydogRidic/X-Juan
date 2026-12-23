import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';

/**
 * 管理后台三个页面 + 新版 Live2D 渲染器的快速冒烟检查。
 * 运行：node test/ops-pages-check.mjs
 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const shots = 'test-output';
mkdirSync(shots, { recursive: true });

const browser = await chromium.launch({ channel: 'msedge', headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } });
const errors = [];
page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
page.on('console', (message) => {
  if (message.type() === 'error' && !/Failed to load resource|ERR_|WebGL/.test(message.text())) {
    errors.push(`console: ${message.text()}`);
  }
});

await page.goto(`${BASE}/admin/login`, { waitUntil: 'networkidle' });
await page.getByPlaceholder('admin').fill('admin');
await page.getByPlaceholder('••••••').fill('admin');
await page.getByRole('button', { name: '进入后台' }).click();
await page.waitForURL('**/admin/dashboard', { timeout: 15000 });

await page.goto(`${BASE}/admin/models`, { waitUntil: 'networkidle' });
await page.getByRole('heading', { name: '切换模型', exact: true }).waitFor({ timeout: 15000 });
console.log('models:', (await page.locator('.notice').first().innerText()).replace(/\s+/g, ' ').slice(0, 160));
await page.screenshot({ path: `${shots}/20-admin-models.png` });

await page.goto(`${BASE}/admin/skills`, { waitUntil: 'networkidle' });
await page.getByRole('heading', { name: '原版技能包' }).waitFor({ timeout: 15000 });
console.log('skills:', (await page.locator('.admin-card h2').allInnerTexts()).join(' | '));
await page.screenshot({ path: `${shots}/21-admin-skills.png` });

await page.goto(`${BASE}/admin/voices`, { waitUntil: 'networkidle' });
await page.getByRole('heading', { name: /当前景区声线/ }).waitFor({ timeout: 15000 });
console.log('voices:', (await page.locator('.voice-tabs [role=tab][aria-selected=true]').innerText()).trim());
await page.screenshot({ path: `${shots}/22-admin-voices.png`, fullPage: true });

// 开源 Live2D：不配置 XMOV，默认 auto 应选 Haru 接待员并完成模型加载。
await page.evaluate(() => window.localStorage.removeItem('xj.dh.kind'));
await page.goto(`${BASE}/visitor/welcome`, { waitUntil: 'networkidle' });
await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
await page.waitForSelector('.live2d-canvas[data-renderer-ready="true"]', { timeout: 45000 });
const canvas = await page.locator('.live2d-canvas').first().evaluate((el) => ({
  width: el.width, height: el.height, action: el.dataset.action, mouth: el.dataset.mouthState,
}));
console.log('live2d canvas:', JSON.stringify(canvas));
await page.screenshot({ path: `${shots}/23-visitor-live2d.png` });

await browser.close();
console.log(errors.length ? `PAGE ERRORS:\n${errors.join('\n')}` : 'NO PAGE/CONSOLE ERRORS');
process.exit(errors.length ? 1 : 0);
