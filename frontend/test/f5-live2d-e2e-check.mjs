import { chromium } from 'playwright-core';

/** 真实端到端：真实大模型回答 → 本机 F5-TTS 声线 → Live2D Haru 口型/官方动作。 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const browser = await chromium.launch({
  channel: 'msedge', headless: true, args: ['--enable-webgl', '--ignore-gpu-blocklist'],
});
const context = await browser.newContext({ viewport: { width: 1440, height: 980 } });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
page.on('console', (message) => {
  if (message.type() === 'error' && !/WebGL|Failed to load resource/.test(message.text())) errors.push(`console: ${message.text()}`);
});

await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
await page.waitForSelector('.live2d-canvas[data-renderer-ready="true"]', { timeout: 45000 });
const kind = await page.locator('.stage-card').getAttribute('data-dh-kind');
const ttsPromise = page.waitForResponse(
  (response) => response.request().method() === 'POST' && response.url().includes('/api/public/voice/audio'),
  { timeout: 180000 },
);
await page.locator('.composer textarea').fill('灵山大佛有多高？');
await page.getByRole('button', { name: '发送', exact: true }).click();
const tts = await ttsPromise;
const audioBytes = (await tts.body()).length;
await page.waitForFunction(() => {
  const bubbles = document.querySelectorAll('.msg.assistant .bubble');
  const last = bubbles[bubbles.length - 1];
  return Boolean(last && !last.classList.contains('streaming') && (last.textContent || '').trim().length > 10);
}, null, { timeout: 30000 });
const answer = (await page.locator('.msg.assistant .bubble').last().innerText()).trim();

let peakMouth = 0;
let peakMouthParam = 0;
let openedMouth = false;
let action = '';
const started = Date.now();
while (Date.now() - started < 30000 && !openedMouth) {
  const state = await page.locator('.live2d-canvas').evaluate((el) => ({
    mouth: el.dataset.mouthState, value: Number(el.dataset.mouth || '0'),
    mouthParam: Number(el.dataset.mouthParam || '0'), action: el.dataset.action,
  }));
  peakMouth = Math.max(peakMouth, state.value);
  peakMouthParam = Math.max(peakMouthParam, state.mouthParam);
  action = state.action || '';
  if (state.mouth && state.mouth !== 'closed') openedMouth = true;
  await page.waitForTimeout(100);
}
await page.waitForTimeout(180);
await page.screenshot({ path: 'test-output/32-f5-live2d-e2e.png' });
console.log(JSON.stringify({
  kind, ttsStatus: tts.status(), ttsContentType: tts.headers()['content-type'], audioBytes,
  answerPreview: answer.slice(0, 100), openedMouth, peakMouth, peakMouthParam, action,
}));
await browser.close();
if (errors.length) console.log(errors.join('\n'));
const ok = kind === 'live2d' && tts.ok() && audioBytes > 50000
  && answer.length > 0 && openedMouth && peakMouthParam > 0.05 && !errors.length;
process.exit(ok ? 0 : 1);
