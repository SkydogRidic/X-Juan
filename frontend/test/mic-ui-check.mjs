import { chromium } from 'playwright-core';

/** 用浏览器假麦克风 + 转写接口桩，验证“录音 → 停止 → 识别文本 → 作为问题发送”的 UI 流程。 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';
const browser = await chromium.launch({
  channel: 'msedge', headless: true,
  args: ['--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'],
});
const context = await browser.newContext({ viewport: { width: 1440, height: 980 } });
await context.grantPermissions(['microphone'], { origin: BASE });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
let received = null;
await page.route('**/api/public/asr/transcribe', async (route) => {
  const request = route.request();
  received = { method: request.method(), type: request.headers()['content-type'] || '' };
  await route.fulfill({
    status: 200, contentType: 'application/json; charset=utf-8',
    body: JSON.stringify({ text: '灵山大佛有多高？', language: 'zh', duration_sec: 1.2, took_ms: 88 }),
  });
});

await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
await page.waitForSelector('.stage-frame');
await page.getByRole('button', { name: '语音提问' }).click();
await page.getByText('语音提问', { exact: true }).first().waitFor();
await page.getByRole('button', { name: '● 开始录音' }).click();
await page.getByRole('button', { name: '■ 停止并识别' }).waitFor({ timeout: 15000 });
await page.waitForTimeout(600);
await page.getByRole('button', { name: '■ 停止并识别' }).click();
await page.locator('.modal textarea').last().waitFor({ timeout: 15000 });
await page.waitForFunction(() => {
  const areas = [...document.querySelectorAll('textarea')];
  return areas.some((area) => area.value.includes('灵山大佛有多高'));
}, null, { timeout: 20000 });
const recognized = await page.locator('.modal textarea').last().inputValue();
await page.getByRole('button', { name: '作为问题发送' }).click();
await page.waitForFunction(() => [...document.querySelectorAll('.msg.user .bubble')].some((el) => el.textContent?.includes('灵山大佛有多高')), null, { timeout: 15000 });
await page.screenshot({ path: 'test-output/27-mic-question.png' });
console.log(JSON.stringify({ recognized, received }));
await browser.close();
if (errors.length) console.log(errors.join('\n'));
process.exit(recognized.includes('灵山大佛') && received?.type?.includes('multipart/form-data') && !errors.length ? 0 : 1);
