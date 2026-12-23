import { chromium } from 'playwright-core';

/** 验证：文本先隐藏为“正在渲染声音…”，待音频真正开始播放时才和口型一起显示。 */
const BASE = process.env.BASE_URL ?? 'http://127.0.0.1:5174';

function makeWav(seconds = 2.2, rate = 16000) {
  const frames = Math.floor(rate * seconds);
  const buffer = Buffer.alloc(44 + frames * 2);
  buffer.write('RIFF', 0); buffer.writeUInt32LE(36 + frames * 2, 4); buffer.write('WAVE', 8);
  buffer.write('fmt ', 12); buffer.writeUInt32LE(16, 16); buffer.writeUInt16LE(1, 20);
  buffer.writeUInt16LE(1, 22); buffer.writeUInt32LE(rate, 24); buffer.writeUInt32LE(rate * 2, 28);
  buffer.writeUInt16LE(2, 32); buffer.writeUInt16LE(16, 34); buffer.write('data', 36);
  buffer.writeUInt32LE(frames * 2, 40);
  for (let i = 0; i < frames; i += 1) {
    const t = i / rate;
    const sample = Math.sin(2 * Math.PI * 180 * t) * 0.42 * (0.45 + 0.45 * Math.sin(2 * Math.PI * 3 * t));
    buffer.writeInt16LE(Math.round(sample * 32767), 44 + i * 2);
  }
  return buffer;
}

const browser = await chromium.launch({
  channel: 'msedge', headless: true, args: ['--enable-webgl', '--ignore-gpu-blocklist'],
});
const page = await browser.newPage({ viewport: { width: 1440, height: 980 } });
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
let ttsRequests = 0;
await page.route('**/api/public/voice/audio', async (route) => {
  ttsRequests += 1;
  // 人为让“声音渲染”有明显等待，确认这段时间文本确实不提前露出。
  await new Promise((resolve) => setTimeout(resolve, 2000));
  await route.fulfill({ status: 200, contentType: 'audio/wav', body: makeWav() });
});

await page.goto(`${BASE}/visitor/chat`, { waitUntil: 'networkidle' });
await page.waitForSelector('.live2d-canvas[data-renderer-ready="true"]', { timeout: 45000 });
await page.locator('.composer textarea').fill('灵山大佛有多高？');
await page.getByRole('button', { name: '发送', exact: true }).click();

const pending = page.getByText('正在渲染声音…', { exact: true }).first();
await pending.waitFor({ timeout: 90000 });
const pendingBubble = (await page.locator('.msg.assistant .bubble').last().innerText()).trim();
const pendingStage = (await page.locator('.stage-state').innerText()).trim();
const pendingHasAnswer = pendingBubble.includes('灵山大佛');
await page.screenshot({ path: 'test-output/33-voice-rendering-wait.png' });

await page.waitForFunction(() => {
  const bubbles = document.querySelectorAll('.msg.assistant .bubble');
  const last = bubbles[bubbles.length - 1];
  return Boolean(last && !last.classList.contains('streaming') && (last.textContent || '').includes('灵山大佛'));
}, null, { timeout: 30000 });
const finalBubble = (await page.locator('.msg.assistant .bubble').last().innerText()).trim();
let openedMouth = false;
let peakMouthParam = 0;
const started = Date.now();
while (Date.now() - started < 10000 && !openedMouth) {
  const state = await page.locator('.live2d-canvas').evaluate((el) => ({
    mouth: el.dataset.mouthState, mouthParam: Number(el.dataset.mouthParam || '0'),
  }));
  peakMouthParam = Math.max(peakMouthParam, state.mouthParam);
  if (state.mouth && state.mouth !== 'closed') openedMouth = true;
  await page.waitForTimeout(80);
}
await page.screenshot({ path: 'test-output/34-voice-sync-playing.png' });
console.log(JSON.stringify({ pendingBubble, pendingStage, pendingHasAnswer, finalBubble: finalBubble.slice(0, 80), openedMouth, peakMouthParam, ttsRequests }));
await browser.close();
const ok = pendingBubble === '正在渲染声音…' && !pendingHasAnswer && pendingStage.includes('渲染')
  && finalBubble.includes('灵山大佛') && !finalBubble.includes('正在渲染声音') && openedMouth && ttsRequests > 0 && !errors.length;
process.exit(ok ? 0 : 1);
