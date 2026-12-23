import { chromium } from 'playwright-core';

/** 根入口、管理员登录、数字人页内 XMOV 面板、旧 /visitor/avatar-lab 重定向。 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const browser = await chromium.launch({ channel: 'msedge', headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 980 } });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));

await page.goto(`${BASE}/`, { waitUntil: 'networkidle' });
if (new URL(page.url()).pathname !== '/') throw new Error(`入口页被自动跳转了：${page.url()}`);
const choices = await page.locator('.entry-choice').allInnerTexts();
if (choices.length !== 2 || !choices.some((text) => text.includes('游客端')) || !choices.some((text) => text.includes('管理员端'))) {
  throw new Error(`入口选择不完整：${JSON.stringify(choices)}`);
}
await page.screenshot({ path: 'test-output/35-entry-page.png' });

await page.getByRole('link', { name: /进入游客端/ }).click();
await page.waitForURL('**/visitor/welcome');
if (await page.locator('.lab-entry').count()) throw new Error('游客端仍然暴露旧联调台入口');

await page.goto(`${BASE}/`);
await page.getByRole('link', { name: /管理员登录/ }).click();
await page.waitForURL('**/admin/login');
await page.fill('input[placeholder="admin"]', 'admin');
await page.fill('input[type="password"]', 'admin');
await page.getByRole('button', { name: /进入后台/ }).click();
await page.waitForURL('**/admin/dashboard', { timeout: 15000 });
await page.locator('.admin-nav a', { hasText: '数字人' }).click();
await page.waitForURL('**/admin/avatar', { timeout: 15000 });
await page.getByRole('heading', { name: 'XMOV 3D 接入（可选）' }).waitFor({ timeout: 15000 });
await page.getByRole('button', { name: '保存并连接' }).waitFor();
await page.locator('.xmov-idle').waitFor({ timeout: 15000 });
await page.getByRole('link', { name: '去对话页' }).waitFor();
const providerConfigText = await page.locator('.xmov-settings textarea[placeholder*="app_id"]').inputValue();
const providerConfigAutoFilled = providerConfigText.includes('"app_id"') && providerConfigText.includes('"access_token"');
await page.screenshot({ path: 'test-output/36-admin-avatar-xmov.png', fullPage: true });

await page.goto(`${BASE}/visitor/avatar-lab`, { waitUntil: 'networkidle' });
if (new URL(page.url()).pathname !== '/admin/avatar') throw new Error(`旧入口未重定向：${page.url()}`);
await page.getByRole('heading', { name: 'XMOV 3D 接入（可选）' }).waitFor();

console.log(JSON.stringify({
  entryChoices: choices.map((text) => text.replace(/\s+/g, ' ').slice(0, 80)),
  adminXmovPanel: true,
  providerConfigAutoFilled,
  oldLabRedirect: '/admin/avatar',
  errors,
}));
await browser.close();
process.exit(errors.length || !providerConfigAutoFilled ? 1 : 0);
