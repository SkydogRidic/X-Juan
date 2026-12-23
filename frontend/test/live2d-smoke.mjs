import { chromium } from 'playwright-core';

const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const browser = await chromium.launch({ channel: 'msedge', headless: true, args: ['--enable-webgl', '--ignore-gpu-blocklist'] });
const context = await browser.newContext({ viewport: { width: 1440, height: 980 } });
const page = await context.newPage();
const logs = [];
page.on('pageerror', (error) => logs.push(`pageerror: ${error.message}`));
page.on('console', (message) => { if (message.type() === 'error' || message.type() === 'warning') logs.push(`console.${message.type()}: ${message.text()}`); });
await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
let ok = false;
try {
  await page.waitForSelector('.live2d-canvas[data-renderer-ready="true"]', { timeout: 45000 });
  ok = true;
} catch (error) {
  logs.push('wait failed: ' + error.message.slice(0, 200));
}
const state = await page.evaluate(() => ({
  stageKind: document.querySelector('.stage-card')?.getAttribute('data-dh-kind'),
  chip: document.querySelector('.xmov-chip')?.textContent,
  ready: document.querySelector('.live2d-canvas')?.getAttribute('data-renderer-ready'),
  error: document.querySelector('.live2d-canvas')?.getAttribute('data-renderer-error'),
  webgl: (() => { try { const c = document.createElement('canvas'); return Boolean(c.getContext('webgl2') || c.getContext('webgl')); } catch { return false; } })(),
}));
console.log(JSON.stringify({ ok, state }));
console.log(logs.slice(0, 30).join('\n'));
await page.screenshot({ path: 'test-output/30-live2d-smoke.png' });
await browser.close();
process.exit(ok && state.stageKind === 'live2d' ? 0 : 1);
